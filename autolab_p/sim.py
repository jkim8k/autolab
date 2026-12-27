"""Drop-in simulator bridges, safety-monitored rollout sessions, and runtime environment probing.

MODULE_VERSION 1.3 (1.0: SimSession/EpisodeContext, MuJoCoAdapter, IsaacSimAdapter, score_stage, probe;
1.1: seal before app.close; 1.2: inline_assets outside AUTOLAB_OUTPUT; 1.3: scaffold extracted to autolab_p.scaffold)
"""

import contextlib, hashlib, importlib, inspect, json, math, os, random, re, shutil, subprocess, sys, tempfile
from pathlib import Path
from . import env as env_module, rollout as rollout_module, safety as safety_module
from .scaffold import DEFAULT_PLANAR_MJCF, ENGINES, SimError, _sha256_file, scaffold_project

MODULE_VERSION = "1.3"
ARCH_MAP = {"x86_64": "x86_64", "amd64": "x86_64", "AMD64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
PINNED_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")

def _to_python(v):
    if v is None or isinstance(v, (bool, int, float, str)): return v
    for attr in ("detach", "cpu", "tolist"):
        if hasattr(v, attr) and callable(getattr(v, attr)): v = getattr(v, attr)()
    if isinstance(v, (list, tuple)): return [_to_python(x) for x in v]
    if isinstance(v, dict): return {k: _to_python(x) for k, x in v.items()}
    try: return float(v)
    except (TypeError, ValueError): return v

def _to_floats(v):
    if v is None: return None
    raw = _to_python(v)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool): return [float(raw)]
    if isinstance(raw, list):
        if len(raw) == 1 and isinstance(raw[0], list): raw = raw[0]
        return [float(x) for x in raw]
    return None

def _to_scalar(v, default=0.0):
    if v is None: return default
    raw = _to_python(v)
    while isinstance(raw, list) and len(raw) == 1: raw = raw[0]
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else default

def _to_bool(v):
    raw = _to_python(v)
    while isinstance(raw, list) and len(raw) == 1: raw = raw[0]
    return bool(raw)

def _call_arity(fn, *args):
    try: params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError): return fn(*args)
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params): return fn(*args)
    pos = sum(1 for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD))
    return fn(*args[:max(0, min(pos, len(args)))])

def _clamp_like(a, lim):
    for m in ("clamp", "clip"):
        if hasattr(a, m) and callable(getattr(a, m)): return getattr(a, m)(-lim, lim)
    if isinstance(a, tuple): return tuple(_clamp_like(v, lim) for v in a)
    if isinstance(a, list): return [_clamp_like(v, lim) for v in a]
    return max(-lim, min(lim, float(a))) if isinstance(a, (int, float)) and not isinstance(a, bool) else a

def _scale_value(b, f):
    if isinstance(b, list): return [_scale_value(v, f) for v in b]
    if isinstance(b, tuple): return tuple(_scale_value(v, f) for v in b)
    return b * f

def _copy_buf(v):
    if hasattr(v, "copy") and callable(v.copy): return v.copy()
    if isinstance(v, list): return [_copy_buf(x) for x in v]
    if isinstance(v, tuple): return tuple(_copy_buf(x) for x in v)
    return v

def _assign_buf(target, attr, val):
    cur = getattr(target, attr)
    try: cur[:] = val
    except (TypeError, ValueError): setattr(target, attr, val)

