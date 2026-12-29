"""Sealed SWE-bench style evaluator (dev + held_out split & generalization_gap)."""
import importlib.util
import json
import math
import os
from pathlib import Path


def _run_code_test(code_str, test_str):
    ns = {}
    try:
        exec(compile(code_str, "<patch>", "exec"), ns, ns)
        exec(compile(test_str, "<test>", "exec"), ns, ns)
        return True, None
    except Exception as err:
        return False, f"{type(err).__name__}: {err}"


def evaluate(stage_dir, data_dir):
    cfg = json.loads((Path(stage_dir) / "harness_config.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("swe_harness", Path(stage_dir) / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    harness = mod.SWECodingHarness(cfg)
    tasks = json.loads((Path(data_dir) / "tasks.json").read_text(encoding="utf-8"))

    dev_ok = dev_n = ho_ok = ho_n = 0
    total_calls = 0
    records = []
    for task in tasks:
        # Expose issue, buggy_code, smoke_test (and full_test ONLY through the verifier sandbox callback)
        def test_runner(code_str, regression=False):
            return _run_code_test(code_str, task["full_test"] if regression else task["smoke_test"])

        res = harness.solve_task(
            {
                "id": task["id"],
                "title": task["title"],
                "issue": task["issue"],
                "buggy_code": task["buggy_code"],
                "candidates": [
                    {"id": f"{task['id']}-cand-{idx + 1}", "code": c["code"]}
                    for idx, c in enumerate(task["candidates"])
                ],
            },
            test_runner=test_runner,
        )
        passed, err = _run_code_test(res["patch"], task["full_test"])
        total_calls += int(res.get("tool_calls", 1))
        if task["split"] == "dev":
            dev_n += 1
            dev_ok += int(passed)
        else:
            ho_n += 1
            ho_ok += int(passed)
        records.append({
            "id": task["id"], "split": task["split"], "passed": passed,
            "tool_calls": int(res.get("tool_calls", 1)), "error": err,
        })

    n = dev_n + ho_n
    hits = dev_ok + ho_ok
    rate = hits / n if n else 0.0
    dev_r = dev_ok / dev_n if dev_n else 0.0
    ho_r = ho_ok / ho_n if ho_n else 0.0
    z = 1.96
    centre = (hits + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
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
