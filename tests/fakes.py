"""Test doubles: nvidia-smi, docker and systemctl stand-ins, and a pool/home builder for test cases."""

import json
import os
import sys
from pathlib import Path

GPU = "GPU-11111111-2222-3333-4444-555555555555"
FAKE_SMI_BODY = r'''import json, sys
config = json.load(open(%(config)r))
args = sys.argv[1:]
if not args:
    print("| NVIDIA-SMI %%s    Driver Version: %%s    CUDA Version: %%s |" %% (config["driver"], config["driver"], config["cuda"]))
elif args[0].startswith("--query-gpu=index,uuid,name,driver_version,memory.total"):
    for i, g in enumerate(config["gpus"]):
        print("%%d, %%s, %%s, %%s, %%s" %% (i, g, config["name"], config["driver"], config["memory"].get(g, 24564)))
elif args[0].startswith("--query-gpu="):
    for g in config["gpus"]:
        print("%%s, %%s, %%s, 10, 0" %% (g, config["name"], config["driver"]))
elif args[0].startswith("--query-compute-apps"):
    for g in config["busy"]:
        print("%%s, 4242" %% g)
'''

FAKE_DOCKER = r'''#!%(python)s
"""docker stand-in. Containers are host processes in their own session; state lives in a directory."""
import json, os, signal, subprocess, sys, time
from pathlib import Path
config = json.load(open(%(config)r))
state = Path(config["state"])
state.mkdir(exist_ok=True)
args = sys.argv[1:]
def out(doc):
    print(json.dumps(doc))
def box(name):
    path = state / (name + ".json")
    return path, (json.loads(path.read_text()) if path.is_file() else None)
def alive(pid):
    try:
        os.kill(pid, 0)
        return Path("/proc/%%d/stat" %% pid).read_text().split()[2] != "Z"
    except OSError:
        return False
with open(config["log"], "a") as log:
    log.write(json.dumps(args) + "\n")
if args[0] == "version":
    if config.get("broken"):
        sys.exit(1)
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
    flags = {"--name", "--label", "-v", "-e", "-w", "--network", "--cap-drop", "--security-opt", "--user",
             "--device", "--gpus", "--entrypoint"}
    while rest and (rest[0] in flags or rest[0].startswith("--pull=")):
        if rest[0].startswith("--pull="):
            pull, rest = rest[0].split("=", 1)[1], rest[1:]
            continue
        flag, value, rest = rest[0], rest[1], rest[2:]
        if flag == "--entrypoint": entrypoint = value
        elif flag == "--name": name = value
        elif flag == "--label": labels.update([value.split("=", 1)])
        elif flag == "-v":
            source, target = value.split(":")[:2]
            mounts[target] = source
        elif flag == "-e": env.update([value.split("=", 1)])
        elif flag == "-w": wd = value
    image, command = rest[0], rest[1:]
    if config.get("vanish_before_run"):                 # the cache is emptied after the target's check
        config["images"] = {}
    known = {ref: i for ref, i in config["images"].items()}
    by_id = {i["Id"]: i for i in known.values()}
    found = known.get(image) or by_id.get(image)
    if found is None:
        if pull == "never":
            sys.stderr.write("Error: No such image: %%s\n" %% image)
            sys.exit(125)
        with open(config["log"], "a") as log:          # the implicit pull branch (pull policy "missing")
            log.write(json.dumps(["pull", image]) + "\n")
        sys.exit(125)
    entry = [entrypoint] if entrypoint else (found.get("Entrypoint") or [])
    command = entry + (command or found.get("Cmd") or [])
    command = [sys.executable if word == "python3" else word for word in command]
    path, existing = box(name)
    if existing is not None:
        sys.stderr.write("Conflict. The container name is already in use\n")
        sys.exit(125)
    def host(p):
        for target, source in mounts.items():
            if p == target or p.startswith(target + "/"):
                return source + p[len(target):]
        return p
    record = {"name": name, "labels": labels, "image": image, "image_id": found["Id"],
              "argv": args, "pid": None, "exit_code": None}
    path.write_text(json.dumps(record))
    if found.get("no_python"):     # created, then the exec fails (like docker)
        record["exit_code"] = 127
        path.write_text(json.dumps(record))
        sys.stderr.write("exec: python3: executable file not found in $PATH\n")
        sys.exit(127)
    child = subprocess.Popen(command,
                             cwd=host(wd), env={"PATH": "/usr/bin:/bin", **{k: host(v) for k, v in env.items()}},
                             start_new_session=True)
    record["pid"] = child.pid
    path.write_text(json.dumps(record))
    code = child.wait()
    code = 128 - code if code < 0 else code
    path, record = box(name)
    if record is not None:
        record["exit_code"] = code
        path.write_text(json.dumps(record))
    sys.exit(code)
elif args[0] == "inspect":
    path, record = box(args[-1])
    if record is None:
        sys.exit(1)
    out([{"Image": config.get("ran_image_id") or record["image_id"],
          "State": {"ExitCode": record["exit_code"], "Running": bool(record["pid"] and alive(record["pid"]))}}])
elif args[0] == "kill":
    path, record = box(args[-1])
    if record and record["pid"]:
        try:
            os.killpg(record["pid"], signal.SIGKILL)
        except OSError:
            pass
elif args[0] == "rm":
    if config.get("rm_fails"):
        sys.stderr.write("Error: removal of container is already in progress\n")
        sys.exit(1)
    path, record = box(args[-1])
    if record and record["pid"]:
        try:
            os.killpg(record["pid"], signal.SIGKILL)
        except OSError:
            pass
    if path.is_file():
        path.unlink()
elif args[0] == "ps":
    key, value = args[args.index("--filter") + 1].split("=", 1)[1].split("=", 1)
    for path in sorted(state.glob("*.json")):
        record = json.loads(path.read_text())
        if record["labels"].get(key) == value:
            print(record["name"])
else:
    sys.exit(2)
'''



