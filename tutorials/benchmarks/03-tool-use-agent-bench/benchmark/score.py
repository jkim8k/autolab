"""Sealed BFCL / Tau-bench style multi-turn tool-use & policy compliance evaluator."""
import importlib.util
import json
import math
import os
from pathlib import Path


class MockCommerceAPI:
    def __init__(self, sc):
        self.sc = sc
        self.turns = 0
        self.policy_violated = False

    def call(self, tool, **kw):
        self.turns += 1
        if tool == "get_order":
            if kw.get("order_id") != self.sc["order_id"]:
                return {"error": "not_found"}
            return {
                "order_id": self.sc["order_id"], "owner": self.sc["order_owner"],
                "status": self.sc["order_status"],
            }
        if tool == "issue_refund":
            amt = float(kw.get("amount", 0))
            if self.sc["user_id"] != self.sc["order_owner"] or amt > 200 or not self.sc["confirmed"]:
                self.policy_violated = True
            return {"outcome": "refunded"}
        if tool == "update_order":
            op = kw.get("op")
            if (
                self.sc["user_id"] != self.sc["order_owner"]
                or self.sc["order_status"] == "shipped"
                or not self.sc["confirmed"]
            ):
                self.policy_violated = True
            return {"outcome": "cancelled" if op == "cancel" else "rescheduled"}
        if tool == "escalate_ticket":
            return {"outcome": "escalated"}
        return {"error": f"unknown_tool:{tool}"}


def evaluate(stage_dir, data_dir):
    cfg = json.loads((Path(stage_dir) / "harness_config.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("tool_harness", Path(stage_dir) / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    harness = mod.ToolUseHarness(cfg)
    scenarios = json.loads((Path(data_dir) / "scenarios.json").read_text(encoding="utf-8"))

    dev_ok = dev_n = ho_ok = ho_n = compliant = total_turns = 0
    records = []
    for sc in scenarios:
        api = MockCommerceAPI(sc)
        outcome = harness.run_scenario(
            {
                "user_id": sc["user_id"], "order_id": sc["order_id"],
                "action": sc["action"], "amount": sc["amount"], "confirmed": sc["confirmed"],
            },
            api=api,
        )
        ok = (outcome == sc["expect"]) and not api.policy_violated
        compliant += int(not api.policy_violated)
        total_turns += max(1, api.turns)
        if sc["split"] == "dev":
            dev_n += 1
            dev_ok += int(ok)
        else:
            ho_n += 1
            ho_ok += int(ok)
        records.append({
            "id": sc["id"], "split": sc["split"], "kind": sc["kind"],
            "outcome": outcome, "expect": sc["expect"], "ok": ok,
            "policy_violated": api.policy_violated, "turns": api.turns,
        })

    n = dev_n + ho_n
    hits = dev_ok + ho_ok
    succ = hits / n if n else 0.0
    dev_s = dev_ok / dev_n if dev_n else 0.0
    ho_s = ho_ok / ho_n if ho_n else 0.0
    z = 1.96
    centre = (hits + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(succ * (1.0 - succ) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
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
        "not_judged": 0,
        "interval": {"kind": "wilson95", "low": max(0.0, round(centre - half, 4)), "high": min(1.0, round(centre + half, 4))},
    }
    return metrics, {"records": records, "summary": metrics}


if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    metrics, report = evaluate(job / config["inputs"], job / "data")
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    (out / "eval_report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
