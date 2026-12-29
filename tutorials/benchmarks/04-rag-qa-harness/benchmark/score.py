"""Sealed HotpotQA-style multi-hop RAG & groundedness evaluator."""
import importlib.util
import json
import math
import os
import re
from pathlib import Path


def _toks(text):
    return re.findall(r"[a-z0-9-]+", (text or "").lower())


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


def evaluate(stage_dir, data_dir):
    cfg = json.loads((Path(stage_dir) / "harness_config.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("rag_harness", Path(stage_dir) / "harness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bundle = json.loads((Path(data_dir) / "corpus_qa.json").read_text(encoding="utf-8"))
    corpus = bundle["corpus"]
    by_id = {doc["doc_id"]: doc["text"].lower() for doc in corpus}
    harness = mod.MultiHopRAGHarness(cfg, corpus)

    dev_scores, ho_scores = [], []
    grounded = ungrounded = 0
    records = []
    for item in bundle["questions"]:
        res = harness.answer(item["q"])
        pred = str(res.get("answer") or "")
        cites = list(res.get("citations") or [])
        f1 = _token_f1(pred, item["answer"])
        if item["answerable"]:
            is_grounded = bool(cites) and all(c in by_id for c in cites) and any(
                all(tok in by_id[c] for tok in _toks(pred)[:2]) for c in cites if _toks(pred)
            )
        else:
            is_grounded = pred.strip().upper() == "UNANSWERABLE"
        grounded += int(is_grounded)
        ungrounded += int(not is_grounded)
        (dev_scores if item["split"] == "dev" else ho_scores).append(f1)
        records.append({
            "id": item["id"], "split": item["split"], "pred": pred,
            "gold": item["answer"], "f1": round(f1, 4), "grounded": is_grounded,
        })

    all_f1 = dev_scores + ho_scores
    n = len(all_f1)
    mean_f1 = sum(all_f1) / n if n else 0.0
    dev_f1 = sum(dev_scores) / len(dev_scores) if dev_scores else 0.0
    ho_f1 = sum(ho_scores) / len(ho_scores) if ho_scores else 0.0
    hits = sum(1 for v in all_f1 if v >= 0.8)
    z = 1.96
    centre = (hits + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(mean_f1 * (1.0 - mean_f1) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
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
