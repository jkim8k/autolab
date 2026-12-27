"""Controller side of a node: local/SSH node.py calls, tar transfers, synchronous run_stage().

MODULE_VERSION 1.4 (1.1: request inside _session; 1.2: read_log; 1.3: from_python adoption; 1.4: local UDS bridges)
"""

import base64, json, shlex, subprocess, sys, tarfile
from contextlib import contextmanager
from pathlib import Path
from .store import CHUNK, StoreError

MODULE_VERSION = "1.4"
SSH, GRACE = "ssh", 150
SOURCE = (Path(__file__).parent / "node.py").read_text(encoding="utf-8")
SSH_OPTIONS = ("BatchMode=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no", "ForwardX11=no", "ClearAllForwardings=yes",
               "PermitLocalCommand=no", "RequestTTY=no", "ConnectTimeout=10", "ServerAliveInterval=10", "ServerAliveCountMax=3")

class NodeError(RuntimeError): pass

def argv(node):
    if node["transport"] == "local":
        return [node.get("python") or sys.executable, "-I", "-B", "-c", SOURCE]
    out = [SSH] + (["-F", node["ssh_config"]] if node.get("ssh_config") else [])
    for opt in SSH_OPTIONS + ((f"UserKnownHostsFile={node['known_hosts']}",) if node.get("known_hosts") else ()):
        out += ["-o", opt]
    return out + (["-p", str(node["port"])] if node.get("port") else []) + ["-T", "--", node.get("ssh_alias", node["name"]), "python3 -I -B -c " + shlex.quote(SOURCE)]

def base(node):
    d = node.get("test_double") or {}
    out = {"root": node.get("root"), "cache_root": node.get("cache_root"), "accelerators": node.get("accelerators") or ["cpu"],
           "nvidia_smi": d.get("nvidia_smi"), "systemctl": d.get("systemctl"),
           "docker": d.get("docker") or ("docker" if "container" in (node.get("runtimes") or []) else None),
           "assume_machine": d.get("assume_machine"), "python": node.get("python")}
    return {k: v for k, v in out.items() if v is not None}

