"""Simulator adapters (MuJoCo, Isaac Sim, Isaac Lab) and runtime environment probing.

MODULE_VERSION 1.0 (extracted from sim.py: MuJoCoAdapter, IsaacSimAdapter, IsaacLabAdapter, probe_runtime_env)
"""

import contextlib
import importlib
import inspect
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .scaffold import ENGINES, SimError

MODULE_VERSION = "1.0"
ARCH_MAP = {"x86_64": "x86_64", "amd64": "x86_64", "AMD64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
PINNED_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")

_PROBE_SNIPPET = """\
import importlib.metadata, importlib.util, json, platform, sys
pkgs = ['mujoco','mujoco_mjx','isaacsim','omni.isaac.sim','omni.isaac.kit',
        'isaaclab','omni.isaac.lab','gymnasium','torch','numpy','autolab','autolab_p']
found = {}
for name in pkgs:
    try:
        spec = importlib.util.find_spec(name)
    except Exception:
        spec = None
    if spec is not None:
        ver = None
        for dist in (name, name.replace('_', '-'), name.split('.')[0]):
            try:
                ver = importlib.metadata.version(dist)
                break
            except Exception:
                pass
        found[name] = ver or 'installed'
print(json.dumps({'python_version': f'{sys.version_info[0]}.{sys.version_info[1]}',
                  'arch': platform.machine(), 'executable': sys.executable, 'packages': found}))
"""


def _to_python(val):
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    for attr in ("detach", "cpu", "tolist"):
        if hasattr(val, attr) and callable(getattr(val, attr)):
            val = getattr(val, attr)()
    if isinstance(val, (list, tuple)):
        return [_to_python(item) for item in val]
    if isinstance(val, dict):
        return {key: _to_python(item) for key, item in val.items()}
    try:
        return float(val)
    except (TypeError, ValueError):
        return val


def _to_floats(val):
    if val is None:
        return None
    raw = _to_python(val)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return [float(raw)]
    if isinstance(raw, list):
        if len(raw) == 1 and isinstance(raw[0], list):
            raw = raw[0]
        return [float(item) for item in raw]
    return None


def _to_scalar(val, default=0.0):
    if val is None:
        return default
    raw = _to_python(val)
    while isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else default


def _to_bool(val):
    raw = _to_python(val)
    while isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    return bool(raw)


def _call_arity(fn, *args):
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return fn(*args)
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        return fn(*args)
    kinds = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    pos = sum(1 for p in params if p.kind in kinds)
    return fn(*args[: max(0, min(pos, len(args)))])


def _clamp_like(action, lim):
    for method in ("clamp", "clip"):
        if hasattr(action, method) and callable(getattr(action, method)):
            return getattr(action, method)(-lim, lim)
    if isinstance(action, tuple):
        return tuple(_clamp_like(item, lim) for item in action)
    if isinstance(action, list):
        return [_clamp_like(item, lim) for item in action]
    if isinstance(action, (int, float)) and not isinstance(action, bool):
        return max(-lim, min(lim, float(action)))
    return action


def _scale_value(buf, factor):
    if isinstance(buf, list):
        return [_scale_value(item, factor) for item in buf]
    if isinstance(buf, tuple):
        return tuple(_scale_value(item, factor) for item in buf)
    return buf * factor


def _copy_buf(val):
    if hasattr(val, "copy") and callable(val.copy):
        return val.copy()
    if isinstance(val, list):
        return [_copy_buf(item) for item in val]
    if isinstance(val, tuple):
        return tuple(_copy_buf(item) for item in val)
    return val


def _assign_buf(target, attr, val):
    cur = getattr(target, attr)
    try:
        cur[:] = val
    except (TypeError, ValueError):
        setattr(target, attr, val)


def _configure_headless_gl():
    if "MUJOCO_GL" not in os.environ:
        os.environ["MUJOCO_GL"] = (
            "egl" if os.environ.get("CUDA_VISIBLE_DEVICES") not in (None, "", "-1") else "osmesa"
        )


def _import_mujoco(mujoco_module=None):
    if mujoco_module is not None:
        return mujoco_module
    _configure_headless_gl()
    try:
        return importlib.import_module("mujoco")
    except ImportError as exc:
        raise SimError(
            "mujoco_not_installed",
            "mujoco is not installed in this runtime; run 'autolab-p sim onboard --engine mujoco ...'",
        ) from exc


def _draw_scale(spec, rng):
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return float(spec)
    if isinstance(spec, (list, tuple)) and len(spec) == 2:
        return rng.uniform(float(spec[0]), float(spec[1]))
    if isinstance(spec, dict) and "low" in spec and "high" in spec:
        return rng.uniform(float(spec["low"]), float(spec["high"]))
    raise SimError("bad_domain_randomization", f"invalid scale specification: {spec!r}")


class MuJoCoAdapter:
    def __init__(self, model, data, sim=None, *, mujoco_module=None):
        self.mj, self.model, self.data, self._base = _import_mujoco(mujoco_module), model, data, {}
        if hasattr(model, "opt") and hasattr(model.opt, "gravity"):
            self._base["gravity"] = _copy_buf(model.opt.gravity)
        for attr in ("geom_friction", "body_mass", "dof_damping"):
            if hasattr(model, attr):
                self._base[attr] = _copy_buf(getattr(model, attr))
        if sim is not None:
            if hasattr(model, "opt"):
                model.opt.timestep = float(sim.timestep_s)
            if sim.domain_randomization:
                self.apply_domain_randomization(sim.domain_randomization, seed=sim.seed)

    @classmethod
    def from_xml(cls, path_or_xml, sim=None, *, mujoco_module=None):
        mj = _import_mujoco(mujoco_module)
        if isinstance(path_or_xml, str) and path_or_xml.lstrip().startswith("<"):
            model = mj.MjModel.from_xml_string(path_or_xml)
        else:
            path = Path(path_or_xml)
            if not path.is_file():
                raise SimError("missing_scene", f"MuJoCo XML file not found: {path}")
            model = mj.MjModel.from_xml_path(str(path))
        return cls(model, mj.MjData(model), sim=sim, mujoco_module=mj)

    def apply_domain_randomization(self, dr_cfg, *, seed=0):
        if not dr_cfg:
            return {}
        rng, applied = random.Random(int(seed)), {}
        if "gravity_scale" in dr_cfg and "gravity" in self._base:
            factor = _draw_scale(dr_cfg["gravity_scale"], rng)
            _assign_buf(self.model.opt, "gravity", _scale_value(self._base["gravity"], factor))
            applied["gravity_scale"] = factor
        for key, attr in (
            ("friction_scale", "geom_friction"),
            ("mass_scale", "body_mass"),
            ("damping_scale", "dof_damping"),
        ):
            if key in dr_cfg and attr in self._base:
                factor = _draw_scale(dr_cfg[key], rng)
                _assign_buf(self.model, attr, _scale_value(self._base[attr], factor))
                applied[key] = factor
        return applied

    def reset(self, *, dr_cfg=None, seed=0):
        self.mj.mj_resetData(self.model, self.data)
        applied = self.apply_domain_randomization(dr_cfg, seed=seed) if dr_cfg else {}
        if hasattr(self.mj, "mj_forward"):
            self.mj.mj_forward(self.model, self.data)
        return applied

    def _obj_id(self, obj_type, name_or_id):
        if isinstance(name_or_id, int):
            return name_or_id
        idx = self.mj.mj_name2id(self.model, obj_type, name_or_id)
        if idx < 0:
            raise SimError("unknown_mujoco_object", f"MuJoCo object not found: {name_or_id!r}")
        return int(idx)

    def extract_state(self, *, ee_site=None, ee_body=None):
        if ee_site is not None:
            pos = _to_floats(self.data.site_xpos[self._obj_id(self.mj.mjtObj.mjOBJ_SITE, ee_site)])
        elif ee_body is not None:
            pos = _to_floats(self.data.xpos[self._obj_id(self.mj.mjtObj.mjOBJ_BODY, ee_body)])
        else:
            pos = _to_floats(getattr(self.data, "qpos", None))
        qpos, jvel = _to_floats(getattr(self.data, "qpos", None)), _to_floats(getattr(self.data, "qvel", None))
        force_n, cfrc = None, _to_python(getattr(self.data, "cfrc_ext", None))
        if isinstance(cfrc, list) and cfrc:
            if isinstance(cfrc[0], list):
                force_n = max(
                    (
                        math.sqrt(sum(float(v) * float(v) for v in (row[3:6] if len(row) >= 6 else row)))
                        for row in cfrc
                    ),
                    default=0.0,
                )
            else:
                force_n = math.sqrt(sum(float(v) * float(v) for v in cfrc))
        else:
            sdata = _to_floats(getattr(self.data, "sensordata", None))
            if sdata:
                force_n = math.sqrt(sum(v * v for v in sdata))
        return {
            "position": pos,
            "joint_vel": jvel,
            "force_n": force_n,
            "qpos": qpos,
            "qvel": jvel,
            "time": float(getattr(self.data, "time", 0.0)),
        }

    def _set_ctrl(self, action):
        vals = _to_floats(action) if action is not None and hasattr(self.data, "ctrl") else None
        if vals is None:
            return
        try:
            self.data.ctrl[: len(vals)] = vals
        except (TypeError, ValueError):
            self.data.ctrl = list(vals)

    def run_rollout(
        self,
        sim,
        policy,
        *,
        reset_fn=None,
        reward_fn=None,
        success_fn=None,
        ee_site=None,
        ee_body=None,
        substeps=1,
        n_episodes=None,
    ):
        substeps = max(1, int(substeps))
        for ep in sim.episodes(n_episodes):
            dr = self.reset(dr_cfg=sim.domain_randomization or None, seed=ep.seed)
            if dr:
                ep.info["domain_randomization"] = {key: round(val, 5) for key, val in dr.items()}
            if reset_fn is not None:
                _call_arity(reset_fn, self.model, self.data, ep)
                if hasattr(self.mj, "mj_forward"):
                    self.mj.mj_forward(self.model, self.data)
            for _ in range(sim.max_episode_steps):
                state = self.extract_state(ee_site=ee_site, ee_body=ee_body)
                self._set_ctrl(ep.guard_action(_call_arity(policy, state, ep)))
                for _ in range(substeps):
                    self.mj.mj_step(self.model, self.data)
                nxt = self.extract_state(ee_site=ee_site, ee_body=ee_body)
                rew = _to_scalar(_call_arity(reward_fn, nxt, ep), 0.0) if reward_fn else 0.0
                succ = _to_bool(_call_arity(success_fn, nxt, ep)) if success_fn else False
                ep.step(
                    position=nxt["position"],
                    joint_vel=nxt["joint_vel"],
                    force_n=nxt["force_n"],
                    dt_s=sim.timestep_s * substeps,
                    reward=rew,
                    done=succ,
                    success=succ,
                )
                if ep.done:
                    break
        return {
            "episodes": len(sim.recorder.episodes),
            "intervention": sim.monitor.intervention,
            "violations": len(sim.monitor.violations),
        }


def _resolve_attr(override, candidates, err_code, err_msg):
    if override is not None:
        return override
    for mod_name, attr in candidates:
        try:
            cls = getattr(importlib.import_module(mod_name), attr, None)
            if cls is not None:
                return cls
        except ImportError:
            continue
    raise SimError(err_code, err_msg)


def _unpack_reset(res):
    return res if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict) else (res, {})


