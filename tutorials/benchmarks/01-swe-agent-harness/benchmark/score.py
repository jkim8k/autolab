"""Sealed SWE-bench style evaluator (AUTOLAB_EVAL_SCOPE dev vs final_certification, isolated cwd & IPC)."""
import collections
import json
import math
import os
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
import json, sys
payload = json.loads(sys.stdin.read())
ns = {}
try:
    exec(compile(payload["code"], "<patch>", "exec"), ns, ns)
    exec(compile(payload["test"], "<test>", "exec"), ns, ns)
    out = {"ok": True, "error": None}
except Exception as err:
    out = {"ok": False, "error": f"{type(err).__name__}: {err}"}
sys.stdout.write(json.dumps(out))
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
    with tempfile.TemporaryDirectory(prefix="autolab-swe-exec-") as td:
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _CODE_EXEC_SCRIPT],
                input=json.dumps({"code": str(code_str), "test": str(test_str)}),
                capture_output=True, text=True, cwd=td, env=_exec_env(td), timeout=10,
            )
        except subprocess.TimeoutExpired as err:
            return False, f"TimeoutExpired: {err}"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-240:]
        return False, f"SubprocessError(rc={proc.returncode}): {tail}"
    try:
        doc = json.loads(proc.stdout)
        return bool(doc.get("ok")), doc.get("error")
    except ValueError as err:
        return False, f"InvalidTestOutput: {err}"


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
