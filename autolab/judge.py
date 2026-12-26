"""Verdicts, pure functions over rows: metrics.json checks, five axes and arm comparison (I7, I7b).

MODULE_VERSION 1.2 (1.1: single measurement design; 1.2: optional intervention axis in metrics.json)
"""

import math
from .digest import digest_of
from .ledger import TIERS, weakest
from .spec import stage_key, stages

MODULE_VERSION = "1.2"
METRICS_SCHEMA = "autolab.metrics.v1"
OFFICIAL = ("success", "failure", "uncertain", "not_judged")
TASK = ("success", "failure", "unknown")
INTERVENTION = ("armed", "not_triggered", "applied", "observed", "released")
LAUNCH_ORDER, COLLECTION_ORDER = ("started", "timeout", "crashed", "refused"), ("collected", "partial", "pending")
_METRICS_KEYS = ("schema", "primary", "secondary", "n", "not_judged", "interval", "official", "task", "intervention", "slices")

def _finite(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

def check_metrics(doc, declared):
    if not isinstance(doc, dict) or doc.get("schema") != METRICS_SCHEMA:
        raise ValueError(f"schema must be {METRICS_SCHEMA}")
    p = doc.get("primary")
    if not isinstance(p, dict) or p.get("name") != declared["primary"]["name"] or not _finite(p.get("value")):
        raise ValueError(f"primary must be {declared['primary']['name']} with a finite value")
    sec, allowed = doc.get("secondary") or {}, set(declared.get("secondary") or [])
    if not isinstance(sec, dict) or set(sec) - allowed or not all(map(_finite, sec.values())):
        raise ValueError(f"secondary metrics must be finite values of {sorted(allowed)}")
    if doc.get("official", "success") not in OFFICIAL or doc.get("task", "unknown") not in TASK:
        raise ValueError("official or task outside their values")
    if doc.get("intervention", "not_triggered") not in INTERVENTION:
        raise ValueError("intervention outside its values")
    for k in ("n", "not_judged"):
        if k in doc and (type(doc[k]) is not int or doc[k] < 0):
            raise ValueError(f"{k} must be a count")
    iv = doc.get("interval")
    if iv is not None and not (isinstance(iv, dict) and _finite(iv.get("low")) and _finite(iv.get("high"))):
        raise ValueError("interval needs finite low and high")
    return {k: doc[k] for k in _METRICS_KEYS if k in doc}

def axes(ended, metrics=None, upstream=None):
    st = ended["state"]
    launch = "refused" if st == "refused" else "timeout" if ended.get("timed_out") else "started" if st == "ended" and ended.get("exit_code") == 0 else "crashed"
    col = ended.get("collection") or "pending"
    if upstream:
        launch = max(launch, upstream["launch"], key=LAUNCH_ORDER.index)
        col = max(col, upstream["collection"], key=COLLECTION_ORDER.index)
    m = metrics or {}
    return {"launch": launch, "collection": col, "task": m.get("task", "unknown") if metrics else "unknown",
            "official": m.get("official", "success") if metrics else "not_judged",
            "intervention": m.get("intervention", "not_triggered") if metrics else "not_triggered"}

def summarize(pairs):
    vals, n = list(pairs.values()), len(pairs)
    if not n:
        return {"n": 0, "mean": None, "interval": None}
    mean = sum(vals) / n
    out = {"n": n, "mean": mean, "interval": None, "per_seed": {str(k): v for k, v in sorted(pairs.items())}}
    if n >= 2:
        half = 1.96 * math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1)) / math.sqrt(n)
        out["interval"] = {"kind": "normal95-over-seeds", "low": mean - half, "high": mean + half}
    return out

def _holds(v, rule):
    op, num = rule.split(" ")
    return {">=": v >= float(num), ">": v > float(num), "<=": v <= float(num), "<": v < float(num)}[op]

def decide(v, criteria):
    if criteria.get("supported_if") and _holds(v, criteria["supported_if"]): return "supported"
    if criteria.get("not_supported_if") and _holds(v, criteria["not_supported_if"]): return "not_supported"
    return "inconclusive"

def latest(rows): return {(r["slot"], r["stage"], r["evaluator"], r["phase"]): r for r in sorted(rows, key=lambda r: r["attempt"])}
def slot_name(slot): return f"{slot['arm']}/{slot['seed']}"
def slot_has_exec(planned, slot): return planned["compositions"][slot["composition_digest"]]["executor"] is not None

