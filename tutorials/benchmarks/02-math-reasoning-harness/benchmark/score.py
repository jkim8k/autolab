"""Sealed GSM8K/MATH-style evaluator measuring original vs perturbed generalization."""
import importlib.util
import json
import math
import os
from pathlib import Path


def evaluate(stage_dir, data_dir):
    cfg = json.loads((Path(stage_dir) / "harness_config.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("math_harness", Path(stage_dir) / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    harness = mod.MathReasonerHarness(cfg)
    items = json.loads((Path(data_dir) / "problems.json").read_text(encoding="utf-8"))

    dev_ok = dev_n = pert_ok = pert_n = verified = 0
    records = []
    for item in items:
        res = harness.solve({
            "id": item["id"], "question": item["question"],
            "expression": item["expression"], "shortcut_guess": item["shortcut_guess"],
            "bounds": item["bounds"],
        })
        pred = res.get("answer")
        ok = isinstance(pred, (int, float)) and abs(float(pred) - float(item["answer"])) <= 1e-4
        verified += int(bool(res.get("verified")))
        if item["split"] == "dev":
            dev_n += 1
            dev_ok += int(ok)
        else:
            pert_n += 1
            pert_ok += int(ok)
        records.append({"id": item["id"], "split": item["split"], "pred": pred, "ok": ok, "verified": bool(res.get("verified"))})

    n = dev_n + pert_n
    hits = dev_ok + pert_ok
    acc = hits / n if n else 0.0
    dev_a = dev_ok / dev_n if dev_n else 0.0
    pert_a = pert_ok / pert_n if pert_n else 0.0
    z = 1.96
    centre = (hits + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(acc * (1.0 - acc) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy", "value": round(acc, 4)},
        "secondary": {
            "dev_accuracy": round(dev_a, 4),
            "perturbed_accuracy": round(pert_a, 4),
            "generalization_gap": round(dev_a - pert_a, 4),
            "verified_ratio": round(verified / n, 4) if n else 0.0,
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