FAKE_SYSTEMCTL = r'''#!%(python)s
import sys
from pathlib import Path
state = Path(%(state)r)
if state.read_text().strip() == "fail":
    sys.exit(4)
for unit in state.read_text().split():
    print(unit + " loaded active running fake")
'''


def python_link(folder):
    """A space-free path to this python, for shebang lines (the repo path has a space)."""
    link = Path(folder) / "py"
    if not link.exists():
        link.symlink_to(sys.executable)
    return str(link)


def install(folder, name, template, **values):
    values = {k: (python_link(folder) if v == sys.executable else v) for k, v in values.items()}
    path = Path(folder) / name
    path.write_text(template % values)
    path.chmod(0o755)
    return str(path)


def fake_docker(folder, images=None, **options):
    config = Path(folder) / "docker.json"
    config.write_text(json.dumps({"state": str(Path(folder) / "docker-state"), "log": str(Path(folder) / "docker.log"),
                                  "version": "27.0", "arch": "amd64", "cdi": [], "images": images or {}, **options}))
    return install(folder, "docker", FAKE_DOCKER, python=sys.executable, config=str(config))


def fake_smi(folder, gpus=(GPU,), busy=(), memory=None):
    """memory {uuid: MiB} (default 24564 each); devices are listed with their index in gpus order."""
    config = Path(folder) / "smi.json"
    config.write_text(json.dumps({"driver": "550.0", "cuda": "12.4", "name": "Fake GPU", "gpus": list(gpus),
                                  "busy": list(busy), "memory": dict(memory or {})}))
    return install(folder, "nvidia-smi", "#!" + python_link(folder) + "\n" + FAKE_SMI_BODY, config=str(config))


def fake_systemctl(folder, active=""):
    state = Path(folder) / "units.txt"
    state.write_text(active)
    return install(folder, "systemctl", FAKE_SYSTEMCTL, python=sys.executable, state=str(state)), state
