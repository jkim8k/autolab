"""Safety-monitored rollout sessions, sealed stage scoring, and re-exported simulator adapters.

MODULE_VERSION 2.0 (1.3: scaffold extracted; 2.0: simulator adapters and probing extracted to autolab_p.adapters)
"""

import hashlib
import json
import math
import os
import random
import shutil
import tempfile
from pathlib import Path

from . import env as env_module
from . import rollout as rollout_module
from . import safety as safety_module
from .adapters import (
    ARCH_MAP as ARCH_MAP,
    PINNED_IMAGE_RE as PINNED_IMAGE_RE,
    IsaacLabAdapter as IsaacLabAdapter,
    IsaacSimAdapter as IsaacSimAdapter,
    MuJoCoAdapter as MuJoCoAdapter,
    _clamp_like,
    _configure_headless_gl as _configure_headless_gl,
    _to_bool as _to_bool,
    _to_floats as _to_floats,
    _to_python as _to_python,
    _to_scalar as _to_scalar,
    probe_runtime_env as probe_runtime_env,
)
from .scaffold import (
    DEFAULT_PLANAR_MJCF as DEFAULT_PLANAR_MJCF,
    ENGINES as ENGINES,
    SimError as SimError,
    _sha256_file,
    scaffold_project as scaffold_project,
)

MODULE_VERSION = "2.0"


class EpisodeContext:
    def __init__(self, session, episode_id, index, seed):
        self.session, self.episode_id, self.index, self.seed = session, episode_id, int(index), int(seed)
        self.rng = random.Random(self.seed)
        self.steps, self.total_reward, self.violations = 0, 0.0, 0
        self.stopped, self.done, self.success, self._recorded = False, False, False, False
        self.metrics, self.info, self.trajectory = {}, {}, []

    def guard_action(self, action):
        envp = self.session.envelope
        if envp.on_violation != "clamp" or envp.max_joint_vel is None:
            return action
        vals = _to_floats(action)
        if (
            vals is not None
            and max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0) > envp.max_joint_vel
        ):
            chk = self.session.monitor.check(self.episode_id, self.steps + 1, joint_vel=vals)
            if chk["violated"]:
                self.violations += len(chk["violations"])
        return _clamp_like(action, envp.max_joint_vel)

    def step(
        self,
        *,
        position=None,
        joint_vel=None,
        force_n=None,
        dt_s=None,
        reward=0.0,
        done=False,
        success=False,
        metrics=None,
        info=None,
        point=None,
    ):
        self.steps += 1
        pos, jvel = _to_floats(position), _to_floats(joint_vel)
        frc = _to_scalar(force_n, None) if force_n is not None else None
        dt = _to_scalar(dt_s, None) if dt_s is not None else None
        self.total_reward += _to_scalar(reward, 0.0)
        pt = _to_floats(point) if point is not None else pos
        if pt and len(pt) >= 2:
            self.trajectory.append([round(pt[0], 5), round(pt[1], 5)])
        chk = self.session.monitor.check(
            self.episode_id, self.steps, position=pos, joint_vel=jvel, force_n=frc, dt_s=dt
        )
        if chk["violated"]:
            self.violations += len(chk["violations"])
            if chk["action"] in ("stop", "e_stop"):
                self.stopped = True
                self.done = True
        if metrics:
            self.metrics.update({key: _to_scalar(val) for key, val in metrics.items()})
        if info:
            self.info.update(dict(info))
        if _to_bool(success) and not self.stopped:
            self.success = True
        if _to_bool(done) or (self.session.max_episode_steps and self.steps >= self.session.max_episode_steps):
            self.done = True
        return {**chk, "stopped": self.stopped, "done": self.done}

    def finish(self, *, success=None, reward=None, metrics=None, info=None):
        if self._recorded:
            return None
        self._recorded = True
        if metrics:
            self.metrics.update({key: _to_scalar(val) for key, val in metrics.items()})
        if info:
            self.info.update(dict(info))
        return self.session.recorder.record_episode(
            self.episode_id,
            success=self.success if success is None else (bool(success) and not self.stopped),
            reward=round(self.total_reward if reward is None else float(reward), 6),
            steps=self.steps,
            metrics=self.metrics or None,
            trajectory=self.trajectory or None,
            safety_violations=self.violations,
            info=self.info or None,
        )


