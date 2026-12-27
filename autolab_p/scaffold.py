"""Project scaffolding and modular tutorial template copy/listing for AutoLab-P.

MODULE_VERSION 1.1 (1.0: MuJoCo/Isaac Sim/Isaac Lab scaffolding; 1.1: modular non_physical/physical template list & copy)
"""

import hashlib, json, os, shutil
from pathlib import Path
import yaml
from autolab.digest import digest_of
from . import env as env_module

MODULE_VERSION = "1.1"
ENGINES = ("mujoco", "isaacsim", "isaaclab")
TEMPLATE_SCHEMA, TEMPLATE_CATEGORIES = "autolab.template.v1", ("non_physical", "physical")
DEFAULT_PLANAR_MJCF = (
    '<mujoco model="planar_reach"><option timestep="0.002" gravity="0 0 -9.81"/><worldbody><light pos="0 0 2" dir="0 0 -1"/>'
    '<body name="link1" pos="0 0 0.2"><joint name="joint1" type="hinge" axis="0 0 1" damping="0.1"/>'
    '<geom name="arm1" type="capsule" fromto="0 0 0 0.35 0 0" size="0.025" mass="0.8"/><body name="link2" pos="0.35 0 0">'
    '<joint name="joint2" type="hinge" axis="0 0 1" damping="0.1"/><geom name="arm2" type="capsule" fromto="0 0 0 0.30 0 0" size="0.02" mass="0.5"/>'
    '<site name="ee" pos="0.30 0 0" size="0.015"/></body></body></worldbody><actuator>'
    '<motor name="act1" joint="joint1" gear="1" ctrllimited="true" ctrlrange="-3 3"/>'
    '<motor name="act2" joint="joint2" gear="1" ctrllimited="true" ctrlrange="-3 3"/></actuator></mujoco>\n'
)

class SimError(RuntimeError):
    def __init__(self, reason, message, detail=None):
        self.reason, self.detail = reason, dict(detail or {})
        super().__init__(message)

def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def _scaffold_run_py(engine, scene_name):
    if engine == "mujoco":
        load = 'MuJoCoAdapter.from_xml(sim.resolve_asset("scene"), sim=sim)' if scene_name else 'MuJoCoAdapter.from_xml(DEFAULT_PLANAR_MJCF, sim=sim)'
        return (f'"""MuJoCo rollout executor using AutoLab-P SimSession + MuJoCoAdapter."""\nimport math\nfrom autolab_p.sim import MuJoCoAdapter, SimSession\n\nL1, L2 = 0.35, 0.30\n'
                'def _ik(gx, gy):\n    c2 = max(-1.0, min(1.0, (gx*gx + gy*gy - L1*L1 - L2*L2) / (2.0*L1*L2)))\n    q2 = math.acos(c2)\n    return math.atan2(gy, gx) - math.atan2(L2*math.sin(q2), L1 + L2*c2), q2\n\n'
                f'with SimSession.from_env() as sim:\n    kp, tol = float(sim.params.get("kp", 2.5)), float(sim.env_params.get("goal_tolerance", 0.05))\n    mj = {load}\n'
                '    def reset(m, d, ep):\n        gx, gy = round(ep.rng.uniform(0.18, 0.52), 3), round(ep.rng.uniform(-0.30, 0.30), 3)\n        ep.info["goal"], ep.info["q_des"] = [gx, gy], list(_ik(gx, gy))\n'
                '    def policy(st, ep):\n        q, qv, qd = st["qpos"], st["qvel"], ep.info["q_des"]\n        return [max(-0.35, min(0.35, 0.18 * (max(-1.3, min(1.3, kp * (qd[i] - q[i]))) - qv[i]))) for i in range(2)]\n'
                '    dist = lambda st, ep: math.hypot(ep.info["goal"][0] - (st["position"][0] if st["position"] else 0.0), ep.info["goal"][1] - (st["position"][1] if st["position"] else 0.0))\n'
                '    mj.run_rollout(sim, policy, reset_fn=reset, reward_fn=lambda s, e: -dist(s, e), success_fn=lambda s, e: dist(s, e) <= tol, ee_site="ee", substeps=10)\n')
    if engine == "isaacsim":
        snote = '    scene_usd = sim.resolve_asset("scene")  # verified SHA-256 USD asset\n' if scene_name else ""
        return ('"""Standalone Isaac Sim World rollout executor using AutoLab-P SimSession + IsaacSimAdapter."""\nimport math\nfrom autolab_p.sim import IsaacSimAdapter, SimSession\n\n'
                f'with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:\n{snote}'
                '    kp, tol = float(sim.params.get("kp", 1.5)), float(sim.env_params.get("goal_tolerance", 0.06))\n    world = IsaacSimAdapter.create_world(sim)\n'
                '    def reset(w, ep):\n        ep.info["goal"], ep.info["pos"] = [round(ep.rng.uniform(0.2, 0.55), 3), round(ep.rng.uniform(-0.35, 0.35), 3), 0.04], [0.0, 0.0, 0.04]\n'
                '    def step(w, ep):\n        g, p = ep.info["goal"], ep.info["pos"]\n        vel = ep.guard_action([kp * (g[i] - p[i]) for i in range(3)])\n'
                '        ep.info["pos"] = [p[i] + vel[i] * sim.timestep_s * 10.0 for i in range(3)]\n'
                '        d = math.sqrt(sum((ep.info["pos"][i] - g[i]) ** 2 for i in range(3)))\n'
                '        return {"position": ep.info["pos"], "joint_vel": vel, "reward": -d, "done": d <= tol, "success": d <= tol}\n'
                '    IsaacSimAdapter.run_world_rollout(sim, world, step_fn=step, reset_fn=reset)\n')
    return ('"""Vectorized Isaac Lab rollout executor using AutoLab-P SimSession + IsaacSimAdapter."""\nfrom autolab_p.sim import IsaacSimAdapter, SimSession\n\n'
            'with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:\n    import gymnasium as gym, isaaclab_tasks  # noqa: F401\n'
            '    env = gym.make(str(sim.params.get("task", "Isaac-Reach-v0")), num_envs=int(sim.params.get("num_envs", 16)))\n'
            '    try: IsaacSimAdapter.run_gym_rollout(sim, env, lambda obs: env.action_space.sample())\n    finally: env.close()\n')

