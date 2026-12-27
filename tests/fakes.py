"""Test doubles: nvidia-smi, docker, systemctl stand-ins, plus duck-typed MuJoCo/Isaac Sim fakes."""

import json, sys, types
from pathlib import Path

GPU = "GPU-11111111-2222-3333-4444-555555555555"
FAKE_SMI_BODY = r'''import json, sys
config, args = json.load(open(%(config)r)), sys.argv[1:]
if not args:
    print("| NVIDIA-SMI %%s    Driver Version: %%s    CUDA Version: %%s |" %% (config["driver"], config["driver"], config["cuda"]))
elif args[0].startswith("--query-gpu=index,uuid,name,driver_version,memory.total"):
    for i, g in enumerate(config["gpus"]):
        print("%%d, %%s, %%s, %%s, %%s" %% (i, g, config["name"], config["driver"], config["memory"].get(g, 24564)))
elif args[0].startswith("--query-gpu="):
    for g in config["gpus"]: print("%%s, %%s, %%s, 10, 0" %% (g, config["name"], config["driver"]))
elif args[0].startswith("--query-compute-apps"):
    for g in config["busy"]: print("%%s, 4242" %% g)
'''

FAKE_DOCKER = r'''#!%(python)s
import json, os, signal, subprocess, sys
from pathlib import Path
config = json.load(open(%(config)r))
state = Path(config["state"])
state.mkdir(exist_ok=True)
args = sys.argv[1:]
def out(doc): print(json.dumps(doc))
def box(name):
    p = state / (name + ".json")
    return p, (json.loads(p.read_text()) if p.is_file() else None)
def alive(pid):
    try:
        os.kill(pid, 0)
        return Path("/proc/%%d/stat" %% pid).read_text().split()[2] != "Z"
    except OSError:
        return False
with open(config["log"], "a") as log: log.write(json.dumps(args) + "\n")
if args[0] == "version":
    if config.get("broken"): sys.exit(1)
    out({"Server": {"Version": config["version"], "Os": "linux", "Arch": config["arch"]}})
elif args[0] == "info":
    out({"DiscoveredDevices": [{"Source": "cdi", "ID": d} for d in config["cdi"]]})
elif args[:2] == ["image", "inspect"]:
    image = config["images"].get(args[-1])
    if image is None:
        sys.stderr.write("Error: No such image\n")
        sys.exit(1)
    out([image])
elif args[0] == "run":
    rest, labels, mounts, env, wd, name, pull, entrypoint = args[1:], {}, {}, {}, None, None, "missing", None
    flags = {"--name", "--label", "-v", "-e", "-w", "--network", "--cap-drop", "--security-opt", "--user", "--device", "--gpus", "--entrypoint"}
    while rest and (rest[0] in flags or rest[0].startswith("--pull=")):
        if rest[0].startswith("--pull="):
            pull, rest = rest[0].split("=", 1)[1], rest[1:]
            continue
        flag, value, rest = rest[0], rest[1], rest[2:]
        if flag == "--entrypoint": entrypoint = value
        elif flag == "--name": name = value
        elif flag == "--label": labels.update([value.split("=", 1)])
        elif flag == "-v":
            s, t = value.split(":")[:2]
            mounts[t] = s
        elif flag == "-e": env.update([value.split("=", 1)])
        elif flag == "-w": wd = value
    image, command = rest[0], rest[1:]
    if config.get("vanish_before_run"): config["images"] = {}
    known = dict(config["images"])
    found = known.get(image) or {i["Id"]: i for i in known.values()}.get(image)
    if found is None:
        if pull == "never":
            sys.stderr.write("Error: No such image: %%s\n" %% image)
            sys.exit(125)
        with open(config["log"], "a") as log: log.write(json.dumps(["pull", image]) + "\n")
        sys.exit(125)
    command = [sys.executable if w == "python3" else w for w in ([entrypoint] if entrypoint else (found.get("Entrypoint") or [])) + (command or found.get("Cmd") or [])]
    path, existing = box(name)
    if existing is not None:
        sys.stderr.write("Conflict. The container name is already in use\n")
        sys.exit(125)
    def host(p):
        for t, s in mounts.items():
            if p == t or p.startswith(t + "/"): return s + p[len(t):]
        return p
    rec = {"name": name, "labels": labels, "image": image, "image_id": found["Id"], "argv": args, "pid": None, "exit_code": None}
    path.write_text(json.dumps(rec))
    if found.get("no_python"):
        rec["exit_code"] = 127
        path.write_text(json.dumps(rec))
        sys.stderr.write("exec: python3: not found\n")
        sys.exit(127)
    child = subprocess.Popen(command, cwd=host(wd), env={"PATH": "/usr/bin:/bin", **{k: host(v) for k, v in env.items()}}, start_new_session=True)
    rec["pid"] = child.pid
    path.write_text(json.dumps(rec))
    code = child.wait()
    code = 128 - code if code < 0 else code
    path, rec = box(name)
    if rec is not None:
        rec["exit_code"] = code
        path.write_text(json.dumps(rec))
    sys.exit(code)
elif args[0] == "inspect":
    path, rec = box(args[-1])
    if rec is None: sys.exit(1)
    out([{"Image": config.get("ran_image_id") or rec["image_id"], "State": {"ExitCode": rec["exit_code"], "Running": bool(rec["pid"] and alive(rec["pid"]))}}])
elif args[0] in ("kill", "rm"):
    if args[0] == "rm" and config.get("rm_fails"):
        sys.stderr.write("Error: removal in progress\n")
        sys.exit(1)
    path, rec = box(args[-1])
    if rec and rec["pid"]:
        try: os.killpg(rec["pid"], signal.SIGKILL)
        except OSError: pass
    if args[0] == "rm" and path.is_file(): path.unlink()
elif args[0] == "ps":
    k, v = args[args.index("--filter") + 1].split("=", 1)[1].split("=", 1)
    for p in sorted(state.glob("*.json")):
        rec = json.loads(p.read_text())
        if rec["labels"].get(k) == v: print(rec["name"])
else: sys.exit(2)
'''

