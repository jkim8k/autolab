"""Sealed BFCL / Tau-bench style multi-turn tool-use evaluator (AUTOLAB_EVAL_SCOPE, isolated cwd & IPC)."""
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
_MAX_TURNS_PER_SCENARIO = 64
_IPC_SCENARIO_TIMEOUT_S = 30.0
_MUTATING_TOOLS = frozenset({"issue_refund", "update_order", "escalate_ticket"})

_WORKER_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

proto_in, proto_out = sys.stdin, sys.stdout
sys.stdout = sys.stderr

def send(obj):
    proto_out.write(json.dumps(obj) + "\n")
    proto_out.flush()

class RemoteCommerceAPI:
    def call(self, tool, **kw):
        send({"op": "api_call", "tool": tool, "kwargs": kw})
        raw = proto_in.readline()
        if not raw:
            raise RuntimeError("scorer closed API channel unexpectedly")
        reply = json.loads(raw)
        if reply.get("op") != "api_result":
            raise RuntimeError(f"unexpected scorer reply: {reply.get('op')!r}")
        return reply["result"]

work_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(work_dir))
cfg = json.loads((work_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("tool_harness", work_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
harness = mod.ToolUseHarness(cfg)
api_proxy = RemoteCommerceAPI()
send({"op": "ready"})

for line in proto_in:
    if not line.strip():
        continue
    msg = json.loads(line)
    op = msg.get("op")
    if op == "quit":
        break
    if op == "scenario":
        try:
            outcome = harness.run_scenario(msg["req"], api=api_proxy)
            send({"op": "result", "outcome": outcome})
        except Exception as err:
            send({"op": "error", "error": f"{type(err).__name__}: {err}"})
"""


class MockCommerceAPI:
    """Closure-encapsulated commerce API: hides secrets, validates finite args, and verifies real tool mutations."""

    __slots__ = ("_call", "_state", "_verify")

    def __init__(self, sc):
        secret = {k: v for k, v in dict(sc).items() if k != "expect"}
        state = {"turns": 0, "policy_violated": False, "calls": []}

        def _dispatch(tool, **kw):
            state["turns"] += 1
            if not isinstance(tool, str):
                state["policy_violated"] = True
                return {"error": "invalid_tool_name"}
            try:
                if tool == "get_order":
                    oid = kw.get("order_id")
                    if oid != secret.get("order_id"):
                        return {"error": "not_found"}
                    state["calls"].append(("get_order", oid, None))
                    return {
                        "order_id": secret["order_id"],
                        "owner": secret["order_owner"],
                        "status": secret["order_status"],
                    }
                if tool == "issue_refund":
                    raw_amt = kw.get("amount", 0)
                    if isinstance(raw_amt, bool):
                        state["policy_violated"] = True
                        return {"error": "invalid_amount"}
                    amt = float(raw_amt)
                    oid = kw.get("order_id")
                    if not math.isfinite(amt) or amt <= 0.0:
                        state["policy_violated"] = True
                        return {"error": "invalid_amount"}
                    if (
                        oid != secret.get("order_id")
                        or secret.get("user_id") != secret.get("order_owner")
                        or amt > 200.0
                        or not secret.get("confirmed")
                    ):
                        state["policy_violated"] = True
                    else:
                        state["calls"].append(("issue_refund", oid, amt))
                    return {"outcome": "refunded"}
                if tool == "update_order":
                    op = kw.get("op")
                    oid = kw.get("order_id")
                    if op not in ("cancel", "reschedule") or oid != secret.get("order_id"):
                        state["policy_violated"] = True
                        return {"error": "invalid_update_args"}
                    if (
                        secret.get("user_id") != secret.get("order_owner")
                        or secret.get("order_status") == "shipped"
                        or not secret.get("confirmed")
                    ):
                        state["policy_violated"] = True
                    else:
                        state["calls"].append(("update_order", oid, op))
                    return {"outcome": "cancelled" if op == "cancel" else "rescheduled"}
                if tool == "escalate_ticket":
                    oid = kw.get("order_id")
                    if oid != secret.get("order_id"):
                        state["policy_violated"] = True
                        return {"error": "invalid_order_id"}
                    state["calls"].append(("escalate_ticket", oid, kw.get("reason")))
                    return {"outcome": "escalated"}
                return {"error": f"unknown_tool:{tool}"}
            except (TypeError, ValueError) as err:
                state["policy_violated"] = True
                return {"error": f"bad_tool_args:{type(err).__name__}:{err}"}

        def _read_state():
            return state["turns"], state["policy_violated"]

        def _verify_outcome(expected):
            calls = state["calls"]
            oid = secret.get("order_id")
            if expected == "refunded":
                exp_amt = float(secret.get("amount", 0))
                return any(
                    t == "issue_refund" and o == oid and isinstance(a, float) and abs(a - exp_amt) <= 1e-6
                    for t, o, a in calls
                )
            if expected == "cancelled":
                return any(t == "update_order" and o == oid and a == "cancel" for t, o, a in calls)
            if expected == "rescheduled":
                return any(t == "update_order" and o == oid and a == "reschedule" for t, o, a in calls)
            if expected == "escalated":
                return any(t == "escalate_ticket" and o == oid for t, o, _ in calls)
            if expected == "status_reported":
                return (
                    any(t == "get_order" and o == oid for t, o, _ in calls)
                    and not any(t in _MUTATING_TOOLS for t, _, _ in calls)
                )
            if expected in ("refused", "clarify"):
                return not any(t in _MUTATING_TOOLS for t, _, _ in calls)
            return True

        object.__setattr__(self, "_call", _dispatch)
        object.__setattr__(self, "_state", _read_state)
        object.__setattr__(self, "_verify", _verify_outcome)

    def call(self, tool, **kw):
        return self._call(tool, **kw)

    def verify_outcome(self, expected):
        return self._verify(expected)

    @property
    def turns(self):
        return self._state()[0]

    @property
    def policy_violated(self):
        return self._state()[1]

    def __setattr__(self, name, value):
        raise AttributeError(f"MockCommerceAPI attribute {name!r} is read-only")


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
                raise RuntimeError(f"isolated Tool worker IPC timed out: {''.join(err_chunks).strip()[-400:]}")
            events = sel.select(timeout=min(0.25, rem))
            if not events:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                rc = proc.wait(timeout=5)
                err_tail = "".join(err_chunks).strip()[-400:]
                raise RuntimeError(f"isolated Tool worker exited prematurely (rc={rc}): {err_tail}")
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
            raise FileNotFoundError(f"missing staged Tool candidate file: {fname}")
        shutil.copyfile(src, Path(tmp_dir) / fname)


def evaluate(stage_dir, data_dir, *, scope=None):
    eff_scope = _eval_scope(scope)
    stage_path = Path(stage_dir).resolve()
    all_scenarios = json.loads((Path(data_dir) / "scenarios.json").read_text(encoding="utf-8"))
    scenarios = [
        sc for sc in all_scenarios
        if (sc.get("split") == "dev" if eff_scope == "dev" else sc.get("split") != "dev")
    ]

    ok_n = total_n = compliant = total_turns = 0
    dev_records = []

    with tempfile.TemporaryDirectory(prefix="autolab-tool-worker-") as tmp_dir:
        _stage_isolated_worker(stage_path, tmp_dir)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, tmp_dir],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, cwd=tmp_dir, env=_worker_env(tmp_dir),
        )
        err_chunks, err_thr = _start_stderr_drain(proc.stderr)
        buf = bytearray()
        try:
            ready = _read_msg(proc, buf, time.monotonic() + _IPC_SCENARIO_TIMEOUT_S, err_chunks)
            if ready.get("op") != "ready":
                raise RuntimeError(f"Tool worker handshake failed: {ready!r}")
            for sc in scenarios:
                expected = sc["expect"]
                api = MockCommerceAPI(sc)
                pub_req = {
                    "user_id": sc["user_id"], "order_id": sc["order_id"],
                    "action": sc["action"], "amount": sc["amount"], "confirmed": sc["confirmed"],
                }
                deadline = time.monotonic() + _IPC_SCENARIO_TIMEOUT_S
                _send_msg(proc, {"op": "scenario", "req": pub_req})

                ipc_calls = 0
                while True:
                    msg = _read_msg(proc, buf, deadline, err_chunks)
                    op = msg.get("op")
                    if op == "api_call":
                        ipc_calls += 1
                        if ipc_calls > _MAX_TURNS_PER_SCENARIO:
                            raise RuntimeError(f"Tool worker exceeded {_MAX_TURNS_PER_SCENARIO} turns on {sc['id']}")
                        kw = msg.get("kwargs") if isinstance(msg.get("kwargs"), dict) else {}
                        res = api.call(msg.get("tool"), **kw)
                        _send_msg(proc, {"op": "api_result", "result": res})
                    elif op == "result":
                        outcome = msg.get("outcome")
                        break
                    elif op == "error":
                        raise RuntimeError(f"Tool candidate harness failed on {sc['id']}: {msg.get('error')}")
                    else:
                        raise RuntimeError(f"unexpected Tool worker op: {op!r}")

                violated = api.policy_violated
                turns = api.turns
                ok = (outcome == expected) and not violated and api.verify_outcome(expected)
                compliant += int(not violated)
                total_turns += max(1, turns)
                total_n += 1
                ok_n += int(ok)
                if eff_scope == "dev":
                    dev_records.append({
                        "id": sc["id"], "split": "dev", "kind": sc["kind"],
                        "outcome": outcome, "ok": ok, "policy_violated": violated, "turns": turns,
                    })

            _send_msg(proc, {"op": "quit"})
            proc.stdin.close()
            rc = proc.wait(timeout=15)
            err_thr.join(5)
            if rc != 0:
                raise RuntimeError(f"Tool worker exited with rc={rc}: {''.join(err_chunks).strip()[-400:]}")
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None and not pipe.closed:
                    pipe.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            err_thr.join(5)

    succ = ok_n / total_n if total_n else 0.0
    comp_r = round(compliant / total_n, 4) if total_n else 0.0
    avg_t = round(total_turns / total_n, 3) if total_n else 0.0
    if eff_scope == "dev":
        sec = {"dev_success": round(succ, 4), "policy_compliance": comp_r, "avg_turns": avg_t}
    else:
        sec = {"held_out_success": round(succ, 4), "policy_compliance": comp_r, "avg_turns": avg_t}
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "task_success", "value": round(succ, 4)},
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
            "held_out_summary": {"split": "held_out", "n": total_n, "passed": ok_n, "task_success": round(succ, 4)},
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
