"""Controller side of a node: local/SSH node.py calls, tar transfers, synchronous run_stage().

MODULE_VERSION 1.7 (1.6: selectors monotonic deadlines; 1.7: scoped extra_env forwarding)
"""

import base64
import json
import os
import selectors
import shlex
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path

from .store import CHUNK, StoreError

MODULE_VERSION = "1.8"
SSH = "ssh"
GRACE = 150
SOURCE = (Path(__file__).parent / "node.py").read_text(encoding="utf-8")
SSH_OPTIONS = (
    "BatchMode=yes",
    "StrictHostKeyChecking=yes",
    "ForwardAgent=no",
    "ForwardX11=no",
    "ClearAllForwardings=yes",
    "PermitLocalCommand=no",
    "RequestTTY=no",
    "ConnectTimeout=10",
    "ServerAliveInterval=10",
    "ServerAliveCountMax=3",
)


class NodeError(RuntimeError):
    """Raised when a local or remote node script fails or refuses a request."""


def argv(node):
    if node["transport"] == "local":
        return [node.get("python") or sys.executable, "-I", "-B", "-c", SOURCE]
    out = [SSH]
    if node.get("ssh_config"):
        out += ["-F", node["ssh_config"]]
    extra_opts = (f'UserKnownHostsFile="{node["known_hosts"]}"',) if node.get("known_hosts") else ()
    for opt in SSH_OPTIONS + extra_opts:
        out += ["-o", opt]
    if node.get("port"):
        out += ["-p", str(node["port"])]
    remote_cmd = "python3 -I -B -c " + shlex.quote(SOURCE)
    return out + ["-T", "--", node.get("ssh_alias", node["name"]), remote_cmd]


def base(node):
    double = node.get("test_double") or {}
    default_docker = "docker" if "container" in (node.get("runtimes") or []) else None
    out = {
        "root": node.get("root"),
        "cache_root": node.get("cache_root"),
        "accelerators": node.get("accelerators") or ["cpu"],
        "nvidia_smi": double.get("nvidia_smi"),
        "systemctl": double.get("systemctl"),
        "docker": double.get("docker") or default_docker,
        "assume_machine": double.get("assume_machine"),
        "python": node.get("python"),
    }
    return {key: val for key, val in out.items() if val is not None}


