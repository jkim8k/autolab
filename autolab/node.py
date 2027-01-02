"""The node script: runs locally or over SSH (stdlib only, I14). Stdin JSON request -> stdout JSON lines.

MODULE_VERSION 1.8 (1.7: CI-01 PYTHONNOUSERSITE, full-lifetime flock; 1.8: scoped extra_env forwarding)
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
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

MODULE_VERSION = "1.9"
VERSION = 1
MAX_DEPTH = 8
KILL_AFTER = 10
GRACE = 30
PASS_ENV_NAME = re.compile(r"\A[A-Z][A-Z0-9_]{1,63}\Z")
_PASS_ENV_EXACT_DENY = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "TEMP", "TMP", "PWD", "OLDPWD",
    "IFS", "ENV", "BASH_ENV", "PROMPT_COMMAND", "CDPATH", "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "KUBECONFIG", "PGPASSWORD", "DOCKER_CONFIG",
    "GOOGLE_APPLICATION_CREDENTIALS", "AUTOLAB_CONFIG", "AUTOLAB_SEED", "AUTOLAB_RUN",
    "AUTOLAB_OUTPUT", "AUTOLAB_HOME", "AUTOLAB_ARTIFACTS", "AUTOLAB_POOL",
})
_PASS_ENV_PREFIX_DENY = (
    "LD_", "DYLD_", "PYTHON", "GIT_", "SSH_", "DOCKER_", "AWS_", "GITHUB_", "GH_",
    "AZURE_", "GCP_", "CLAUDE", "ANTHROPIC", "AUTOLAB_BRIDGE_",
)
_PASS_ENV_SUBSTR_DENY = ("SECRET", "PASSWORD", "PASSWD", "PRIVATE_KEY", "CREDENTIAL", "_TOKEN", "CLAUDE", "ANTHROPIC")
SECRET = re.compile(
    r"(^\.env$|^id_[a-z0-9]+|\.pem$|\.key$|\.p12$|\.pfx$|credential|secret|"
    r"(^|[._-])token($|[._-])|password|^known_hosts$|^authorized_keys$|^\.netrc$|^\.pgpass$|kubeconfig)",
    re.I,
)
NAME = SAFE_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
BRIDGE_NAME = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,31}\Z")
SHA = re.compile(r"\A[0-9a-f]{64}\Z")
UNIT = re.compile(r"\A[A-Za-z0-9_.@*-]{1,128}\Z")
IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
PATH_ENV = "/usr/local/bin:/usr/bin:/bin"


class Refused(Exception):
    """Raised when a node request violates policy or cannot be fulfilled."""


class Wait(Exception):
    """Raised when a node device is temporarily busy or not quiet."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _cache_digest(files):
    payload = json.dumps(
        {path: info["sha256"] for path, info in files.items()},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _has_symlink(target, rel_path):
    depth = len(rel_path.split("/"))
    return any(parent.is_symlink() for parent in [target, *target.parents][:depth])


def _pip_env(home=None):
    env = {
        "PATH": PATH_ENV,
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    }
    if home is not None:
        env["HOME"] = str(home)
    return env


def write(path, doc):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True))
    os.replace(tmp, path)


def read(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text())
    except FileNotFoundError:
        return None
    except ValueError as err:
        raise Refused(f"corrupt_json: {p.name}: {err}") from None


def _validated_pass_env(names):
    if not names:
        return []
    if not isinstance(names, list):
        raise Refused("bad_request: pass_env")
    clean = []
    for name in names:
        if (
            not isinstance(name, str)
            or not PASS_ENV_NAME.fullmatch(name)
            or name in _PASS_ENV_EXACT_DENY
            or name.startswith(_PASS_ENV_PREFIX_DENY)
            or any(tok in name for tok in _PASS_ENV_SUBSTR_DENY)
        ):
            raise Refused(f"forbidden_pass_env: {name!r}")
        if name not in clean:
            clean.append(name)
    return sorted(clean)


def _validated_extra_env(raw, allowed_names):
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise Refused("bad_request: extra_env")
    allowed = set(allowed_names)
    clean = {}
    for name, val in raw.items():
        if not isinstance(name, str) or name not in allowed:
            raise Refused(f"forbidden_extra_env: {name!r}")
        if not isinstance(val, str) or "\x00" in val:
            raise Refused(f"bad_request: extra_env value for {name!r}")
        clean[name] = val
    return clean


