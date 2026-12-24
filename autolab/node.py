"""The node script: the only code that runs on a node, local or over SSH. Standard library only (I14).

The controller runs ``python3 -I -B -c SOURCE``; stdin is one JSON request line (then, for put, a tar stream);
stdout is JSON lines, the last one the answer (get: a tar stream instead). Writes only under <root>:
store/sha256/<sha> (read-only, never overwritten), runs/<run>/{job,out,...}, locks/<device>.{lock,json}.

run: device flock (busy -> wait) -> residual check (holder record, labelled containers) -> quiet (units, GPU
compute processes; the one quiet check) -> environment observed and compared with the pins now (venv record,
cache records and paths, image Id) -> a "started" line -> launch -> wait -> cleanup -> output checks.
A host job inherits the lock fd (lock lifetime = job lifetime). A container job ends itself (--entrypoint timeout);
its occupation is guarded by the autolab.device label, since the flock ends with the docker client (r1).

MODULE_VERSION 1.3 (1.1: probe devices carry the nvidia-smi index; 1.2: read-only op_log for live job.log tail;
1.3: adopt existing venv via from_python with launch-time freeze_digest verification)
  IN : stdin JSON request line {op, root, ...} (+ tar stream for put)
  OUT: stdout JSON lines, last {ok, ...} | {ok: false, wait} | {ok: false, refused}; get: tar stream
  ops: probe, have, put, prepare, run (started line, then {exit_code, timed_out, outputs, residual}), get, clean,
       log, quiet, provision_venv, cache_assemble
"""

import base64
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

MODULE_VERSION = "1.3"

VERSION = 1
MAX_DEPTH = 8
KILL_AFTER = 10                              # timeout -k: seconds between TERM and KILL
GRACE = 30                                   # the node's own deadline is max_seconds + GRACE
# "token" as a word (b1: not inside tokenizer.json); other words match anywhere in a name.
SECRET = re.compile(r"(^\.env$|^id_[a-z0-9]+|\.pem$|\.key$|\.p12$|\.pfx$|credential|secret|(^|[._-])token($|[._-])|"
                    r"password|^known_hosts$|^authorized_keys$|^\.netrc$|^\.pgpass$|kubeconfig)", re.I)
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
UNIT = re.compile(r"^[A-Za-z0-9_.@*-]{1,128}$")
IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
PATH_ENV = "/usr/local/bin:/usr/bin:/bin"


class Refused(Exception):
    pass


class Wait(Exception):
    pass


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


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


def root_of(request):
    return Path(os.path.expanduser(request.get("root") or "~/autolab-node"))


def run_dir(request):
    if not isinstance(request.get("run"), str) or not SAFE_ID.match(request["run"]):
        raise Refused("bad_request: run")
    return root_of(request) / "runs" / request["run"]


def store_path(request, sha):
    if not isinstance(sha, str) or not SHA.match(sha):
        raise Refused("bad_request: sha256")
    return root_of(request) / "store" / "sha256" / sha


def publish(request, tmp, sha, size):
    """tmp -> read-only file at its address (an existing address is kept)."""
    try:
        if tmp.stat().st_size != size or sha256_file(tmp) != sha:
            raise Refused(f"store_mismatch: {sha}")
        os.chmod(tmp, 0o444)
        final = store_path(request, sha)
        final.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(tmp, final)
        except FileExistsError:
            pass
    finally:
        tmp.unlink(missing_ok=True)


def copy_checked(source, target, sha, size):
    if not source.is_file() or source.stat().st_size != size:
        raise Refused(f"input_missing: {sha}")
    shutil.copyfile(source, target)
    if sha256_file(target) != sha:
        target.unlink()
        raise Refused(f"input_mismatch: {sha}")
    os.chmod(target, 0o444)


