"""Operational helpers extracted from pipeline: detached runs, capture, backup and pool init.

MODULE_VERSION 1.5 (1.4: refuse_if_stopped; 1.5: extra_env & allow_exec_reuse propagation)
"""

import argparse
import hashlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import pool as placement
from . import spec
from .digest import digest_of
from .ledger import verify
from .node import MAX_DEPTH, NAME, SECRET
from .store import file_sha256

MODULE_VERSION = "1.6"
DEFAULT_HOME = Path.home() / ".local" / "share" / "autolab"

_SPAWN_DETACHED = """\
import json
import os
import sys

log_path = sys.argv[1]
argv = json.loads(sys.argv[2])
pid = os.fork()
if pid == 0:
    try:
        os.setsid()
        null_fd = os.open(os.devnull, os.O_RDONLY)
        out_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.dup2(null_fd, 0)
        os.dup2(out_fd, 1)
        os.dup2(out_fd, 2)
        for fd in (null_fd, out_fd):
            if fd > 2:
                os.close(fd)
        os.execv(argv[0], argv)
    finally:
        os._exit(127)
os.write(1, f"{pid}\\n".encode())
"""


class PipelineError(RuntimeError):
    """Structured pipeline failure carrying a machine-readable reason and detail map."""

    def __init__(self, reason, message=None, **detail):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {message}" if message else reason)


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if not Path("/proc").is_dir():
        return True
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        parts = stat_text.rsplit(")", 1)
        return len(parts) < 2 or parts[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


class _DetachedRun:
    def __init__(self, pid):
        self.pid = pid

    def is_alive(self):
        return _pid_alive(self.pid)

    def join(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while _pid_alive(self.pid) and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.05)


def _check_timeout(val, reason, label, *, allow_zero=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise PipelineError(reason, f"{label} must be a finite number, got {val!r}")
    if (val < 0) if allow_zero else (val <= 0):
        raise PipelineError(reason, f"{label} out of range: {val!r}")
    return float(val)


def _prevalidate_detached(lab, exp, plan_digest, granted_by, *, modules, options, require_modules, extra_env):
    if require_modules:
        if not isinstance(require_modules, dict):
            raise PipelineError("module_version_mismatch", "require_modules is {module: version}")
        versions = getattr(lab, "module_versions", None) or {}
        wrong = {
            mod: {"required": ver, "running": versions.get(mod)}
            for mod, ver in sorted(require_modules.items())
            if versions and versions.get(mod) != str(ver)
        }
        if wrong:
            raise PipelineError("module_version_mismatch", f"{sorted(wrong)} differ", modules=wrong)
    if extra_env is not None:
        if not isinstance(extra_env, dict):
            raise PipelineError("bad_extra_env", "extra_env must be a {name: value} mapping")
        for k, v in extra_env.items():
            if not isinstance(k, str):
                raise PipelineError("bad_extra_env", f"extra_env key must be string, got {k!r}")
            err = spec.check_pass_env_name(k)
            if err is not None:
                raise PipelineError("bad_extra_env", err)
            if not isinstance(v, str) or "\x00" in v:
                raise PipelineError("bad_extra_env", f"extra_env value for {k!r} must be a NUL-free string")
    if exp is None:
        exp_doc = None
    else:
        exp_doc = spec.load(exp, "exp") if isinstance(exp, (str, Path)) else spec.validate(exp, "exp")
    planned = spec.plan(lab.ledger, spec.compose(lab.ledger, exp_doc, modules, options))
    approver = (lab.need_pool().get("approval") or {}).get("default")
    if not granted_by or (approver and granted_by != approver):
        raise PipelineError("not_approved", f"grant must be by {approver or 'an approver'}")
    if plan_digest != planned["plan_digest"]:
        raise PipelineError(
            "plan_digest_mismatch",
            f"plan_digest {plan_digest!r} != {planned['plan_digest']}",
            expected=planned["plan_digest"],
        )
    return planned


def start_detached(
    lab,
    exp,
    plan_digest,
    granted_by,
    actor="cli",
    surface=None,
    ready_timeout=120,
    *,
    modules=None,
    options=None,
    target=None,
    require_modules=None,
    wait_interval=30,
    max_wait=3600,
    request_id=None,
    job_id=None,
    job_meta=None,
    retry_infra_errors=False,
    refuse_if_stopped=False,
    extra_env=None,
    allow_exec_reuse=True,
):
    ready_timeout = _check_timeout(ready_timeout, "bad_ready_timeout", "ready_timeout")
    wait_interval = _check_timeout(wait_interval, "bad_wait_interval", "wait_interval")
    max_wait = _check_timeout(max_wait, "bad_max_wait", "max_wait", allow_zero=True)
    eff_job_id = job_id
    exp_id_pre = None
    submitted_job = bool(request_id or job_meta)
    safe_meta = {k: v for k, v in (job_meta or {}).items() if k not in ("exp_id", "run_id")}
    if submitted_job:
        planned = _prevalidate_detached(
            lab, exp, plan_digest, granted_by,
            modules=modules, options=options, require_modules=require_modules, extra_env=extra_env,
        )
        exp_id_pre = spec.exp_id_of(planned)
        eff_job_id = eff_job_id or f"job-{uuid.uuid4().hex[:12]}"
        if request_id:
            existing, is_dup = lab.ledger.claim_request(
                request_id,
                actor,
                exp_id_pre,
                {"job_id": eff_job_id, "plan_digest": planned["plan_digest"], **safe_meta},
            )
            if is_dup:
                return {**existing, "started": False, "deduplicated": True}
        elif safe_meta or job_meta:
            lab.ledger.event(
                actor,
                "request_submitted",
                None,
                planned_exp_id=exp_id_pre,
                job_id=eff_job_id,
                plan_digest=planned["plan_digest"],
                **safe_meta,
            )

    def _fail_submitted(reason, message):
        if submitted_job and eff_job_id:
            lab.ledger.record_job_finished(
                eff_job_id,
                actor,
                exp_id_pre,
                {"request_id": request_id, "state": "failed", "error": reason, "message": str(message)[:500]},
            )
    logs = lab.home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    tag = f"{stamp}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    log_path = logs / f"run-{tag}.log"
    req_path = logs / f"req-{tag}.json"
    exp_val = str(Path(exp).resolve()) if isinstance(exp, (str, Path)) and str(exp) else exp
    payload = {
        "home": str(lab.home.resolve()),
        "artifacts": str(lab.store.root.resolve()),
        "pool": lab._pool_static,
        "pool_path": str(lab._pool_path.resolve()) if lab._pool_path else None,
        "pool_explicit": lab._pool_explicit,
        "exp": exp_val,
        "plan_digest": plan_digest,
        "granted_by": granted_by,
        "modules": modules,
        "options": options,
        "target": target,
        "require_modules": require_modules,
        "actor": actor,
        "surface": surface,
        "wait_interval": wait_interval,
        "max_wait": max_wait,
        "request_id": request_id,
        "job_id": eff_job_id,
        "retry_infra_errors": bool(retry_infra_errors),
        "refuse_if_stopped": bool(refuse_if_stopped),
        "extra_env": dict(extra_env) if extra_env else None,
        "allow_exec_reuse": bool(allow_exec_reuse),
        "request_claimed": bool(request_id),
    }
    req_fd = os.open(req_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(req_fd, "wb") as handle:
        handle.write(json.dumps(payload, default=str).encode("utf-8"))

    read_end, write_end = os.pipe()
    pkg_root = str(Path(__file__).resolve().parents[1])
    child_env = dict(os.environ)
    existing_pp = child_env.get("PYTHONPATH", "")
    if not existing_pp or existing_pp.split(os.pathsep)[0] != pkg_root:
        child_env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{existing_pp}" if existing_pp else pkg_root
    child_argv = [
        sys.executable,
        "-B",
        "-m",
        "autolab.pipeline",
        "--detached-request",
        str(req_path),
        "--ready-fd",
        str(write_end),
    ]
    spawner_argv = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        _SPAWN_DETACHED,
        str(log_path),
        json.dumps(child_argv),
    ]
    try:
        try:
            spawned = subprocess.run(
                spawner_argv,
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(write_end,),
                close_fds=True,
                timeout=30,
            )
        finally:
            os.close(write_end)
        if spawned.returncode != 0:
            req_path.unlink(missing_ok=True)
            tail = spawned.stderr.decode("utf-8", "replace")[-400:]
            _fail_submitted("detach_failed", f"spawner exit {spawned.returncode}: {tail}")
            raise PipelineError(
                "detach_failed",
                f"spawner exit {spawned.returncode}: {tail}",
                log=str(log_path),
            )
        pid = int(spawned.stdout.decode("utf-8").strip().splitlines()[-1])
        data = b""
        deadline = time.monotonic() + ready_timeout
        sel = selectors.DefaultSelector()
        try:
            sel.register(read_end, selectors.EVENT_READ)
            while b"\n" not in data and time.monotonic() < deadline:
                remaining = max(deadline - time.monotonic(), 0)
                if sel.select(timeout=remaining):
                    chunk = os.read(read_end, 65536)
                    if not chunk:
                        break
                    data += chunk
        finally:
            sel.close()
    except PipelineError:
        raise
    except Exception as exc:
        req_path.unlink(missing_ok=True)
        _fail_submitted(type(exc).__name__, str(exc))
        raise
    finally:
        os.close(read_end)

    if b"\n" not in data:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        req_path.unlink(missing_ok=True)
        _fail_submitted("detach_failed", f"no ready line within {ready_timeout} s")
        raise PipelineError(
            "detach_failed",
            f"no ready line within {ready_timeout} s",
            log=str(log_path),
        )

    answer = json.loads(data.split(b"\n", 1)[0])
    if not answer.pop("ok"):
        req_path.unlink(missing_ok=True)
        err = answer.pop("error", "detach_failed")
        msg = answer.pop("message", "")
        prefix = f"{err}: "
        cleaned = msg[len(prefix) :] if isinstance(msg, str) and msg.startswith(prefix) else msg
        _fail_submitted(err, cleaned or err)
        raise PipelineError(err, cleaned or err, **{**answer, "log": str(log_path)})

    lab.threads[answer["exp_id"]] = _DetachedRun(pid)
    if submitted_job:
        lab.ledger.event(
            actor,
            "request_started",
            answer["exp_id"],
            job_id=eff_job_id,
            request_id=request_id,
            pid=pid,
            log=str(log_path),
            **safe_meta,
        )
        return {
            **answer,
            "pid": pid,
            "log": str(log_path),
            "started": True,
            "job_id": eff_job_id,
            "request_id": request_id,
            "deduplicated": False,
        }
    return {**answer, "pid": pid, "log": str(log_path), "started": True}


def run_detached_main(lab_cls, run_fn, argv=None):
    parser = argparse.ArgumentParser(prog="autolab-detached")
    parser.add_argument("--detached-request", required=True)
    parser.add_argument("--ready-fd", type=int, required=True)
    args = parser.parse_args(argv)
    req_path = Path(args.detached_request)
    ready_open = [True]
    ready_exp_id = [None]
    lab = None
    req = {}

    def write_ready(doc):
        if ready_open[0]:
            if doc.get("ok") and doc.get("exp_id"):
                ready_exp_id[0] = doc["exp_id"]
            try:
                os.write(args.ready_fd, (json.dumps(doc, default=str) + "\n").encode("utf-8"))
            finally:
                os.close(args.ready_fd)
                ready_open[0] = False

    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        req_path.unlink(missing_ok=True)
        if req.get("pool") is not None:
            pool_arg = req["pool"]
        elif req.get("pool_explicit"):
            pool_arg = req["pool_path"]
        else:
            pool_arg = None
        lab = lab_cls(req["home"], pool_arg, req.get("artifacts"))
        run_fn(
            lab,
            req.get("exp"),
            req.get("plan_digest"),
            req["granted_by"],
            modules=req.get("modules"),
            options=req.get("options"),
            target=req.get("target"),
            require_modules=req.get("require_modules"),
            on_ready=lambda info: write_ready({"ok": True, **info}),
            actor=req.get("actor", "cli"),
            surface=req.get("surface"),
            wait_interval=req.get("wait_interval", 30),
            max_wait=req.get("max_wait", 3600),
            request_id=req.get("request_id"),
            job_id=req.get("job_id"),
            retry_infra_errors=bool(req.get("retry_infra_errors")),
            refuse_if_stopped=bool(req.get("refuse_if_stopped")),
            extra_env=req.get("extra_env"),
            allow_exec_reuse=bool(req.get("allow_exec_reuse", True)),
            _request_claimed=bool(req.get("request_claimed")),
        )
        return 0
    except Exception as err:
        req_path.unlink(missing_ok=True)
        if ready_open[0]:
            payload = {
                "ok": False,
                "error": getattr(err, "reason", None) or type(err).__name__,
                "message": str(err),
                **(getattr(err, "detail", None) or {}),
            }
            if getattr(err, "problems", None):
                payload["problems"] = err.problems
            write_ready(payload)
        elif lab is not None:
            try:
                lab.ledger.event(
                    req.get("actor", "cli"), "run_failed", ready_exp_id[0],
                    error=str(err)[:500], job_id=req.get("job_id"), request_id=req.get("request_id"),
                )
                if req.get("job_id"):
                    lab.ledger.record_job_finished(
                        req["job_id"],
                        req.get("actor", "cli"),
                        ready_exp_id[0],
                        {
                            "request_id": req.get("request_id"),
                            "state": "failed",
                            "error": getattr(err, "reason", None) or type(err).__name__,
                            "message": str(err)[:500],
                        },
                    )
            except Exception as log_err:
                sys.stderr.write(f"autolab-detached: failed to record run_failed event: {log_err}\n")
        return 1


def hash_cache_dir(source, skip_hidden=False):
    source = Path(source)
    if not source.is_dir():
        raise PipelineError("not_a_directory", f"{source} is not a directory")
    files = {}
    unsafe = []
    skipped = []
    candidates = sorted(p for p in source.rglob("*") if not p.is_dir() or p.is_symlink())
    for path in candidates:
        rel = path.relative_to(source).as_posix()
        parts = rel.split("/")
        if skip_hidden and any(part.startswith(".") for part in parts):
            skipped.append(rel)
        elif path.is_symlink():
            unsafe.append(rel)
        elif (
            len(parts) > MAX_DEPTH
            or not path.is_file()
            or any(not NAME.match(part) or SECRET.search(part) for part in parts)
        ):
            unsafe.append(rel)
        else:
            files[rel] = path
    if unsafe:
        raise PipelineError(
            "unsafe_name",
            f"names refused before the digest check: {unsafe[:10]}",
            names=unsafe,
        )
    if not files:
        raise PipelineError("empty_cache", f"{source} contains no cacheable files")
    listed = {rel: {"sha256": file_sha256(path), "size": path.stat().st_size} for rel, path in files.items()}
    digest_value = "sha256:" + digest_of({rel: info["sha256"] for rel, info in listed.items()})
    return files, listed, digest_value, skipped


def capture_runtime(
    name,
    python_path,
    out,
    *,
    version="1",
    accelerator="cpu",
    arch=None,
    provides=None,
    tier="real",
):
    import yaml

    py_path = Path(python_path).parent.resolve() / Path(python_path).name
    if not py_path.is_file() or not os.access(py_path, os.X_OK):
        raise PipelineError("python_unavailable", f"{python_path} is not an executable Python interpreter")
    pip_env = {
        k: v for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP", "PYTHONHOME")
    }
    pip_env.update({
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    })
    probe_code = "import platform, sys; print(f'{sys.version_info[0]}.{sys.version_info[1]} {platform.machine()}')"
    info = subprocess.run([str(py_path), "-c", probe_code], capture_output=True, text=True, timeout=30, env=pip_env)
    if info.returncode != 0 or len(info.stdout.strip().split()) != 2:
        raise PipelineError(
            "python_unavailable",
            f"failed to inspect {python_path}: {info.stderr.strip()[:200]}",
        )
    py_ver, raw_arch = info.stdout.strip().split()
    arch_val = arch or placement.ARCH.get(raw_arch)
    frz = subprocess.run(
        [str(py_path), "-m", "pip", "freeze", "--all"],
        capture_output=True,
        text=True,
        timeout=300,
        env=pip_env,
    )
    if frz.returncode != 0:
        raise PipelineError("freeze_failed", f"pip freeze failed: {frz.stderr.strip()[-200:]}")
    lines = sorted(
        line.strip() for line in frz.stdout.splitlines() if line.strip() and not line.strip().startswith("#")
    )
    unpinned = [line for line in lines if line.startswith("-")]
    if unpinned:
        raise PipelineError(
            "unpinned_package",
            f"pip freeze contains non-pinned entries: {unpinned[:5]}",
        )
    freeze_digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    body_text = "\n".join(lines) + "\n" if lines else ""
    lock_bytes = f"# captured by autolab (python {py_ver})\n{body_text}".encode("utf-8")
    match = {"accelerator": accelerator}
    if arch_val in ("x86_64", "aarch64"):
        match["arch"] = arch_val
    doc = spec.validate(
        {
            "schema": "autolab.runtime.v1",
            "name": name,
            "version": str(version),
            "evidence_tier": tier,
            "variants": [{"match": match, "kind": "venv", "lock": "requirements.lock", "python": py_ver}],
            "provides": sorted({"python3", *(provides or [])}),
        },
        "runtime",
    )
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / "requirements.lock"
    runtime_path = out_dir / "runtime.yaml"
    lock_path.write_bytes(lock_bytes)
    runtime_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return {
        "runtime_yaml": str(runtime_path),
        "lock": str(lock_path),
        "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "python_version": py_ver,
        "packages": len(lines),
        "freeze_digest": freeze_digest,
        "spec": doc,
    }


def capture_cache(name, ref, source, *, out=None):
    if not isinstance(name, str) or not NAME.match(name):
        raise PipelineError("unsafe_name", f"invalid cache name: {name!r}")
    _, listed, dval, skipped = hash_cache_dir(source, skip_hidden=True)
    if out is not None:
        manifest_path = Path(out)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest = {"name": name, "ref": str(ref), "digest": dval, "files": listed}
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    result = {
        "name": name,
        "ref": str(ref),
        "digest": dval,
        "file_count": len(listed),
        "total_bytes": sum(info["size"] for info in listed.values()),
        "skipped_hidden": skipped,
        "cache_entry": {"name": name, "ref": str(ref), "digest": dval},
    }
    if out is not None:
        result["manifest"] = str(Path(out))
    return result


def backup_home(lab, out, with_artifacts=True):
    return lab.ledger.backup(out, lab.store, with_artifacts)


def verify_backup(out):
    return verify(out)


def init_pool(home=DEFAULT_HOME, out=None, *, name="local", force=False, dry_run=False):
    import yaml

    home_dir = Path(home).expanduser().resolve()
    target = Path(out).expanduser().resolve() if out else (home_dir / "pool.yaml")
    if target.exists() and not force and not dry_run:
        raise PipelineError("pool_exists", f"{target} already exists (pass --force to overwrite)")
    cpus = os.cpu_count() or 1
    gpus = []
    runtimes = ["host"]
    warnings = []
    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                ["nvidia-smi", "--query-gpu=uuid,name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = [item.strip() for item in line.split(",")]
                    if len(parts) >= 3 and re.fullmatch(r"GPU-[0-9a-f-]{36}", parts[0]):
                        gpus.append({"uuid": parts[0], "name": parts[1], "memory_mib": parts[2]})
            else:
                warnings.append(f"nvidia-smi exited {proc.returncode}")
        except (OSError, subprocess.SubprocessError) as err:
            warnings.append(f"nvidia-smi probe failed: {err}")
    if shutil.which("docker"):
        try:
            proc = subprocess.run(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0:
                runtimes.append("container")
            else:
                warnings.append(f"docker version exited {proc.returncode}")
        except (OSError, subprocess.SubprocessError) as err:
            warnings.append(f"docker probe failed: {err}")
    node = {
        "name": name,
        "transport": "local",
        "accelerators": ["cpu", "nvidia"] if gpus else ["cpu"],
        "runtimes": runtimes,
        "root": str(home_dir / "nodes" / name),
        "cache_root": str(home_dir / "cache"),
        "python": sys.executable,
    }
    if gpus:
        node["allow_gpus"] = [gpu["uuid"] for gpu in gpus]
        node["require_quiet"] = {"gpu_processes": "none"}
    doc = spec.validate(
        {
            "schema": "autolab.pool.v1",
            "name": name,
            "version": "1",
            "nodes": [node],
            "approval": {"default": "owner"},
        },
        "pool",
    )
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return {
        "path": str(target),
        "written": not dry_run,
        "cpus": cpus,
        "gpus": gpus,
        "runtimes": runtimes,
        "warnings": warnings,
        "pool": doc,
    }