class SimSession:
    def __init__(self, config, out_dir, *, config_path=None):
        if not isinstance(config, dict):
            raise SimError("invalid_config", "AUTOLAB_CONFIG must contain a JSON object")
        self.config, self.config_path = config, Path(config_path) if config_path else None
        self.job_dir = self.config_path.parent if self.config_path else Path.cwd()
        self.out_dir = Path(out_dir)
        self.env_doc = env_module.from_config(config)
        self.env_pin, self.env_digest, self.env_spec = (
            self.env_doc["pin"],
            self.env_doc["digest"],
            self.env_doc["spec"],
        )
        self.env_params, self.params = dict(self.env_spec.get("params") or {}), dict(config.get("params") or {})
        self.seed = int(config.get("seed", os.environ.get("AUTOLAB_SEED", 0)))
        sim_cfg, saf_cfg = self.env_spec.get("simulator") or {}, self.env_spec.get("safety") or {}
        self.engine, self.timestep_s = sim_cfg.get("engine", ""), float(sim_cfg.get("timestep_s", 0.02))
        self.max_episode_steps = int(sim_cfg.get("max_episode_steps") or saf_cfg.get("max_steps") or 200)
        self.domain_randomization = dict(sim_cfg.get("domain_randomization") or {})
        self.episodes_per_seed = int(
            self.env_params.get("episodes_per_seed", self.params.get("episodes_per_seed", 10))
        )
        self.envelope = safety_module.SafetyEnvelope.from_env(self.env_spec)
        self.monitor = safety_module.SafetyMonitor(self.envelope, armed=True)
        self.recorder = rollout_module.RolloutRecorder(
            self.out_dir,
            env_pin=self.env_pin,
            env_digest=self.env_digest,
            safety_monitor=self.monitor,
        )
        self._closed, self._written, self._asset_tmpdir = False, None, None

    @classmethod
    def from_env(cls, *, config_path=None, out_dir=None):
        cfg_raw = config_path or os.environ.get("AUTOLAB_CONFIG")
        out_raw = out_dir or os.environ.get("AUTOLAB_OUTPUT")
        if not cfg_raw or not out_raw:
            raise SimError(
                "missing_autolab_env", "AUTOLAB_CONFIG and AUTOLAB_OUTPUT must be set (or passed explicitly)"
            )
        cfg_path = Path(cfg_raw)
        if not cfg_path.is_file():
            raise SimError("missing_config", f"AUTOLAB_CONFIG file not found: {cfg_path}")
        return cls(json.loads(cfg_path.read_text(encoding="utf-8")), out_raw, config_path=cfg_path)

    def resolve_asset(self, name, search_dirs=None):
        entry = next((item for item in (self.env_doc.get("files") or []) if item.get("name") == name), None)
        if entry is None:
            raise SimError(
                "unknown_asset",
                f"environment {self.env_pin} declares no asset {name!r}",
                {"asset": name, "environment": self.env_pin},
            )
        roots = [Path(d) for d in (search_dirs or ())] + [self.job_dir]
        roots += [Path(v) for v in (self.config.get("caches") or {}).values() if v]
        roots += [Path(v) for k, v in sorted(os.environ.items()) if k.startswith("AUTOLAB_CACHE_") and v]
        rel, base = entry["path"], Path(entry["path"]).name
        for root in roots:
            for cand in (root / rel, root / base, root / "assets" / base):
                if cand.is_file():
                    got = _sha256_file(cand)
                    if got != entry["sha256"]:
                        raise SimError(
                            "asset_tampered",
                            f"asset {name!r} at {cand} has sha256 {got}, expected {entry['sha256']}",
                            {"asset": name, "path": str(cand), "expected": entry["sha256"], "got": got},
                        )
                    return cand.resolve()
        inline = (self.env_doc.get("inline_assets") or {}).get(name)
        if isinstance(inline, dict) and isinstance(inline.get("text"), str):
            raw = inline["text"].encode("utf-8")
            got = hashlib.sha256(raw).hexdigest()
            if got != entry["sha256"]:
                raise SimError(
                    "asset_tampered",
                    f"inline asset {name!r} has sha256 {got}, expected {entry['sha256']}",
                    {"asset": name, "expected": entry["sha256"], "got": got},
                )
            if self._asset_tmpdir is None:
                self._asset_tmpdir = Path(tempfile.mkdtemp(prefix="autolab-p-assets-"))
            dest = (self._asset_tmpdir / rel).resolve()
            dest.relative_to(self._asset_tmpdir.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.is_file():
                dest.write_bytes(raw)
            return dest
        raise SimError(
            "missing_asset",
            f"pinned asset {name!r} ({rel}, sha256:{entry['sha256'][:12]}) not found in job or cache dirs",
            {"asset": name, "path": rel, "sha256": entry["sha256"]},
        )

    def new_episode(self, idx):
        return EpisodeContext(self, f"seed{self.seed}-ep{idx}", idx, self.seed * 100003 + idx)

    def episodes(self, count=None):
        for idx in range(self.episodes_per_seed if count is None else int(count)):
            ep = self.new_episode(idx)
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

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.close()
        else:
            self._cleanup_assets()
        return False


def score_stage(*, in_dir=None, out_dir=None, metric_name=None, secondary_names=None, min_episodes=None):
    job_dir, cfg_doc = None, None
    if os.environ.get("AUTOLAB_CONFIG") and Path(os.environ["AUTOLAB_CONFIG"]).is_file():
        cfg_path = Path(os.environ["AUTOLAB_CONFIG"])
        job_dir, cfg_doc = cfg_path.parent, json.loads(cfg_path.read_text(encoding="utf-8"))
    if in_dir is None:
        if os.environ.get("AUTOLAB_INPUT"):
            in_dir = Path(os.environ["AUTOLAB_INPUT"])
        elif cfg_doc is not None and job_dir is not None:
            in_dir = job_dir / (cfg_doc.get("inputs") or "inputs")
        else:
            raise SimError("missing_autolab_env", "AUTOLAB_INPUT or AUTOLAB_CONFIG must be set")
    else:
        in_dir = Path(in_dir)
    if out_dir is None:
        if not os.environ.get("AUTOLAB_OUTPUT"):
            raise SimError("missing_autolab_env", "AUTOLAB_OUTPUT must be set")
        out_dir = Path(os.environ["AUTOLAB_OUTPUT"])
    else:
        out_dir = Path(out_dir)
    declared = (cfg_doc or {}).get("metrics") or {}
    metric_name = metric_name or ((declared.get("primary") or {}).get("name")) or "success_rate"
    if secondary_names is None:
        sec_cfg = declared.get("secondary")
        secondary_names = tuple(sec_cfg) if isinstance(sec_cfg, list) else ("violation_rate", "mean_reward")
    if min_episodes is None and job_dir is not None and (job_dir / "data/spec.json").is_file():
        sdoc = json.loads((job_dir / "data/spec.json").read_text(encoding="utf-8"))
        if isinstance(sdoc, dict) and isinstance(sdoc.get("min_episodes"), int):
            min_episodes = sdoc["min_episodes"]
    saf_doc = (
        json.loads((in_dir / "safety.json").read_text(encoding="utf-8"))
        if (in_dir / "safety.json").is_file()
        else None
    )
    traj_doc = (
        json.loads((in_dir / "trajectory.json").read_text(encoding="utf-8"))
        if (in_dir / "trajectory.json").is_file()
        else None
    )
    res = rollout_module.write_evaluation(
        out_dir,
        in_dir / "episodes.jsonl",
        saf_doc,
        metric_name=metric_name,
        secondary_names=secondary_names,
        trajectories=traj_doc,
        workspace_bounds=((saf_doc or {}).get("envelope") or {}).get("workspace_bounds"),
    )
    if min_episodes is not None and res["metrics"]["n"] < int(min_episodes):
        res["metrics"]["official"] = "not_judged"
        res["metrics"]["not_judged"] = max(1, int(min_episodes) - res["metrics"]["n"])
        (out_dir / "metrics.json").write_text(
            json.dumps(res["metrics"], indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    return res


__all__ = [
    "ARCH_MAP",
    "DEFAULT_PLANAR_MJCF",
    "ENGINES",
    "EpisodeContext",
    "IsaacLabAdapter",
    "IsaacSimAdapter",
    "MODULE_VERSION",
    "MuJoCoAdapter",
    "PINNED_IMAGE_RE",
    "SimError",
    "SimSession",
    "_sha256_file",
    "_to_bool",
    "_to_floats",
    "_to_python",
    "_to_scalar",
    "probe_runtime_env",
    "scaffold_project",
    "score_stage",
]