def host(request):
    uname = platform.uname()
    try:
        machine_id = Path("/etc/machine-id").read_text().strip() or None
    except OSError:
        machine_id = None
    memory = None
    try:
        memory = int(next(l for l in Path("/proc/meminfo").read_text().splitlines()
                          if l.startswith("MemTotal:")).split()[1]) // 1024
    except (OSError, StopIteration, ValueError):
        pass
    out = {"nodename": uname.node, "machine": uname.machine, "machine_id": machine_id,
           "python": platform.python_version(), "memory_mib": memory}
    if request.get("assume_machine"):            # test doubles only (the pool marks such a node test-double)
        out.update(machine=request["assume_machine"], machine_assumed=uname.machine)
    return out


def user_bus():
    """The minimal environment `systemctl --user` needs to reach the user's bus (S4: PATH alone gives exit 1)."""
    env = {"PATH": PATH_ENV}
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if Path(runtime).is_dir():
        env["XDG_RUNTIME_DIR"] = runtime
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        env["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    return env


def tool(argv, timeout=60, fail="tool_failed", env=None):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env or {"PATH": PATH_ENV})
    except (OSError, subprocess.SubprocessError) as error:
        raise Refused(f"{fail}: {Path(argv[0]).name}: {error!r}")
    return done


def smi(request, *args):
    done = tool([request.get("nvidia_smi") or "nvidia-smi", *args], 30, "nvidia_smi_unavailable")
    if done.returncode != 0:
        raise Refused(f"nvidia_smi_failed: exit {done.returncode}")
    return done.stdout


def docker(request, *words, timeout=60):
    return tool([request["docker"], *words], timeout, "runtime_unavailable")


def gpus(request):
    found = []
    for line in smi(request, "--query-gpu=index,uuid,name,driver_version,memory.total",
                    "--format=csv,noheader,nounits").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 5:
            found.append({"index": parts[0], "uuid": parts[1], "name": parts[2], "driver": parts[3],
                          "memory_mib": parts[4], "accelerator": "nvidia"})
    cuda = re.search(r"CUDA Version:\s*([0-9.]+)", smi(request))
    return found, cuda.group(1) if cuda else None


def busy_gpus(request):
    return sorted({l.split(",")[0].strip() for l in smi(request, "--query-compute-apps=gpu_uuid,pid",
                                                        "--format=csv,noheader").splitlines() if l.strip()})


def image_info(request, ref):
    seen = docker(request, "image", "inspect", "--format", "{{json .}}", ref)
    if seen.returncode != 0:
        return None
    record = json.loads(seen.stdout)
    record = record[0] if isinstance(record, list) else record
    return {"image_id": record.get("Id"), "repo_digests": sorted(record.get("RepoDigests") or []),
            "architecture": record.get("Architecture")}


def cache_root(request):
    value = request.get("cache_root")
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        raise Refused("no_cache_root")
    return Path(value)


def op_probe(request):
    accelerators = request.get("accelerators") or ["cpu"]
    devices, cuda = [], None
    if "nvidia" in accelerators:
        devices, cuda = gpus(request)
    if "cpu" in accelerators:
        devices.append({"uuid": "cpu0", "name": f"cpu x{os.cpu_count()}", "accelerator": "cpu", "memory_mib": None})
    answer = {"host": host(request), "devices": devices, "cuda": cuda, "venvs": [], "caches": [], "images": {}}
    if request.get("cache_root"):
        cache = cache_root(request)
        answer["venvs"] = [d for d in map(read, sorted((cache / "venvs").glob("*/autolab-venv.json")))
                           if d and (cache / "venvs" / str(d.get("lock_sha256"))).is_dir()]
        for record in sorted((cache / "caches").glob("*/autolab-cache.json")):
            doc = read(record) or {}
            if record.parent.name == f"{doc.get('name')}@{str(doc.get('digest', '')).split(':')[-1]}":
                answer["caches"].append({"name": doc["name"], "digest": doc["digest"]})
    if request.get("docker"):
        answer["images"] = {ref: image_info(request, ref) for ref in request.get("images") or []}
    return answer


