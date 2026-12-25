"""Verdicts, pure functions over rows: metrics.json checks, the five axes of a run and the comparison of arms.

compare() never reads or writes the ledger or the store: pipeline passes the rows and audit_ok (each run's
outputs re-checked against the store) (r1). Rules: one comparison never mixes tiers; a weaker tier than expected,
a not-judged or pending slot, or failed integrity makes the verdict inconclusive (I7, I7b); NaN is never a value.

MODULE_VERSION 1.2 (1.1: single measurement design with verdict 'measured' or threshold decision;
1.2: optional intervention axis in metrics.json validated against the five ledger states)
  check_metrics(document, declared)  IN metrics.json, benchmark metrics   OUT checked metrics | ValueError
  axes(ended, metrics, upstream)     IN Ended, metrics, input exec axes    OUT {launch, collection, task, official, intervention}
  compare(planned, exp_id, rows, rows_by_id, audit_ok)  IN rows, audit_ok {run_id: bool}
      OUT conclusion body {verdict, arms, delta, tier, problems, run_ids, final} (pure)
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
LAUNCH_ORDER = ("started", "timeout", "crashed", "refused")          # better first
COLLECTION_ORDER = ("collected", "partial", "pending")


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def check_metrics(document, declared):
    """A metrics.json in the standard form, checked against the benchmark's declared metrics."""
    if not isinstance(document, dict) or document.get("schema") != METRICS_SCHEMA:
        raise ValueError(f"schema must be {METRICS_SCHEMA}")
    primary = document.get("primary")
    if not isinstance(primary, dict) or primary.get("name") != declared["primary"]["name"] \
            or not _finite(primary.get("value")):
        raise ValueError(f"primary must be {declared['primary']['name']} with a finite value")
    secondary, allowed = document.get("secondary") or {}, set(declared.get("secondary") or [])
    if not isinstance(secondary, dict) or set(secondary) - allowed or not all(map(_finite, secondary.values())):
        raise ValueError(f"secondary metrics must be finite values of {sorted(allowed)}")
    if document.get("official", "success") not in OFFICIAL or document.get("task", "unknown") not in TASK:
        raise ValueError("official or task outside their values")
    if document.get("intervention", "not_triggered") not in INTERVENTION:
        raise ValueError("intervention outside its values")
    for key in ("n", "not_judged"):
        if key in document and (type(document[key]) is not int or document[key] < 0):
            raise ValueError(f"{key} must be a count")
    interval = document.get("interval")
    if interval is not None and not (isinstance(interval, dict) and _finite(interval.get("low"))
                                     and _finite(interval.get("high"))):
        raise ValueError("interval needs finite low and high")
    return {k: document[k] for k in ("schema", "primary", "secondary", "n", "not_judged", "interval", "official",
                                     "task", "intervention", "slices") if k in document}


def axes(ended, metrics=None, upstream=None):
    """Five independent axes of a finished stage; an eval also carries the worst of its input exec's."""
    state = ended["state"]
    if state == "refused":
        launch = "refused"
    elif ended.get("timed_out"):
        launch = "timeout"
    elif state == "ended" and ended.get("exit_code") == 0:
        launch = "started"
    else:
        launch = "crashed"                            # non-zero exit, lost, residual, cancelled
    collection = ended.get("collection") or "pending"
    if upstream:
        launch = max(launch, upstream["launch"], key=LAUNCH_ORDER.index)
        collection = max(collection, upstream["collection"], key=COLLECTION_ORDER.index)
    return {"launch": launch, "collection": collection,
            "task": (metrics or {}).get("task", "unknown") if metrics else "unknown",
            "official": (metrics or {}).get("official", "success") if metrics else "not_judged",
            "intervention": (metrics or {}).get("intervention", "not_triggered") if metrics else "not_triggered"}


def summarize(pairs):
    values, n = list(pairs.values()), len(pairs)
    if not n:
        return {"n": 0, "mean": None, "interval": None}
    mean = sum(values) / n
    out = {"n": n, "mean": mean, "interval": None, "per_seed": {str(k): v for k, v in sorted(pairs.items())}}
    if n >= 2:
        half = 1.96 * math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1)) / math.sqrt(n)
        out["interval"] = {"kind": "normal95-over-seeds", "low": mean - half, "high": mean + half}
    return out


def _holds(value, rule):
    op, number = rule.split(" ")
    return {">=": value >= float(number), ">": value > float(number), "<=": value <= float(number),
            "<": value < float(number)}[op]


def decide(value, criteria):
    if criteria.get("supported_if") and _holds(value, criteria["supported_if"]):
        return "supported"
    if criteria.get("not_supported_if") and _holds(value, criteria["not_supported_if"]):
        return "not_supported"
    return "inconclusive"


def latest(rows):
    """The last attempt of every (slot, stage, evaluator, phase)."""
    out = {}
    for row in sorted(rows, key=lambda r: r["attempt"]):
        out[(row["slot"], row["stage"], row["evaluator"], row["phase"])] = row
    return out


def slot_name(slot):
    return f"{slot['arm']}/{slot['seed']}"


