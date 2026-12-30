"""Sealed SWE-bench style evaluator (dev/held_out split, subprocess-isolated candidate & code execution)."""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

_SAFE_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "SYSTEMROOT", "COMSPEC",
)
_EXEC_ENV_KEYS = ("PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "COMSPEC")
_MAX_TEST_CALLS_PER_TASK = 64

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

stage_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(stage_dir))
cfg = json.loads((stage_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("swe_harness", stage_dir / "harness.py")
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


def _worker_env():
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    for k, v in os.environ.items():
        if k.startswith("AUTOLAB_HARNESS_"):
            env[k] = v
    return env


def _exec_env():
    return {k: os.environ[k] for k in _EXEC_ENV_KEYS if k in os.environ}


def _run_code_test(code_str, test_str):
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _CODE_EXEC_SCRIPT],
            input=json.dumps({"code": str(code_str), "test": str(test_str)}),
            capture_output=True, text=True, env=_exec_env(), timeout=10,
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


def _read_msg(proc):
    line = proc.stdout.readline()
    if not line:
        err_tail = (proc.stderr.read() if proc.stderr else "").strip()[-400:]
        rc = proc.wait(timeout=5)
        raise RuntimeError(f"isolated SWE worker exited prematurely (rc={rc}): {err_tail}")
    return json.loads(line)


def evaluate(stage_dir, data_dir):
    stage_path = Path(stage_dir).resolve()
    tasks = json.loads((Path(data_dir) / "tasks.json").read_text(encoding="utf-8"))

    dev_ok = dev_n = ho_ok = ho_n = 0
    total_calls = 0
    dev_records = []

    proc = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, str(stage_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(stage_path), env=_worker_env(),
    )
    try:
        ready = _read_msg(proc)
        if ready.get("op") != "ready":
            raise RuntimeError(f"SWE worker handshake failed: {ready!r}")
        for task in tasks:
            # Expose ONLY public problem fields + public smoke/dev_regression tests via IPC;
            # sealed full_test never crosses into the candidate worker process.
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
            proc.stdin.write(json.dumps({"op": "solve", "task": pub_task}) + "\n")
            proc.stdin.flush()

            test_calls = 0
            while True:
                msg = _read_msg(proc)
                op = msg.get("op")
                if op == "test":
                    test_calls += 1
                    if test_calls > _MAX_TEST_CALLS_PER_TASK:
                        raise RuntimeError(f"SWE worker exceeded {_MAX_TEST_CALLS_PER_TASK} test calls on {task['id']}")
                    ok, terr = _run_code_test(msg.get("code", ""), pub_reg if msg.get("regression") else task["smoke_test"])
                    proc.stdin.write(json.dumps({"op": "test_result", "ok": ok, "error": terr}) + "\n")
                    proc.stdin.flush()
                elif op == "result":
                    res = msg
                    break
                elif op == "error":
                    raise RuntimeError(f"SWE candidate harness failed on {task['id']}: {msg.get('error')}")
                else:
                    raise RuntimeError(f"unexpected SWE worker op: {op!r}")

            passed, err = _run_code_test(res["patch"], task["full_test"])
            total_calls += int(res.get("tool_calls", 1))
            if task["split"] == "dev":
                dev_n += 1
                dev_ok += int(passed)
                dev_records.append({
                    "id": task["id"], "split": "dev", "passed": passed,
                    "tool_calls": int(res.get("tool_calls", 1)), "error": err,
                })
            else:
                ho_n += 1
                ho_ok += int(passed)

        proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        err_out = proc.stderr.read()
        rc = proc.wait(timeout=15)
        if rc != 0:
            raise RuntimeError(f"SWE worker exited with rc={rc}: {err_out.strip()[-400:]}")
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    n = dev_n + ho_n
    hits = dev_ok + ho_ok
    rate = hits / n if n else 0.0
    dev_r = dev_ok / dev_n if dev_n else 0.0
    ho_r = ho_ok / ho_n if ho_n else 0.0
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "resolve_rate", "value": round(rate, 4)},
        "secondary": {
            "dev_resolve_rate": round(dev_r, 4),
            "held_out_resolve_rate": round(ho_r, 4),
            "generalization_gap": round(dev_r - ho_r, 4),
            "avg_tool_calls": round(total_calls / n, 3) if n else 0.0,
        },
        "n": n,
        "not_judged": 0 if n else 1,
        "official": "success" if n else "not_judged",
        "task": ("success" if hits > 0 else "failure") if n else "unknown",
        "interval": _wilson95(hits, n),
    }
    report = {
        "dev_records": dev_records,
        "held_out_summary": {"split": "held_out", "n": ho_n, "passed": ho_ok, "resolve_rate": round(ho_r, 4)},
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
