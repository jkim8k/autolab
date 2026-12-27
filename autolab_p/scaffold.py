"""Project scaffolding and modular tutorial template listing, on-demand install, and copy for AutoLab-P.

MODULE_VERSION 1.2 (1.0: MuJoCo/Isaac Sim/Isaac Lab scaffolding; 1.1: template list/copy; 1.2: built-in catalog & on-demand install)
"""

import hashlib, json, os, re, shutil, tarfile, tempfile, urllib.request
from pathlib import Path, PurePosixPath
import yaml
from autolab.digest import digest_of
from . import env as env_module

MODULE_VERSION = "1.2"
ENGINES = ("mujoco", "isaacsim", "isaaclab")
TEMPLATE_SCHEMA, TEMPLATE_CATEGORIES = "autolab.template.v1", ("non_physical", "physical")
DEFAULT_TEMPLATE_ID = "physical/01-reach-safety-sim"
DEFAULT_ARCHIVE_URL = "https://github.com/jkim8k/autolab/archive/{ref}.tar.gz"
_TPL_ID_RE = re.compile(r"^(non_physical|physical)/[a-z0-9][a-z0-9-]*$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
TEMPLATE_CATALOG = (
    {"id": "non_physical/01-linear-ab", "category": "non_physical", "name": "Linear A/B Comparison & Iteration", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-ab.yaml"},
    {"id": "non_physical/02-sgd-ablation", "category": "non_physical", "name": "Multi-Seed SGD Ablation & Stage Reuse", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-before-after.yaml"},
    {"id": "non_physical/03-prompt-policy-eval", "category": "non_physical", "name": "Prompt & Policy Multi-Evaluator Benchmark", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-policy-ab.yaml"},
    {"id": "non_physical/04-math-grpo", "category": "non_physical", "name": "Real LLM Post-Training (TRL GRPO)", "evidence_tier": "real", "hardware": "gpu", "entry_exp": "exp-t12.yaml"},
    {"id": "physical/01-reach-safety-sim", "category": "physical", "name": "2-DOF Reach Safety Interlock & Intervention Axis", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-safety-ab.yaml"},
    {"id": "physical/02-sim-to-sim-transfer", "category": "physical", "name": "Sim-to-Sim Dynamics Transfer (Per-Arm Environments)", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-sim2sim-ab.yaml"},
    {"id": "physical/03-human-robot-handover", "category": "physical", "name": "Multi-Participant Room & Human-Robot Handover", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-handover-ab.yaml"},
    {"id": "physical/04-mujoco-control", "category": "physical", "name": "MuJoCo Rigid-Body Control & Real-Robot Clearance Gate", "evidence_tier": "smoke", "hardware": "mujoco", "entry_exp": "exp-mujoco-ab.yaml"},
    {"id": "physical/05-isaac-sim-control", "category": "physical", "name": "Isaac Sim PhysX World, USD Articulation & Isaac Lab", "evidence_tier": "smoke", "hardware": "isaac_sim", "entry_exp": "exp-isaac-ab.yaml"},
    {"id": "physical/06-heterogeneous-handover-harness", "category": "physical", "name": "Dual-Loop Heterogeneous Handover Harness (4-Axis A/B/C/D)", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-handover-ab.yaml"},
    {"id": "physical/07-astra-robodojo-harness", "category": "physical", "name": "Sensor-Only Astra Harness, XPolicyLab & Local UDS Bridge", "evidence_tier": "smoke", "hardware": "cpu", "entry_exp": "exp-robodojo-ab.yaml"},
)
_CATALOG_BY_ID = {item["id"]: item for item in TEMPLATE_CATALOG}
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

def _find_template_root(source=None, home=None, *, required=True):
    if source is not None:
        p = Path(source)
        if not p.is_dir(): raise SimError("templates_not_found", f"templates source directory not found: {p}")
        return p
    cands = [Path(e) for e in (os.environ.get("AUTOLAB_TUTORIALS_DIR"),) if e]
    cands.extend([(Path(home) if home else Path.home() / ".local/share/autolab") / "tutorials", Path(__file__).resolve().parents[1] / "tutorials"])
    for p in cands:
        if p.is_dir() and any((p / c).is_dir() for c in TEMPLATE_CATEGORIES): return p
    if required: raise SimError("templates_not_found", "tutorials directory not found; pass --source or set AUTOLAB_TUTORIALS_DIR")
    return None

def _discover_templates(root, category=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    if root is None: return []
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

def list_templates(*, category=None, installed_only=False, source=None, home=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    root = _find_template_root(source=source, home=home, required=(source is not None))
    local = {doc["id"]: doc for _, doc in _discover_templates(root, category=category)}
    items, seen = [], set()
    for base in TEMPLATE_CATALOG:
        if category and base["category"] != category: continue
        tid = base["id"]
        doc = local.get(tid)
        entry = {**(doc if doc else base), "installed": tid in local, "default": tid == DEFAULT_TEMPLATE_ID}
        items.append({k: entry[k] for k in ("id", "category", "name", "evidence_tier", "hardware", "entry_exp", "installed", "default")
                      if k in entry} | ({k: doc.get(k) for k in ("register", "swap_points")} if doc else {}))
        seen.add(tid)
    for tid, doc in sorted(local.items()):
        if tid in seen: continue
        items.append({**{k: doc.get(k) for k in ("id", "category", "name", "evidence_tier", "hardware", "entry_exp", "register", "swap_points")},
                      "installed": True, "default": False})
    if installed_only: items = [i for i in items if i["installed"]]
    return {"source": str(root) if root else None, "count": len(items),
            "installed_count": sum(1 for i in items if i["installed"]), "templates": items}

def _resolve_targets(targets, source_root=None):
    raw = [targets] if isinstance(targets, str) else list(targets or [])
    tokens = [tok.strip() for item in raw for tok in str(item).split(",") if tok.strip()]
    if not tokens: raise SimError("bad_target", "provide at least one template ID, category (non_physical|physical), default, or all")
    wanted, seen = [], set()
    def add(tid):
        if tid not in seen:
            seen.add(tid)
            wanted.append(tid)
    for tok in tokens:
        if tok == "default": add(DEFAULT_TEMPLATE_ID)
        elif tok == "all":
            for item in TEMPLATE_CATALOG: add(item["id"])
        elif tok in TEMPLATE_CATEGORIES:
            for item in TEMPLATE_CATALOG:
                if item["category"] == tok: add(item["id"])
        elif tok in _CATALOG_BY_ID: add(tok)
        elif source_root is not None and _TPL_ID_RE.fullmatch(tok) and (Path(source_root) / tok / "template.yaml").is_file(): add(tok)
        else: raise SimError("unknown_template", f"unknown template target: {tok}")
    return wanted

def _safe_extract_tutorials(tar_path, out_dir):
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for m in members:
            if m.issym() or m.islnk() or not (m.isfile() or m.isdir()):
                raise SimError("unsafe_archive", f"disallowed archive entry type: {m.name}")
            parts = PurePosixPath(m.name).parts
            if m.name.startswith(("/", "\\")) or ".." in parts:
                raise SimError("unsafe_archive", f"unsafe archive path: {m.name}")
        found_root = None
        for m in members:
            parts = PurePosixPath(m.name).parts
            if "tutorials" not in parts: continue
            idx = parts.index("tutorials")
            rel_parts = parts[idx + 1:]
            if "pools" in rel_parts or "__pycache__" in rel_parts: continue
            found_root = out_dir
            if not rel_parts: continue
            dst = out_dir.joinpath(*rel_parts)
            if m.isdir():
                dst.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                dst.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(m)
                if src_f is not None:
                    with src_f: dst.write_bytes(src_f.read())
                if m.mode & 0o111: dst.chmod(0o755)
    if found_root is None or not any((out_dir / c).is_dir() for c in TEMPLATE_CATEGORIES):
        raise SimError("invalid_archive", f"tutorials/ directory not found in archive: {tar_path}")
    return out_dir

def install_templates(targets, *, source=None, archive=None, ref="main", force=False, home=None):
    wanted = _resolve_targets(targets, source_root=source)
    dest_root = (Path(home) if home else Path.home() / ".local/share/autolab") / "tutorials"
    with tempfile.TemporaryDirectory(prefix="autolab-tpl-inst-") as tmp:
        tmp_p = Path(tmp)
        if source is not None:
            src_root = Path(source)
            if not src_root.is_dir(): raise SimError("templates_not_found", f"templates source directory not found: {src_root}")
        else:
            if archive is not None:
                if "://" in str(archive):
                    if not str(archive).startswith("https://"):
                        raise SimError("unsafe_archive_url", f"archive URL must use https:// scheme: {archive}")
                    tar_path = tmp_p / "repo.tar.gz"
                    with urllib.request.urlopen(str(archive), timeout=60) as resp: tar_path.write_bytes(resp.read())
                else:
                    tar_path = Path(archive)
                    if not tar_path.is_file(): raise SimError("archive_not_found", f"archive file not found: {tar_path}")
            else:
                if not _REF_RE.fullmatch(str(ref)) or ".." in str(ref):
                    raise SimError("bad_ref", f"invalid git ref: {ref!r}")
                tar_path = tmp_p / "repo.tar.gz"
                with urllib.request.urlopen(DEFAULT_ARCHIVE_URL.format(ref=ref), timeout=60) as resp: tar_path.write_bytes(resp.read())
            src_root = _safe_extract_tutorials(tar_path, tmp_p / "tutorials")
        for idx in ("README.md", "non_physical/README.md", "physical/README.md"):
            if (src_root / idx).is_file():
                (dest_root / idx).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_root / idx, dest_root / idx)
        installed, skipped = [], []
        for tid in wanted:
            src_dir = src_root / tid
            if not (src_dir / "template.yaml").is_file():
                raise SimError("unknown_template", f"template {tid!r} missing from source")
            tdest = dest_root / tid
            if tdest.exists() and not force:
                skipped.append(tid)
                continue
            tdest.parent.mkdir(parents=True, exist_ok=True)
            stage = tdest.parent / f".{tdest.name}.tmp.{os.getpid()}"
            if stage.exists(): shutil.rmtree(stage)
            shutil.copytree(src_dir, stage, ignore=shutil.ignore_patterns("pools", "__pycache__", "*.pyc"))
            if tdest.exists(): shutil.rmtree(tdest)
            stage.rename(tdest)
            installed.append(tid)
    first = (installed or skipped)[0]
    cmds = [f"autolab-p template copy {first} ./my-project", "autolab-p template list"]
    return {"installed": installed, "skipped": skipped, "tutorials_dir": str(dest_root), "next_commands": cmds}

def copy_template(template_id, dest_dir, *, name=None, force=False, source=None, home=None):
    root = _find_template_root(source=source, home=home, required=(source is not None))
    match = next(((d, doc) for d, doc in _discover_templates(root) if doc["id"] == template_id), None)
    if match is None:
        if template_id in _CATALOG_BY_ID:
            raise SimError("template_not_installed",
                           f"template {template_id!r} is not installed locally; run 'autolab-p template install {template_id}' first",
                           {"template_id": template_id})
        raise SimError("unknown_template", f"template not found: {template_id}")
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