def _value(planned, slot, row, rows_by_id, audit_ok, criteria):
    """(value, reason, tier) of one eval row for the criteria metric."""
    if row is None:
        return None, "pending", None
    if row["state"] == "running":
        return None, "pending", None
    if row["state"] != "ended":                              # refused/residual/lost/cancelled: say why, not audit
        return None, row["refusal"] or row["state"], row["tier"]
    checked = [row["run_id"]] + ([row["input_run"]] if row["input_run"] else [])
    if not all(audit_ok.get(r) for r in checked):
        return None, "integrity_failed", row["tier"]
    if row["phase"] != "before" and slot_has_exec(planned, slot):
        source = rows_by_id.get(row["input_run"])
        expected = stage_key(stages(planned, slot)[0])
        if source is None or source["stage_key"] != expected:
            return None, "input_not_slot_exec", row["tier"]
    if row["official"] == "not_judged" or not row["metrics"]:
        return None, row["refusal"] or "not_judged", row["tier"]
    metrics = row["metrics"]
    value = metrics["primary"]["value"] if metrics["primary"]["name"] == criteria["metric"] else \
        (metrics.get("secondary") or {}).get(criteria["metric"])
    return value, None if value is not None else "metric_missing", row["tier"]


def slot_has_exec(planned, slot):
    return planned["compositions"][slot["composition_digest"]]["executor"] is not None


def compare(planned, exp_id, rows, rows_by_id, audit_ok):
    """The comparison of the criteria's arms over seeds (pure), or single-arm measurement. final: no slot pending."""
    criteria, kind = planned["criteria"], planned["exp"]["design"]["kind"]
    last = latest(rows)
    groups, problems = {}, []
    for slot in planned["slots"]:
        name = slot_name(slot)
        exec_row = last.get((name, "exec", "", ""))
        phases = ["before", "after"] if kind == "before_after" else [""]
        for phase in phases:
            group = phase if kind == "before_after" else slot["arm"]
            row = last.get((name, "eval", criteria["evaluator"], phase))
            if row is None and exec_row is not None and exec_row["state"] != "running" and (
                    exec_row["state"] != "ended" or exec_row["exit_code"] != 0 or exec_row["timed_out"]
                    or exec_row["collection"] != "collected"):
                value, reason, tier = None, f"exec_failed: {exec_row['refusal'] or exec_row['state']}", exec_row["tier"]
            else:
                value, reason, tier = _value(planned, slot, row, rows_by_id, audit_ok, criteria)
            entry = groups.setdefault(group, {"values": {}, "not_judged": {}, "tiers": set(), "runs": {}})
            if tier:
                entry["tiers"].add(tier)
            if row:
                entry["runs"][str(slot["seed"])] = row["run_id"]
            if value is None:
                entry["not_judged"][str(slot["seed"])] = reason
            else:
                entry["values"][str(slot["seed"])] = value
    final = not any(r == "pending" for g in groups.values() for r in g["not_judged"].values())
    arms = {name: {"values": dict(sorted(e["values"].items())), "not_judged": dict(sorted(e["not_judged"].items())),
                   "mean": sum(e["values"].values()) / len(e["values"]) if e["values"] else None,
                   "tiers": sorted(e["tiers"]), "runs": e["runs"]} for name, e in sorted(groups.items())}
    expected = planned["evidence_tier"]
    if kind == "single":
        arm_group = groups.get("run") or {"values": {}, "not_judged": {}, "tiers": set()}
        compared = set(arm_group["tiers"])
        delta = None
        missing = len(arm_group["not_judged"])
        has_values = bool(arm_group["values"])
        mean = arms["run"]["mean"] if "run" in arms else None
        has_rule = bool(criteria.get("supported_if") or criteria.get("not_supported_if"))
        on_values = (decide(mean, criteria) if has_rule else "measured") if mean is not None else None
        changed = []
    else:
        left, right = criteria["compare"].split(" - ")
        compared = set().union(*(groups.get(a, {}).get("tiers", set()) for a in (left, right)))
        pairs = {seed: groups[left]["values"][seed] - groups[right]["values"][seed]
                 for seed in (groups.get(left, {}).get("values") or {})
                 if seed in (groups.get(right, {}).get("values") or {})}
        delta = summarize(pairs)
        missing = sum(len(groups.get(a, {}).get("not_judged") or {}) for a in (left, right))
        has_values = bool(pairs)
        on_values = decide(delta["mean"], criteria) if delta["mean"] is not None else None
        by_arm = {}
        for slot in planned["slots"]:
            by_arm.setdefault(slot["arm"], planned["compositions"][slot["composition_digest"]])
        a, b = by_arm.get(left, {}), by_arm.get(right, {})
        changed = ["phase"] if kind == "before_after" else sorted(
            k for k in set(a) | set(b) if k not in ("seed", "composition_digest") and a.get(k) != b.get(k))
    if len(compared) > 1:
        verdict = "inconclusive"
        problems.append(f"mixed_tiers: the compared arms have evidence tiers {sorted(compared)}")
    elif any(TIERS.index(t) > TIERS.index(expected) for t in compared):
        verdict = "inconclusive"
        problems.append(f"weaker_evidence: the experiment expects {expected}, the runs are {sorted(compared)}")
    elif missing or not has_values:
        verdict = "inconclusive"
        problems.append(f"not_judged_slots: {missing} slot value(s) not judged")
    else:
        verdict = on_values
    run_ids = sorted({r for g in groups.values() for r in g["runs"].values()})
    return {"schema": "autolab.conclusion.v1", "exp_id": exp_id, "plan_digest": planned["plan_digest"],
            "criteria": criteria, "evidence_tier": expected, "tier": weakest(*compared) if compared else None,
            "arms": arms, "delta": delta, "changed": changed, "criteria_on_values": on_values, "verdict": verdict,
            "problems": problems, "run_ids": run_ids, "final": final,
            "rows_digest": digest_of(sorted(run_ids))}
