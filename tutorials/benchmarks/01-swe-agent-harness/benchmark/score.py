"""Sealed SWE-bench style evaluator (AUTOLAB_EVAL_SCOPE dev vs final_certification, isolated cwd & IPC)."""
import collections
import json
import math
import os
import secrets
import selectors
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

_SAFE_ENV_KEYS = (
    "PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "SYSTEMROOT", "COMSPEC",
)
_EXEC_ENV_KEYS = ("PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "COMSPEC")
_MAX_TEST_CALLS_PER_TASK = 64
_IPC_TASK_TIMEOUT_S = 30.0

_CODE_EXEC_SCRIPT = r"""
def _sandbox_main():
    import ast, builtins, importlib, json, os, sys

    _fd = int(sys.argv[1])
    _p = json.loads(sys.stdin.read())
    sys.stdout = sys.stderr
    _code, _test, _nonce = str(_p["code"]), str(_p["test"]), str(_p["nonce"])
    del _p

    _ALLOWED_IMPORTS = frozenset({
        "collections", "csv", "re", "math", "itertools", "functools",
        "heapq", "bisect", "dataclasses", "typing",
    })
    _ALLOWED_DUNDERS = frozenset({
        "__init__", "__len__", "__iter__", "__next__", "__repr__", "__str__", "__eq__", "__hash__",
    })
    _BLOCKED_BUILTINS = frozenset({
        "__import__", "eval", "exec", "compile", "open", "getattr", "setattr", "delattr",
        "globals", "locals", "vars", "type", "object", "breakpoint", "input",
    })
    _BLOCKED_ATTRS = frozenset({
        "sys", "os", "builtins", "importlib", "subprocess", "ctypes", "gc", "inspect",
        "posix", "nt", "io", "_io", "_sys", "_os",
        "gi_frame", "gi_code", "gi_yieldfrom", "cr_frame", "cr_code", "cr_await",
        "ag_frame", "ag_code", "ag_await", "tb_frame", "tb_next",
        "f_back", "f_locals", "f_globals", "f_builtins", "f_code",
        "format", "format_map",
    })
    _SAFE_NAMES = (
        "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes", "callable",
        "chr", "classmethod", "complex", "dict", "divmod", "enumerate", "filter", "float",
        "frozenset", "hasattr", "hash", "hex", "id", "int", "isinstance",
        "issubclass", "iter", "len", "list", "map", "max", "min", "next", "oct", "ord",
        "pow", "print", "property", "range", "repr", "reversed", "round", "set", "slice",
        "sorted", "staticmethod", "str", "sum", "super", "tuple", "zip",
        "ArithmeticError", "AssertionError", "AttributeError", "BaseException", "EOFError",
        "Exception", "IndexError", "KeyError", "LookupError", "NameError",
        "NotImplementedError", "OverflowError", "RecursionError", "RuntimeError",
        "StopIteration", "SyntaxError", "TypeError", "ValueError", "ZeroDivisionError",
    )

    _orig_exec = builtins.exec
    _orig_compile = builtins.compile
    _orig_import = builtins.__import__
    _orig_write = os.write
    _orig_close = os.close
    _json_dumps = json.dumps
    _add_hook = sys.addaudithook

    for _mod_name in sorted(_ALLOWED_IMPORTS):
        importlib.import_module(_mod_name)

    def _safe_import(name, globs=None, locs=None, fromlist=(), level=0):
        if level != 0 or not isinstance(name, str) or not name:
            raise ImportError(f"blocked import: {name!r}")
        parts = name.split(".")
        if parts[0] not in _ALLOWED_IMPORTS or any(p.startswith("_") for p in parts):
            raise ImportError(f"blocked import: {name!r}")
        for item in (fromlist or ()):
            if not isinstance(item, str) or item == "*" or item.startswith("_") or item in _BLOCKED_ATTRS:
                raise ImportError(f"blocked from-import: {name}.{item}")
        return _orig_import(name, None, None, fromlist, 0)

    def _check_ast(src):
        tree = ast.parse(src, filename="<patch>")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    parts = a.name.split(".")
                    if parts[0] not in _ALLOWED_IMPORTS or any(p.startswith("_") for p in parts):
                        raise PermissionError(f"blocked import: {a.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                parts = mod.split(".") if mod else []
                if node.level != 0 or not parts or parts[0] not in _ALLOWED_IMPORTS or any(p.startswith("_") for p in parts):
                    raise PermissionError(f"blocked from-import: {mod}")
                for a in node.names:
                    if a.name == "*" or a.name.startswith("_") or a.name in _BLOCKED_ATTRS:
                        raise PermissionError(f"blocked import symbol: {mod}.{a.name}")
            elif isinstance(node, ast.Name):
                if node.id in _BLOCKED_BUILTINS or (
                    node.id.startswith("__") and node.id.endswith("__") and node.id not in _ALLOWED_DUNDERS
                ):
                    raise PermissionError(f"blocked builtin or dunder: {node.id}")
            elif isinstance(node, ast.Attribute):
                if node.attr in _BLOCKED_ATTRS or (
                    node.attr.startswith("__") and node.attr.endswith("__") and node.attr not in _ALLOWED_DUNDERS
                ):
                    raise PermissionError(f"blocked attribute: {node.attr}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name.startswith("__") and node.name.endswith("__") and node.name not in _ALLOWED_DUNDERS:
                    raise PermissionError(f"blocked dunder definition: {node.name}")

    _safe_builtins = {k: getattr(builtins, k) for k in _SAFE_NAMES if hasattr(builtins, k)}
    _safe_builtins["__build_class__"] = builtins.__build_class__
    _safe_builtins["__import__"] = _safe_import

    globals().clear()

    _code_co = None
    _test_co = None

    def _audit(event, args):
        if event in ("open", "sys._getframe", "sys._current_frames", "compile", "code.__new__"):
            raise PermissionError(f"audit blocked: {event}")
        if event.startswith(("os.", "subprocess.", "ctypes.", "socket.")):
            raise PermissionError(f"audit blocked: {event}")
        if event == "exec" and (not args or (args[0] is not _code_co and args[0] is not _test_co)):
            raise PermissionError("audit blocked: nested exec")

    try:
        _check_ast(_code)
        _code_co = _orig_compile(_code, "<patch>", "exec")
        _test_co = _orig_compile(_test, "<test>", "exec")
        _ns = {"__builtins__": _safe_builtins, "__name__": "__patch__"}
        _add_hook(_audit)
        del os, sys, builtins, importlib, ast, json, _test, _code, _orig_compile, _add_hook, _check_ast
        _orig_exec(_code_co, _ns, _ns)
        _orig_exec(_test_co, _ns, _ns)
        _out = {"nonce": _nonce, "ok": True, "error": None}
    except BaseException as err:
        _out = {"nonce": _nonce, "ok": False, "error": f"{type(err).__name__}: {err}"}

    _raw = _json_dumps(_out).encode("utf-8")
    _view = memoryview(_raw)
    _sent = 0
    while _sent < len(_raw):
        _sent += _orig_write(_fd, _view[_sent:])
    _orig_close(_fd)

_sandbox_main()
"""

_WORKER_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

proto_in, proto_out = sys.stdin, sys.stdout
sys.stdout = sys.stderr

def send(obj):
    proto_out.write(json.dumps(obj) + "\n")
    proto_out.flush()

work_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(work_dir))
cfg = json.loads((work_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("swe_harness", work_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
harness = mod.SWECodingHarness(cfg)
send({"op": "ready"})

def remote_test_runner(code_str, regression=False):
    send({"op": "test", "code": code_str, "regression": bool(regression)})
    raw = proto_in.readline()
    if not raw:
        raise RuntimeError("scorer closed test channel unexpectedly")
    reply = json.loads(raw)
    if reply.get("op") != "test_result":
        raise RuntimeError(f"unexpected scorer reply: {reply.get('op')!r}")
    return bool(reply.get("ok")), reply.get("error")

for line in proto_in:
    if not line.strip():
        continue
    msg = json.loads(line)
    op = msg.get("op")
    if op == "quit":
        break
    if op == "solve":
        try:
            res = harness.solve_task(msg["task"], test_runner=remote_test_runner)
            if not isinstance(res, dict) or "patch" not in res:
                raise ValueError("solve_task() must return a dict containing 'patch'")
            send({"op": "result", "patch": str(res["patch"]), "tool_calls": int(res.get("tool_calls", 1))})
        except Exception as err:
            send({"op": "error", "error": f"{type(err).__name__}: {err}"})
"""


def _eval_scope(scope=None):
    val = (scope if scope is not None else os.environ.get("AUTOLAB_EVAL_SCOPE", "dev")).strip().lower() or "dev"
    if val not in ("dev", "final_certification"):
        raise ValueError(f"invalid AUTOLAB_EVAL_SCOPE={val!r}; expected 'dev' or 'final_certification'")
    return val


def _worker_env(work_dir):
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["HOME"] = env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(work_dir)
    for k, v in os.environ.items():
        if k.startswith("AUTOLAB_HARNESS_"):
            env[k] = v
    return env


def _exec_env(exec_dir):
    env = {k: os.environ[k] for k in _EXEC_ENV_KEYS if k in os.environ}
    env["HOME"] = env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(exec_dir)
    return env


def _run_code_test(code_str, test_str):
    nonce = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(prefix="autolab-swe-exec-") as td:
        payload = json.dumps({"code": str(code_str), "test": str(test_str), "nonce": nonce})
        r_fd, w_fd = os.pipe()
        w_closed = False
        try:
            try:
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", _CODE_EXEC_SCRIPT, str(w_fd)],
                    input=payload, capture_output=True, text=True, cwd=td,
                    env=_exec_env(td), pass_fds=(w_fd,), timeout=10,
                )
            except subprocess.TimeoutExpired as err:
                return False, f"TimeoutExpired: {err}"
            os.close(w_fd)
            w_closed = True
            chunks, total = [], 0
            while total < 65536:
                part = os.read(r_fd, 4096)
                if not part:
                    break
                chunks.append(part)
                total += len(part)
            raw_verdict = b"".join(chunks).decode("utf-8", errors="replace")
        finally:
            if not w_closed:
                os.close(w_fd)
            os.close(r_fd)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-240:]
            return False, f"SubprocessError(rc={proc.returncode}): {tail}"
        if not raw_verdict:
            return False, "MissingVerdictPipe: execution exited before test completion"
        try:
            doc = json.loads(raw_verdict)
        except ValueError as err:
            return False, f"InvalidTestOutput: {err}"
        if not isinstance(doc, dict) or doc.get("nonce") != nonce or not isinstance(doc.get("ok"), bool):
            return False, "InvalidVerdictNonce: forged or malformed test verdict"
        return doc["ok"], doc.get("error")


def _wilson95(hits, n):
    if n <= 0:
        return None
    rate, z = hits / n, 1.96
    denom = 1.0 + z * z / n
    centre = (rate + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / denom
    return {"kind": "wilson95", "low": max(0.0, round(centre - half, 4)), "high": min(1.0, round(centre + half, 4))}


def _start_stderr_drain(pipe):
    chunks = collections.deque(maxlen=64)

    def _drain():
        while True:
            data = pipe.read(4096)
            if not data:
                break
            chunks.append(data.decode("utf-8", errors="replace"))

    thr = threading.Thread(target=_drain, daemon=True)
    thr.start()
    return chunks, thr


def _read_msg(proc, buf, deadline, err_chunks):
    fd = proc.stdout.fileno()
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ)
    try:
        while True:
            nl = buf.find(b"\n")
            if nl != -1:
                raw = bytes(buf[:nl])
                del buf[: nl + 1]
                return json.loads(raw.decode("utf-8"))
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise RuntimeError(f"isolated SWE worker IPC timed out: {''.join(err_chunks).strip()[-400:]}")
            events = sel.select(timeout=min(0.25, rem))
            if not events:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                rc = proc.wait(timeout=5)
                err_tail = "".join(err_chunks).strip()[-400:]
                raise RuntimeError(f"isolated SWE worker exited prematurely (rc={rc}): {err_tail}")
            buf.extend(chunk)
    finally:
        sel.close()


def _send_msg(proc, obj):
    proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _stage_isolated_worker(stage_path, tmp_dir):
    for fname in ("harness.py", "harness_config.json"):
        src = stage_path / fname
        if not src.is_file():
            raise FileNotFoundError(f"missing staged SWE candidate file: {fname}")
        shutil.copyfile(src, Path(tmp_dir) / fname)


def evaluate(stage_dir, data_dir, *, scope=None):
    eff_scope = _eval_scope(scope)
    stage_path = Path(stage_dir).resolve()
    all_tasks = json.loads((Path(data_dir) / "tasks.json").read_text(encoding="utf-8"))
    tasks = [
        t for t in all_tasks
        if (t.get("split") == "dev" if eff_scope == "dev" else t.get("split") != "dev")
    ]

    ok_n = total_n = total_calls = 0
    dev_records = []

    with tempfile.TemporaryDirectory(prefix="autolab-swe-worker-") as tmp_dir:
        _stage_isolated_worker(stage_path, tmp_dir)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, tmp_dir],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, cwd=tmp_dir, env=_worker_env(tmp_dir),
        )
        err_chunks, err_thr = _start_stderr_drain(proc.stderr)
        buf = bytearray()
        try:
            ready = _read_msg(proc, buf, time.monotonic() + _IPC_TASK_TIMEOUT_S, err_chunks)
            if ready.get("op") != "ready":
                raise RuntimeError(f"SWE worker handshake failed: {ready!r}")
            for task in tasks:
                pub_reg = task.get("dev_regression_test") or task["smoke_test"]
                pub_task = {
                    "id": task["id"],
                    "title": task["title"],
                    "issue": task["issue"],
                    "buggy_code": task["buggy_code"],
                    "candidates": [
                        {"id": f"{task['id']}-cand-{idx + 1}", "code": c["code"]}
                        for idx, c in enumerate(task["candidates"])
                    ],
                }
                deadline = time.monotonic() + _IPC_TASK_TIMEOUT_S
                _send_msg(proc, {"op": "solve", "task": pub_task})

                test_calls = 0
                while True:
                    msg = _read_msg(proc, buf, deadline, err_chunks)
                    op = msg.get("op")
                    if op == "test":
                        test_calls += 1
                        if test_calls > _MAX_TEST_CALLS_PER_TASK:
                            raise RuntimeError(
                                f"SWE worker exceeded {_MAX_TEST_CALLS_PER_TASK} test calls on {task['id']}"
                            )
                        t_src = pub_reg if msg.get("regression") else task["smoke_test"]
                        ok, terr = _run_code_test(msg.get("code", ""), t_src)
                        _send_msg(proc, {"op": "test_result", "ok": ok, "error": terr})
                    elif op == "result":
                        res = msg
                        break
                    elif op == "error":
                        raise RuntimeError(f"SWE candidate harness failed on {task['id']}: {msg.get('error')}")
                    else:
                        raise RuntimeError(f"unexpected SWE worker op: {op!r}")

                passed, err = _run_code_test(res["patch"], task["full_test"])
                t_calls = int(res.get("tool_calls", 1))
                total_calls += t_calls
                total_n += 1
                ok_n += int(passed)
                if eff_scope == "dev":
                    dev_records.append({
                        "id": task["id"], "split": "dev", "passed": passed,
                        "tool_calls": t_calls, "error": err,
                    })

            _send_msg(proc, {"op": "quit"})
            proc.stdin.close()
            rc = proc.wait(timeout=15)
            err_thr.join(5)
            if rc != 0:
                raise RuntimeError(f"SWE worker exited with rc={rc}: {''.join(err_chunks).strip()[-400:]}")
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None and not pipe.closed:
                    pipe.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            err_thr.join(5)

    rate = ok_n / total_n if total_n else 0.0
    avg_calls = round(total_calls / total_n, 3) if total_n else 0.0
    if eff_scope == "dev":
        sec = {"dev_resolve_rate": round(rate, 4), "avg_tool_calls": avg_calls}
    else:
        sec = {"held_out_resolve_rate": round(rate, 4), "avg_tool_calls": avg_calls}
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "resolve_rate", "value": round(rate, 4)},
        "secondary": sec,
        "n": total_n,
        "not_judged": 0 if total_n else 1,
        "official": "success" if total_n else "not_judged",
        "task": ("success" if ok_n > 0 else "failure") if total_n else "unknown",
        "interval": _wilson95(ok_n, total_n),
    }
    if eff_scope == "dev":
        report = {"evaluation_scope": "dev", "dev_records": dev_records, "summary": metrics}
    else:
        report = {
            "evaluation_scope": "final_certification",
            "held_out_summary": {"split": "held_out", "n": total_n, "passed": ok_n, "resolve_rate": round(rate, 4)},
            "summary": metrics,
        }
    return metrics, report


if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    metrics, report = evaluate(job / config["inputs"], job / "data")
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    (out / "eval_report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