FAKE_SYSTEMCTL = r'''#!%(python)s
import sys
from pathlib import Path
state = Path(%(state)r)
if state.read_text().strip() == "fail": sys.exit(4)
for unit in state.read_text().split(): print(unit + " loaded active running fake")
'''

def python_link(folder):
    link = Path(folder) / "py"
    if not link.exists(): link.symlink_to(sys.executable)
    return str(link)

def install(folder, name, template, **values):
    values = {k: (python_link(folder) if v == sys.executable else v) for k, v in values.items()}
    path = Path(folder) / name
    path.write_text(template % values)
    path.chmod(0o755)
    return str(path)

def fake_docker(folder, images=None, **options):
    cfg = Path(folder) / "docker.json"
    cfg.write_text(json.dumps({"state": str(Path(folder) / "docker-state"), "log": str(Path(folder) / "docker.log"),
                               "version": "27.0", "arch": "amd64", "cdi": [], "images": images or {}, **options}))
    return install(folder, "docker", FAKE_DOCKER, python=sys.executable, config=str(cfg))

def fake_smi(folder, gpus=(GPU,), busy=(), memory=None):
    cfg = Path(folder) / "smi.json"
    cfg.write_text(json.dumps({"driver": "550.0", "cuda": "12.4", "name": "Fake GPU", "gpus": list(gpus),
                               "busy": list(busy), "memory": dict(memory or {})}))
    return install(folder, "nvidia-smi", "#!" + python_link(folder) + "\n" + FAKE_SMI_BODY, config=str(cfg))

def fake_systemctl(folder, active=""):
    state = Path(folder) / "units.txt"
    state.write_text(active)
    return install(folder, "systemctl", FAKE_SYSTEMCTL, python=sys.executable, state=str(state)), state

class FakeTensor:
    def __init__(self, data): self._data = data
    def detach(self): return self
    def cpu(self): return self
    def tolist(self): return json.loads(json.dumps(self._data))
    def clamp(self, lo, hi):
        c = lambda v: [c(x) for x in v] if isinstance(v, list) else max(lo, min(hi, float(v)))
        return FakeTensor(c(self._data))

