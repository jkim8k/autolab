"""The controller side of a node: node.py calls (local child process or SSH alias) and run_stage(), synchronous.

Transport is an argv prefix only: local [python, -I, -B, -c, SOURCE], ssh [ssh, (-F cfg), strict options, --, alias,
"python3 -I -B -c SOURCE"]. AutoLab never reads, copies or stores a credential. Bytes move as tar streams.
The runner writes nothing to the ledger: it returns what happened (pipeline records it).

MODULE_VERSION 1.3 (1.1: the request line is written inside _session; 1.2: 16 KiB log_tail and read_log;
1.3: provision_venv supports from_python adoption)
  probe(node, images)            IN pool node, image refs    OUT {host, devices, cuda, venvs, caches, images}
  push(node, store, items)       IN [{sha256, size}]         OUT shas sent (only the missing ones)
  run_stage(store, node, binding, run_id, job, max_seconds, quiet, caches, on_started)
      IN binding, job          OUT Ended {state: waiting|refused|ended|lost|residual, exit_code, timed_out,
      outputs {path: {sha256, size}}, collection, environment, refusal}; on_started(environment) at the started line
  clean(node, run_id, device)    IN run                      OUT remaining processes/containers (empty: clean)
  read_log(node, run_id, tail_bytes) IN run, tail_bytes      OUT {log_tail, size, truncated, exists}
"""

import base64
import json
import shlex
import subprocess
import sys
import tarfile
from contextlib import contextmanager
from pathlib import Path

from .store import CHUNK, StoreError

MODULE_VERSION = "1.3"

SOURCE = (Path(__file__).parent / "node.py").read_text(encoding="utf-8")
SSH = "ssh"
SSH_OPTIONS = ("BatchMode=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no", "ForwardX11=no",
               "ClearAllForwardings=yes", "PermitLocalCommand=no", "RequestTTY=no", "ConnectTimeout=10",
               "ServerAliveInterval=10", "ServerAliveCountMax=3")
GRACE = 30 + 120


class NodeError(RuntimeError):
    """The node could not be reached or did not answer."""


def argv(node):
    if node["transport"] == "local":
        return [node.get("python") or sys.executable, "-I", "-B", "-c", SOURCE]
    out = [SSH] + (["-F", node["ssh_config"]] if node.get("ssh_config") else [])
    for option in SSH_OPTIONS + ((f"UserKnownHostsFile={node['known_hosts']}",) if node.get("known_hosts") else ()):
        out += ["-o", option]
    out += (["-p", str(node["port"])] if node.get("port") else []) + ["-T", "--", node.get("ssh_alias", node["name"])]
    return out + ["python3 -I -B -c " + shlex.quote(SOURCE)]


def base(node):
    doubles = node.get("test_double") or {}
    out = {"root": node.get("root"), "cache_root": node.get("cache_root"),
           "accelerators": node.get("accelerators") or ["cpu"], "nvidia_smi": doubles.get("nvidia_smi"), "systemctl": doubles.get("systemctl"),
           "docker": doubles.get("docker") or ("docker" if "container" in (node.get("runtimes") or []) else None),
           "assume_machine": doubles.get("assume_machine"), "python": node.get("python")}
    return {k: v for k, v in out.items() if v is not None}


