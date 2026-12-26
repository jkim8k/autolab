"""The node script: runs locally or over SSH (stdlib only, I14). Stdin JSON request -> stdout JSON lines.

MODULE_VERSION 1.4 (1.1: nvidia-smi index; 1.2: op_log; 1.3: from_python venv adoption; 1.4: local UDS bridges)
"""

import base64, fcntl, hashlib, json, os, platform, re, shutil, signal, stat, subprocess, sys, tarfile, time
from pathlib import Path

MODULE_VERSION = "1.4"
VERSION, MAX_DEPTH, KILL_AFTER, GRACE = 1, 8, 10, 30
SECRET = re.compile(r"(^\.env$|^id_[a-z0-9]+|\.pem$|\.key$|\.p12$|\.pfx$|credential|secret|(^|[._-])token($|[._-])|"
                    r"password|^known_hosts$|^authorized_keys$|^\.netrc$|^\.pgpass$|kubeconfig)", re.I)
NAME = SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
BRIDGE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
UNIT = re.compile(r"^[A-Za-z0-9_.@*-]{1,128}$")
IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
PATH_ENV = "/usr/local/bin:/usr/bin:/bin"


class Refused(Exception): pass
class Wait(Exception): pass

def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()

def _cache_digest(files):
    return "sha256:" + hashlib.sha256(json.dumps({p: i["sha256"] for p, i in files.items()}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def _has_symlink(target, rel_path):
    return any(p.is_symlink() for p in [target, *target.parents][:len(rel_path.split("/"))])

def _pip_env(home=None):
    return {"PATH": PATH_ENV, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", **({"HOME": str(home)} if home is not None else {})}

def write(path, doc):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True))
    os.replace(tmp, path)

def read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None

def check_name(path):
    parts = path.split("/") if isinstance(path, str) else []
    if any(SECRET.search(p) for p in parts):
        raise Refused(f"secret_like_file: {path}")
    if not parts or len(parts) > MAX_DEPTH or not all(NAME.match(p) for p in parts):
        raise Refused(f"unsafe_name: {path}")

def root_of(req): return Path(os.path.expanduser(req.get("root") or "~/autolab-node"))

def run_dir(req):
    if not isinstance(req.get("run"), str) or not SAFE_ID.match(req["run"]):
        raise Refused("bad_request: run")
    return root_of(req) / "runs" / req["run"]

def store_path(req, sha):
    if not isinstance(sha, str) or not SHA.match(sha):
        raise Refused("bad_request: sha256")
    return root_of(req) / "store" / "sha256" / sha

def publish(req, tmp, sha, size):
    try:
        if tmp.stat().st_size != size or sha256_file(tmp) != sha:
            raise Refused(f"store_mismatch: {sha}")
        os.chmod(tmp, 0o444)
        final = store_path(req, sha)
        final.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(tmp, final)
        except FileExistsError:
            pass
    finally:
        tmp.unlink(missing_ok=True)

def copy_checked(src, dst, sha, size):
    if not src.is_file() or src.stat().st_size != size:
        raise Refused(f"input_missing: {sha}")
    shutil.copyfile(src, dst)
    if sha256_file(dst) != sha:
        dst.unlink()
        raise Refused(f"input_mismatch: {sha}")
    os.chmod(dst, 0o444)

def host(req):
    u, mid, mem = platform.uname(), None, None
    try:
        mid = Path("/etc/machine-id").read_text().strip() or None
    except OSError:
        pass
    try:
        mem = int(next(l for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemTotal:")).split()[1]) // 1024
    except (OSError, StopIteration, ValueError):
        pass
    out = {"nodename": u.node, "machine": u.machine, "machine_id": mid, "python": platform.python_version(), "memory_mib": mem}
    if req.get("assume_machine"):
        out.update(machine=req["assume_machine"], machine_assumed=u.machine)
    return out

def user_bus():
    env, rt = {"PATH": PATH_ENV}, os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if Path(rt).is_dir():
        env["XDG_RUNTIME_DIR"] = rt
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        env["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    return env

def tool(argv, timeout=60, fail="tool_failed", env=None):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env or {"PATH": PATH_ENV})
    except (OSError, subprocess.SubprocessError) as err:
        raise Refused(f"{fail}: {Path(argv[0]).name}: {err!r}")

def smi(req, *args):
    done = tool([req.get("nvidia_smi") or "nvidia-smi", *args], 30, "nvidia_smi_unavailable")
    if done.returncode != 0:
        raise Refused(f"nvidia_smi_failed: exit {done.returncode}")
    return done.stdout

def docker(req, *words, timeout=60):
    return tool([req["docker"], *words], timeout, "runtime_unavailable")

def gpus(req):
    found = [{"index": p[0], "uuid": p[1], "name": p[2], "driver": p[3], "memory_mib": p[4], "accelerator": "nvidia"}
             for l in smi(req, "--query-gpu=index,uuid,name,driver_version,memory.total", "--format=csv,noheader,nounits").splitlines()
             for p in [[x.strip() for x in l.split(",")]] if len(p) == 5]
    cuda = re.search(r"CUDA Version:\s*([0-9.]+)", smi(req))
    return found, cuda.group(1) if cuda else None

def busy_gpus(req):
    return sorted({l.split(",")[0].strip() for l in smi(req, "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader").splitlines() if l.strip()})

def image_info(req, ref):
    seen = docker(req, "image", "inspect", "--format", "{{json .}}", ref)
    if seen.returncode != 0:
        return None
    rec = json.loads(seen.stdout)
    rec = rec[0] if isinstance(rec, list) else rec
    return {"image_id": rec.get("Id"), "repo_digests": sorted(rec.get("RepoDigests") or []), "architecture": rec.get("Architecture")}

def cache_root(req):
    val = req.get("cache_root")
    if not isinstance(val, str) or not val.startswith("/") or "\x00" in val:
        raise Refused("no_cache_root")
    return Path(val)

def op_probe(req):
    accs = req.get("accelerators") or ["cpu"]
    devices, cuda = gpus(req) if "nvidia" in accs else ([], None)
    if "cpu" in accs:
        devices.append({"uuid": "cpu0", "name": f"cpu x{os.cpu_count()}", "accelerator": "cpu", "memory_mib": None})
    ans = {"host": host(req), "devices": devices, "cuda": cuda, "venvs": [], "caches": [], "images": {}}
    if req.get("cache_root"):
        cache = cache_root(req)
        ans["venvs"] = [d for d in map(read, sorted((cache / "venvs").glob("*/autolab-venv.json"))) if d and (cache / "venvs" / str(d.get("lock_sha256"))).is_dir()]
        ans["caches"] = [{"name": d["name"], "digest": d["digest"]} for r in sorted((cache / "caches").glob("*/autolab-cache.json"))
                         for d in [read(r) or {}] if r.parent.name == f"{d.get('name')}@{str(d.get('digest', '')).split(':')[-1]}"]
    if req.get("docker"):
        ans["images"] = {ref: image_info(req, ref) for ref in req.get("images") or []}
    return ans

def op_have(req):
    return {"present": [sha for sha, size in req.get("items") or [] if store_path(req, sha).is_file() and store_path(req, sha).stat().st_size == size]}

def op_put(req, stream):
    tmpdir = root_of(req) / "store" / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    stored = []
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for m in archive:
            if not m.isfile() or not SHA.match(m.name):
                raise Refused(f"bad_request: put member {m.name}")
            tmp = tmpdir / f"{m.name}.{os.getpid()}"
            try:
                with archive.extractfile(m) as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                publish(req, tmp, m.name, m.size)
            finally:
                tmp.unlink(missing_ok=True)
            stored.append(m.name)
    return {"stored": stored}

def op_prepare(req):
    run, files, entry = run_dir(req), req.get("files"), req.get("entry")
    if not isinstance(files, dict) or entry not in files:
        raise Refused("bad_request: files or entry")
    for name in files:
        check_name(name)
    if {"/".join(n.split("/")[:i]) for n in files for i in range(1, n.count("/") + 1)} & set(files):
        raise Refused("unsafe_name: a file is also a folder")
    inputs = sum(i["size"] for n, i in files.items() if n.startswith("inputs/"))
    if inputs > req["limits"]["max_input_bytes"]:
        raise Refused(f"inputs_too_large: {inputs} bytes over {req['limits']['max_input_bytes']}")
    if run.exists():
        raise Refused("run_exists")
    for name, item in sorted(files.items()):
        target = run / "job" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_checked(store_path(req, item["sha256"]), target, item["sha256"], item["size"])
    return {"prepared": len(files)}

def quiet_units(req, patterns):
    if not isinstance(patterns, list) or not all(isinstance(p, str) and UNIT.match(p) for p in patterns):
        raise Refused("bad_request: units")
    done = tool([req.get("systemctl") or "systemctl", "--user", "list-units", "--state=active", "--plain", "--no-legend", "--", *patterns], 30, "quiet_check_failed", user_bus())
    if done.returncode != 0:
        raise Refused(f"quiet_check_failed: systemctl exit {done.returncode}")
    return sorted(line.split()[0] for line in done.stdout.splitlines() if line.strip())

def op_quiet(req): return {"active": quiet_units(req, req.get("units"))}

def alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError):
        return False

def labelled(req, label):
    if not req.get("docker"):
        return []
    seen = docker(req, "ps", "-a", "-q", "--filter", f"label={label}")
    if seen.returncode != 0:
        raise Refused(f"runtime_unavailable: docker ps exit {seen.returncode}")
    return sorted(l.strip() for l in seen.stdout.splitlines() if l.strip())

def environment(req, job):
    env, python = {"host": host(req)}, req.get("python") or sys.executable
    if req.get("gpu_uuid"):
        found, env["cuda"] = gpus(req)
        dev = next((g for g in found if g["uuid"] == req["gpu_uuid"]), None)
        if dev is None:
            raise Refused("gpu_not_present")
        env["driver"] = dev["driver"]
    if req.get("venv"):
        doc = read(cache_root(req) / "venvs" / req["venv"] / "autolab-venv.json") or {}
        if doc.get("lock_sha256") != req["venv"] or not Path(str(doc.get("python"))).is_file() or (req.get("python_version") and doc.get("python_version") != req["python_version"]):
            raise Refused("pin_mismatch: the venv differs from its pin")
        if doc.get("adopted") and _freeze_python(doc["python"])[1] != doc.get("freeze_digest"):
            raise Refused("pin_mismatch: adopted venv changed")
        python, env["venv"] = doc["python"], doc
    caches = {}
    for name, digest in sorted((req.get("caches") or {}).items()):
        folder = cache_root(req) / "caches" / f"{name}@{digest.split(':')[1]}"
        doc = None if folder.is_symlink() else read(folder / "autolab-cache.json")
        files = (doc or {}).get("files")
        if not doc or doc.get("digest") != digest or not isinstance(files, dict) or _cache_digest(files) != digest:
            raise Refused(f"pin_mismatch: cache {name} differs from its pin")
        for path, item in files.items():
            target = folder / path
            if _has_symlink(target, path) or not target.is_file() or target.stat().st_size != item["size"]:
                raise Refused(f"pin_mismatch: cache {name} file {path} changed")
        caches[name] = str(folder)
    env["caches"] = dict(sorted((req.get("caches") or {}).items()))
    if req.get("runtime") == "container":
        if not req.get("docker"):
            raise Refused("runtime_mismatch: a container job needs the node's container runtime")
        image = image_info(req, req["image"])
        if image is None or image["image_id"] != req.get("image_id") or not IMAGE_ID.match(str(image["image_id"])) or req["image"].split("@")[1] not in [d.split("@")[-1] for d in image["repo_digests"]]:
            raise Refused("pin_mismatch: the image is absent or its Id or digest differs (images are never pulled)")
        env["image_id"] = image["image_id"]
    bridges = {}
    for name, sock in sorted((req.get("bridges") or {}).items()):
        if not isinstance(name, str) or not BRIDGE_NAME.match(name) or not isinstance(sock, str) or not sock.startswith("/"):
            raise Refused(f"bridge_unavailable: invalid bridge {name!r}")
        try:
            st = os.stat(sock)
        except OSError:
            raise Refused(f"bridge_unavailable: socket {name} not found") from None
        if not stat.S_ISSOCK(st.st_mode):
            raise Refused(f"bridge_unavailable: {name} is not a Unix domain socket")
        bridges[name] = sock
    if bridges:
        env["bridges"] = sorted(bridges)
    declared = read(job / "autolab-env.json") or {}
    if set(declared) - {"AUTOLAB_CONFIG", "AUTOLAB_SEED"} or not (job / str(declared.get("AUTOLAB_CONFIG"))).is_file() or not re.fullmatch(r"[0-9]{1,18}", str(declared.get("AUTOLAB_SEED", ""))):
        raise Refused("bad_job_env")
    return env, python, caches, bridges, declared

def command(req, run, python, caches, bridges, declared):
    sec, entry, gpu = str(int(req["max_seconds"])), req["entry"], req.get("gpu_uuid") or ""
    if req.get("runtime") != "container":
        env = {"PATH": PATH_ENV, "HOME": str(run), "CUDA_VISIBLE_DEVICES": gpu, "AUTOLAB_RUN": req["run"], "AUTOLAB_OUTPUT": str(run / "out"),
               "AUTOLAB_CONFIG": str(run / "job" / declared["AUTOLAB_CONFIG"]), "AUTOLAB_SEED": str(declared["AUTOLAB_SEED"]),
               **{"AUTOLAB_BRIDGE_" + n.upper().replace("-", "_"): s for n, s in sorted(bridges.items())}}
        return ["timeout", "-k", str(KILL_AFTER), sec, python, "-I", "-B", entry], env
    argv = [req["docker"], "run", "--pull=never", "--name", "autolab-" + req["run"], "--label", "autolab.run=" + req["run"],
            "--label", "autolab.device=" + req["device"], "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{run / 'job'}:/autolab/job:ro", "-v", f"{run / 'out'}:/autolab/out",
            "-w", "/autolab/job", "-e", "AUTOLAB_OUTPUT=/autolab/out", "-e", "AUTOLAB_RUN=" + req["run"],
            "-e", "AUTOLAB_CONFIG=/autolab/job/" + declared["AUTOLAB_CONFIG"], "-e", "AUTOLAB_SEED=" + str(declared["AUTOLAB_SEED"])]
    for name, path in sorted(caches.items()):
        argv += ["-v", f"{path}:/autolab/caches/{name}:ro"]
    for name, sock in sorted(bridges.items()):
        t = f"/autolab/bridges/{name}.sock"
        argv += ["-v", f"{sock}:{t}", "-e", "AUTOLAB_BRIDGE_" + name.upper().replace("-", "_") + "=" + t]
    if req.get("gpu_access") == "cdi":
        argv += ["--device", "nvidia.com/gpu=" + gpu]
    elif req.get("gpu_access") == "gpus":
        argv += ["--gpus", "device=" + gpu]
    return argv + ["--entrypoint", "timeout", req["image_id"], "-k", str(KILL_AFTER), sec, "python3", "-I", "-B", entry], {"PATH": PATH_ENV, "HOME": str(run)}

def cleanup(req, run, pgid):
    if pgid:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for name in labelled(req, "autolab.run=" + req["run"]):
        docker(req, "rm", "-f", name)
    deadline = time.monotonic() + 5
    while pgid and alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)
    remaining = ([f"process group {pgid}"] if pgid and alive(pgid) else []) + [f"container {c}" for c in labelled(req, "autolab.run=" + req["run"])]
    holder = root_of(req) / "locks" / f"{req['device']}.json"
    if not remaining and (read(holder) or {}).get("run") == req["run"]:
        holder.unlink(missing_ok=True)
    return remaining

def outputs(req, out):
    found, total, limit = {}, 0, req["limits"]["max_output_bytes"]
    for cur, dirs, names in os.walk(out, followlinks=False):
        base, rel = Path(cur), Path(cur).relative_to(out)
        if len(rel.parts) >= MAX_DEPTH:
            return found, "unsafe_output: too deep"
        for name in sorted(dirs) + sorted(names):
            path, key = base / name, (rel / name).as_posix()
            if path.is_symlink() or not NAME.match(name) or (name in names and not path.is_file()):
                return found, f"unsafe_output: {key}"
            if name in names:
                size = path.stat().st_size
                total += size
                if total > limit:
                    return found, f"outputs_too_large: more than {limit} bytes"
                found[key] = {"sha256": sha256_file(path), "size": size}
    return found, None

def op_run(req, emit):
    run, sec = run_dir(req), req.get("max_seconds")
    if not (run / "job").is_dir() or (run / "exit.json").exists():
        raise Refused("not_prepared")
    if not isinstance(req.get("device"), str) or not SAFE_ID.match(req["device"]):
        raise Refused("bad_request: device")
    if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not 1 <= sec <= 7 * 86400:
        raise Refused("bad_request: max_seconds")
    locks = root_of(req) / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / f"{req['device']}.lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Wait(f"busy: device {req['device']} is held by another run")
        hpath = locks / f"{req['device']}.json"
        holder, left = read(hpath), labelled(req, "autolab.device=" + req["device"])
        if left or (holder and alive(holder.get("pgid"))):
            raise Refused(f"residual_present: {holder.get('run') if holder else ''} {' '.join(left)}".strip())
        hpath.unlink(missing_ok=True)
        quiet = req.get("quiet") or {}
        if quiet.get("units"):
            active = quiet_units(req, quiet["units"])
            if active:
                raise Wait("not_quiet: active units " + ", ".join(active))
        if quiet.get("gpu_processes") == "none" and req.get("gpu_uuid") and req["gpu_uuid"] in busy_gpus(req):
            raise Wait("not_quiet: the GPU has compute processes")
        env_seen, python, caches, bridges, declared = environment(req, run / "job")
        argv, env = command(req, run, python, caches, bridges, declared)
        (run / "out").mkdir()
        write(hpath, {"run": req["run"], "pgid": None})
        emit({"started": True, "environment": env_seen})
        started = time.monotonic()
        with open(run / "job.log", "wb") as log:
            job = subprocess.Popen(argv, cwd=str(run / "job"), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(fd,))
        write(hpath, {"run": req["run"], "pgid": job.pid})
        write(run / "proc.json", {"pgid": job.pid, "device": req["device"]})
    finally:
        os.close(fd)
    deadline_hit = False
    try:
        code = job.wait(timeout=sec + GRACE)
    except subprocess.TimeoutExpired:
        deadline_hit = True
        if req.get("runtime") == "container":
            docker(req, "kill", "autolab-" + req["run"])
        try:
            os.killpg(job.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        code = job.wait()
    elapsed = time.monotonic() - started
    remaining = cleanup(req, run, job.pid)
    found, problem = outputs(req, run / "out")
    if not problem:
        for path, item in found.items():
            if not store_path(req, item["sha256"]).is_file():
                tmp = root_of(req) / "store" / "tmp" / f"{item['sha256']}.{os.getpid()}"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(run / "out" / path, tmp)
                publish(req, tmp, item["sha256"], item["size"])
    result = {"exit_code": code, "timed_out": deadline_hit or (code in (124, 137) and elapsed >= sec - 1), "seconds": round(elapsed, 3), "ended_at": time.time()}
    write(run / "exit.json", result)
    with open(run / "job.log", "rb") as log:
        log.seek(max(0, (run / "job.log").stat().st_size - 65536))
        tail = log.read().decode("utf-8", "replace")
    return {**result, "outputs": found, "outputs_problem": problem, "residual": remaining, "log_tail": tail}

def op_get(req, out):
    run = run_dir(req)
    with tarfile.open(fileobj=out, mode="w|") as archive:
        for path in req.get("paths") or []:
            parts = path.split("/") if isinstance(path, str) else []
            target = run / "out" / path if parts else None
            if not parts or len(parts) > MAX_DEPTH or not all(NAME.match(p) for p in parts) or _has_symlink(target, path) or not target.is_file():
                raise Refused(f"unsafe_output: {path}")
            archive.add(str(target), arcname=path, recursive=False)

def op_clean(req):
    run = run_dir(req)
    return {"remaining": cleanup(req, run, (read(run / "proc.json") or {}).get("pgid"))}

def op_log(req):
    run, tb = run_dir(req), req.get("tail_bytes", 16384)
    if isinstance(tb, bool) or not isinstance(tb, int) or not 1 <= tb <= 65536:
        raise Refused("bad_request: tail_bytes")
    lp = run / "job.log"
    if lp.is_symlink() or not lp.is_file():
        return {"log_tail": "", "size": 0, "truncated": False, "exists": False}
    size, off = lp.stat().st_size, max(0, lp.stat().st_size - tb)
    with open(lp, "rb") as log:
        if off:
            log.seek(off)
        data = log.read(tb)
    return {"log_tail": data.decode("utf-8", "replace"), "size": size, "truncated": off > 0, "exists": True}

def _lock_pins(text):
    pins = {}
    for raw in text.splitlines():
        line = raw.strip().rstrip("\\").strip()
        if not line or line.startswith("#") or line.startswith("--hash="):
            continue
        if "==" in line:
            n, rest = line.split("==", 1)
            pins[re.sub(r"[-_.]+", "-", n.strip().lower())] = rest.split()[0].rstrip("\\").strip()
        else:
            pins[line.lower()] = ""
    return pins

def _freeze_python(python_path, timeout=300):
    done = tool([str(python_path), "-m", "pip", "freeze", "--all"], timeout, "provision_failed", _pip_env())
    if done.returncode != 0:
        raise Refused(f"provision_failed: pip freeze exit {done.returncode}: {done.stderr.strip().splitlines()[-1:]}")
    lines = sorted(l.strip() for l in done.stdout.splitlines() if l.strip() and not l.strip().startswith("#"))
    return lines, hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()

def _atomic_dir(parent, name, target, populate):
    tmp = parent / f".tmp-{name}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    parent.mkdir(parents=True, exist_ok=True)
    try:
        out = populate(tmp)
        os.rename(tmp, target)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def _adopt_venv(cache, target, digest, version, lock, from_python, timeout):
    if not isinstance(from_python, str) or not from_python.startswith("/") or "\x00" in from_python:
        raise Refused("bad_request: from_python")
    py = Path(from_python).parent.resolve() / Path(from_python).name
    if not py.is_file() or not os.access(py, os.X_OK):
        raise Refused(f"python_unavailable: {from_python}")
    vd = tool([str(py), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"], 30, "python_unavailable")
    if vd.returncode != 0:
        raise Refused(f"python_unavailable: {from_python} exit {vd.returncode}")
    actual = vd.stdout.strip()
    if version is not None and actual != str(version):
        raise Refused(f"pin_mismatch: python {actual} != {version}")
    frozen_lines, fdig = _freeze_python(py, timeout=timeout)
    want, have = _lock_pins(lock.decode("utf-8", "replace")), _lock_pins("\n".join(frozen_lines))
    bad = [f"{p}=={v} (have {have.get(p, 'missing')})" for p, v in sorted(want.items()) if have.get(p) != v]
    extra = sorted(p for p in (set(have) - set(want)) if p not in ("pip", "setuptools", "wheel"))
    if bad or extra:
        raise Refused(f"pin_mismatch: packages differ from lock (mismatch={bad[:5]}, extra={extra[:5]})")
    doc = {"lock_sha256": digest, "python": str(py), "python_version": actual, "freeze_digest": fdig, "adopted": True}
    _atomic_dir(cache / "venvs", digest, target, lambda tmp: (tmp.mkdir(parents=True, exist_ok=True), write(tmp / "autolab-venv.json", doc)))
    return {"venv": doc, "repeated": False}

def op_provision_venv(req):
    cache, lock = cache_root(req), base64.b64decode(str(req.get("lock", "")).encode(), validate=True)
    digest, version = req.get("lock_sha256"), req.get("python_version")
    if not isinstance(digest, str) or not SHA.match(digest) or hashlib.sha256(lock).hexdigest() != digest:
        raise Refused("bad_request: lock_sha256")
    for line in lock.decode("utf-8", "replace").splitlines():
        w = line.strip().rstrip("\\").strip()
        if w.startswith("-") and not w.startswith("--hash=sha256:"):
            raise Refused("bad_request: a lock names no pip options; the index comes from the pool")
    if version is not None and not re.match(r"^3\.[0-9]+$", str(version)):
        raise Refused("bad_request: python_version")
    target = cache / "venvs" / digest
    existing = read(target / "autolab-venv.json")
    if existing:
        wanted = str(version) if version else ".".join(platform.python_version_tuple()[:2])
        if existing.get("python_version") != wanted:
            raise Refused(f"venv_conflict: the venv of this lock is python {existing.get('python_version')}, not {wanted}")
        return {"venv": existing, "repeated": True}
    if req.get("from_python") is not None:
        return _adopt_venv(cache, target, digest, version, lock, req["from_python"], req.get("pip_timeout", 300))
    interpreter = shutil.which(f"python{version}") if version else sys.executable
    if not interpreter:
        raise Refused(f"python_unavailable: python{version}")
    index = req.get("pip_index")
    if index is not None and not (re.match(r"^https://[^@\s/]+(/[^@\s]*)?$", str(index)) or re.match(r"^/[^@\s\x00]*$", str(index))):
        raise Refused("bad_request: pip_index")
    listed = cache / "venvs" / f".lock-{digest}"
    def _build(tmp):
        env = _pip_env(tmp)
        listed.write_bytes(lock)
        install = [str(tmp / "bin" / "python"), "-m", "pip", "install", "--require-hashes", "--no-deps", "--only-binary=:all:", "-r", str(listed)]
        if index:
            install += ["--index-url", index] if index.startswith("https://") else ["--no-index", "--find-links", index]
        for step in ([interpreter, "-m", "venv", str(tmp)], install):
            done = subprocess.run(step, capture_output=True, text=True, timeout=req.get("pip_timeout", 1800), env=env)
            if done.returncode != 0:
                raise Refused(f"provision_failed: {Path(step[0]).name} exit {done.returncode}: {done.stderr.strip().splitlines()[-1:]}")
        frz = subprocess.run([str(tmp / "bin" / "python"), "-m", "pip", "freeze", "--all"], capture_output=True, text=True, timeout=300, env=env)
        if frz.returncode != 0:
            raise Refused("provision_failed: pip freeze")
        doc = {"lock_sha256": digest, "python": str(target / "bin" / "python"),
               "python_version": str(version) if version else ".".join(platform.python_version_tuple()[:2]),
               "freeze_digest": hashlib.sha256("\n".join(sorted(frz.stdout.split())).encode()).hexdigest()}
        write(tmp / "autolab-venv.json", doc)
        return doc
    try:
        return {"venv": _atomic_dir(cache / "venvs", digest, target, _build), "repeated": False}
    except subprocess.TimeoutExpired:
        raise Refused("provision_failed: timeout")
    finally:
        listed.unlink(missing_ok=True)

def op_cache_assemble(req):
    cache, name, digest, files = cache_root(req), req.get("name"), req.get("digest"), req.get("files")
    if not isinstance(name, str) or not NAME.match(name) or not re.match(r"^sha256:[0-9a-f]{64}$", str(digest)) or not isinstance(files, dict) or not files:
        raise Refused("bad_request: cache")
    if _cache_digest(files) != digest:
        raise Refused("cache_mismatch: the files do not have the pinned digest")
    target = cache / "caches" / f"{name}@{digest.split(':')[1]}"
    if read(target / "autolab-cache.json"):
        return {"cache": {"name": name, "digest": digest}, "repeated": True}
    def _build(tmp):
        for path, item in sorted(files.items()):
            check_name(path)
            (tmp / path).parent.mkdir(parents=True, exist_ok=True)
            copy_checked(store_path(req, item["sha256"]), tmp / path, item["sha256"], item["size"])
        write(tmp / "autolab-cache.json", {"name": name, "digest": digest, "files": files})
        os.chmod(tmp / "autolab-cache.json", 0o444)
    _atomic_dir(cache / "caches", name, target, _build)
    return {"cache": {"name": name, "digest": digest}, "repeated": False}

OPS = {"probe": op_probe, "have": op_have, "prepare": op_prepare, "quiet": op_quiet, "clean": op_clean,
       "log": op_log, "provision_venv": op_provision_venv, "cache_assemble": op_cache_assemble}

def main():
    stdin, stdout, req = sys.stdin.buffer, sys.stdout.buffer, {}
    emit = lambda doc: (stdout.write(json.dumps(doc, sort_keys=True).encode() + b"\n"), stdout.flush())
    try:
        req = json.loads(stdin.readline())
        op = req.get("op") if isinstance(req, dict) else None
        if op == "get":
            op_get(req, stdout)
            return 0
        answer = op_put(req, stdin) if op == "put" else op_run(req, emit) if op == "run" else OPS[op](req) if op in OPS else None
        if answer is None:
            raise Refused("bad_request: op")
        emit({"ok": True, "version": VERSION, **answer})
    except Wait as wait:
        emit({"ok": False, "wait": str(wait)})
    except (Refused, ValueError, OSError, tarfile.TarError) as err:
        msg = str(err) if isinstance(err, Refused) else f"node_error: {err!r}"
        if req.get("op") == "get":
            sys.stderr.write(json.dumps({"refused": msg}))
            return 3
        emit({"ok": False, "refused": msg})
    return 0

if __name__ == "__main__":
    sys.exit(main())