def make_fake_mujoco():
    class _Opt:
        def __init__(self): self.timestep, self.gravity = 0.01, [0.0, 0.0, -9.81]
    class _MjModel:
        def __init__(self, src):
            self.source, self.opt = src, _Opt()
            self.geom_friction, self.body_mass, self.dof_damping = [[1.0, 0.005, 0.0001]], [0.0, 0.8, 0.5], [0.1, 0.1]
        @classmethod
        def from_xml_path(cls, p): return cls(Path(p).read_text(encoding="utf-8"))
        @classmethod
        def from_xml_string(cls, x): return cls(x)
    class _MjData:
        def __init__(self, _m):
            self.qpos, self.qvel, self.ctrl, self.time = [0.0, 0.0], [0.0, 0.0], [0.0, 0.0], 0.0
            self.site_xpos, self.xpos = [[0.0, 0.0, 0.2]], [[0.0, 0.0, 0.0], [0.0, 0.0, 0.2]]
            self.cfrc_ext = [[0.0] * 6, [0.0, 0.0, 0.0, 1.0, 0.0, 0.0]]
    class _ObjType: mjOBJ_SITE, mjOBJ_BODY = 1, 2
    def mj_forward(_m, d): d.site_xpos[0] = [d.qpos[0], d.qpos[1], 0.2]
    def mj_resetData(_m, d):
        d.qpos[:], d.qvel[:], d.ctrl[:], d.site_xpos[0], d.time = [0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0, 0.2], 0.0
    def mj_step(m, d):
        dt = m.opt.timestep
        d.qvel[:] = [float(d.ctrl[0]), float(d.ctrl[1])]
        d.qpos[0] += d.qvel[0] * dt * 20.0
        d.qpos[1] += d.qvel[1] * dt * 20.0
        d.time += dt
        mj_forward(m, d)
    def mj_name2id(_m, t, n):
        return 0 if (t == 1 and n == "ee") else (1 if (t == 2 and n == "link2") else -1)
    return types.SimpleNamespace(MjModel=_MjModel, MjData=_MjData, mjtObj=_ObjType,
                                 mj_resetData=mj_resetData, mj_forward=mj_forward, mj_step=mj_step, mj_name2id=mj_name2id)

class FakeIsaacPrim:
    def __init__(self, *, prim_path, name, position=None, scale=None, mass=None, z_position=None):
        self.prim_path, self.name = prim_path, name
        self.pos = list(position) if position is not None else [0.0, 0.0, float(z_position or 0.0)]
        self.vel = [0.0, 0.0, 0.0]
    def set_world_pose(self, position=None):
        if position is not None: self.pos = [float(v) for v in position]
    def set_linear_velocity(self, v): self.vel = [float(x) for x in v]
    def set_angular_velocity(self, v): pass
    def get_world_pose(self): return self.pos, [1.0, 0.0, 0.0, 0.0]
    def get_linear_velocity(self): return self.vel

def fake_isaac_env(closed=None, *, prim_cls=FakeIsaacPrim, world_cls=None, omni=False):
    class _App:
        def __init__(self, cfg): self.cfg = cfg
        def close(self):
            if closed is not None: closed.append(self.cfg)
    class _World:
        def __init__(self, *, physics_dt=0.016, rendering_dt=0.016, stage_units_in_meters=1.0):
            self.physics_dt, self.rendering_dt, self.stage_units_in_meters = physics_dt, rendering_dt, stage_units_in_meters
            self.resets, self.reset_soft_flags, self.steps = 0, [], 0
        def reset(self, soft=False):
            self.resets += 1
            self.reset_soft_flags.append(soft)
        def step(self, render=False): self.steps += 1
    wcls = world_cls or _World
    fake_np = types.ModuleType("numpy")
    fake_np.array = lambda seq, dtype=float: [float(v) for v in seq]
    objs = types.ModuleType("isaacsim.core.api.objects")
    objs.DynamicCuboid = objs.FixedCuboid = objs.GroundPlane = prim_cls
    if omni:
        m_o, m_oi, m_ok, m_oc = (types.ModuleType(n) for n in ("omni", "omni.isaac", "omni.isaac.kit", "omni.isaac.core"))
        m_ok.SimulationApp, m_oc.World = _App, wcls
        return {"isaacsim": None, "isaacsim.core.api": None, "omni": m_o, "omni.isaac": m_oi,
                "omni.isaac.kit": m_ok, "omni.isaac.core": m_oc, "numpy": fake_np, "isaacsim.core.api.objects": objs}
    m_i, m_ic, m_ia = (types.ModuleType(n) for n in ("isaacsim", "isaacsim.core", "isaacsim.core.api"))
    m_i.SimulationApp, m_ia.World = _App, wcls
    return {"isaacsim": m_i, "isaacsim.core": m_ic, "isaacsim.core.api": m_ia, "numpy": fake_np, "isaacsim.core.api.objects": objs}
