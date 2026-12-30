"""Sealed GSM8K/MATH-style evaluator measuring original vs perturbed generalization (subprocess-isolated)."""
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

_WORKER_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

proto_out = sys.stdout
sys.stdout = sys.stderr

stage_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(stage_dir))
cfg = json.loads((stage_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("math_harness", stage_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
harness = mod.MathReasonerHarness(cfg)

pub_prompts = json.loads(sys.stdin.read())
results = [harness.solve(p) for p in pub_prompts]
proto_out.write(json.dumps(results))
proto_out.flush()
"""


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


def evaluate(stage_dir, data_dir):
    stage_path = Path(stage_dir).resolve()
    items = json.loads((Path(data_dir) / "problems.json").read_text(encoding="utf-8"))
    public_items = [
        {
            "id": item["id"], "question": item["question"],
            "expression": item["expression"], "shortcut_guess": item["shortcut_guess"],
            "bounds": item["bounds"],
        }
        for item in items
    ]
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, str(stage_path)],
        input=json.dumps(public_items),
        capture_output=True, text=True, cwd=str(stage_path), env=_worker_env(), timeout=120,
    )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"isolated Math worker failed (rc={proc.returncode}): {err_tail}")
    results = json.loads(proc.stdout)
    if not isinstance(results, list) or len(results) != len(items):
        raise RuntimeError(f"isolated Math worker returned {len(results) if isinstance(results, list) else type(results)} for {len(items)} items")

    dev_ok = dev_n = pert_ok = pert_n = verified = 0
    dev_records = []
    for item, res in zip(items, results):
        res = res if isinstance(res, dict) else {}
        pred = res.get("answer")
        ok = isinstance(pred, (int, float)) and not isinstance(pred, bool) and abs(float(pred) - float(item["answer"])) <= 1e-4
        verified += int(bool(res.get("verified")))
        if item["split"] == "dev":
            dev_n += 1
            dev_ok += int(ok)
            dev_records.append({
                "id": item["id"], "split": "dev", "pred": pred,
                "ok": ok, "verified": bool(res.get("verified")),
            })
        else:
            pert_n += 1
            pert_ok += int(ok)

    n = dev_n + pert_n
    hits = dev_ok + pert_ok
    acc = hits / n if n else 0.0
    dev_a = dev_ok / dev_n if dev_n else 0.0
    pert_a = pert_ok / pert_n if pert_n else 0.0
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
        "not_judged": 0 if n else 1,
        "official": "success" if n else "not_judged",
        "task": ("success" if hits > 0 else "failure") if n else "unknown",
        "interval": _wilson95(hits, n),
    }
    report = {
        "dev_records": dev_records,
        "held_out_summary": {"split": "perturbed", "n": pert_n, "passed": pert_ok, "accuracy": round(pert_a, 4)},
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