def check_name(path):
    parts = path.split("/") if isinstance(path, str) else []
    if any(SECRET.search(part) for part in parts):
        raise Refused(f"secret_like_file: {path}")
    if not parts or len(parts) > MAX_DEPTH or not all(NAME.match(part) for part in parts):
        raise Refused(f"unsafe_name: {path}")


def root_of(req):
    return Path(os.path.expanduser(req.get("root") or "~/autolab-node"))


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
            bad_existing = (
                final.is_symlink()
                or not final.is_file()
                or final.stat().st_size != size
                or sha256_file(final) != sha
            )
            if bad_existing:
                os.replace(tmp, final)
    finally:
        tmp.unlink(missing_ok=True)


def copy_checked(src, dst, sha, size):
    if src.is_symlink() or not src.is_file() or src.stat().st_size != size:
        raise Refused(f"input_missing: {sha}")
    shutil.copyfile(src, dst)
    if sha256_file(dst) != sha:
        dst.unlink()
        raise Refused(f"input_mismatch: {sha}")
    os.chmod(dst, 0o444)


def host(req):
    uname = platform.uname()
    machine_id = None
    mem_mib = None
    mid_path = Path("/etc/machine-id")
    if mid_path.is_file():
        try:
            machine_id = mid_path.read_text().strip() or None
        except FileNotFoundError:
            machine_id = None
    mem_path = Path("/proc/meminfo")
    if mem_path.is_file():
        try:
            mem_lines = mem_path.read_text().splitlines()
            mem_line = next((line for line in mem_lines if line.startswith("MemTotal:")), "")
            if mem_line:
                mem_mib = int(mem_line.split()[1]) // 1024
        except (FileNotFoundError, ValueError):
            mem_mib = None
    out = {
        "nodename": uname.node,
        "machine": uname.machine,
        "machine_id": machine_id,
        "python": platform.python_version(),
        "memory_mib": mem_mib,
    }
    if req.get("assume_machine"):
        out.update(machine=req["assume_machine"], machine_assumed=uname.machine)
    return out


def user_bus():
    env = {"PATH": PATH_ENV}
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if Path(runtime_dir).is_dir():
        env["XDG_RUNTIME_DIR"] = runtime_dir
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        env["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    return env


def tool(argv, timeout=60, fail="tool_failed", env=None):
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env or {"PATH": PATH_ENV},
        )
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
    query = smi(
        req,
        "--query-gpu=index,uuid,name,driver_version,memory.total",
        "--format=csv,noheader,nounits",
    )
    found = []
    for line in query.splitlines():
        parts = [item.strip() for item in line.split(",")]
        if len(parts) == 5:
            found.append(
                {
                    "index": parts[0],
                    "uuid": parts[1],
                    "name": parts[2],
                    "driver": parts[3],
                    "memory_mib": parts[4],
                    "accelerator": "nvidia",
                }
            )
    cuda = re.search(r"CUDA Version:\s*([0-9]+(?:\.[0-9]+)*)", smi(req))
    return found, cuda.group(1) if cuda else None


def busy_gpus(req):
    query = smi(req, "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader")
    return sorted({line.split(",")[0].strip() for line in query.splitlines() if line.strip()})


def image_info(req, ref):
    seen = docker(req, "image", "inspect", "--format", "{{json .}}", ref)
    if seen.returncode != 0:
        return None
    rec = json.loads(seen.stdout)
    rec = rec[0] if isinstance(rec, list) else rec
    return {
        "image_id": rec.get("Id"),
        "repo_digests": sorted(rec.get("RepoDigests") or []),
        "architecture": rec.get("Architecture"),
    }


def cache_root(req):
    val = req.get("cache_root")
    if not isinstance(val, str) or not val.startswith("/") or "\x00" in val:
        raise Refused("no_cache_root")
    return Path(val)