class EpisodeContext:
    def __init__(self, session, episode_id, index, seed):
        self.session, self.episode_id, self.index, self.seed = session, episode_id, int(index), int(seed)
        self.rng, self.steps, self.total_reward, self.violations = random.Random(self.seed), 0, 0.0, 0
        self.stopped, self.done, self.success, self._recorded = False, False, False, False
        self.metrics, self.info, self.trajectory = {}, {}, []

    def guard_action(self, action):
        envp = self.session.envelope
        if envp.on_violation != "clamp" or envp.max_joint_vel is None: return action
        vals = _to_floats(action)
        if vals is not None and max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0) > envp.max_joint_vel:
            chk = self.session.monitor.check(self.episode_id, self.steps + 1, joint_vel=vals)
            if chk["violated"]: self.violations += len(chk["violations"])
        return _clamp_like(action, envp.max_joint_vel)

    def step(self, *, position=None, joint_vel=None, force_n=None, dt_s=None, reward=0.0, done=False, success=False, metrics=None, info=None, point=None):
        self.steps += 1
        pos, jvel = _to_floats(position), _to_floats(joint_vel)
        frc, dt = (_to_scalar(force_n, None) if force_n is not None else None), (_to_scalar(dt_s, None) if dt_s is not None else None)
        self.total_reward += _to_scalar(reward, 0.0)
        pt = _to_floats(point) if point is not None else pos
        if pt and len(pt) >= 2: self.trajectory.append([round(pt[0], 5), round(pt[1], 5)])
        chk = self.session.monitor.check(self.episode_id, self.steps, position=pos, joint_vel=jvel, force_n=frc, dt_s=dt)
        if chk["violated"]:
            self.violations += len(chk["violations"])
            if chk["action"] in ("stop", "e_stop"): self.stopped = self.done = True
        if metrics: self.metrics.update({k: _to_scalar(v) for k, v in metrics.items()})
        if info: self.info.update(dict(info))
        if _to_bool(success) and not self.stopped: self.success = True
        if _to_bool(done) or (self.session.max_episode_steps and self.steps >= self.session.max_episode_steps): self.done = True
        return {**chk, "stopped": self.stopped, "done": self.done}

    def finish(self, *, success=None, reward=None, metrics=None, info=None):
        if self._recorded: return None
        self._recorded = True
        if metrics: self.metrics.update({k: _to_scalar(v) for k, v in metrics.items()})
        if info: self.info.update(dict(info))
        return self.session.recorder.record_episode(
            self.episode_id, success=self.success if success is None else (bool(success) and not self.stopped),
            reward=round(self.total_reward if reward is None else float(reward), 6), steps=self.steps,
            metrics=self.metrics or None, trajectory=self.trajectory or None, safety_violations=self.violations, info=self.info or None)