def scaffold_project(engine, out_dir, *, name=None, scene=None, dof=7, timestep_s=None, episodes=20, runtime_pin=None):
    if engine not in ENGINES: raise SimError("bad_engine", f"engine must be one of {', '.join(ENGINES)}")
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()): raise SimError("out_dir_not_empty", f"output directory already exists and is not empty: {out}")
    slug = (name or f"{engine}-task").strip().lower()
    if not env_module.NAME_RE.match(slug): raise SimError("bad_name", f"project name {slug!r} must match {env_module.NAME_RE.pattern}")
    dof, episodes = int(dof), max(1, int(episodes))
    if dof < 1: raise SimError("bad_dof", "dof must be >= 1")
    dt = float(timestep_s) if timestep_s is not None else (0.002 if engine == "mujoco" else 0.0083333333)
    env_dir, exec_dir, bench_dir = out / "environment", out / "executor", out / "benchmark"
    for d in (env_dir, exec_dir, bench_dir / "data"): d.mkdir(parents=True, exist_ok=True)
    scene_name, scene_sha = None, None
    if scene is not None:
        src = Path(scene)
        if not src.is_file(): raise SimError("missing_scene", f"scene file not found: {src}")
        scene_name = src.name
        if not env_module.REL_FILE_RE.match(scene_name): raise SimError("unsafe_scene_name", f"invalid scene filename: {scene_name!r}")
        shutil.copy2(src, env_dir / scene_name)
        scene_sha = _sha256_file(env_dir / scene_name)
    elif engine == "mujoco":
        scene_name = "planar_reach.xml"
        (env_dir / scene_name).write_text(DEFAULT_PLANAR_MJCF, encoding="utf-8")
        scene_sha = _sha256_file(env_dir / scene_name)
    env_doc = env_module.validate_env({
        "schema": env_module.ENV_SCHEMA, "name": f"{slug}-env", "version": "1", "description": f"{engine} simulation environment with safety envelope",
        "evidence_tier": "real", "mode": "sim", "simulator": {"engine": "mujoco" if engine == "mujoco" else "isaac_sim", "timestep_s": dt, "max_episode_steps": 200},
        "embodiment": {"kind": f"manipulator_{dof}dof", "dof": dof, "sensors": ["joint_pos", "joint_vel", "ee_pose", "contact_force"]},
        "safety": {"workspace_bounds": {"low": [-0.8, -0.8, 0.0], "high": [0.8, 0.8, 1.2]}, "max_joint_vel": 2.0, "max_force_n": 30.0,
                   "max_steps": 200, "watchdog_s": 0.05, "on_violation": "stop", "require_clearance": False},
        "params": {"episodes_per_seed": episodes, "goal_tolerance": 0.05},
        **({"assets": [{"name": "scene", "file": scene_name, "digest": f"sha256:{scene_sha}"}]} if scene_name and scene_sha else {}),
    })
    (env_dir / "env.yaml").write_text(yaml.safe_dump(env_doc, sort_keys=False), encoding="utf-8")
    (exec_dir / "run.py").write_text(_scaffold_run_py(engine, scene_name), encoding="utf-8")
    provides = ["python3", "mujoco"] if engine == "mujoco" else (["python3", "isaacsim"] if engine == "isaacsim" else ["python3", "isaacsim", "isaaclab"])
    exec_params = {"autolab_p_env": {"type": "string", "default": ""},
                   **({"task": {"type": "string", "default": "Isaac-Reach-v0"}, "num_envs": {"type": "integer", "default": 16}} if engine == "isaaclab"
                      else {"kp": {"type": "number", "default": 2.0}})}
    exec_doc = {"schema": "autolab.executor.v1", "name": f"{slug}-policy", "version": "1", "evidence_tier": "real", "entry": "run.py", "files": ["run.py"],
                "requires": {"runtime_provides": provides, "compute": {"kind": "cpu"} if engine == "mujoco" else {"kind": "gpu", "min_vram_gb": 8}},
                "params": exec_params, "outputs": [{"name": n, "kind": "file", "required": True} for n in ("episodes.jsonl", "safety.json", "trajectory.json")]}
    (exec_dir / "executor.yaml").write_text(yaml.safe_dump(exec_doc, sort_keys=False), encoding="utf-8")
    spec_bytes = (json.dumps({"schema": "autolab_p.eval_ref.v1", "min_episodes": min(episodes, 10)}, indent=1, sort_keys=True) + "\n").encode("utf-8")
    (bench_dir / "data/spec.json").write_bytes(spec_bytes)
    (bench_dir / "score.py").write_text('"""Sealed rollout evaluator using AutoLab-P score_stage()."""\nfrom autolab_p.sim import score_stage\n\nif __name__ == "__main__":\n    score_stage()\n', encoding="utf-8")
    bench_doc = {"schema": "autolab.benchmark.v1", "name": f"{slug}-eval", "version": "1", "evidence_tier": "real",
                 "data": {"files": ["data/spec.json"], "digest": "sha256:" + digest_of({"data/spec.json": hashlib.sha256(spec_bytes).hexdigest()})},
                 "evaluators": [{"name": "rollout", "entry": "score.py", "version": "1"}],
                 "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                 "metrics": {"primary": {"name": "success_rate", "higher_is_better": True}, "secondary": ["violation_rate", "mean_reward"], "intervals": "wilson95"}}
    (bench_dir / "benchmark.yaml").write_text(yaml.safe_dump(bench_doc, sort_keys=False), encoding="utf-8")
    rt_pin = runtime_pin or f"{engine}-py@1"
    exp_doc = {"schema": "autolab.exp.v1", "name": f"{slug}-baseline", "version": "1", "evidence_tier": "real",
               "hypothesis": f"Measure baseline {slug}-policy@1 success_rate in {slug}-env@1", "runtime": rt_pin,
               "executor": f"{slug}-policy@1", "benchmark": f"{slug}-eval@1", "environment": f"{slug}-env@1",
               "design": {"kind": "single"}, "seeds": [1, 2, 3], "criteria": {"evaluator": "rollout", "metric": "success_rate"},
               "compute": {"max_seconds_per_run": 600}, "limits": {"total_seconds": 1800, "max_runs": 3}}
    (out / "exp.yaml").write_text(yaml.safe_dump(exp_doc, sort_keys=False), encoding="utf-8")
    (out / "README.md").write_text(
        f"# {slug} ({engine})\n\nGenerated by `autolab-p init`. Three steps to run:\n\n```sh\n"
        f"# 1. Onboard your {engine} runtime (venv or pinned container image)\n"
        f"autolab-p sim onboard --engine {engine} --name {rt_pin.split('@', 1)[0]} --python /path/to/python --out ./runtime --register --provision-node local\n\n"
        "# 2. Register environment, policy, and benchmark\nautolab-p env register environment/env.yaml\n"
        "autolab-p register executor/executor.yaml benchmark/benchmark.yaml\n\n# 3. Plan and run\n"
        "autolab-p plan exp.yaml\nautolab-p run exp.yaml --granted-by owner --plan-digest <PLAN_DIGEST> --detach\n```\n", encoding="utf-8")
    return {"out_dir": str(out), "engine": engine, "name": slug, "runtime_pin": rt_pin, "environment_pin": f"{slug}-env@1",
            "executor_pin": f"{slug}-policy@1", "benchmark_pin": f"{slug}-eval@1", "scene": scene_name, "scene_sha256": scene_sha,
            "files": sorted(str(p.relative_to(out).as_posix()) for p in out.rglob("*") if p.is_file())}

def _template_root(source=None, home=None):
    if source is not None:
        p = Path(source)
        if not p.is_dir(): raise SimError("templates_not_found", f"templates source directory not found: {p}")
        return p
    cands = [Path(e) for e in (os.environ.get("AUTOLAB_TUTORIALS_DIR"),) if e]
    cands.extend([(Path(home) if home else Path.home() / ".local/share/autolab") / "tutorials", Path(__file__).resolve().parents[1] / "tutorials"])
    for p in cands:
        if p.is_dir() and any((p / c).is_dir() for c in TEMPLATE_CATEGORIES): return p
    raise SimError("templates_not_found", "tutorials directory not found; pass --source or set AUTOLAB_TUTORIALS_DIR")

def _discover_templates(root, category=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    found = []
    for cat in ([category] if category else TEMPLATE_CATEGORIES):
        cdir = root / cat
        if not cdir.is_dir(): continue
        for manifest in sorted(cdir.glob("*/template.yaml")):
            doc = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or doc.get("schema") != TEMPLATE_SCHEMA or doc.get("category") != cat or not doc.get("id") or not doc.get("entry_exp"):
                raise SimError("invalid_template", f"invalid template manifest: {manifest}")
            found.append((manifest.parent, doc))
    return found

def list_templates(*, category=None, source=None, home=None):
    root = _template_root(source=source, home=home)
    items = [{k: doc.get(k) for k in ("id", "category", "name", "evidence_tier", "hardware", "entry_exp", "register", "swap_points")}
             for _, doc in _discover_templates(root, category=category)]
    return {"source": str(root), "count": len(items), "templates": items}

def copy_template(template_id, dest_dir, *, name=None, force=False, source=None, home=None):
    root = _template_root(source=source, home=home)
    match = next(((d, doc) for d, doc in _discover_templates(root) if doc["id"] == template_id), None)
    if match is None: raise SimError("unknown_template", f"template not found: {template_id}")
    src_dir, doc = match
    dest = Path(dest_dir)
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        if not force: raise SimError("dest_exists", f"destination already exists and is not empty: {dest}")
        shutil.rmtree(dest) if (dest.is_dir() and not dest.is_symlink()) else dest.unlink()
    elif dest.exists():
        dest.rmdir()
    shutil.copytree(src_dir, dest, ignore=shutil.ignore_patterns("pools", "__pycache__", "*.pyc"))
    reg = doc.get("register") or {"environments": [], "specs": []}
    envs, specs = reg.get("environments") or [], reg.get("specs") or []
    cmds = [f"cd {dest}"]
    if envs: cmds.append("autolab-p env register " + " ".join(envs))
    if specs: cmds.append("autolab-p register " + " ".join(specs))
    cmds.extend([f"autolab-p plan {doc['entry_exp']}", f"autolab-p run {doc['entry_exp']} --granted-by owner --plan-digest <PLAN_DIGEST>"])
    return {"template_id": doc["id"], "category": doc["category"], "name": doc["name"], "project_name": name or dest.name,
            "source": str(src_dir), "dest": str(dest), "entry_exp": doc["entry_exp"], "register": reg,
            "swap_points": doc.get("swap_points") or [], "next_commands": cmds}