def _open(node):
    return subprocess.Popen(argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


@contextmanager
def _session(node, op, fields):
    """One node call whose pipes are closed and whose process is reaped on every path (no ResourceWarning)."""
    process = _open(node)
    try:
        try:                                          # the request line is written inside the cleanup scope
            process.stdin.write(json.dumps({**base(node), **fields, "op": op}).encode() + b"\n")
        except BrokenPipeError:
            pass                                      # the node died at once: the answer reader reports it
        yield process
    finally:
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            process.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _answer(process, on_line=None, timeout=600):
    """Read JSON lines; every line but the last goes to on_line. None when no answer came."""
    answer = None
    for line in process.stdout:
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if "ok" in doc:
            answer = doc
        elif on_line:
            on_line(doc)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
    return answer


def call(node, op, timeout=600, **fields):
    with _session(node, op, fields) as process:
        process.stdin.close()
        answer = _answer(process, timeout=timeout)
        if answer is None:
            raise NodeError(f"{node['name']}: no answer to {op} (exit {process.returncode}): "
                            f"{process.stderr.read()[-400:]!r}")
        return answer


def probe(node, images=()):
    answer = call(node, "probe", 120, images=list(images))
    if not answer["ok"]:
        raise NodeError(answer["refused"])
    return answer


def push(node, store, items):
    """Make the node store hold every (sha, size) of items: only the missing ones are sent (one tar stream)."""
    items = sorted({(i["sha256"], i["size"]) for i in items})
    present = set(call(node, "have", 120, items=[list(i) for i in items]).get("present", []))
    missing = [i for i in items if i[0] not in present]
    if not missing:
        return []
    with _session(node, "put", {}) as process:
        try:
            with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
                for sha, size in missing:
                    info = tarfile.TarInfo(sha)
                    info.size = size
                    with open(store.path(sha), "rb") as handle:
                        archive.addfile(info, handle)
            process.stdin.close()
        except BrokenPipeError:
            pass
        answer = _answer(process, timeout=3600)
        if not answer or not answer["ok"]:
            raise NodeError(f"put failed: {(answer or {}).get('refused') or process.stderr.read()[-400:]!r}")
        return [sha for sha, _ in missing]


def clean(node, run_id, device):
    """Kill what is left of a run on its node; the answer lists what still remains (residual)."""
    answer = call(node, "clean", 120, run=run_id, device=device)
    if not answer["ok"]:
        raise NodeError(answer["refused"])
    return answer["remaining"]


def read_log(node, run_id, tail_bytes=16384):
    """Read-only tail of a run's job.log on its node (local or SSH)."""
    answer = call(node, "log", 30, run=run_id, tail_bytes=tail_bytes)
    if not answer["ok"]:
        raise NodeError(answer["refused"])
    return {k: answer[k] for k in ("log_tail", "size", "truncated", "exists")}


def fetch(node, store, run_id, outputs, limit):
    """Copy the run's outputs missing from the store, each checked against its listed sha256 and size."""
    wanted = {p: i for p, i in outputs.items() if not store.has(i["sha256"], i["size"])}
    if sum(i["size"] for i in outputs.values()) > limit:
        return f"outputs_too_large: more than {limit} bytes"
    if not wanted:
        return None
    seen = set()
    with _session(node, "get", {"run": run_id, "paths": sorted(wanted)}) as process:
        process.stdin.close()
        try:
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                for member in archive:
                    item = wanted.get(member.name)
                    if item is None or member.name in seen or not member.isfile() or member.size != item["size"]:
                        return f"unsafe_output: {member.name}"
                    seen.add(member.name)
                    source = archive.extractfile(member)
                    store.put_stream(iter(lambda: source.read(CHUNK), b""), item["sha256"], item["size"], limit)
        except (tarfile.TarError, StoreError, OSError) as error:
            return f"collect_failed: {error}"
    missing = sorted(set(wanted) - seen)
    return f"collect_failed: missing {missing[:5]}" if missing else None


def run_stage(store, node, binding, run_id, job, *, max_seconds, quiet, caches, on_started):
    """One stage, synchronously: prepare -> run (lock, residual, quiet, environment, started, launch, wait,
    cleanup) -> fetch outputs. Returns {state: waiting|refused|ended|lost|residual, ...}."""
    try:
        push(node, store, job["files"].values())
        prepared = call(node, "prepare", 3600, run=run_id, files=job["files"], entry=job["entry"],
                        limits=binding["limits"])
    except (NodeError, OSError) as error:
        return {"state": "refused", "refusal": f"node_unreachable: {error}"[:400]}
    if not prepared["ok"]:
        return {"state": "refused", "refusal": prepared["refused"]}
    started = {}

    def seen(line):
        if line.get("started"):
            started["environment"] = line["environment"]
            on_started(line["environment"])
    request = {"run": run_id, "device": binding["device"], "gpu_uuid": binding["gpu_uuid"], "entry": job["entry"],
               "max_seconds": max_seconds, "runtime": binding["runtime"], "image": binding["image"],
               "image_id": binding["image_id"], "gpu_access": binding["gpu_access"], "venv": binding["venv"],
               "python_version": binding["python_version"], "caches": caches, "quiet": quiet,
               "limits": binding["limits"]}
    try:
        with _session(node, "run", request) as process:
            process.stdin.close()
            answer = _answer(process, seen, timeout=max_seconds + GRACE)
    except OSError:
        answer = None
    if answer is None:                                 # ssh dropped or the node script died
        try:
            remaining = clean(node, run_id, binding["device"])
        except NodeError as error:
            remaining = [f"clean failed: {error}"]
        state = "residual" if remaining else ("lost" if started else "refused")
        return {"state": state, "refusal": "no answer from the node" + (f"; remaining {remaining}" if remaining
                                                                         else ""), "started": bool(started)}
    if not answer["ok"]:
        if "wait" in answer:
            return {"state": "waiting", "refusal": answer["wait"]}
        state = "ended" if started else "refused"     # a launch that failed after the started line crashed
        return {"state": state, "refusal": answer["refused"], "exit_code": None, "timed_out": False,
                "outputs": {}, "collection": "pending", "environment": started.get("environment")}
    problem = answer["outputs_problem"] or fetch(node, store, run_id, answer["outputs"],
                                                 binding["limits"]["max_output_bytes"])
    return {"state": "residual" if answer["residual"] else "ended", "exit_code": answer["exit_code"],
            "timed_out": answer["timed_out"], "outputs": {} if problem else answer["outputs"],
            "collection": "partial" if problem else "collected", "refusal": problem or (
                f"residual: {answer['residual']}" if answer["residual"] else None),
            "environment": started.get("environment"), "log_tail": answer["log_tail"][-16384:],
            "seconds": answer["seconds"]}


def provision_venv(node, lock, lock_sha256, python_version, timeout, from_python=None):
    fields = {"lock": base64.b64encode(lock).decode(), "lock_sha256": lock_sha256,
              "python_version": python_version, "pip_index": node.get("pip_index"), "pip_timeout": timeout}
    if from_python is not None:
        fields["from_python"] = str(from_python)
    return call(node, "provision_venv", timeout + 120, **fields)


def cache_assemble(node, name, digest, files):
    return call(node, "cache_assemble", 3600, name=name, digest=digest, files=files)