def op_have(request):
    return {"present": [sha for sha, size in request.get("items") or []
                        if store_path(request, sha).is_file() and store_path(request, sha).stat().st_size == size]}


def op_put(request, stream):
    """Tar members named by sha256; each is hashed, made read-only and linked at its address."""
    tmpdir = root_of(request) / "store" / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    stored = []
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            if not member.isfile() or not SHA.match(member.name):
                raise Refused(f"bad_request: put member {member.name}")
            tmp = tmpdir / f"{member.name}.{os.getpid()}"
            try:
                with archive.extractfile(member) as source, open(tmp, "wb") as target:
                    shutil.copyfileobj(source, target, 1 << 20)
                publish(request, tmp, member.name, member.size)
            finally:
                tmp.unlink(missing_ok=True)       # an interrupted put leaves nothing behind (CE2)
            stored.append(member.name)
    return {"stored": stored}


def op_prepare(request):
    run, files, entry = run_dir(request), request.get("files"), request.get("entry")
    if not isinstance(files, dict) or entry not in files:
        raise Refused("bad_request: files or entry")
    for name in files:
        check_name(name)
    prefixes = {"/".join(n.split("/")[:i]) for n in files for i in range(1, n.count("/") + 1)}
    if prefixes & set(files):
        raise Refused("unsafe_name: a file is also a folder")
    inputs = sum(i["size"] for n, i in files.items() if n.startswith("inputs/"))
    if inputs > request["limits"]["max_input_bytes"]:
        raise Refused(f"inputs_too_large: {inputs} bytes over {request['limits']['max_input_bytes']}")
    if run.exists():
        raise Refused("run_exists")
    job = run / "job"
    for name, item in sorted(files.items()):
        target = job / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_checked(store_path(request, item["sha256"]), target, item["sha256"], item["size"])
    return {"prepared": len(files)}


def quiet_units(request, patterns):
    if not isinstance(patterns, list) or not all(isinstance(p, str) and UNIT.match(p) for p in patterns):
        raise Refused("bad_request: units")
    done = tool([request.get("systemctl") or "systemctl", "--user", "list-units", "--state=active", "--plain", "--no-legend", "--", *patterns],
                30, "quiet_check_failed", user_bus())
    if done.returncode != 0:
        raise Refused(f"quiet_check_failed: systemctl exit {done.returncode}")
    return sorted(line.split()[0] for line in done.stdout.splitlines() if line.strip())


def op_quiet(request):
    return {"active": quiet_units(request, request.get("units"))}


def alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError):
        return False


def labelled(request, label):
    if not request.get("docker"):
        return []
    seen = docker(request, "ps", "-a", "-q", "--filter", f"label={label}")
    if seen.returncode != 0:
        raise Refused(f"runtime_unavailable: docker ps exit {seen.returncode}")
    return sorted(l.strip() for l in seen.stdout.splitlines() if l.strip())