class SimSession:
    def __init__(self, config, out_dir, *, config_path=None):
        if not isinstance(config, dict): raise SimError("invalid_config", "AUTOLAB_CONFIG must contain a JSON object")
        self.config, self.config_path = config, Path(config_path) if config_path else None
        self.job_dir, self.out_dir = (self.config_path.parent if self.config_path else Path.cwd()), Path(out_dir)
        self.env_doc = env_module.from_config(config)
        self.env_pin, self.env_digest, self.env_spec = self.env_doc["pin"], self.env_doc["digest"], self.env_doc["spec"]
        self.env_params, self.params = dict(self.env_spec.get("params") or {}), dict(config.get("params") or {})
        self.seed = int(config.get("seed", os.environ.get("AUTOLAB_SEED", 0)))
        sim_cfg, saf_cfg = self.env_spec.get("simulator") or {}, self.env_spec.get("safety") or {}
        self.engine, self.timestep_s = sim_cfg.get("engine", ""), float(sim_cfg.get("timestep_s", 0.02))
        self.max_episode_steps = int(sim_cfg.get("max_episode_steps") or saf_cfg.get("max_steps") or 200)
        self.domain_randomization = dict(sim_cfg.get("domain_randomization") or {})
        self.episodes_per_seed = int(self.env_params.get("episodes_per_seed", self.params.get("episodes_per_seed", 10)))
        self.envelope = safety_module.SafetyEnvelope.from_env(self.env_spec)
        self.monitor = safety_module.SafetyMonitor(self.envelope, armed=True)
        self.recorder = rollout_module.RolloutRecorder(self.out_dir, env_pin=self.env_pin, env_digest=self.env_digest, safety_monitor=self.monitor)
        self._closed, self._written, self._asset_tmpdir = False, None, None

    @classmethod
    def from_env(cls, *, config_path=None, out_dir=None):
        cfg_raw, out_raw = config_path or os.environ.get("AUTOLAB_CONFIG"), out_dir or os.environ.get("AUTOLAB_OUTPUT")
        if not cfg_raw or not out_raw:
            raise SimError("missing_autolab_env", "AUTOLAB_CONFIG and AUTOLAB_OUTPUT must be set (or passed explicitly)")
        cfg_p = Path(cfg_raw)
        if not cfg_p.is_file(): raise SimError("missing_config", f"AUTOLAB_CONFIG file not found: {cfg_p}")
        return cls(json.loads(cfg_p.read_text(encoding="utf-8")), out_raw, config_path=cfg_p)

    def resolve_asset(self, name, search_dirs=None):
        entry = next((i for i in (self.env_doc.get("files") or []) if i.get("name") == name), None)
        if entry is None:
            raise SimError("unknown_asset", f"environment {self.env_pin} declares no asset {name!r}", {"asset": name, "environment": self.env_pin})
        roots = [Path(d) for d in (search_dirs or ())] + [self.job_dir] + [
            Path(v) for v in (self.config.get("caches") or {}).values() if v] + [
            Path(v) for k, v in sorted(os.environ.items()) if k.startswith("AUTOLAB_CACHE_") and v]
        rel, base = entry["path"], Path(entry["path"]).name
        for root in roots:
            for cand in (root / rel, root / base, root / "assets" / base):
                if cand.is_file():
                    got = _sha256_file(cand)
                    if got != entry["sha256"]:
                        raise SimError("asset_tampered", f"asset {name!r} at {cand} has sha256 {got}, expected {entry['sha256']}",
                                       {"asset": name, "path": str(cand), "expected": entry["sha256"], "got": got})
                    return cand.resolve()
        inline = (self.env_doc.get("inline_assets") or {}).get(name)
        if isinstance(inline, dict) and isinstance(inline.get("text"), str):
            raw = inline["text"].encode("utf-8")
            got = hashlib.sha256(raw).hexdigest()
            if got != entry["sha256"]:
                raise SimError("asset_tampered", f"inline asset {name!r} has sha256 {got}, expected {entry['sha256']}",
                               {"asset": name, "expected": entry["sha256"], "got": got})
            if self._asset_tmpdir is None: self._asset_tmpdir = Path(tempfile.mkdtemp(prefix="autolab-p-assets-"))
            dest = (self._asset_tmpdir / rel).resolve()
            dest.relative_to(self._asset_tmpdir.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.is_file(): dest.write_bytes(raw)
            return dest
        raise SimError("missing_asset", f"pinned asset {name!r} ({rel}, sha256:{entry['sha256'][:12]}) not found in job or cache dirs",
                       {"asset": name, "path": rel, "sha256": entry["sha256"]})

    def episodes(self, n=None):
        for idx in range(self.episodes_per_seed if n is None else int(n)):
            ep = EpisodeContext(self, f"seed{self.seed}-ep{idx}", idx, self.seed * 100003 + idx)
            yield ep
            ep.finish()

    def _cleanup_assets(self):
        if self._asset_tmpdir is not None:
            shutil.rmtree(self._asset_tmpdir, ignore_errors=True)
            self._asset_tmpdir = None

    def close(self):
        if not self._closed:
            self._written, self._closed = self.recorder.write(), True
        self._cleanup_assets()
        return self._written

    def __enter__(self): return self
    def __exit__(self, exc_type, exc, tb):
        if exc_type is None: self.close()
        else: self._cleanup_assets()
        return False

def _configure_headless_gl():
    if "MUJOCO_GL" not in os.environ:
        os.environ["MUJOCO_GL"] = "egl" if os.environ.get("CUDA_VISIBLE_DEVICES") not in (None, "", "-1") else "osmesa"

def _import_mujoco(mujoco_module=None):
    if mujoco_module is not None: return mujoco_module
    _configure_headless_gl()
    try: return importlib.import_module("mujoco")
    except ImportError as exc:
        raise SimError("mujoco_not_installed", "mujoco is not installed in this runtime; run 'autolab-p sim onboard --engine mujoco ...'") from exc

def _draw_scale(spec, rng):
    if isinstance(spec, (int, float)) and not isinstance(spec, bool): return float(spec)
    if isinstance(spec, (list, tuple)) and len(spec) == 2: return rng.uniform(float(spec[0]), float(spec[1]))
    if isinstance(spec, dict) and "low" in spec and "high" in spec: return rng.uniform(float(spec["low"]), float(spec["high"]))
    raise SimError("bad_domain_randomization", f"invalid scale specification: {spec!r}")

class MuJoCoAdapter:
    def __init__(self, model, data, sim=None, *, mujoco_module=None):
        self.mj, self.model, self.data, self._base = _import_mujoco(mujoco_module), model, data, {}
        if hasattr(model, "opt") and hasattr(model.opt, "gravity"): self._base["gravity"] = _copy_buf(model.opt.gravity)
        for attr in ("geom_friction", "body_mass", "dof_damping"):
            if hasattr(model, attr): self._base[attr] = _copy_buf(getattr(model, attr))
        if sim is not None:
            if hasattr(model, "opt"): model.opt.timestep = float(sim.timestep_s)
            if sim.domain_randomization: self.apply_domain_randomization(sim.domain_randomization, seed=sim.seed)

    @classmethod
    def from_xml(cls, path_or_xml, sim=None, *, mujoco_module=None):
        mj = _import_mujoco(mujoco_module)
        if isinstance(path_or_xml, str) and path_or_xml.lstrip().startswith("<"):
            model = mj.MjModel.from_xml_string(path_or_xml)
        else:
            p = Path(path_or_xml)
            if not p.is_file(): raise SimError("missing_scene", f"MuJoCo XML file not found: {p}")
            model = mj.MjModel.from_xml_path(str(p))
        return cls(model, mj.MjData(model), sim=sim, mujoco_module=mj)

    def apply_domain_randomization(self, dr_cfg, *, seed=0):
        if not dr_cfg: return {}
        rng, applied = random.Random(int(seed)), {}
        if "gravity_scale" in dr_cfg and "gravity" in self._base:
            f = _draw_scale(dr_cfg["gravity_scale"], rng)
            _assign_buf(self.model.opt, "gravity", _scale_value(self._base["gravity"], f))
            applied["gravity_scale"] = f
        for key, attr in (("friction_scale", "geom_friction"), ("mass_scale", "body_mass"), ("damping_scale", "dof_damping")):
            if key in dr_cfg and attr in self._base:
                f = _draw_scale(dr_cfg[key], rng)
                _assign_buf(self.model, attr, _scale_value(self._base[attr], f))
                applied[key] = f
        return applied

    def reset(self, *, dr_cfg=None, seed=0):
        self.mj.mj_resetData(self.model, self.data)
        applied = self.apply_domain_randomization(dr_cfg, seed=seed) if dr_cfg else {}
        if hasattr(self.mj, "mj_forward"): self.mj.mj_forward(self.model, self.data)
        return applied

    def _obj_id(self, obj_type, name_or_id):
        if isinstance(name_or_id, int): return name_or_id
        idx = self.mj.mj_name2id(self.model, obj_type, name_or_id)
        if idx < 0: raise SimError("unknown_mujoco_object", f"MuJoCo object not found: {name_or_id!r}")
        return int(idx)

    def extract_state(self, *, ee_site=None, ee_body=None):
        pos = (_to_floats(self.data.site_xpos[self._obj_id(self.mj.mjtObj.mjOBJ_SITE, ee_site)]) if ee_site is not None
               else _to_floats(self.data.xpos[self._obj_id(self.mj.mjtObj.mjOBJ_BODY, ee_body)]) if ee_body is not None
               else _to_floats(getattr(self.data, "qpos", None)))
        qpos, jvel = _to_floats(getattr(self.data, "qpos", None)), _to_floats(getattr(self.data, "qvel", None))
        force_n, cfrc = None, _to_python(getattr(self.data, "cfrc_ext", None))
        if isinstance(cfrc, list) and cfrc:
            if isinstance(cfrc[0], list):
                force_n = max((math.sqrt(sum(float(v) * float(v) for v in (row[3:6] if len(row) >= 6 else row))) for row in cfrc), default=0.0)
            else:
                force_n = math.sqrt(sum(float(v) * float(v) for v in cfrc))
        elif (sdata := _to_floats(getattr(self.data, "sensordata", None))):
            force_n = math.sqrt(sum(v * v for v in sdata))
        return {"position": pos, "joint_vel": jvel, "force_n": force_n, "qpos": qpos, "qvel": jvel, "time": float(getattr(self.data, "time", 0.0))}

    def _set_ctrl(self, action):
        vals = _to_floats(action) if action is not None and hasattr(self.data, "ctrl") else None
        if vals is None: return
        try: self.data.ctrl[:len(vals)] = vals
        except (TypeError, ValueError): self.data.ctrl = list(vals)

    def run_rollout(self, sim, policy, *, reset_fn=None, reward_fn=None, success_fn=None, ee_site=None, ee_body=None, substeps=1, n_episodes=None):
        substeps = max(1, int(substeps))
        for ep in sim.episodes(n_episodes):
            dr = self.reset(dr_cfg=sim.domain_randomization or None, seed=ep.seed)
            if dr: ep.info["domain_randomization"] = {k: round(v, 5) for k, v in dr.items()}
            if reset_fn is not None:
                _call_arity(reset_fn, self.model, self.data, ep)
                if hasattr(self.mj, "mj_forward"): self.mj.mj_forward(self.model, self.data)
            for _ in range(sim.max_episode_steps):
                self._set_ctrl(ep.guard_action(_call_arity(policy, self.extract_state(ee_site=ee_site, ee_body=ee_body), ep)))
                for _ in range(substeps): self.mj.mj_step(self.model, self.data)
                nxt = self.extract_state(ee_site=ee_site, ee_body=ee_body)
                rew = _to_scalar(_call_arity(reward_fn, nxt, ep), 0.0) if reward_fn else 0.0
                succ = _to_bool(_call_arity(success_fn, nxt, ep)) if success_fn else False
                ep.step(position=nxt["position"], joint_vel=nxt["joint_vel"], force_n=nxt["force_n"], dt_s=sim.timestep_s * substeps, reward=rew, done=succ, success=succ)
                if ep.done: break
        return {"episodes": len(sim.recorder.episodes), "intervention": sim.monitor.intervention, "violations": len(sim.monitor.violations)}

def _resolve_attr(override, candidates, err_code, err_msg):
    if override is not None: return override
    for mod_name, attr in candidates:
        try:
            cls = getattr(importlib.import_module(mod_name), attr, None)
            if cls is not None: return cls
        except ImportError: continue
    raise SimError(err_code, err_msg)

def _unpack_reset(res): return res if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict) else (res, {})

