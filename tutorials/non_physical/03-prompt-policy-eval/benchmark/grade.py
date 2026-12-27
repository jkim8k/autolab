"""Multi-evaluator sealed benchmark grader for non_physical/03-prompt-policy-eval.

# SWAP POINT: Replace grade_case(case, policy, mode) or evaluate(stage_dir, data_dir, mode) for your eval suite.
"""
import json
import math
import os
from pathlib import Path


def grade_case(case, policy, mode):
    """Return (passed, formatted) for one benchmark case under strict or lenient grading."""
    err = abs(case["difficulty"] * (0.4 + policy["margin"]) + policy["bias"])
    json_ok = (not case["needs_json"]) or bool(policy["enforce_json"])
    unit_ok = (not case["needs_unit"]) or bool(policy["normalize_units"])
    formatted = json_ok and unit_ok
    if mode == "strict":
        ok = formatted and (err <= case["tolerance"])
    else:
        ok = err <= max(case["tolerance"] * 2.0, 0.08)
    return ok, formatted


def evaluate(stage_dir, data_dir, mode="strict"):
    """Score a sealed policy.json against held-out data/cases.json under strict or lenient rules."""
    policy = {"enforce_json": False, "normalize_units": False, "margin": 0.6, "bias": 0.05}
    if stage_dir is not None:
        policy = json.loads((Path(stage_dir) / "policy.json").read_text(encoding="utf-8"))
    cases = json.loads((Path(data_dir) / "cases.json").read_text(encoding="utf-8"))
    passed = 0
    formatted = 0
    for case in cases:
        ok, fmt = grade_case(case, policy, mode)
        if fmt:
            formatted += 1
        if ok:
            passed += 1
    n = len(cases)
    rate = passed / n
    z = 1.96
    centre = (passed + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
    return {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "pass_rate", "value": rate},
        "secondary": {"format_rate": formatted / n},
        "n": n,
        "not_judged": 0,
        "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
    }


if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    stage_dir = (job / config["inputs"]) if config.get("inputs") else None
    metrics = evaluate(stage_dir, job / "data", config["evaluator"])
    Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