def op_probe(req):
    accs = req.get("accelerators") or ["cpu"]
    devices, cuda = gpus(req) if "nvidia" in accs else ([], None)
    if "cpu" in accs:
        devices.append(
            {
                "uuid": "cpu0",
                "name": f"cpu x{os.cpu_count()}",
                "accelerator": "cpu",
                "memory_mib": None,
            }
        )
    ans = {"host": host(req), "devices": devices, "cuda": cuda, "venvs": [], "caches": [], "images": {}}
    if req.get("cache_root"):
        cache = cache_root(req)
        ans["venvs"] = [
            doc
            for doc in map(read, sorted((cache / "venvs").glob("*/autolab-venv.json")))
            if doc and (cache / "venvs" / str(doc.get("lock_sha256"))).is_dir()
        ]
        caches = []
        for marker in sorted((cache / "caches").glob("*/autolab-cache.json")):
            doc = read(marker) or {}
            expected_dir = f"{doc.get('name')}@{str(doc.get('digest', '')).split(':')[-1]}"
            if marker.parent.name == expected_dir:
                caches.append({"name": doc["name"], "digest": doc["digest"]})
        ans["caches"] = caches
    if req.get("docker"):
        ans["images"] = {ref: image_info(req, ref) for ref in req.get("images") or []}
    return ans


def op_have(req):
    present = []
    for sha, size in req.get("items") or []:
        target = store_path(req, sha)
        if not target.is_symlink() and target.is_file() and target.stat().st_size == size:
            present.append(sha)
    return {"present": present}


def op_put(req, stream):
    tmpdir = root_of(req) / "store" / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    stored = []
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            if not member.isfile() or not SHA.match(member.name):
                raise Refused(f"bad_request: put member {member.name}")
            tmp = tmpdir / f"{member.name}.{os.getpid()}"
            try:
                with archive.extractfile(member) as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                publish(req, tmp, member.name, member.size)
            finally:
                tmp.unlink(missing_ok=True)
            stored.append(member.name)
    return {"stored": stored}


def op_prepare(req):
    run = run_dir(req)
    files = req.get("files")
    entry = req.get("entry")
    if not isinstance(files, dict) or entry not in files:
        raise Refused("bad_request: files or entry")
    for name in files:
        check_name(name)
    parents = {"/".join(name.split("/")[:i]) for name in files for i in range(1, name.count("/") + 1)}
    if parents & set(files):
        raise Refused("unsafe_name: a file is also a folder")
    inputs = sum(item["size"] for name, item in files.items() if name.startswith("inputs/"))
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
    if not isinstance(patterns, list) or not all(isinstance(pat, str) and UNIT.match(pat) for pat in patterns):
        raise Refused("bad_request: units")
    argv = [
        req.get("systemctl") or "systemctl",
        "--user",
        "list-units",
        "--state=active",
        "--plain",
        "--no-legend",
        "--",
        *patterns,
    ]
    done = tool(argv, 30, "quiet_check_failed", user_bus())
    if done.returncode != 0:
        raise Refused(f"quiet_check_failed: systemctl exit {done.returncode}")
    return sorted(line.split()[0] for line in done.stdout.splitlines() if line.strip())


def op_quiet(req):
    return {"active": quiet_units(req, req.get("units"))}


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
    return sorted(line.strip() for line in seen.stdout.splitlines() if line.strip())