def _unpack_step(res):
    if isinstance(res, tuple) and len(res) == 5:
        return res
    if isinstance(res, tuple) and len(res) == 4:
        return res[0], res[1], res[2], False, res[3]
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
    if envelope.on_violation != "clamp" or envelope.max_joint_vel is None:
        return actions
    lim, raw = envelope.max_joint_vel, _to_python(actions)
    if isinstance(raw, list):
        for idx, ep in enumerate(slots[: len(raw)]):
            vals = _to_floats(raw[idx])
            if vals and max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0) > lim:
                chk = ep.session.monitor.check(ep.episode_id, ep.steps + 1, joint_vel=vals)
                if chk["violated"]:
                    ep.violations += len(chk["violations"])
    return _clamp_like(actions, lim)


def _reset_env(env, seed):
    try:
        return _unpack_reset(env.reset(seed=seed))
    except TypeError:
        return _unpack_reset(env.reset())


class IsaacSimAdapter:
    @classmethod
    @contextlib.contextmanager
    def launch(cls, *, headless=True, accept_eula=True, kit_config=None, sim_app_cls=None, sim=None):
        if accept_eula:
            for key, val in (("OMNI_KIT_ACCEPT_EULA", "YES"), ("ACCEPT_EULA", "Y"), ("PRIVACY_CONSENT", "Y")):
                os.environ.setdefault(key, val)
        app_cls = _resolve_attr(
            sim_app_cls,
            (("isaacsim", "SimulationApp"), ("omni.isaac.kit", "SimulationApp")),
            "isaacsim_not_installed",
            "neither isaacsim.SimulationApp nor omni.isaac.kit.SimulationApp is installed",
        )
        app, failed = app_cls({"headless": bool(headless), **(kit_config or {})}), False
        try:
            yield app
        except BaseException:
            failed = True
            raise
        finally:
            if not failed and sim is not None and callable(getattr(sim, "close", None)):
                sim.close()
            if callable(getattr(app, "close", None)):
                app.close()

    @classmethod
    def create_world(cls, sim, *, world_cls=None, stage_units_in_meters=1.0, render_substeps=1):
        wcls = _resolve_attr(
            world_cls,
            (("isaacsim.core.api", "World"), ("omni.isaac.core", "World")),
            "isaacsim_world_unavailable",
            "neither isaacsim.core.api.World nor omni.isaac.core.World is available",
        )
        dt = float(sim.timestep_s)
        return wcls(
            physics_dt=dt,
            rendering_dt=dt * max(1, int(render_substeps)),
            stage_units_in_meters=float(stage_units_in_meters),
        )

    @classmethod
    def run_world_rollout(cls, sim, world, *, step_fn, reset_fn=None, render=False, n_episodes=None, soft_reset=True):
        initialized = bool(callable(getattr(world, "is_playing", None)) and world.is_playing())
        for ep in sim.episodes(n_episodes):
            if callable(getattr(world, "reset", None)):
                if initialized and soft_reset:
                    try:
                        world.reset(soft=True)
                    except TypeError:
                        world.reset()
                else:
                    world.reset()
                    initialized = True
            if reset_fn is not None:
                _call_arity(reset_fn, world, ep)
            for _ in range(sim.max_episode_steps):
                out = _call_arity(step_fn, world, ep) or {}
                if out.get("step_world", True) and callable(getattr(world, "step", None)):
                    world.step(render=bool(render))
                ep.step(
                    position=out.get("position"),
                    joint_vel=out.get("joint_vel"),
                    force_n=out.get("force_n"),
                    dt_s=out.get("dt_s", sim.timestep_s),
                    reward=out.get("reward", 0.0),
                    done=out.get("done", False),
                    success=out.get("success", False),
                    metrics=out.get("metrics"),
                    info=out.get("info"),
                )
                if ep.done:
                    break
        return {
            "episodes": len(sim.recorder.episodes),
            "intervention": sim.monitor.intervention,
            "violations": len(sim.monitor.violations),
        }

    @classmethod
    def run_gym_rollout(
        cls, sim, env, policy, *, state_extractor=None, success_extractor=None, n_episodes=None, max_steps=None
    ):
        target = sim.episodes_per_seed if n_episodes is None else int(n_episodes)
        step_cap = sim.max_episode_steps if max_steps is None else int(max_steps)
        raw_n = getattr(env, "num_envs", None)
        if raw_n is None and hasattr(env, "unwrapped"):
            raw_n = getattr(env.unwrapped, "num_envs", None)
        num_envs = int(raw_n) if raw_n is not None else 1
        if num_envs <= 1:
            for ep in sim.episodes(target):
                obs, _ = _reset_env(env, ep.seed)
                for _ in range(step_cap):
                    obs, rew, term, trunc, info = _unpack_step(
                        env.step(ep.guard_action(_call_arity(policy, obs, ep)))
                    )
                    info = info if isinstance(info, dict) else {}
                    raw_st = (
                        state_extractor(env, obs, info)
                        if state_extractor
                        else (obs if isinstance(obs, dict) else info)
                    )
                    st = raw_st if isinstance(raw_st, dict) else {}
                    succ = _to_bool(
                        success_extractor(env, obs, info)
                        if success_extractor
                        else info.get("success", info.get("is_success", False))
                    )
                    ep.step(
                        position=st.get("position"),
                        joint_vel=st.get("joint_vel"),
                        force_n=st.get("force_n"),
                        dt_s=sim.timestep_s,
                        reward=_to_scalar(rew, 0.0),
                        done=_to_bool(term) or _to_bool(trunc),
                        success=succ,
                    )
                    if ep.done:
                        break
            return {
                "episodes": len(sim.recorder.episodes),
                "num_envs": 1,
                "intervention": sim.monitor.intervention,
                "violations": len(sim.monitor.violations),
            }
        obs, _ = _reset_env(env, sim.seed)
        slots, next_idx, recorded = [sim.new_episode(i) for i in range(num_envs)], num_envs, 0
        for _ in range(step_cap * max(1, (target + num_envs - 1) // num_envs + 1)):
            if recorded >= target:
                break
            actions = _guard_batch_actions(_call_arity(policy, obs, slots), slots, sim.envelope)
            obs, rews, terms, truncs, info = _unpack_step(env.step(actions))
            info = info if isinstance(info, dict) else {}
            rew_l, term_l, trunc_l = _to_python(rews), _to_python(terms), _to_python(truncs)
            st_batch = state_extractor(env, obs, info) if state_extractor else info
            succ_batch = _to_python(
                success_extractor(env, obs, info)
                if success_extractor
                else info.get("success", info.get("is_success"))
            )
            for idx in range(num_envs):
                if recorded >= target:
                    break
                ep = slots[idx]
                rew_i = _to_scalar(rew_l[idx] if isinstance(rew_l, list) else rew_l, 0.0)
                done_i = _to_bool(term_l[idx] if isinstance(term_l, list) else term_l) or _to_bool(
                    trunc_l[idx] if isinstance(trunc_l, list) else trunc_l
                )
                succ_v = succ_batch[idx] if isinstance(succ_batch, list) else succ_batch
                ep.step(
                    position=_extract_batch_field(st_batch, "position", idx),
                    joint_vel=_extract_batch_field(st_batch, "joint_vel", idx),
                    force_n=_extract_batch_field(st_batch, "force_n", idx),
                    dt_s=sim.timestep_s,
                    reward=rew_i,
                    done=done_i,
                    success=_to_bool(succ_v) if succ_batch is not None else False,
                )
                if ep.done:
                    safety_stop = ep.stopped and not done_i
                    ep.finish()
                    recorded += 1
                    if recorded < target:
                        if safety_stop and callable(getattr(env, "reset_idx", None)):
                            env.reset_idx([idx])
                        slots[idx] = sim.new_episode(next_idx)
                        next_idx += 1
        return {
            "episodes": len(sim.recorder.episodes),
            "num_envs": num_envs,
            "intervention": sim.monitor.intervention,
            "violations": len(sim.monitor.violations),
        }


class IsaacLabAdapter(IsaacSimAdapter):
    """Convenience alias for vectorized Isaac Lab Gymnasium rollouts."""


def _resolve_python_candidate(python_path=None):
    if python_path:
        path = Path(python_path).expanduser()
        if path.is_dir():
            if (path / "python.sh").is_file():
                path = path / "python.sh"
            elif (path / "bin/python").is_file():
                path = path / "bin/python"
        if not path.is_file() or not os.access(path, os.X_OK):
            raise SimError("python_unavailable", f"executable Python / python.sh not found: {python_path}")
        return path.parent.resolve() / path.name
    for env_key, rel in (
        ("ISAAC_SIM_PATH", "python.sh"),
        ("CONDA_PREFIX", "bin/python"),
        ("VIRTUAL_ENV", "bin/python"),
    ):
        if os.environ.get(env_key):
            cand = Path(os.environ[env_key]) / rel
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand.parent.resolve() / cand.name
    return Path(sys.executable)


def probe_runtime_env(*, engine="auto", python_path=None, image=None):
    if engine not in ("auto", *ENGINES):
        raise SimError("bad_engine", f"engine must be one of auto, {', '.join(ENGINES)}")
    if image is not None:
        pinned, tool = bool(PINNED_IMAGE_RE.fullmatch(image)), shutil.which("docker") or shutil.which("podman")
        repo_digests, warnings = [], []
        if tool and not pinned:
            proc = subprocess.run(
                [tool, "image", "inspect", "--format", "{{json .RepoDigests}}", image],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                try:
                    repo_digests = json.loads(proc.stdout.strip()) or []
                except ValueError:
                    repo_digests = []
        if not pinned:
            warnings.append(
                "image is not pinned by @sha256:<64-hex> digest; resolve via 'docker image inspect' before onboarding"
            )
        eff = "isaacsim" if engine == "auto" else engine
        ref = repo_digests[0] if repo_digests else (image if pinned else f"{image}@sha256:<64-hex>")
        rec_p = {
            "isaacsim": {"python3", "isaacsim", "autolab_p"},
            "isaaclab": {"python3", "isaacsim", "isaaclab", "autolab_p"},
        }.get(eff, {"python3", "mujoco", "autolab_p"})
        return {
            "mode": "container",
            "engine": eff,
            "image": image,
            "pinned": pinned,
            "container_runtime": Path(tool).name if tool else None,
            "repo_digests": repo_digests,
            "warnings": warnings,
            "recommended_provides": sorted(rec_p),
            "recommended_command": (
                f"autolab-p sim onboard --engine {eff} --name {eff}-img "
                f"--image {ref} --out ./runtime --register"
            ),
        }
    py = _resolve_python_candidate(python_path)
    info_proc = subprocess.run([str(py), "-c", _PROBE_SNIPPET], capture_output=True, text=True, timeout=30)
    if info_proc.returncode != 0:
        raise SimError("probe_failed", f"failed to inspect {py}: {info_proc.stderr.strip()[-200:]}")
    try:
        info = json.loads(info_proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise SimError("probe_failed", f"unparseable probe output from {py}") from exc
    pkgs = info["packages"]
    pip_env = {**os.environ, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    frz = subprocess.run(
        [str(py), "-m", "pip", "freeze", "--all"], capture_output=True, text=True, timeout=120, env=pip_env
    )
    freeze_ok = frz.returncode == 0
    editable = [
        s
        for line in (frz.stdout.splitlines() if freeze_ok else ())
        for s in [line.strip()]
        if s and not s.startswith("#") and (s.startswith("-") or " @ " in s)
    ]
    if engine != "auto":
        detected = engine
    elif "isaaclab" in pkgs or "omni.isaac.lab" in pkgs:
        detected = "isaaclab"
    elif any(key in pkgs for key in ("isaacsim", "omni.isaac.sim", "omni.isaac.kit")):
        detected = "isaacsim"
    else:
        detected = "mujoco" if "mujoco" in pkgs else "unknown"
    checks = (
        (
            py.name == "python.sh",
            "python.sh wrapper detected; if pip freeze contains editable/local kit paths, "
            "prefer pinned container @sha256: onboarding",
        ),
        (
            bool(editable),
            f"editable or unpinned pip entries detected ({len(editable)}, e.g. {editable[0] if editable else ''}); "
            "autolab capture runtime refuses '-e' entries -- reinstall non-editable or use a pinned container image",
        ),
        (
            not freeze_ok,
            "pip freeze failed in this interpreter; ensure pip is available or use a pinned container image",
        ),
        (
            "autolab_p" not in pkgs,
            "autolab_p is not installed in this interpreter; install autolab-p into it to use autolab_p.sim helpers",
        ),
    )
    warnings = [msg for cond, msg in checks if cond]
    provides = {"python3"}
    if "mujoco" in pkgs or detected == "mujoco":
        provides.add("mujoco")
    if any(k in pkgs for k in ("isaacsim", "omni.isaac.sim", "omni.isaac.kit")) or detected in (
        "isaacsim",
        "isaaclab",
    ):
        provides.add("isaacsim")
    if "isaaclab" in pkgs or "omni.isaac.lab" in pkgs or detected == "isaaclab":
        provides.add("isaaclab")
    if "autolab_p" in pkgs:
        provides.add("autolab_p")
    rec_e = detected if detected in ENGINES else "mujoco"
    rec_accel = "cpu" if rec_e == "mujoco" else "nvidia"
    return {
        "mode": "python",
        "engine": detected,
        "python_path": str(py),
        "resolved_executable": info["executable"],
        "python_version": info["python_version"],
        "arch": ARCH_MAP.get(info["arch"], info["arch"]),
        "packages": pkgs,
        "freeze_ok": freeze_ok,
        "editable_or_unpinned": editable,
        "ready_for_venv_capture": freeze_ok and not editable,
        "warnings": warnings,
        "recommended_provides": sorted(provides),
        "recommended_command": (
            f"autolab-p sim onboard --engine {rec_e} --name {rec_e}-py --python {py} "
            f"--accelerator {rec_accel} --out ./runtime --register --provision-node local"
        ),
    }