def _unpack_step(res):
    if isinstance(res, tuple) and len(res) == 5: return res
    if isinstance(res, tuple) and len(res) == 4: return res[0], res[1], res[2], False, res[3]
    raise SimError("bad_gym_step", f"env.step() must return a 4- or 5-tuple, got {type(res).__name__}")

def _extract_batch_field(container, key, idx):
    if isinstance(container, list):
        item = container[idx] if idx < len(container) else None
        return item.get(key) if isinstance(item, dict) else None
    if isinstance(container, dict) and container.get(key) is not None:
        vals = _to_python(container[key])
        return vals[idx] if isinstance(vals, list) and idx < len(vals) else vals
    return None

def _guard_batch_actions(actions, slots, envelope):
    if envelope.on_violation != "clamp" or envelope.max_joint_vel is None: return actions
    lim, raw = envelope.max_joint_vel, _to_python(actions)
    if isinstance(raw, list):
        for i, ep in enumerate(slots[:len(raw)]):
            vals = _to_floats(raw[i])
            if vals and max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0) > lim:
                chk = ep.session.monitor.check(ep.episode_id, ep.steps + 1, joint_vel=vals)
                if chk["violated"]: ep.violations += len(chk["violations"])
    return _clamp_like(actions, lim)

def _reset_env(env, seed):
    try: return _unpack_reset(env.reset(seed=seed))
    except TypeError: return _unpack_reset(env.reset())