def environment(req, job_dir):
    env = {"host": host(req)}
    python = req.get("python") or sys.executable
    if req.get("gpu_uuid"):
        found, env["cuda"] = gpus(req)
        dev = next((gpu for gpu in found if gpu["uuid"] == req["gpu_uuid"]), None)
        if dev is None:
            raise Refused("gpu_not_present")
        env["driver"] = dev["driver"]
    if req.get("venv"):
        if not isinstance(req["venv"], str) or not SHA.match(req["venv"]):
            raise Refused("bad_request: venv")
        doc = read(cache_root(req) / "venvs" / req["venv"] / "autolab-venv.json") or {}
        ver_mismatch = req.get("python_version") and doc.get("python_version") != req["python_version"]
        if doc.get("lock_sha256") != req["venv"] or not Path(str(doc.get("python"))).is_file() or ver_mismatch:
            raise Refused("pin_mismatch: the venv differs from its pin")
        if doc.get("adopted") and _freeze_python(doc["python"])[1] != doc.get("freeze_digest"):
            raise Refused("pin_mismatch: adopted venv changed")
        python = doc["python"]
        env["venv"] = doc

    caches = {}
    for name, digest in sorted((req.get("caches") or {}).items()):
        if not isinstance(name, str) or not NAME.match(name) or not IMAGE_ID.match(str(digest)):
            raise Refused(f"bad_request: cache {name!r}")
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
        expected_digest = req["image"].split("@")[1]
        repo_digests = [d.split("@")[-1] for d in (image["repo_digests"] if image else [])]
        bad_image = (
            image is None
            or image["image_id"] != req.get("image_id")
            or not IMAGE_ID.match(str(image["image_id"]))
            or expected_digest not in repo_digests
        )
        if bad_image:
            raise Refused("pin_mismatch: the image is absent or its Id or digest differs (images are never pulled)")
        env["image_id"] = image["image_id"]
        env["isolation"] = "container"
        env["isolation_unverified"] = False
    else:
        env["isolation"] = "unverified_host"
        env["isolation_unverified"] = True

    bridges = {}
    for name, sock in sorted((req.get("bridges") or {}).items()):
        bad_bridge = (
            not isinstance(name, str)
            or not BRIDGE_NAME.match(name)
            or not isinstance(sock, str)
            or not sock.startswith("/")
        )
        if bad_bridge:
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

    pass_env_names = _validated_pass_env(req.get("pass_env"))
    extra_env = _validated_extra_env(req.get("extra_env"), pass_env_names)
    if pass_env_names:
        env["passed_env"] = [name for name in pass_env_names if name in extra_env or name in os.environ]

    declared = read(job_dir / "autolab-env.json") or {}
    bad_declared = (
        set(declared) - {"AUTOLAB_CONFIG", "AUTOLAB_SEED"}
        or not (job_dir / str(declared.get("AUTOLAB_CONFIG"))).is_file()
        or not re.fullmatch(r"[0-9]{1,18}", str(declared.get("AUTOLAB_SEED", "")))
    )
    if bad_declared:
        raise Refused("bad_job_env")
    return env, python, caches, bridges, declared


def command(req, run, python, caches, bridges, declared):
    sec = str(int(req["max_seconds"]))
    entry = req["entry"]
    gpu = req.get("gpu_uuid") or ""
    pass_env_names = _validated_pass_env(req.get("pass_env"))
    extra_env = _validated_extra_env(req.get("extra_env"), pass_env_names)
    if req.get("runtime") != "container":
        env = {
            "PATH": PATH_ENV,
            "HOME": str(run),
            "CUDA_VISIBLE_DEVICES": gpu,
            "AUTOLAB_RUN": req["run"],
            "AUTOLAB_OUTPUT": str(run / "out"),
            "AUTOLAB_CONFIG": str(run / "job" / declared["AUTOLAB_CONFIG"]),
            "AUTOLAB_SEED": str(declared["AUTOLAB_SEED"]),
        }
        for name, sock in sorted(bridges.items()):
            env["AUTOLAB_BRIDGE_" + name.upper().replace("-", "_")] = sock
        for name in pass_env_names:
            if name in extra_env:
                env[name] = extra_env[name]
            elif name in os.environ:
                env[name] = os.environ[name]
        return ["timeout", "-k", str(KILL_AFTER), sec, python, "-I", "-B", entry], env

    argv = [
        req["docker"],
        "run",
        "--pull=never",
        "--name",
        "autolab-" + req["run"],
        "--label",
        "autolab.run=" + req["run"],
        "--label",
        "autolab.device=" + req["device"],
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{run / 'job'}:/autolab/job:ro",
        "-v",
        f"{run / 'out'}:/autolab/out",
        "-w",
        "/autolab/job",
        "-e",
        "AUTOLAB_OUTPUT=/autolab/out",
        "-e",
        "AUTOLAB_RUN=" + req["run"],
        "-e",
        "AUTOLAB_CONFIG=/autolab/job/" + declared["AUTOLAB_CONFIG"],
        "-e",
        "AUTOLAB_SEED=" + str(declared["AUTOLAB_SEED"]),
    ]
    for name, path in sorted(caches.items()):
        argv += ["-v", f"{path}:/autolab/caches/{name}:ro"]
    for name, sock in sorted(bridges.items()):
        target = f"/autolab/bridges/{name}.sock"
        env_var = "AUTOLAB_BRIDGE_" + name.upper().replace("-", "_") + "=" + target
        argv += ["-v", f"{sock}:{target}", "-e", env_var]
    proc_env = {"PATH": PATH_ENV, "HOME": str(run)}
    for name in pass_env_names:
        if name in extra_env:
            argv += ["-e", name]
            proc_env[name] = extra_env[name]
        elif name in os.environ:
            argv += ["-e", name]
            proc_env[name] = os.environ[name]
    if req.get("gpu_access") == "cdi":
        argv += ["--device", "nvidia.com/gpu=" + gpu]
    elif req.get("gpu_access") == "gpus":
        argv += ["--gpus", "device=" + gpu]
    argv += ["--entrypoint", "timeout", req["image_id"], "-k", str(KILL_AFTER), sec, "python3", "-I", "-B", entry]
    return argv, proc_env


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
    remaining = [f"process group {pgid}"] if pgid and alive(pgid) else []
    remaining += [f"container {cid}" for cid in labelled(req, "autolab.run=" + req["run"])]
    holder = root_of(req) / "locks" / f"{req['device']}.json"
    if not remaining and (read(holder) or {}).get("run") == req["run"]:
        holder.unlink(missing_ok=True)
    return remaining