@contextmanager
def _session(node, op, fields):
    proc = subprocess.Popen(argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        try:
            proc.stdin.write(json.dumps({**base(node), **fields, "op": op}).encode() + b"\n")
        except BrokenPipeError:
            pass
        yield proc
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe and not pipe.closed:
                try:
                    pipe.close()
                except BrokenPipeError:
                    pass
        try:
            proc.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _answer(proc, on_line=None, timeout=600):
    answer = None
    deadline = time.monotonic() + float(timeout)
    out_fd = proc.stdout.fileno()
    err_fd = proc.stderr.fileno() if (proc.stderr and not proc.stderr.closed) else None
    buf = b""
    err_buf = bytearray()
    timed_out = False
    sel = selectors.DefaultSelector()
    try:
        sel.register(out_fd, selectors.EVENT_READ, "out")
        if err_fd is not None:
            sel.register(err_fd, selectors.EVENT_READ, "err")
        while sel.get_map():
            rem = deadline - time.monotonic()
            if rem <= 0:
                timed_out = True
                break
            events = sel.select(timeout=rem)
            if not events:
                timed_out = True
                break
            for key, _ in events:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    sel.unregister(key.fd)
                    continue
                if key.data == "err":
                    err_buf.extend(chunk)
                    if len(err_buf) > 4096:
                        del err_buf[:-4096]
                    continue
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    try:
                        doc = json.loads(raw_line)
                    except ValueError:
                        continue
                    if "ok" in doc:
                        answer = doc
                    elif on_line:
                        on_line(doc)
        if not timed_out and buf.strip():
            try:
                doc = json.loads(buf)
                if "ok" in doc:
                    answer = doc
                elif on_line:
                    on_line(doc)
            except ValueError:
                pass
    finally:
        sel.close()
        proc._stderr_tail = bytes(err_buf)
    if timed_out:
        proc.kill()
        proc.wait()
        return None
    try:
        proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return None
    return answer


class _DeadlineReader:
    """Byte-stream wrapper enforcing a monotonic read deadline via selectors."""

    def __init__(self, stream, timeout, proc):
        self._fd = stream.fileno()
        self._deadline = time.monotonic() + float(timeout)
        self._proc = proc
        self._sel = selectors.DefaultSelector()
        self._sel.register(self._fd, selectors.EVENT_READ)
        self._closed = False

    def read(self, size=-1):
        want = 65536 if (size is None or size < 0) else max(1, int(size))
        rem = self._deadline - time.monotonic()
        if rem <= 0 or not self._sel.select(timeout=rem):
            self._proc.kill()
            raise TimeoutError("fetch stream timed out")
        return os.read(self._fd, want)

    def close(self):
        if not self._closed:
            self._closed = True
            self._sel.close()


def _err_tail(proc):
    tail = getattr(proc, "_stderr_tail", None)
    if tail is not None:
        return tail[-400:]
    return proc.stderr.read()[-400:] if (proc.stderr and not proc.stderr.closed) else b""


def call(node, op, timeout=600, **fields):
    with _session(node, op, fields) as proc:
        proc.stdin.close()
        ans = _answer(proc, timeout=timeout)
        if ans is None:
            err_tail = _err_tail(proc)
            raise NodeError(f"{node['name']}: no answer to {op} (exit {proc.returncode}): {err_tail!r}")
        return ans


def _call_ok(node, op, timeout=120, **fields):
    ans = call(node, op, timeout, **fields)
    if not ans["ok"]:
        raise NodeError(ans["refused"])
    return ans


def probe(node, images=()):
    return _call_ok(node, "probe", 120, images=list(images))


def clean(node, run_id, device):
    return _call_ok(node, "clean", 120, run=run_id, device=device)["remaining"]


def read_log(node, run_id, tail_bytes=16384):
    ans = _call_ok(node, "log", 30, run=run_id, tail_bytes=tail_bytes)
    return {key: ans[key] for key in ("log_tail", "size", "truncated", "exists")}


def push(node, store, items):
    unique = sorted({(item["sha256"], item["size"]) for item in items})
    present = set(call(node, "have", 120, items=[list(pair) for pair in unique]).get("present", []))
    missing = [pair for pair in unique if pair[0] not in present]
    if not missing:
        return []
    with _session(node, "put", {}) as proc:
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|") as archive:
                for sha, size in missing:
                    info = tarfile.TarInfo(sha)
                    info.size = size
                    with open(store.path(sha), "rb") as handle:
                        archive.addfile(info, handle)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        ans = _answer(proc, timeout=3600)
        if not ans or not ans["ok"]:
            detail = (ans or {}).get("refused") or _err_tail(proc)
            raise NodeError(f"put failed: {detail!r}")
        return [sha for sha, _ in missing]


def fetch(node, store, run_id, outputs, limit, timeout=600):
    wanted = {path: item for path, item in outputs.items() if not store.has(item["sha256"], item["size"])}
    if sum(item["size"] for item in outputs.values()) > limit:
        return f"outputs_too_large: more than {limit} bytes"
    if not wanted:
        return None
    seen = set()
    with _session(node, "get", {"run": run_id, "paths": sorted(wanted)}) as proc:
        proc.stdin.close()
        reader = _DeadlineReader(proc.stdout, timeout=timeout, proc=proc)
        try:
            with tarfile.open(fileobj=reader, mode="r|") as archive:
                for member in archive:
                    item = wanted.get(member.name)
                    if item is None or member.name in seen or not member.isfile() or member.size != item["size"]:
                        proc.kill()
                        return f"unsafe_output: {member.name}"
                    seen.add(member.name)
                    src = archive.extractfile(member)
                    store.put_stream(iter(lambda: src.read(CHUNK), b""), item["sha256"], item["size"], limit)
        except (tarfile.TarError, StoreError, TimeoutError, OSError) as err:
            proc.kill()
            return f"collect_failed: {err}"
        finally:
            reader.close()
    missing = sorted(set(wanted) - seen)
    return f"collect_failed: missing {missing[:5]}" if missing else None


def run_stage(store, node, binding, run_id, job, *, max_seconds, quiet, caches, on_started, extra_env=None):
    try:
        push(node, store, job["files"].values())
        prepared = call(
            node,
            "prepare",
            3600,
            run=run_id,
            files=job["files"],
            entry=job["entry"],
            limits=binding["limits"],
        )
    except (NodeError, OSError) as err:
        return {"state": "refused", "refusal": f"node_unreachable: {err}"[:400]}
    if not prepared["ok"]:
        return {"state": "refused", "refusal": prepared["refused"]}

    started = {}

    def seen(line):
        if line.get("started"):
            started["environment"] = line["environment"]
            on_started(line["environment"])

    allowed_bridges = node.get("allow_bridges") or {}
    bridges = {name: allowed_bridges[name]["socket"] for name in (binding.get("bridges") or ())}
    binding_keys = (
        "device",
        "gpu_uuid",
        "runtime",
        "image",
        "image_id",
        "gpu_access",
        "venv",
        "python_version",
        "limits",
    )
    req = {
        "run": run_id,
        "entry": job["entry"],
        "max_seconds": max_seconds,
        "caches": caches,
        "quiet": quiet,
        **{key: binding[key] for key in binding_keys},
    }
    if bridges:
        req["bridges"] = bridges
    if job.get("pass_env"):
        req["pass_env"] = list(job["pass_env"])
        if extra_env:
            declared = set(req["pass_env"])
            scoped = {k: str(v) for k, v in extra_env.items() if k in declared}
            if scoped:
                req["extra_env"] = scoped
    try:
        with _session(node, "run", req) as proc:
            proc.stdin.close()
            ans = _answer(proc, seen, timeout=max_seconds + GRACE)
    except OSError:
        ans = None

    if ans is None:
        try:
            rem = clean(node, run_id, binding["device"])
        except NodeError as err:
            rem = [f"clean failed: {err}"]
        state = "residual" if rem else ("lost" if started else "refused")
        refusal = "no answer from the node" + (f"; remaining {rem}" if rem else "")
        return {"state": state, "refusal": refusal, "started": bool(started)}
    if not ans["ok"]:
        if "wait" in ans:
            return {"state": "waiting", "refusal": ans["wait"]}
        return {
            "state": "ended" if started else "refused",
            "refusal": ans["refused"],
            "exit_code": None,
            "timed_out": False,
            "outputs": {},
            "collection": "pending",
            "environment": started.get("environment"),
        }

    problem = ans["outputs_problem"] or fetch(
        node,
        store,
        run_id,
        ans["outputs"],
        binding["limits"]["max_output_bytes"],
    )
    return {
        "state": "residual" if ans["residual"] else "ended",
        "exit_code": ans["exit_code"],
        "timed_out": ans["timed_out"],
        "outputs": {} if problem else ans["outputs"],
        "collection": "partial" if problem else "collected",
        "refusal": problem or (f"residual: {ans['residual']}" if ans["residual"] else None),
        "environment": started.get("environment"),
        "log_tail": ans["log_tail"][-16384:],
        "seconds": ans["seconds"],
    }


def provision_venv(node, lock, lock_sha256, python_version, timeout, from_python=None):
    fields = {
        "lock": base64.b64encode(lock).decode(),
        "lock_sha256": lock_sha256,
        "python_version": python_version,
        "pip_index": node.get("pip_index"),
        "pip_timeout": timeout,
    }
    if from_python is not None:
        fields["from_python"] = str(from_python)
    return call(node, "provision_venv", timeout + 120, **fields)


def cache_assemble(node, name, digest, files):
    return call(node, "cache_assemble", 3600, name=name, digest=digest, files=files)