def _value(planned, slot, row, rows_by_id, audit_ok, criteria):
    if row is None or row["state"] == "running": return None, "pending", None
    if row["state"] != "ended": return None, row["refusal"] or row["state"], row["tier"]
    if not all(audit_ok.get(r) for r in [row["run_id"]] + ([row["input_run"]] if row["input_run"] else [])):
        return None, "integrity_failed", row["tier"]
    if row["phase"] != "before" and slot_has_exec(planned, slot):
        src = rows_by_id.get(row["input_run"])
        if src is None or src["stage_key"] != stage_key(stages(planned, slot)[0]):
            return None, "input_not_slot_exec", row["tier"]
    if row["official"] == "not_judged" or not row["metrics"]:
        return None, row["refusal"] or "not_judged", row["tier"]
    m = row["metrics"]
    val = m["primary"]["value"] if m["primary"]["name"] == criteria["metric"] else (m.get("secondary") or {}).get(criteria["metric"])
    return val, None if val is not None else "metric_missing", row["tier"]

def compare(planned, exp_id, rows, rows_by_id, audit_ok):
    criteria, kind = planned["criteria"], planned["exp"]["design"]["kind"]
    last, groups, problems = latest(rows), {}, []
    for slot in planned["slots"]:
        name = slot_name(slot)
        exec_row = last.get((name, "exec", "", ""))
        for phase in (["before", "after"] if kind == "before_after" else [""]):
            group, row = (phase if kind == "before_after" else slot["arm"]), last.get((name, "eval", criteria["evaluator"], phase))
            exec_bad = (row is None and exec_row is not None and exec_row["state"] != "running" and (
                exec_row["state"] != "ended" or exec_row["exit_code"] != 0 or exec_row["timed_out"] or exec_row["collection"] != "collected"))
            value, reason, tier = ((None, f"exec_failed: {exec_row['refusal'] or exec_row['state']}", exec_row["tier"]) if exec_bad
                                   else _value(planned, slot, row, rows_by_id, audit_ok, criteria))
            e = groups.setdefault(group, {"values": {}, "not_judged": {}, "tiers": set(), "runs": {}})
            if tier: e["tiers"].add(tier)
            if row: e["runs"][str(slot["seed"])] = row["run_id"]
            (e["not_judged"] if value is None else e["values"])[str(slot["seed"])] = reason if value is None else value
    final = not any(r == "pending" for g in groups.values() for r in g["not_judged"].values())
    arms = {n: {"values": dict(sorted(e["values"].items())), "not_judged": dict(sorted(e["not_judged"].items())),
                "mean": sum(e["values"].values()) / len(e["values"]) if e["values"] else None, "tiers": sorted(e["tiers"]), "runs": e["runs"]}
            for n, e in sorted(groups.items())}
    expected = planned["evidence_tier"]
    if kind == "single":
        g = groups.get("run") or {"values": {}, "not_judged": {}, "tiers": set()}
        compared, delta, missing, has_values, changed = set(g["tiers"]), None, len(g["not_judged"]), bool(g["values"]), []
        mean = arms["run"]["mean"] if "run" in arms else None
        on_values = (decide(mean, criteria) if (criteria.get("supported_if") or criteria.get("not_supported_if")) else "measured") if mean is not None else None
    else:
        left, right = criteria["compare"].split(" - ")
        compared = set().union(*(groups.get(a, {}).get("tiers", set()) for a in (left, right)))
        lv, rv = groups.get(left, {}).get("values") or {}, groups.get(right, {}).get("values") or {}
        pairs = {seed: lv[seed] - rv[seed] for seed in lv if seed in rv}
        delta, missing, has_values = summarize(pairs), sum(len(groups.get(a, {}).get("not_judged") or {}) for a in (left, right)), bool(pairs)
        on_values = decide(delta["mean"], criteria) if delta["mean"] is not None else None
        by_arm = {s["arm"]: planned["compositions"][s["composition_digest"]] for s in reversed(planned["slots"])}
        a, b = by_arm.get(left, {}), by_arm.get(right, {})
        changed = ["phase"] if kind == "before_after" else sorted(k for k in set(a) | set(b) if k not in ("seed", "composition_digest") and a.get(k) != b.get(k))
    if len(compared) > 1:
        verdict, problems = "inconclusive", [f"mixed_tiers: the compared arms have evidence tiers {sorted(compared)}"]
    elif any(TIERS.index(t) > TIERS.index(expected) for t in compared):
        verdict, problems = "inconclusive", [f"weaker_evidence: the experiment expects {expected}, the runs are {sorted(compared)}"]
    elif missing or not has_values:
        verdict, problems = "inconclusive", [f"not_judged_slots: {missing} slot value(s) not judged"]
    else:
        verdict = on_values
    run_ids = sorted({r for g in groups.values() for r in g["runs"].values()})
    return {"schema": "autolab.conclusion.v1", "exp_id": exp_id, "plan_digest": planned["plan_digest"], "criteria": criteria,
            "evidence_tier": expected, "tier": weakest(*compared) if compared else None, "arms": arms, "delta": delta, "changed": changed,
            "criteria_on_values": on_values, "verdict": verdict, "problems": problems, "run_ids": run_ids, "final": final, "rows_digest": digest_of(sorted(run_ids))}
