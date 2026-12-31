"""Sealed HotpotQA-style multi-hop RAG & groundedness evaluator (Unicode-aware, Student-t95, subprocess-isolated)."""
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

_TOK_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_SAFE_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "SYSTEMROOT", "COMSPEC",
)
_T95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706, 6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314, 16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930,
    20: 2.0860, 21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595, 26: 2.0555, 27: 2.0518, 28: 2.0484,
    29: 2.0452,
}

_WORKER_SCRIPT = r"""
import importlib.util, json, sys
from pathlib import Path

proto_out = sys.stdout
sys.stdout = sys.stderr

stage_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(stage_dir))
cfg = json.loads((stage_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("rag_harness", stage_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

payload = json.loads(sys.stdin.read())
harness = mod.MultiHopRAGHarness(cfg, payload["corpus"])
results = [harness.answer(q) for q in payload["questions"]]
proto_out.write(json.dumps(results))
proto_out.flush()
"""


def _worker_env():
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    for k, v in os.environ.items():
        if k.startswith("AUTOLAB_HARNESS_"):
            env[k] = v
    return env


def _toks(text):
    return _TOK_RE.findall((text or "").lower())


def _token_f1(pred, gold):
    pt, gt = _toks(pred), _toks(gold)
    if not pt and not gt:
        return 1.0
    if not pt or not gt:
        return 0.0
    common = 0
    g_copy = list(gt)
    for t in pt:
        if t in g_copy:
            common += 1
            g_copy.remove(t)
    if not common:
        return 0.0
    prec, rec = common / len(pt), common / len(gt)
    return 2 * prec * rec / (prec + rec)


def _t95_interval(vals):
    n = len(vals)
    if n < 2:
        return None
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    crit = _T95.get(n - 1, 1.96)
    half = crit * math.sqrt(max(0.0, var)) / math.sqrt(n)
    return {"kind": "t95", "low": max(0.0, round(mean - half, 4)), "high": min(1.0, round(mean + half, 4))}


def evaluate(stage_dir, data_dir):
    stage_path = Path(stage_dir).resolve()
    bundle = json.loads((Path(data_dir) / "corpus_qa.json").read_text(encoding="utf-8"))
    corpus = bundle["corpus"]
    questions = bundle["questions"]
    by_id = {doc["doc_id"]: set(_toks(doc["text"])) for doc in corpus}

    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, str(stage_path)],
        input=json.dumps({"corpus": corpus, "questions": [item["q"] for item in questions]}),
        capture_output=True, text=True, cwd=str(stage_path), env=_worker_env(), timeout=120,
    )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"isolated RAG worker failed (rc={proc.returncode}): {err_tail}")
    results = json.loads(proc.stdout)
    if not isinstance(results, list) or len(results) != len(questions):
        raise RuntimeError(
            f"isolated RAG worker returned {len(results) if isinstance(results, list) else type(results)} for {len(questions)} questions"
        )

    dev_scores, ho_scores = [], []
    grounded = ungrounded = 0
    dev_records = []
    for item, res in zip(questions, results):
        res = res if isinstance(res, dict) else {}
        pred = str(res.get("answer") or "")
        cites = list(res.get("citations") or [])
        f1 = _token_f1(pred, item["answer"])
        pred_toks = _toks(pred)
        if item["answerable"]:
            is_grounded = bool(cites) and bool(pred_toks) and all(c in by_id for c in cites) and any(
                all(tok in by_id[c] for tok in pred_toks[:2]) for c in cites
            )
        else:
            is_grounded = pred.strip().upper() == "UNANSWERABLE"
        grounded += int(is_grounded)
        ungrounded += int(not is_grounded)
        if item["split"] == "dev":
            dev_scores.append(f1)
            dev_records.append({
                "id": item["id"], "split": "dev", "pred": pred,
                "f1": round(f1, 4), "grounded": is_grounded, "answerable": bool(item["answerable"]),
            })
        else:
            ho_scores.append(f1)

    all_f1 = dev_scores + ho_scores
    n = len(all_f1)
    mean_f1 = sum(all_f1) / n if n else 0.0
    dev_f1 = sum(dev_scores) / len(dev_scores) if dev_scores else 0.0
    ho_f1 = sum(ho_scores) / len(ho_scores) if ho_scores else 0.0
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "exact_f1", "value": round(mean_f1, 4)},
        "secondary": {
            "dev_f1": round(dev_f1, 4),
            "held_out_f1": round(ho_f1, 4),
            "generalization_gap": round(dev_f1 - ho_f1, 4),
            "groundedness": round(grounded / n, 4) if n else 0.0,
            "ungrounded_rate": round(ungrounded / n, 4) if n else 0.0,
        },
        "n": n,
        "not_judged": 0 if n else 1,
        "official": "success" if n else "not_judged",
        "task": ("success" if mean_f1 > 0.0 else "failure") if n else "unknown",
        "interval": _t95_interval(all_f1),
    }
    report = {
        "dev_records": dev_records,
        "held_out_summary": {"split": "held_out", "n": len(ho_scores), "mean_f1": round(ho_f1, 4)},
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