def environment(request, job):
    """What the job will run with, observed now and compared with the pins (pin_mismatch on any difference)."""
    env = {"host": host(request)}
    if request.get("gpu_uuid"):
        found, env["cuda"] = gpus(request)
        device = next((g for g in found if g["uuid"] == request["gpu_uuid"]), None)
        if device is None:
            raise Refused("gpu_not_present")
        env["driver"] = device["driver"]
    python = request.get("python") or sys.executable
    if request.get("venv"):
        doc = read(cache_root(request) / "venvs" / request["venv"] / "autolab-venv.json") or {}
        if doc.get("lock_sha256") != request["venv"] or not Path(str(doc.get("python"))).is_file() or (
                request.get("python_version") and doc.get("python_version") != request["python_version"]):
            raise Refused("pin_mismatch: the venv differs from its pin")
        if doc.get("adopted"):
            _, now_digest = _freeze_python(doc["python"])
            if now_digest != doc.get("freeze_digest"):
                raise Refused("pin_mismatch: adopted venv changed")
        python, env["venv"] = doc["python"], doc
    caches = {}
    for name, digest in sorted((request.get("caches") or {}).items()):
        folder = cache_root(request) / "caches" / f"{name}@{digest.split(':')[1]}"
        doc = None if folder.is_symlink() else read(folder / "autolab-cache.json")
        files = (doc or {}).get("files")
        if not doc or doc.get("digest") != digest or not isinstance(files, dict) or "sha256:" + hashlib.sha256(
                json.dumps({p: i["sha256"] for p, i in files.items()}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode()).hexdigest() != digest:
            raise Refused(f"pin_mismatch: cache {name} differs from its pin")
        for path, item in files.items():
            target = folder / path
            if any(p.is_symlink() for p in [target, *target.parents][:len(path.split("/"))]) or \
                    not target.is_file() or target.stat().st_size != item["size"]:
                raise Refused(f"pin_mismatch: cache {name} file {path} changed")
        caches[name] = str(folder)
    env["caches"] = {name: digest for name, digest in sorted((request.get("caches") or {}).items())}
    if request.get("runtime") == "container":
        if not request.get("docker"):
            raise Refused("runtime_mismatch: a container job needs the node's container runtime")
        image = image_info(request, request["image"])
        if image is None or image["image_id"] != request.get("image_id") or not IMAGE_ID.match(str(image["image_id"])) \
                or request["image"].split("@")[1] not in [d.split("@")[-1] for d in image["repo_digests"]]:
            raise Refused("pin_mismatch: the image is absent or its Id or digest differs (images are never pulled)")
        env["image_id"] = image["image_id"]
    declared = read(job / "autolab-env.json") or {}
    if set(declared) - {"AUTOLAB_CONFIG", "AUTOLAB_SEED"} or not (job / str(declared.get("AUTOLAB_CONFIG"))).is_file() \
            or not re.fullmatch(r"[0-9]{1,18}", str(declared.get("AUTOLAB_SEED", ""))):
        raise Refused("bad_job_env")
    return env, python, caches, declared


def command(request, run, python, caches, declared):
    seconds, entry = str(int(request["max_seconds"])), request["entry"]
    gpu = request.get("gpu_uuid") or ""
    if request.get("runtime") != "container":
        env = {"PATH": PATH_ENV, "HOME": str(run), "CUDA_VISIBLE_DEVICES": gpu, "AUTOLAB_RUN": request["run"],
               "AUTOLAB_OUTPUT": str(run / "out"), "AUTOLAB_CONFIG": str(run / "job" / declared["AUTOLAB_CONFIG"]),
               "AUTOLAB_SEED": str(declared["AUTOLAB_SEED"])}
        return ["timeout", "-k", str(KILL_AFTER), seconds, python, "-I", "-B", entry], env
    argv = [request["docker"], "run", "--pull=never", "--name", "autolab-" + request["run"],
            "--label", "autolab.run=" + request["run"], "--label", "autolab.device=" + request["device"],
            "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{run / 'job'}:/autolab/job:ro",
            "-v", f"{run / 'out'}:/autolab/out", "-w", "/autolab/job", "-e", "AUTOLAB_OUTPUT=/autolab/out",
            "-e", "AUTOLAB_RUN=" + request["run"], "-e", "AUTOLAB_CONFIG=/autolab/job/" + declared["AUTOLAB_CONFIG"],
            "-e", "AUTOLAB_SEED=" + str(declared["AUTOLAB_SEED"])]
    for name, path in sorted(caches.items()):
        argv += ["-v", f"{path}:/autolab/caches/{name}:ro"]
    if request.get("gpu_access") == "cdi":
        argv += ["--device", "nvidia.com/gpu=" + gpu]
    elif request.get("gpu_access") == "gpus":
        argv += ["--gpus", "device=" + gpu]
    argv += ["--entrypoint", "timeout", request["image_id"], "-k", str(KILL_AFTER), seconds,
             "python3", "-I", "-B", entry]
    return argv, {"PATH": PATH_ENV, "HOME": str(run)}


def cleanup(request, run, pgid):
    """Kill what is left of the run (its process group, its containers); what still remains is residual."""
    if pgid:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for name in labelled(request, "autolab.run=" + request["run"]):
        docker(request, "rm", "-f", name)
    deadline = time.monotonic() + 5
    while pgid and alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)
    remaining = ([f"process group {pgid}"] if pgid and alive(pgid) else []) + \
        [f"container {c}" for c in labelled(request, "autolab.run=" + request["run"])]
    holder = root_of(request) / "locks" / f"{request['device']}.json"
    if not remaining and (read(holder) or {}).get("run") == request["run"]:
        holder.unlink(missing_ok=True)
    return remaining


