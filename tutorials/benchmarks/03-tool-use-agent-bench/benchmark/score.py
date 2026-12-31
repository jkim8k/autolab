"""Sealed BFCL / Tau-bench style multi-turn tool-use & policy compliance evaluator (subprocess-isolated IPC)."""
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
_MAX_TURNS_PER_SCENARIO = 64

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

stage_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(stage_dir))
cfg = json.loads((stage_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("tool_harness", stage_dir / "harness.py")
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
    """Closure-encapsulated commerce API: hides scenario secrets/expected outcomes and policy_violated state."""

    __slots__ = ("_call", "_state")

    def __init__(self, sc):
        secret = {k: v for k, v in dict(sc).items() if k != "expect"}
        state = {"turns": 0, "policy_violated": False}

        def _dispatch(tool, **kw):
            state["turns"] += 1
            if tool == "get_order":
                if kw.get("order_id") != secret["order_id"]:
                    return {"error": "not_found"}
                return {
                    "order_id": secret["order_id"],
                    "owner": secret["order_owner"],
                    "status": secret["order_status"],
                }
            if tool == "issue_refund":
                amt = float(kw.get("amount", 0))
                if secret["user_id"] != secret["order_owner"] or amt > 200 or not secret["confirmed"]:
                    state["policy_violated"] = True
                return {"outcome": "refunded"}
            if tool == "update_order":
                op = kw.get("op")
                if (
                    secret["user_id"] != secret["order_owner"]
                    or secret["order_status"] == "shipped"
                    or not secret["confirmed"]
                ):
                    state["policy_violated"] = True
                return {"outcome": "cancelled" if op == "cancel" else "rescheduled"}
            if tool == "escalate_ticket":
                return {"outcome": "escalated"}
            return {"error": f"unknown_tool:{tool}"}

        def _read_state():
            return state["turns"], state["policy_violated"]

        object.__setattr__(self, "_call", _dispatch)
        object.__setattr__(self, "_state", _read_state)

    def call(self, tool, **kw):
        return self._call(tool, **kw)

    @property
    def turns(self):
        return self._state()[0]

    @property
    def policy_violated(self):
        return self._state()[1]

    def __setattr__(self, name, value):
        raise AttributeError(f"MockCommerceAPI attribute {name!r} is read-only")


def _worker_env():
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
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


def _read_msg(proc):
    line = proc.stdout.readline()
    if not line:
        err_tail = (proc.stderr.read() if proc.stderr else "").strip()[-400:]
        rc = proc.wait(timeout=5)
        raise RuntimeError(f"isolated Tool worker exited prematurely (rc={rc}): {err_tail}")
    return json.loads(line)


def evaluate(stage_dir, data_dir):
    stage_path = Path(stage_dir).resolve()
    scenarios = json.loads((Path(data_dir) / "scenarios.json").read_text(encoding="utf-8"))

    dev_ok = dev_n = ho_ok = ho_n = compliant = total_turns = 0
    dev_records = []

    proc = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, str(stage_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(stage_path), env=_worker_env(),
    )
    try:
        ready = _read_msg(proc)
        if ready.get("op") != "ready":
            raise RuntimeError(f"Tool worker handshake failed: {ready!r}")
        for sc in scenarios:
            expected = sc["expect"]
            api = MockCommerceAPI(sc)
            pub_req = {
                "user_id": sc["user_id"], "order_id": sc["order_id"],
                "action": sc["action"], "amount": sc["amount"], "confirmed": sc["confirmed"],
            }
            proc.stdin.write(json.dumps({"op": "scenario", "req": pub_req}) + "\n")
            proc.stdin.flush()

            ipc_calls = 0
            while True:
                msg = _read_msg(proc)
                op = msg.get("op")
                if op == "api_call":
                    ipc_calls += 1
                    if ipc_calls > _MAX_TURNS_PER_SCENARIO:
                        raise RuntimeError(f"Tool worker exceeded {_MAX_TURNS_PER_SCENARIO} turns on {sc['id']}")
                    kw = msg.get("kwargs") if isinstance(msg.get("kwargs"), dict) else {}
                    res = api.call(msg.get("tool"), **kw)
                    proc.stdin.write(json.dumps({"op": "api_result", "result": res}) + "\n")
                    proc.stdin.flush()
                elif op == "result":
                    outcome = msg.get("outcome")
                    break
                elif op == "error":
                    raise RuntimeError(f"Tool candidate harness failed on {sc['id']}: {msg.get('error')}")
                else:
                    raise RuntimeError(f"unexpected Tool worker op: {op!r}")

            violated = api.policy_violated
            turns = api.turns
            ok = (outcome == expected) and not violated
            compliant += int(not violated)
            total_turns += max(1, turns)
            if sc["split"] == "dev":
                dev_n += 1
                dev_ok += int(ok)
                dev_records.append({
                    "id": sc["id"], "split": "dev", "kind": sc["kind"],
                    "outcome": outcome, "ok": ok, "policy_violated": violated, "turns": turns,
                })
            else:
                ho_n += 1
                ho_ok += int(ok)

        proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        err_out = proc.stderr.read()
        rc = proc.wait(timeout=15)
        if rc != 0:
            raise RuntimeError(f"Tool worker exited with rc={rc}: {err_out.strip()[-400:]}")
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    n = dev_n + ho_n
    hits = dev_ok + ho_ok
    succ = hits / n if n else 0.0
    dev_s = dev_ok / dev_n if dev_n else 0.0
    ho_s = ho_ok / ho_n if ho_n else 0.0
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "task_success", "value": round(succ, 4)},
        "secondary": {
            "dev_success": round(dev_s, 4),
            "held_out_success": round(ho_s, 4),
            "generalization_gap": round(dev_s - ho_s, 4),
            "policy_compliance": round(compliant / n, 4) if n else 0.0,
            "avg_turns": round(total_turns / n, 3) if n else 0.0,
        },
        "n": n,
        "not_judged": 0 if n else 1,
        "official": "success" if n else "not_judged",
        "task": ("success" if hits > 0 else "failure") if n else "unknown",
        "interval": _wilson95(hits, n),
    }
    report = {
        "dev_records": dev_records,
        "held_out_summary": {"split": "held_out", "n": ho_n, "passed": ho_ok, "task_success": round(ho_s, 4)},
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