def outputs(req, out):
    found = {}
    total = 0
    limit = req["limits"]["max_output_bytes"]
    for cur, dirs, names in os.walk(out, followlinks=False):
        base = Path(cur)
        rel = base.relative_to(out)
        if len(rel.parts) >= MAX_DEPTH:
            return found, "unsafe_output: too deep"
        for name in sorted(dirs) + sorted(names):
            path = base / name
            key = (rel / name).as_posix()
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
    run = run_dir(req)
    sec = req.get("max_seconds")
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
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Wait(f"busy: device {req['device']} is held by another run")
            hpath = locks / f"{req['device']}.json"
            holder = read(hpath)
            left = labelled(req, "autolab.device=" + req["device"])
            if left or (holder and alive(holder.get("pgid"))):
                holder_run = holder.get("run") if holder else ""
                raise Refused(f"residual_present: {holder_run} {' '.join(left)}".strip())
            hpath.unlink(missing_ok=True)
            quiet = req.get("quiet") or {}
            if quiet.get("units"):
                active = quiet_units(req, quiet["units"])
                if active:
                    raise Wait("not_quiet: active units " + ", ".join(active))
            if quiet.get("gpu_processes") == "none" and req.get("gpu_uuid") and req["gpu_uuid"] in busy_gpus(req):
                raise Wait("not_quiet: the GPU has compute processes")
        except Wait:
            shutil.rmtree(run, ignore_errors=True)
            raise
        env_seen, python, caches, bridges, declared = environment(req, run / "job")
        argv, env = command(req, run, python, caches, bridges, declared)
        (run / "out").mkdir()
        write(hpath, {"run": req["run"], "pgid": None})
        emit({"started": True, "environment": env_seen})
        started = time.monotonic()
        with open(run / "job.log", "wb") as log:
            job_proc = subprocess.Popen(
                argv,
                cwd=str(run / "job"),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        write(hpath, {"run": req["run"], "pgid": job_proc.pid})
        write(run / "proc.json", {"pgid": job_proc.pid, "device": req["device"]})

        deadline_hit = False
        try:
            code = job_proc.wait(timeout=sec + GRACE)
        except subprocess.TimeoutExpired:
            deadline_hit = True
            if req.get("runtime") == "container":
                docker(req, "kill", "autolab-" + req["run"])
            try:
                os.killpg(job_proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            code = job_proc.wait()
        elapsed = time.monotonic() - started
        remaining = cleanup(req, run, job_proc.pid)
    finally:
        os.close(fd)
    found, problem = outputs(req, run / "out")
    if not problem:
        for path, item in found.items():
            dst = store_path(req, item["sha256"])
            if dst.is_symlink() or not dst.is_file():
                tmp = root_of(req) / "store" / "tmp" / f"{item['sha256']}.{os.getpid()}"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copyfile(run / "out" / path, tmp)
                    publish(req, tmp, item["sha256"], item["size"])
                finally:
                    tmp.unlink(missing_ok=True)
    result = {
        "exit_code": code,
        "timed_out": deadline_hit or (code in (124, 137) and elapsed >= sec - 1),
        "seconds": round(elapsed, 3),
        "ended_at": time.time(),
    }
    write(run / "exit.json", result)
    with open(run / "job.log", "rb") as log:
        log.seek(max(0, (run / "job.log").stat().st_size - 65536))
        tail = log.read().decode("utf-8", "replace")
    return {
        **result,
        "outputs": found,
        "outputs_problem": problem,
        "residual": remaining,
        "log_tail": tail,
    }


def op_get(req, out):
    run = run_dir(req)
    with tarfile.open(fileobj=out, mode="w|") as archive:
        for path in req.get("paths") or []:
            parts = path.split("/") if isinstance(path, str) else []
            target = run / "out" / path if parts else None
            bad = (
                not parts
                or len(parts) > MAX_DEPTH
                or not all(NAME.match(part) for part in parts)
                or _has_symlink(target, path)
                or not target.is_file()
            )
            if bad:
                raise Refused(f"unsafe_output: {path}")
            archive.add(str(target), arcname=path, recursive=False)


def op_clean(req):
    run = run_dir(req)
    pgid = (read(run / "proc.json") or {}).get("pgid")
    return {"remaining": cleanup(req, run, pgid)}


def op_log(req):
    run = run_dir(req)
    tail_bytes = req.get("tail_bytes", 16384)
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


def _lock_pins(text):
    pins = {}
    for raw in text.splitlines():
        line = raw.strip().rstrip("\\").strip()
        if not line or line.startswith("#") or line.startswith("--hash="):
            continue
        if "==" in line:
            name, rest = line.split("==", 1)
            norm = re.sub(r"[-_.]+", "-", name.strip().lower())
            pins[norm] = rest.split()[0].rstrip("\\").strip()
        else:
            pins[line.lower()] = ""
    return pins


def _freeze_python(python_path, timeout=300):
    done = tool([str(python_path), "-m", "pip", "freeze", "--all"], timeout, "provision_failed", _pip_env())
    if done.returncode != 0:
        tail = done.stderr.strip().splitlines()[-1:]
        raise Refused(f"provision_failed: pip freeze exit {done.returncode}: {tail}")
    lines = sorted(
        line.strip() for line in done.stdout.splitlines() if line.strip() and not line.strip().startswith("#")
    )
    return lines, hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _atomic_dir(parent, name, target, populate):
    tmp = parent / f".tmp-{name}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    parent.mkdir(parents=True, exist_ok=True)
    try:
        out = populate(tmp)
        try:
            os.rename(tmp, target)
        except OSError:
            if target.is_dir():
                return out
            raise
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _adopt_venv(cache, target, digest, version, lock, from_python, timeout):
    if not isinstance(from_python, str) or not from_python.startswith("/") or "\x00" in from_python:
        raise Refused("bad_request: from_python")
    py = Path(from_python).parent.resolve() / Path(from_python).name
    if not py.is_file() or not os.access(py, os.X_OK):
        raise Refused(f"python_unavailable: {from_python}")
    probe_cmd = [str(py), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"]
    ver_done = tool(probe_cmd, 30, "python_unavailable")
    if ver_done.returncode != 0:
        raise Refused(f"python_unavailable: {from_python} exit {ver_done.returncode}")
    actual = ver_done.stdout.strip()
    if version is not None and actual != str(version):
        raise Refused(f"pin_mismatch: python {actual} != {version}")
    frozen_lines, freeze_digest = _freeze_python(py, timeout=timeout)
    want = _lock_pins(lock.decode("utf-8", "replace"))
    have = _lock_pins("\n".join(frozen_lines))
    bad = [
        f"{pkg}=={ver} (have {have.get(pkg, 'missing')})" for pkg, ver in sorted(want.items()) if have.get(pkg) != ver
    ]
    extra = sorted(pkg for pkg in (set(have) - set(want)) if pkg not in ("pip", "setuptools", "wheel"))
    if bad or extra:
        raise Refused(f"pin_mismatch: packages differ from lock (mismatch={bad[:5]}, extra={extra[:5]})")
    doc = {
        "lock_sha256": digest,
        "python": str(py),
        "python_version": actual,
        "freeze_digest": freeze_digest,
        "adopted": True,
    }

    def _populate(tmp):
        tmp.mkdir(parents=True, exist_ok=True)
        write(tmp / "autolab-venv.json", doc)

    _atomic_dir(cache / "venvs", digest, target, _populate)
    saved = read(target / "autolab-venv.json") or doc
    return {"venv": saved, "repeated": saved != doc}


def op_provision_venv(req):
    cache = cache_root(req)
    lock = base64.b64decode(str(req.get("lock", "")).encode(), validate=True)
    digest = req.get("lock_sha256")
    version = req.get("python_version")
    if not isinstance(digest, str) or not SHA.match(digest) or hashlib.sha256(lock).hexdigest() != digest:
        raise Refused("bad_request: lock_sha256")
    for line in lock.decode("utf-8", "replace").splitlines():
        word = line.strip().rstrip("\\").strip()
        if word.startswith("-") and not word.startswith("--hash=sha256:"):
            raise Refused("bad_request: a lock names no pip options; the index comes from the pool")
    if version is not None and not re.fullmatch(r"3\.[0-9]+", str(version)):
        raise Refused("bad_request: python_version")
    target = cache / "venvs" / digest
    existing = read(target / "autolab-venv.json")
    if existing:
        if version is not None and existing.get("python_version") != str(version):
            raise Refused(
                f"venv_conflict: the venv of this lock is python {existing.get('python_version')}, not {version}"
            )
        if version is None and not existing.get("adopted"):
            wanted = ".".join(platform.python_version_tuple()[:2])
            if existing.get("python_version") != wanted:
                raise Refused(
                    f"venv_conflict: the venv of this lock is python {existing.get('python_version')}, not {wanted}"
                )
        return {"venv": existing, "repeated": True}
    if req.get("from_python") is not None:
        return _adopt_venv(cache, target, digest, version, lock, req["from_python"], req.get("pip_timeout", 300))
    interpreter = shutil.which(f"python{version}") if version else sys.executable
    if not interpreter:
        raise Refused(f"python_unavailable: python{version}")
    index = req.get("pip_index")
    if index is not None:
        valid_https = re.fullmatch(r"https://[^@\s/]+(/[^@\s]*)?", str(index))
        valid_path = re.fullmatch(r"/[^@\s\x00]*", str(index))
        if not (valid_https or valid_path):
            raise Refused("bad_request: pip_index")
    listed = cache / "venvs" / f".lock-{digest}.{os.getpid()}"

    def _build(tmp):
        env = _pip_env(tmp)
        listed.write_bytes(lock)
        install = [
            str(tmp / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "-r",
            str(listed),
        ]
        if index:
            if index.startswith("https://"):
                install += ["--index-url", index]
            else:
                install += ["--no-index", "--find-links", index]
        for step in ([interpreter, "-m", "venv", str(tmp)], install):
            done = subprocess.run(step, capture_output=True, text=True, timeout=req.get("pip_timeout", 1800), env=env)
            if done.returncode != 0:
                tail = done.stderr.strip().splitlines()[-1:]
                raise Refused(f"provision_failed: {Path(step[0]).name} exit {done.returncode}: {tail}")
        _, freeze_digest = _freeze_python(tmp / "bin" / "python", timeout=300)
        py_ver = str(version) if version else ".".join(platform.python_version_tuple()[:2])
        doc = {
            "lock_sha256": digest,
            "python": str(target / "bin" / "python"),
            "python_version": py_ver,
            "freeze_digest": freeze_digest,
        }
        write(tmp / "autolab-venv.json", doc)
        return doc

    try:
        built = _atomic_dir(cache / "venvs", digest, target, _build)
        saved = read(target / "autolab-venv.json") or built
        return {"venv": saved, "repeated": False}
    except subprocess.TimeoutExpired:
        raise Refused("provision_failed: timeout")
    finally:
        listed.unlink(missing_ok=True)


def op_cache_assemble(req):
    cache = cache_root(req)
    name = req.get("name")
    digest = req.get("digest")
    files = req.get("files")
    bad = (
        not isinstance(name, str)
        or not NAME.match(name)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(digest))
        or not isinstance(files, dict)
        or not files
    )
    if bad:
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


OPS = {
    "probe": op_probe,
    "have": op_have,
    "prepare": op_prepare,
    "quiet": op_quiet,
    "clean": op_clean,
    "log": op_log,
    "provision_venv": op_provision_venv,
    "cache_assemble": op_cache_assemble,
}


def main():
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    req = {}

    def emit(doc):
        stdout.write(json.dumps(doc, sort_keys=True).encode() + b"\n")
        stdout.flush()

    try:
        req = json.loads(stdin.readline())
        op = req.get("op") if isinstance(req, dict) else None
        if op == "get":
            op_get(req, stdout)
            return 0
        if op == "put":
            answer = op_put(req, stdin)
        elif op == "run":
            answer = op_run(req, emit)
        elif op in OPS:
            answer = OPS[op](req)
        else:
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