def outputs(request, out):
    """{path: {sha256, size}} of every regular file under out, or a problem (unsafe entry, over the limit)."""
    found, total, limit = {}, 0, request["limits"]["max_output_bytes"]
    for current, dirs, names in os.walk(out, followlinks=False):
        base = Path(current)
        relative = base.relative_to(out)
        if len(relative.parts) >= MAX_DEPTH:
            return found, "unsafe_output: too deep"
        for name in sorted(dirs) + sorted(names):
            path, key = base / name, (relative / name).as_posix()
            if path.is_symlink() or not NAME.match(name) or (name in names and not path.is_file()):
                return found, f"unsafe_output: {key}"
            if name in names:
                total += path.stat().st_size
                if total > limit:
                    return found, f"outputs_too_large: more than {limit} bytes"
                found[key] = {"sha256": sha256_file(path), "size": path.stat().st_size}
    return found, None


def op_run(request, emit):
    run = run_dir(request)
    if not (run / "job").is_dir() or (run / "exit.json").exists():
        raise Refused("not_prepared")
    if not isinstance(request.get("device"), str) or not SAFE_ID.match(request["device"]):
        raise Refused("bad_request: device")
    seconds = request.get("max_seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= 7 * 86400:
        raise Refused("bad_request: max_seconds")
    locks = root_of(request) / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    fd = os.open(locks / f"{request['device']}.lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Wait(f"busy: device {request['device']} is held by another run")
        holder_path = locks / f"{request['device']}.json"
        holder = read(holder_path)
        left = labelled(request, "autolab.device=" + request["device"])
        if left or (holder and alive(holder.get("pgid"))):
            raise Refused(f"residual_present: {holder.get('run') if holder else ''} {' '.join(left)}".strip())
        holder_path.unlink(missing_ok=True)
        quiet = request.get("quiet") or {}
        if quiet.get("units"):
            active = quiet_units(request, quiet["units"])
            if active:
                raise Wait("not_quiet: active units " + ", ".join(active))
        if quiet.get("gpu_processes") == "none" and request.get("gpu_uuid") and \
                request["gpu_uuid"] in busy_gpus(request):
            raise Wait("not_quiet: the GPU has compute processes")
        env_seen, python, caches, declared = environment(request, run / "job")
        argv, env = command(request, run, python, caches, declared)
        (run / "out").mkdir()
        write(holder_path, {"run": request["run"], "pgid": None})
        emit({"started": True, "environment": env_seen})
        started = time.monotonic()
        with open(run / "job.log", "wb") as log:
            job = subprocess.Popen(argv, cwd=str(run / "job"), env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(fd,))
        write(holder_path, {"run": request["run"], "pgid": job.pid})
        write(run / "proc.json", {"pgid": job.pid, "device": request["device"]})
    finally:
        os.close(fd)                              # the job keeps its inherited copy of the lock
    deadline_hit = False
    try:
        code = job.wait(timeout=seconds + GRACE)
    except subprocess.TimeoutExpired:
        deadline_hit = True
        if request.get("runtime") == "container":
            docker(request, "kill", "autolab-" + request["run"])
        try:
            os.killpg(job.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        code = job.wait()
    elapsed = time.monotonic() - started
    timed_out = deadline_hit or (code in (124, 137) and elapsed >= seconds - 1)
    remaining = cleanup(request, run, job.pid)
    found, problem = outputs(request, run / "out")
    if not problem:
        for path, item in found.items():           # the node keeps a read-only copy for later inputs
            final = store_path(request, item["sha256"])
            if not final.is_file():
                final.parent.mkdir(parents=True, exist_ok=True)
                tmp = root_of(request) / "store" / "tmp" / f"{item['sha256']}.{os.getpid()}"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(run / "out" / path, tmp)
                publish(request, tmp, item["sha256"], item["size"])
    result = {"exit_code": code, "timed_out": timed_out, "seconds": round(elapsed, 3), "ended_at": time.time()}
    write(run / "exit.json", result)
    with open(run / "job.log", "rb") as log:
        log.seek(max(0, (run / "job.log").stat().st_size - 65536))
        tail = log.read().decode("utf-8", "replace")
    return {**result, "outputs": found, "outputs_problem": problem, "residual": remaining, "log_tail": tail}


def op_get(request, out):
    run = run_dir(request)
    with tarfile.open(fileobj=out, mode="w|") as archive:
        for path in request.get("paths") or []:
            parts = path.split("/") if isinstance(path, str) else []
            if not parts or len(parts) > MAX_DEPTH or not all(NAME.match(p) for p in parts):
                raise Refused(f"unsafe_output: {path}")
            target = run / "out" / path
            if any(p.is_symlink() for p in [target, *target.parents][:len(path.split("/"))]) or not target.is_file():
                raise Refused(f"unsafe_output: {path}")
            archive.add(str(target), arcname=path, recursive=False)


def op_clean(request):
    run = run_dir(request)
    return {"remaining": cleanup(request, run, (read(run / "proc.json") or {}).get("pgid"))}


def op_log(request):
    """Read-only tail of a run's job.log (live while running or after exit); tail_bytes <= 65536."""
    run = run_dir(request)
    tail_bytes = request.get("tail_bytes", 16384)
    if isinstance(tail_bytes, bool) or not isinstance(tail_bytes, int) or not 1 <= tail_bytes <= 65536:
        raise Refused("bad_request: tail_bytes")
    log_path = run / "job.log"
    if log_path.is_symlink() or not log_path.is_file():
        return {"log_tail": "", "size": 0, "truncated": False, "exists": False}
    size = log_path.stat().st_size
    offset = max(0, size - tail_bytes)
    with open(log_path, "rb") as log:
        if offset:
            log.seek(offset)
        data = log.read(tail_bytes)
    return {"log_tail": data.decode("utf-8", "replace"), "size": size, "truncated": offset > 0, "exists": True}


def _norm_pkg(name):
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _lock_pins(text):
    pins = {}
    for raw in text.splitlines():
        line = raw.strip().rstrip("\\").strip()
        if not line or line.startswith("#") or line.startswith("--hash="):
            continue
        if "==" in line:
            name, rest = line.split("==", 1)
            pins[_norm_pkg(name)] = rest.split()[0].rstrip("\\").strip()
        else:
            pins[line.lower()] = ""
    return pins


def _freeze_python(python_path, timeout=300):
    env = {"PATH": PATH_ENV, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1",
           "PIP_NO_INPUT": "1"}
    try:
        done = subprocess.run([str(python_path), "-m", "pip", "freeze", "--all"], capture_output=True,
                              text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as error:
        raise Refused(f"provision_failed: pip freeze: {error!r}")
    if done.returncode != 0:
        raise Refused(f"provision_failed: pip freeze exit {done.returncode}: {done.stderr.strip().splitlines()[-1:]}")
    lines = sorted(l.strip() for l in done.stdout.splitlines() if l.strip() and not l.strip().startswith("#"))
    return lines, hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def op_provision_venv(request):
    """A venv for a hash-pinned lock under <cache_root>/venvs/<lock sha256>: builds from an index, or adopts
    an existing verified venv via from_python (checked against lock pins and re-checked by freeze_digest at run)."""
    cache, lock = cache_root(request), base64.b64decode(str(request.get("lock", "")).encode(), validate=True)
    digest, version = request.get("lock_sha256"), request.get("python_version")
    if not isinstance(digest, str) or not SHA.match(digest) or hashlib.sha256(lock).hexdigest() != digest:
        raise Refused("bad_request: lock_sha256")
    for line in lock.decode("utf-8", "replace").splitlines():
        word = line.strip().rstrip("\\").strip()
        if word.startswith("-") and not word.startswith("--hash=sha256:"):
            raise Refused("bad_request: a lock names no pip options; the index comes from the pool")
    if version is not None and not re.match(r"^3\.[0-9]+$", str(version)):
        raise Refused("bad_request: python_version")
    target = cache / "venvs" / digest
    existing = read(target / "autolab-venv.json")
    if existing:
        wanted = str(version) if version else ".".join(platform.python_version_tuple()[:2])
        if existing.get("python_version") != wanted:
            raise Refused(f"venv_conflict: the venv of this lock is python {existing.get('python_version')}, "
                          f"not {wanted}")
        return {"venv": existing, "repeated": True}
    from_python = request.get("from_python")
    if from_python is not None:
        if not isinstance(from_python, str) or not from_python.startswith("/") or "\x00" in from_python:
            raise Refused("bad_request: from_python")
        # Preserve final symlink name so PEP 405 venv pyvenv.cfg discovery stays intact.
        py_path = Path(from_python).parent.resolve() / Path(from_python).name
        if not py_path.is_file() or not os.access(py_path, os.X_OK):
            raise Refused(f"python_unavailable: {from_python}")
        ver_done = tool([str(py_path), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
                        30, "python_unavailable")
        if ver_done.returncode != 0:
            raise Refused(f"python_unavailable: {from_python} exit {ver_done.returncode}")
        actual_ver = ver_done.stdout.strip()
        if version is not None and actual_ver != str(version):
            raise Refused(f"pin_mismatch: python {actual_ver} != {version}")
        frozen_lines, freeze_digest = _freeze_python(py_path, timeout=request.get("pip_timeout", 300))
        want = _lock_pins(lock.decode("utf-8", "replace"))
        have = _lock_pins("\n".join(frozen_lines))
        bad = [f"{p}=={v} (have {have.get(p, 'missing')})" for p, v in sorted(want.items()) if have.get(p) != v]
        extra = sorted(p for p in (set(have) - set(want)) if p not in ("pip", "setuptools", "wheel"))
        if bad or extra:
            raise Refused(f"pin_mismatch: packages differ from lock (mismatch={bad[:5]}, extra={extra[:5]})")
        doc = {"lock_sha256": digest, "python": str(py_path), "python_version": actual_ver,
               "freeze_digest": freeze_digest, "adopted": True}
        tmp = cache / "venvs" / f".tmp-{digest}-{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            write(tmp / "autolab-venv.json", doc)
            os.rename(tmp, target)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {"venv": doc, "repeated": False}
    interpreter = shutil.which(f"python{version}") if version else sys.executable
    if not interpreter:
        raise Refused(f"python_unavailable: python{version}")
    index = request.get("pip_index")
    if index is not None and not (re.match(r"^https://[^@\s/]+(/[^@\s]*)?$", str(index)) or
                                  re.match(r"^/[^@\s\x00]*$", str(index))):
        raise Refused("bad_request: pip_index")
    tmp, listed = cache / "venvs" / f".tmp-{digest}-{os.getpid()}", cache / "venvs" / f".lock-{digest}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    env = {"PATH": PATH_ENV, "HOME": str(tmp), "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1",
           "PIP_NO_INPUT": "1"}
    try:
        listed.write_bytes(lock)
        install = [str(tmp / "bin" / "python"), "-m", "pip", "install", "--require-hashes", "--no-deps",
                   "--only-binary=:all:", "-r", str(listed)]
        if index:
            install += ["--index-url", index] if index.startswith("https://") else ["--no-index", "--find-links", index]
        for step in ([interpreter, "-m", "venv", str(tmp)], install):
            done = subprocess.run(step, capture_output=True, text=True, timeout=request.get("pip_timeout", 1800), env=env)
            if done.returncode != 0:
                raise Refused(f"provision_failed: {Path(step[0]).name} exit {done.returncode}: "
                              f"{done.stderr.strip().splitlines()[-1:]}")
        frozen = subprocess.run([str(tmp / "bin" / "python"), "-m", "pip", "freeze", "--all"], capture_output=True,
                                text=True, timeout=300, env=env)
        if frozen.returncode != 0:
            raise Refused("provision_failed: pip freeze")
        doc = {"lock_sha256": digest, "python": str(target / "bin" / "python"),
               "python_version": str(version) if version else ".".join(platform.python_version_tuple()[:2]),
               "freeze_digest": hashlib.sha256("\n".join(sorted(frozen.stdout.split())).encode()).hexdigest()}
        write(tmp / "autolab-venv.json", doc)
        os.rename(tmp, target)
    except subprocess.TimeoutExpired:
        raise Refused("provision_failed: timeout")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        listed.unlink(missing_ok=True)
    return {"venv": doc, "repeated": False}


def op_cache_assemble(request):
    cache, name, digest, files = cache_root(request), request.get("name"), request.get("digest"), request.get("files")
    if not isinstance(name, str) or not NAME.match(name) or not re.match(r"^sha256:[0-9a-f]{64}$", str(digest)) \
            or not isinstance(files, dict) or not files:
        raise Refused("bad_request: cache")
    if hashlib.sha256(json.dumps({p: i["sha256"] for p, i in files.items()}, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode()).hexdigest() != digest.split(":")[1]:
        raise Refused("cache_mismatch: the files do not have the pinned digest")
    target = cache / "caches" / f"{name}@{digest.split(':')[1]}"
    if read(target / "autolab-cache.json"):
        return {"cache": {"name": name, "digest": digest}, "repeated": True}
    tmp = cache / "caches" / f".tmp-{name}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        for path, item in sorted(files.items()):
            check_name(path)
            (tmp / path).parent.mkdir(parents=True, exist_ok=True)
            copy_checked(store_path(request, item["sha256"]), tmp / path, item["sha256"], item["size"])
        write(tmp / "autolab-cache.json", {"name": name, "digest": digest, "files": files})
        os.chmod(tmp / "autolab-cache.json", 0o444)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(tmp, target)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return {"cache": {"name": name, "digest": digest}, "repeated": False}


OPS = {"probe": op_probe, "have": op_have, "prepare": op_prepare, "quiet": op_quiet, "clean": op_clean,
       "log": op_log, "provision_venv": op_provision_venv, "cache_assemble": op_cache_assemble}


def main():
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer

    def emit(doc):
        stdout.write(json.dumps(doc, sort_keys=True).encode() + b"\n")
        stdout.flush()
    request = {}
    try:
        request = json.loads(stdin.readline())
        op = request.get("op") if isinstance(request, dict) else None
        if op == "get":
            op_get(request, stdout)
            return 0
        if op == "put":
            answer = op_put(request, stdin)
        elif op == "run":
            answer = op_run(request, emit)
        elif op in OPS:
            answer = OPS[op](request)
        else:
            raise Refused("bad_request: op")
        emit({"ok": True, "version": VERSION, **answer})
    except Wait as wait:
        emit({"ok": False, "wait": str(wait)})
    except Refused as refusal:
        if request.get("op") == "get":
            sys.stderr.write(json.dumps({"refused": str(refusal)}))
            return 3
        emit({"ok": False, "refused": str(refusal)})
    except (ValueError, OSError, tarfile.TarError) as error:
        if request.get("op") == "get":
            sys.stderr.write(json.dumps({"refused": f"node_error: {error!r}"}))
            return 3
        emit({"ok": False, "refused": f"node_error: {error!r}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
