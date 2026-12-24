"""Multi-evaluator sealed benchmark grader: scores the same sealed policy.json under strict and lenient rules."""
import json
import math
import os
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
mode = config["evaluator"]

policy = {"enforce_json": False, "normalize_units": False, "margin": 0.6, "bias": 0.05}
if config["inputs"]:
    policy = json.loads((job / config["inputs"] / "policy.json").read_text(encoding="utf-8"))

cases = json.loads((job / "data" / "cases.json").read_text(encoding="utf-8"))
passed = 0
formatted = 0
for case in cases:
    err = abs(case["difficulty"] * (0.4 + policy["margin"]) + policy["bias"])
    json_ok = (not case["needs_json"]) or bool(policy["enforce_json"])
    unit_ok = (not case["needs_unit"]) or bool(policy["normalize_units"])
    if json_ok and unit_ok:
        formatted += 1
    if mode == "strict":
        ok = json_ok and unit_ok and (err <= case["tolerance"])
    else:
        ok = err <= max(case["tolerance"] * 2.0, 0.08)
    if ok:
        passed += 1

n = len(cases)
rate = passed / n
z = 1.96
centre = (passed + z * z / 2.0) / (n + z * z)
half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)

Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
    "schema": "autolab.metrics.v1",
    "primary": {"name": "pass_rate", "value": rate},
    "secondary": {"format_rate": formatted / n},
    "n": n,
    "not_judged": 0,
    "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
}), encoding="utf-8")