@contextmanager
def _session(node, op, fields):
    proc = subprocess.Popen(argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        try: proc.stdin.write(json.dumps({**base(node), **fields, "op": op}).encode() + b"\n")
        except BrokenPipeError: pass
        yield proc
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try: pipe.close()
            except OSError: pass
        try: proc.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

def _answer(proc, on_line=None, timeout=600):
    answer = None
    for line in proc.stdout:
        try: doc = json.loads(line)
        except ValueError: continue
        if "ok" in doc: answer = doc
        elif on_line: on_line(doc)
    try: proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired: proc.kill()
    return answer

def call(node, op, timeout=600, **fields):
    with _session(node, op, fields) as proc:
        proc.stdin.close()
        ans = _answer(proc, timeout=timeout)
        if ans is None:
            raise NodeError(f"{node['name']}: no answer to {op} (exit {proc.returncode}): {proc.stderr.read()[-400:]!r}")
        return ans

def _call_ok(node, op, timeout=120, **fields):
    ans = call(node, op, timeout, **fields)
    if not ans["ok"]:
        raise NodeError(ans["refused"])
    return ans

def probe(node, images=()): return _call_ok(node, "probe", 120, images=list(images))
def clean(node, run_id, device): return _call_ok(node, "clean", 120, run=run_id, device=device)["remaining"]
def read_log(node, run_id, tail_bytes=16384):
    ans = _call_ok(node, "log", 30, run=run_id, tail_bytes=tail_bytes)
    return {k: ans[k] for k in ("log_tail", "size", "truncated", "exists")}

def push(node, store, items):
    items = sorted({(i["sha256"], i["size"]) for i in items})
    present = set(call(node, "have", 120, items=[list(i) for i in items]).get("present", []))
    missing = [i for i in items if i[0] not in present]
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
            raise NodeError(f"put failed: {(ans or {}).get('refused') or proc.stderr.read()[-400:]!r}")
        return [sha for sha, _ in missing]

def fetch(node, store, run_id, outputs, limit):
    wanted = {p: i for p, i in outputs.items() if not store.has(i["sha256"], i["size"])}
    if sum(i["size"] for i in outputs.values()) > limit:
        return f"outputs_too_large: more than {limit} bytes"
    if not wanted:
        return None
    seen = set()
    with _session(node, "get", {"run": run_id, "paths": sorted(wanted)}) as proc:
        proc.stdin.close()
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for m in archive:
                    item = wanted.get(m.name)
                    if item is None or m.name in seen or not m.isfile() or m.size != item["size"]:
                        return f"unsafe_output: {m.name}"
                    seen.add(m.name)
                    src = archive.extractfile(m)
                    store.put_stream(iter(lambda: src.read(CHUNK), b""), item["sha256"], item["size"], limit)
        except (tarfile.TarError, StoreError, OSError) as err:
            return f"collect_failed: {err}"
    missing = sorted(set(wanted) - seen)
    return f"collect_failed: missing {missing[:5]}" if missing else None

def run_stage(store, node, binding, run_id, job, *, max_seconds, quiet, caches, on_started):
    try:
        push(node, store, job["files"].values())
        prepared = call(node, "prepare", 3600, run=run_id, files=job["files"], entry=job["entry"], limits=binding["limits"])
    except (NodeError, OSError) as err:
        return {"state": "refused", "refusal": f"node_unreachable: {err}"[:400]}
    if not prepared["ok"]:
        return {"state": "refused", "refusal": prepared["refused"]}
    started = {}
    def seen(line):
        if line.get("started"):
            started["environment"] = line["environment"]
            on_started(line["environment"])
    bridges = {n: (node.get("allow_bridges") or {})[n]["socket"] for n in (binding.get("bridges") or ())}
    req = {"run": run_id, "entry": job["entry"], "max_seconds": max_seconds, "caches": caches, "quiet": quiet,
           **{k: binding[k] for k in ("device", "gpu_uuid", "runtime", "image", "image_id", "gpu_access", "venv", "python_version", "limits")},
           **({"bridges": bridges} if bridges else {})}
    try:
        with _session(node, "run", req) as proc:
            proc.stdin.close()
            ans = _answer(proc, seen, timeout=max_seconds + GRACE)
    except OSError:
        ans = None
    if ans is None:
        try: rem = clean(node, run_id, binding["device"])
        except NodeError as err: rem = [f"clean failed: {err}"]
        return {"state": "residual" if rem else ("lost" if started else "refused"),
                "refusal": "no answer from the node" + (f"; remaining {rem}" if rem else ""), "started": bool(started)}
    if not ans["ok"]:
        if "wait" in ans:
            return {"state": "waiting", "refusal": ans["wait"]}
        return {"state": "ended" if started else "refused", "refusal": ans["refused"], "exit_code": None, "timed_out": False,
                "outputs": {}, "collection": "pending", "environment": started.get("environment")}
    problem = ans["outputs_problem"] or fetch(node, store, run_id, ans["outputs"], binding["limits"]["max_output_bytes"])
    return {"state": "residual" if ans["residual"] else "ended", "exit_code": ans["exit_code"], "timed_out": ans["timed_out"],
            "outputs": {} if problem else ans["outputs"], "collection": "partial" if problem else "collected",
            "refusal": problem or (f"residual: {ans['residual']}" if ans["residual"] else None),
            "environment": started.get("environment"), "log_tail": ans["log_tail"][-16384:], "seconds": ans["seconds"]}

def provision_venv(node, lock, lock_sha256, python_version, timeout, from_python=None):
    return call(node, "provision_venv", timeout + 120, lock=base64.b64encode(lock).decode(), lock_sha256=lock_sha256,
                python_version=python_version, pip_index=node.get("pip_index"), pip_timeout=timeout,
                **({"from_python": str(from_python)} if from_python is not None else {}))

def cache_assemble(node, name, digest, files):
    return call(node, "cache_assemble", 3600, name=name, digest=digest, files=files)
