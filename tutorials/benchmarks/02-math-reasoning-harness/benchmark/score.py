"""Sealed GSM8K/MATH-style evaluator (AUTOLAB_EVAL_SCOPE dev vs final_certification, isolated cwd)."""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_SAFE_ENV_KEYS = (
    "PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "SYSTEMROOT", "COMSPEC",
)

_WORKER_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

proto_out = sys.stdout
sys.stdout = sys.stderr

work_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(work_dir))
cfg = json.loads((work_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("math_harness", work_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
harness = mod.MathReasonerHarness(cfg)

pub_prompts = json.loads(sys.stdin.read())
results = [harness.solve(p) for p in pub_prompts]
proto_out.write(json.dumps(results))
proto_out.flush()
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


def _wilson95(hits, n):
    if n <= 0:
        return None
    rate, z = hits / n, 1.96
    denom = 1.0 + z * z / n
    centre = (rate + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / denom
    return {"kind": "wilson95", "low": max(0.0, round(centre - half, 4)), "high": min(1.0, round(centre + half, 4))}


def _stage_isolated_worker(stage_path, tmp_dir):
    for fname in ("harness.py", "harness_config.json"):
        src = stage_path / fname
        if not src.is_file():
            raise FileNotFoundError(f"missing staged Math candidate file: {fname}")
        shutil.copyfile(src, Path(tmp_dir) / fname)


def evaluate(stage_dir, data_dir, *, scope=None):
    eff_scope = _eval_scope(scope)
    stage_path = Path(stage_dir).resolve()
    all_items = json.loads((Path(data_dir) / "problems.json").read_text(encoding="utf-8"))
    items = [
        item for item in all_items
        if (item.get("split") == "dev" if eff_scope == "dev" else item.get("split") != "dev")
    ]
    public_items = [
        {
            "id": item["id"], "question": item["question"],
            "expression": item["expression"], "shortcut_guess": item["shortcut_guess"],
            "bounds": item["bounds"],
        }
        for item in items
    ]
    with tempfile.TemporaryDirectory(prefix="autolab-math-worker-") as tmp_dir:
        _stage_isolated_worker(stage_path, tmp_dir)
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, tmp_dir],
            input=json.dumps(public_items),
            capture_output=True, text=True, cwd=tmp_dir, env=_worker_env(tmp_dir), timeout=120,
        )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"isolated Math worker failed (rc={proc.returncode}): {err_tail}")
    results = json.loads(proc.stdout)
    if not isinstance(results, list) or len(results) != len(items):
        got = len(results) if isinstance(results, list) else type(results)
        raise RuntimeError(f"isolated Math worker returned {got} for {len(items)} items")

    ok_n = total_n = verified = 0
    dev_records = []
    for item, res in zip(items, results):
        res = res if isinstance(res, dict) else {}
        pred = res.get("answer")
        ok = (
            isinstance(pred, (int, float))
            and not isinstance(pred, bool)
            and math.isfinite(float(pred))
            and abs(float(pred) - float(item["answer"])) <= 1e-4
        )
        verified += int(bool(res.get("verified")))
        total_n += 1
        ok_n += int(ok)
        if eff_scope == "dev":
            dev_records.append({
                "id": item["id"], "split": "dev", "pred": pred,
                "ok": ok, "verified": bool(res.get("verified")),
            })

    acc = ok_n / total_n if total_n else 0.0
    ver_r = round(verified / total_n, 4) if total_n else 0.0
    if eff_scope == "dev":
        sec = {"dev_accuracy": round(acc, 4), "verified_ratio": ver_r}
    else:
        sec = {"perturbed_accuracy": round(acc, 4), "verified_ratio": ver_r}
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy", "value": round(acc, 4)},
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
            "held_out_summary": {"split": "perturbed", "n": total_n, "passed": ok_n, "accuracy": round(acc, 4)},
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
