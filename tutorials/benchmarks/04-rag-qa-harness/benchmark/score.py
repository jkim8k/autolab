"""Sealed HotpotQA-style multi-hop RAG evaluator (AUTOLAB_EVAL_SCOPE, Student-t95, evidence grounding, isolated cwd)."""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_TOK_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_SAFE_ENV_KEYS = (
    "PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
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

work_dir = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(work_dir))
cfg = json.loads((work_dir / "harness_config.json").read_text(encoding="utf-8"))
spec = importlib.util.spec_from_file_location("rag_harness", work_dir / "harness.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

payload = json.loads(sys.stdin.read())
harness = mod.MultiHopRAGHarness(cfg, payload["corpus"])
results = [harness.answer(q) for q in payload["questions"]]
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


def _stage_isolated_worker(stage_path, tmp_dir):
    for fname in ("harness.py", "harness_config.json"):
        src = stage_path / fname
        if not src.is_file():
            raise FileNotFoundError(f"missing staged RAG candidate file: {fname}")
        shutil.copyfile(src, Path(tmp_dir) / fname)


def evaluate(stage_dir, data_dir, *, scope=None):
    eff_scope = _eval_scope(scope)
    stage_path = Path(stage_dir).resolve()
    bundle = json.loads((Path(data_dir) / "corpus_qa.json").read_text(encoding="utf-8"))
    corpus = bundle["corpus"]
    all_questions = bundle["questions"]
    questions = [
        item for item in all_questions
        if (item.get("split") == "dev" if eff_scope == "dev" else item.get("split") != "dev")
    ]
    by_id = {doc["doc_id"]: set(_toks(doc["text"])) for doc in corpus}

    with tempfile.TemporaryDirectory(prefix="autolab-rag-worker-") as tmp_dir:
        _stage_isolated_worker(stage_path, tmp_dir)
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _WORKER_SCRIPT, tmp_dir],
            input=json.dumps({"corpus": corpus, "questions": [item["q"] for item in questions]}),
            capture_output=True, text=True, cwd=tmp_dir, env=_worker_env(tmp_dir), timeout=120,
        )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"isolated RAG worker failed (rc={proc.returncode}): {err_tail}")
    results = json.loads(proc.stdout)
    if not isinstance(results, list) or len(results) != len(questions):
        got = len(results) if isinstance(results, list) else type(results)
        raise RuntimeError(f"isolated RAG worker returned {got} for {len(questions)} questions")

    scores = []
    grounded = ungrounded = 0
    dev_records = []
    for item, res in zip(questions, results):
        res = res if isinstance(res, dict) else {}
        raw_ans = res.get("answer")
        pred = raw_ans if isinstance(raw_ans, str) else ""
        raw_cites = res.get("citations")
        cites_valid = (
            (raw_cites is None)
            or (isinstance(raw_cites, list) and all(isinstance(c, str) for c in raw_cites))
        )
        cites = list(raw_cites) if (cites_valid and isinstance(raw_cites, list)) else []
        f1 = _token_f1(pred, item["answer"])
        pred_toks = _toks(pred)
        ev_set = set(item.get("evidence") or [])
        if item["answerable"]:
            is_grounded = (
                cites_valid
                and bool(cites)
                and bool(pred_toks)
                and all(c in by_id for c in cites)
                and (not ev_set or all(c in ev_set for c in cites))
                and any(all(tok in by_id[c] for tok in pred_toks) for c in cites)
            )
        else:
            is_grounded = (pred.strip().upper() == "UNANSWERABLE") and cites_valid and (len(cites) == 0)
        grounded += int(is_grounded)
        ungrounded += int(not is_grounded)
        scores.append(f1)
        if eff_scope == "dev":
            dev_records.append({
                "id": item["id"], "split": "dev", "pred": pred,
                "f1": round(f1, 4), "grounded": is_grounded, "answerable": bool(item["answerable"]),
            })

    n = len(scores)
    mean_f1 = sum(scores) / n if n else 0.0
    g_rate = round(grounded / n, 4) if n else 0.0
    u_rate = round(ungrounded / n, 4) if n else 0.0
    if eff_scope == "dev":
        sec = {"dev_f1": round(mean_f1, 4), "groundedness": g_rate, "ungrounded_rate": u_rate}
    else:
        sec = {"held_out_f1": round(mean_f1, 4), "groundedness": g_rate, "ungrounded_rate": u_rate}
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "exact_f1", "value": round(mean_f1, 4)},
        "secondary": sec,
        "n": n,
        "not_judged": 0 if n else 1,
        "official": "success" if n else "not_judged",
        "task": ("success" if mean_f1 > 0.0 else "failure") if n else "unknown",
        "interval": _t95_interval(scores),
    }
    if eff_scope == "dev":
        report = {"evaluation_scope": "dev", "dev_records": dev_records, "summary": metrics}
    else:
        report = {
            "evaluation_scope": "final_certification",
            "held_out_summary": {"split": "held_out", "n": n, "mean_f1": round(mean_f1, 4)},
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