class IsaacSimAdapter:
    @classmethod
    @contextlib.contextmanager
    def launch(cls, *, headless=True, accept_eula=True, kit_config=None, sim_app_cls=None, sim=None):
        if accept_eula:
            for k, v in (("OMNI_KIT_ACCEPT_EULA", "YES"), ("ACCEPT_EULA", "Y"), ("PRIVACY_CONSENT", "Y")):
                os.environ.setdefault(k, v)
        app_cls = _resolve_attr(sim_app_cls, (("isaacsim", "SimulationApp"), ("omni.isaac.kit", "SimulationApp")),
                                "isaacsim_not_installed", "neither isaacsim.SimulationApp nor omni.isaac.kit.SimulationApp is installed")
        app, failed = app_cls({"headless": bool(headless), **(kit_config or {})}), False
        try: yield app
        except BaseException:
            failed = True
            raise
        finally:
            if not failed and sim is not None and callable(getattr(sim, "close", None)): sim.close()
            if callable(getattr(app, "close", None)): app.close()

    @classmethod
    def create_world(cls, sim, *, world_cls=None, stage_units_in_meters=1.0, render_substeps=1):
        wcls = _resolve_attr(world_cls, (("isaacsim.core.api", "World"), ("omni.isaac.core", "World")),
                             "isaacsim_world_unavailable", "neither isaacsim.core.api.World nor omni.isaac.core.World is available")
        dt = float(sim.timestep_s)
        return wcls(physics_dt=dt, rendering_dt=dt * max(1, int(render_substeps)), stage_units_in_meters=float(stage_units_in_meters))

    @classmethod
    def run_world_rollout(cls, sim, world, *, step_fn, reset_fn=None, render=False, n_episodes=None, soft_reset=True):
        initialized = bool(callable(getattr(world, "is_playing", None)) and world.is_playing())
        for ep in sim.episodes(n_episodes):
            if callable(getattr(world, "reset", None)):
                if initialized and soft_reset:
                    try: world.reset(soft=True)
                    except TypeError: world.reset()
                else:
                    world.reset()
                    initialized = True
            if reset_fn is not None: _call_arity(reset_fn, world, ep)
            for _ in range(sim.max_episode_steps):
                out = _call_arity(step_fn, world, ep) or {}
                if out.get("step_world", True) and callable(getattr(world, "step", None)): world.step(render=bool(render))
                ep.step(position=out.get("position"), joint_vel=out.get("joint_vel"), force_n=out.get("force_n"),
                        dt_s=out.get("dt_s", sim.timestep_s), reward=out.get("reward", 0.0), done=out.get("done", False),
                        success=out.get("success", False), metrics=out.get("metrics"), info=out.get("info"))
                if ep.done: break
        return {"episodes": len(sim.recorder.episodes), "intervention": sim.monitor.intervention, "violations": len(sim.monitor.violations)}

    @classmethod
    def run_gym_rollout(cls, sim, env, policy, *, state_extractor=None, success_extractor=None, n_episodes=None, max_steps=None):
        target = sim.episodes_per_seed if n_episodes is None else int(n_episodes)
        step_cap = sim.max_episode_steps if max_steps is None else int(max_steps)
        raw_n = getattr(env, "num_envs", None)
        if raw_n is None and hasattr(env, "unwrapped"): raw_n = getattr(env.unwrapped, "num_envs", None)
        num_envs = int(raw_n) if raw_n is not None else 1
        if num_envs <= 1:
            for ep in sim.episodes(target):
                obs, _ = _reset_env(env, ep.seed)
                for _ in range(step_cap):
                    obs, rew, term, trunc, info = _unpack_step(env.step(ep.guard_action(_call_arity(policy, obs, ep))))
                    info = info if isinstance(info, dict) else {}
                    st = state_extractor(env, obs, info) if state_extractor else (obs if isinstance(obs, dict) else info)
                    st = st if isinstance(st, dict) else {}
                    succ = _to_bool(success_extractor(env, obs, info) if success_extractor else info.get("success", info.get("is_success", False)))
                    ep.step(position=st.get("position"), joint_vel=st.get("joint_vel"), force_n=st.get("force_n"),
                            dt_s=sim.timestep_s, reward=_to_scalar(rew, 0.0), done=_to_bool(term) or _to_bool(trunc), success=succ)
                    if ep.done: break
            return {"episodes": len(sim.recorder.episodes), "num_envs": 1, "intervention": sim.monitor.intervention, "violations": len(sim.monitor.violations)}
        obs, _ = _reset_env(env, sim.seed)
        slots = [EpisodeContext(sim, f"seed{sim.seed}-ep{i}", i, sim.seed * 100003 + i) for i in range(num_envs)]
        next_idx, recorded = num_envs, 0
        for _ in range(step_cap * max(1, (target + num_envs - 1) // num_envs + 1)):
            if recorded >= target: break
            obs, rews, terms, truncs, info = _unpack_step(env.step(_guard_batch_actions(_call_arity(policy, obs, slots), slots, sim.envelope)))
            info = info if isinstance(info, dict) else {}
            rew_l, term_l, trunc_l = _to_python(rews), _to_python(terms), _to_python(truncs)
            st_batch = state_extractor(env, obs, info) if state_extractor else info
            succ_batch = _to_python(success_extractor(env, obs, info) if success_extractor else info.get("success", info.get("is_success")))
            for i in range(num_envs):
                if recorded >= target: break
                ep = slots[i]
                rew_i = _to_scalar(rew_l[i] if isinstance(rew_l, list) else rew_l, 0.0)
                done_i = _to_bool(term_l[i] if isinstance(term_l, list) else term_l) or _to_bool(trunc_l[i] if isinstance(trunc_l, list) else trunc_l)
                succ_i = _to_bool(succ_batch[i] if isinstance(succ_batch, list) else succ_batch) if succ_batch is not None else False
                ep.step(position=_extract_batch_field(st_batch, "position", i), joint_vel=_extract_batch_field(st_batch, "joint_vel", i),
                        force_n=_extract_batch_field(st_batch, "force_n", i), dt_s=sim.timestep_s, reward=rew_i, done=done_i, success=succ_i)
                if ep.done:
                    safety_stop = ep.stopped and not done_i
                    ep.finish()
                    recorded += 1
                    if recorded < target:
                        if safety_stop and callable(getattr(env, "reset_idx", None)): env.reset_idx([i])
                        slots[i] = EpisodeContext(sim, f"seed{sim.seed}-ep{next_idx}", next_idx, sim.seed * 100003 + next_idx)
                        next_idx += 1
        return {"episodes": len(sim.recorder.episodes), "num_envs": num_envs, "intervention": sim.monitor.intervention, "violations": len(sim.monitor.violations)}

def score_stage(*, in_dir=None, out_dir=None, metric_name=None, secondary_names=None, min_episodes=None):
    job_dir, cfg_doc = None, None
    if os.environ.get("AUTOLAB_CONFIG") and Path(os.environ["AUTOLAB_CONFIG"]).is_file():
        cfg_p = Path(os.environ["AUTOLAB_CONFIG"])
        job_dir, cfg_doc = cfg_p.parent, json.loads(cfg_p.read_text(encoding="utf-8"))
    if in_dir is None:
        if os.environ.get("AUTOLAB_INPUT"): in_dir = Path(os.environ["AUTOLAB_INPUT"])
        elif cfg_doc is not None and job_dir is not None: in_dir = job_dir / (cfg_doc.get("inputs") or "inputs")
        else: raise SimError("missing_autolab_env", "AUTOLAB_INPUT or AUTOLAB_CONFIG must be set")
    else: in_dir = Path(in_dir)
    if out_dir is None:
        if not os.environ.get("AUTOLAB_OUTPUT"): raise SimError("missing_autolab_env", "AUTOLAB_OUTPUT must be set")
        out_dir = Path(os.environ["AUTOLAB_OUTPUT"])
    else: out_dir = Path(out_dir)
    declared = (cfg_doc or {}).get("metrics") or {}
    metric_name = metric_name or ((declared.get("primary") or {}).get("name")) or "success_rate"
    secondary_names = secondary_names or (tuple(declared["secondary"]) if isinstance(declared.get("secondary"), list) else ("violation_rate", "mean_reward"))
    if min_episodes is None and job_dir is not None and (job_dir / "data/spec.json").is_file():
        sdoc = json.loads((job_dir / "data/spec.json").read_text(encoding="utf-8"))
        if isinstance(sdoc, dict) and isinstance(sdoc.get("min_episodes"), int): min_episodes = sdoc["min_episodes"]
    saf_doc = json.loads((in_dir / "safety.json").read_text(encoding="utf-8")) if (in_dir / "safety.json").is_file() else None
    traj_doc = json.loads((in_dir / "trajectory.json").read_text(encoding="utf-8")) if (in_dir / "trajectory.json").is_file() else None
    res = rollout_module.write_evaluation(out_dir, in_dir / "episodes.jsonl", saf_doc, metric_name=metric_name, secondary_names=secondary_names,
                                          trajectories=traj_doc, workspace_bounds=((saf_doc or {}).get("envelope") or {}).get("workspace_bounds"))
    if min_episodes is not None and res["metrics"]["n"] < int(min_episodes):
        res["metrics"]["official"], res["metrics"]["not_judged"] = "not_judged", max(1, int(min_episodes) - res["metrics"]["n"])
        (out_dir / "metrics.json").write_text(json.dumps(res["metrics"], indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return res

def _resolve_python_candidate(python_path=None):
    if python_path:
        p = Path(python_path).expanduser()
        if p.is_dir(): p = p / "python.sh" if (p / "python.sh").is_file() else (p / "bin/python" if (p / "bin/python").is_file() else p)
        if not p.is_file() or not os.access(p, os.X_OK):
            raise SimError("python_unavailable", f"executable Python / python.sh not found: {python_path}")
        return p.parent.resolve() / p.name
    for env_key, rel in (("ISAAC_SIM_PATH", "python.sh"), ("CONDA_PREFIX", "bin/python"), ("VIRTUAL_ENV", "bin/python")):
        if os.environ.get(env_key):
            cand = Path(os.environ[env_key]) / rel
            if cand.is_file() and os.access(cand, os.X_OK): return cand.parent.resolve() / cand.name
    return Path(sys.executable)

_PROBE_SNIPPET = (
    "import importlib.metadata, importlib.util, json, platform, sys\n"
    "pkgs = ['mujoco','mujoco_mjx','isaacsim','omni.isaac.sim','omni.isaac.kit','isaaclab','omni.isaac.lab','gymnasium','torch','numpy','autolab','autolab_p']\n"
    "found = {}\nfor n in pkgs:\n"
    "  try: sp = importlib.util.find_spec(n)\n  except Exception: sp = None\n"
    "  if sp is not None:\n    v = None\n    for d in (n, n.replace('_','-'), n.split('.')[0]):\n"
    "      try: v = importlib.metadata.version(d); break\n      except Exception: pass\n    found[n] = v or 'installed'\n"
    "print(json.dumps({'python_version': f'{sys.version_info[0]}.{sys.version_info[1]}', 'arch': platform.machine(), 'executable': sys.executable, 'packages': found}))\n"
)

def probe_runtime_env(*, engine="auto", python_path=None, image=None):
    if engine not in ("auto", *ENGINES): raise SimError("bad_engine", f"engine must be one of auto, {', '.join(ENGINES)}")
    if image is not None:
        pinned, tool, repo_digests, warnings = bool(PINNED_IMAGE_RE.fullmatch(image)), shutil.which("docker") or shutil.which("podman"), [], []
        if tool and not pinned:
            proc = subprocess.run([tool, "image", "inspect", "--format", "{{json .RepoDigests}}", image], capture_output=True, text=True, timeout=15)
            if proc.returncode == 0:
                try: repo_digests = json.loads(proc.stdout.strip()) or []
                except ValueError: repo_digests = []
        if not pinned: warnings.append("image is not pinned by @sha256:<64-hex> digest; resolve via 'docker image inspect' before onboarding")
        eff = "isaacsim" if engine == "auto" else engine
        ref = repo_digests[0] if repo_digests else (image if pinned else f"{image}@sha256:<64-hex>")
        rec_p = {"isaacsim": {"python3", "isaacsim", "autolab_p"}, "isaaclab": {"python3", "isaacsim", "isaaclab", "autolab_p"}}.get(eff, {"python3", "mujoco", "autolab_p"})
        return {"mode": "container", "engine": eff, "image": image, "pinned": pinned, "container_runtime": Path(tool).name if tool else None,
                "repo_digests": repo_digests, "warnings": warnings, "recommended_provides": sorted(rec_p),
                "recommended_command": f"autolab-p sim onboard --engine {eff} --name {eff}-img --image {ref} --out ./runtime --register"}
    py = _resolve_python_candidate(python_path)
    info_proc = subprocess.run([str(py), "-c", _PROBE_SNIPPET], capture_output=True, text=True, timeout=30)
    if info_proc.returncode != 0: raise SimError("probe_failed", f"failed to inspect {py}: {info_proc.stderr.strip()[-200:]}")
    try: info = json.loads(info_proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc: raise SimError("probe_failed", f"unparseable probe output from {py}") from exc
    pkgs = info["packages"]
    pip_env = {**os.environ, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    frz = subprocess.run([str(py), "-m", "pip", "freeze", "--all"], capture_output=True, text=True, timeout=120, env=pip_env)
    freeze_ok = frz.returncode == 0
    editable = [s for l in (frz.stdout.splitlines() if freeze_ok else ()) for s in [l.strip()] if s and not s.startswith("#") and (s.startswith("-") or " @ " in s)]
    detected = (engine if engine != "auto" else "isaaclab" if ("isaaclab" in pkgs or "omni.isaac.lab" in pkgs)
                else "isaacsim" if any(k in pkgs for k in ("isaacsim", "omni.isaac.sim", "omni.isaac.kit")) else "mujoco" if "mujoco" in pkgs else "unknown")
    warnings = ([w for cond, w in (
        (py.name == "python.sh", "python.sh wrapper detected; if pip freeze contains editable/local kit paths, prefer pinned container @sha256: onboarding"),
        (bool(editable), f"editable or unpinned pip entries detected ({len(editable)}, e.g. {editable[0] if editable else ''}); autolab capture runtime refuses '-e' entries -- reinstall non-editable or use a pinned container image"),
        (not freeze_ok, "pip freeze failed in this interpreter; ensure pip is available or use a pinned container image"),
        ("autolab_p" not in pkgs, "autolab_p is not installed in this interpreter; install autolab-p into it to use autolab_p.sim helpers"),
    ) if cond])
    provides = {"python3"} | ({"mujoco"} if ("mujoco" in pkgs or detected == "mujoco") else set()) | (
        {"isaacsim"} if (any(k in pkgs for k in ("isaacsim", "omni.isaac.sim", "omni.isaac.kit")) or detected in ("isaacsim", "isaaclab")) else set()) | (
        {"isaaclab"} if ("isaaclab" in pkgs or "omni.isaac.lab" in pkgs or detected == "isaaclab") else set()) | ({"autolab_p"} if "autolab_p" in pkgs else set())
    rec_e = detected if detected in ENGINES else "mujoco"
    return {"mode": "python", "engine": detected, "python_path": str(py), "resolved_executable": info["executable"], "python_version": info["python_version"],
            "arch": ARCH_MAP.get(info["arch"], info["arch"]), "packages": pkgs, "freeze_ok": freeze_ok, "editable_or_unpinned": editable,
            "ready_for_venv_capture": freeze_ok and not editable, "warnings": warnings, "recommended_provides": sorted(provides),
            "recommended_command": f"autolab-p sim onboard --engine {rec_e} --name {rec_e}-py --python {py} --accelerator {'cpu' if rec_e == 'mujoco' else 'nvidia'} --out ./runtime --register --provision-node local"}
