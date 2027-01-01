"""Verdicts, pure functions over rows: metrics.json checks, five axes and arm comparison (I7, I7b).

MODULE_VERSION 1.5 (1.5: QA-01 z95-normal-approx df>=30, interval bounds/primary check, lost/cancelled non-final)
"""

import math
import re

from .digest import digest_of
from .ledger import TIERS, weakest
from .spec import stage_key, stages

MODULE_VERSION = "1.5"
_T95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706, 6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314, 16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930,
    20: 2.0860, 21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595, 26: 2.0555, 27: 2.0518, 28: 2.0484,
    29: 2.0452,
}
_RULE_RE = re.compile(r"^\s*(>=|>|<=|<)\s*(-?[0-9]+(?:\.[0-9]+)?)\s*$")
METRICS_SCHEMA = "autolab.metrics.v1"
OFFICIAL = ("success", "failure", "uncertain", "not_judged")
TASK = ("success", "failure", "unknown")
INTERVENTION = ("armed", "not_triggered", "applied", "observed", "released")
LAUNCH_ORDER = ("started", "timeout", "crashed", "refused")
COLLECTION_ORDER = ("collected", "partial", "pending")
_METRICS_KEYS = (
    "schema",
    "primary",
    "secondary",
    "n",
    "not_judged",
    "interval",
    "official",
    "task",
    "intervention",
    "slices",
)


def _finite(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def check_metrics(doc, declared):
    if not isinstance(doc, dict) or doc.get("schema") != METRICS_SCHEMA:
        raise ValueError(f"schema must be {METRICS_SCHEMA}")
    primary = doc.get("primary")
    if (
        not isinstance(primary, dict)
        or primary.get("name") != declared["primary"]["name"]
        or not _finite(primary.get("value"))
    ):
        raise ValueError(f"primary must be {declared['primary']['name']} with a finite value")
    sec = doc.get("secondary") or {}
    allowed = set(declared.get("secondary") or [])
    if not isinstance(sec, dict) or set(sec) - allowed or not all(map(_finite, sec.values())):
        raise ValueError(f"secondary metrics must be finite values of {sorted(allowed)}")
    if doc.get("official", "success") not in OFFICIAL or doc.get("task", "unknown") not in TASK:
        raise ValueError("official or task outside their values")
    if doc.get("intervention", "not_triggered") not in INTERVENTION:
        raise ValueError("intervention outside its values")
    for key in ("n", "not_judged"):
        if key in doc and (type(doc[key]) is not int or doc[key] < 0):
            raise ValueError(f"{key} must be a count")
    interval = doc.get("interval")
    if interval is not None:
        if not (
            isinstance(interval, dict)
            and _finite(interval.get("low"))
            and _finite(interval.get("high"))
            and float(interval["low"]) <= float(interval["high"])
        ):
            raise ValueError("interval needs finite low <= high")
    return {key: doc[key] for key in _METRICS_KEYS if key in doc}


def axes(ended, metrics=None, upstream=None):
    st = ended["state"]
    if st == "refused":
        launch = "refused"
    elif ended.get("timed_out"):
        launch = "timeout"
    elif st == "ended" and ended.get("exit_code") == 0:
        launch = "started"
    else:
        launch = "crashed"
    col = ended.get("collection") or "pending"
    if upstream:
        launch = max(launch, upstream["launch"], key=LAUNCH_ORDER.index)
        col = max(col, upstream["collection"], key=COLLECTION_ORDER.index)
    m = metrics or {}
    return {
        "launch": launch,
        "collection": col,
        "task": m.get("task", "unknown") if metrics else "unknown",
        "official": m.get("official", "success") if metrics else "not_judged",
        "intervention": m.get("intervention", "not_triggered") if metrics else "not_triggered",
    }


def summarize(pairs):
    vals = list(pairs.values())
    count = len(vals)
    if not count:
        return {"n": 0, "mean": None, "interval": None}
    mean = sum(vals) / count
    out = {
        "n": count,
        "mean": mean,
        "interval": None,
        "per_seed": {str(k): v for k, v in sorted(pairs.items())},
    }
    if count >= 2:
        variance = sum((v - mean) ** 2 for v in vals) / (count - 1)
        df = count - 1
        if df in _T95:
            crit, iv_kind = _T95[df], "t95-over-seeds"
        else:
            crit, iv_kind = 1.959964, "z95-normal-approx"
        half = crit * math.sqrt(variance) / math.sqrt(count)
        out["interval"] = {"kind": iv_kind, "low": mean - half, "high": mean + half}
    return out


def _holds(val, rule):
    match = _RULE_RE.fullmatch(str(rule))
    if not match:
        raise ValueError(f"invalid criterion rule: {rule!r}")
    op, num = match.group(1), match.group(2)
    threshold = float(num)
    return {
        ">=": val >= threshold,
        ">": val > threshold,
        "<=": val <= threshold,
        "<": val < threshold,
    }[op]


def decide(val, criteria):
    if criteria.get("supported_if") and _holds(val, criteria["supported_if"]):
        return "supported"
    if criteria.get("not_supported_if") and _holds(val, criteria["not_supported_if"]):
        return "not_supported"
    return "inconclusive"


def latest(rows):
    return {
        (row["slot"], row["stage"], row["evaluator"], row["phase"]): row
        for row in sorted(rows, key=lambda row: row["attempt"])
    }


def slot_name(slot):
    return f"{slot['arm']}/{slot['seed']}"


def slot_has_exec(planned, slot):
    return planned["compositions"][slot["composition_digest"]]["executor"] is not None


def _value(planned, slot, row, rows_by_id, audit_ok, criteria):
    if row is None or row["state"] == "running":
        return None, "pending", None
    if row["state"] in ("lost", "cancelled"):
        return None, f"pending:{row['state']}", row["tier"]
    if row["state"] != "ended":
        return None, row["refusal"] or row["state"], row["tier"]
    checked_ids = [row["run_id"]] + ([row["input_run"]] if row["input_run"] else [])
    if not all(audit_ok.get(run_id) for run_id in checked_ids):
        return None, "integrity_failed", row["tier"]
    if row["phase"] != "before" and slot_has_exec(planned, slot):
        src = rows_by_id.get(row["input_run"])
        if src is None or src["stage_key"] != stage_key(stages(planned, slot)[0]):
            return None, "input_not_slot_exec", row["tier"]
    if row["official"] == "not_judged" or not row["metrics"]:
        return None, row["refusal"] or "not_judged", row["tier"]
    metrics = row["metrics"]
    if metrics["primary"]["name"] == criteria["metric"]:
        val = metrics["primary"]["value"]
    else:
        val = (metrics.get("secondary") or {}).get(criteria["metric"])
    return val, None if val is not None else "metric_missing", row["tier"]


def compare(planned, exp_id, rows, rows_by_id, audit_ok):
    criteria = planned["criteria"]
    kind = planned["exp"]["design"]["kind"]
    last = latest(rows)
    groups = {}
    problems = []

    for slot in planned["slots"]:
        name = slot_name(slot)
        exec_row = last.get((name, "exec", "", ""))
        phases = ["before", "after"] if kind == "before_after" else [""]
        for phase in phases:
            group = phase if kind == "before_after" else slot["arm"]
            row = last.get((name, "eval", criteria["evaluator"], phase))
            exec_pending = (
                row is None
                and phase != "before"
                and exec_row is not None
                and exec_row["state"] in ("lost", "cancelled")
            )
            exec_bad = (
                row is None
                and exec_row is not None
                and exec_row["state"] not in ("running", "lost", "cancelled")
                and (
                    exec_row["state"] != "ended"
                    or exec_row["exit_code"] != 0
                    or exec_row["timed_out"]
                    or exec_row["collection"] != "collected"
                )
            )
            if exec_pending:
                value = None
                reason = f"pending:exec_{exec_row['state']}"
                tier = exec_row["tier"]
            elif exec_bad:
                value = None
                reason = f"exec_failed: {exec_row['refusal'] or exec_row['state']}"
                tier = exec_row["tier"]
            else:
                value, reason, tier = _value(planned, slot, row, rows_by_id, audit_ok, criteria)
            entry = groups.setdefault(
                group, {"values": {}, "not_judged": {}, "tiers": set(), "runs": {}, "item_intervals": []},
            )
            if tier:
                entry["tiers"].add(tier)
            if row:
                entry["runs"][str(slot["seed"])] = row["run_id"]
            if value is None:
                entry["not_judged"][str(slot["seed"])] = reason
            else:
                entry["values"][str(slot["seed"])] = value
                row_metrics = row.get("metrics") if isinstance(row, dict) else None
                row_iv = row_metrics.get("interval") if isinstance(row_metrics, dict) else None
                primary_match = (
                    isinstance(row_metrics, dict)
                    and isinstance(row_metrics.get("primary"), dict)
                    and row_metrics["primary"].get("name") == criteria["metric"]
                )
                if (
                    primary_match
                    and isinstance(row_iv, dict)
                    and _finite(row_iv.get("low"))
                    and _finite(row_iv.get("high"))
                    and float(row_iv["low"]) <= float(row_iv["high"])
                ):
                    entry["item_intervals"].append({
                        "seed": slot["seed"],
                        "n": row_metrics.get("n"),
                        "interval": row_iv,
                    })

    final = not any(
        reason == "pending" or str(reason).startswith("pending:")
        for group in groups.values()
        for reason in group["not_judged"].values()
    )
    arms = {
        name: {
            "values": dict(sorted(entry["values"].items())),
            "not_judged": dict(sorted(entry["not_judged"].items())),
            "mean": sum(entry["values"].values()) / len(entry["values"]) if entry["values"] else None,
            "tiers": sorted(entry["tiers"]),
            "runs": entry["runs"],
        }
        for name, entry in sorted(groups.items())
    }
    expected = planned["evidence_tier"]

    if kind == "single":
        single_group = groups.get("run") or {"values": {}, "not_judged": {}, "tiers": set()}
        compared = set(single_group["tiers"])
        delta = None
        missing = len(single_group["not_judged"])
        has_values = bool(single_group["values"])
        changed = []
        mean = arms["run"]["mean"] if "run" in arms else None
        if mean is None:
            on_values = None
        elif criteria.get("supported_if") or criteria.get("not_supported_if"):
            on_values = decide(mean, criteria)
        else:
            on_values = "measured"
    else:
        left, right = criteria["compare"].split(" - ")
        compared = set().union(*(groups.get(arm, {}).get("tiers", set()) for arm in (left, right)))
        left_vals = groups.get(left, {}).get("values") or {}
        right_vals = groups.get(right, {}).get("values") or {}
        pairs = {seed: left_vals[seed] - right_vals[seed] for seed in left_vals if seed in right_vals}
        delta = summarize(pairs)
        missing = sum(len(groups.get(arm, {}).get("not_judged") or {}) for arm in (left, right))
        has_values = bool(pairs)
        on_values = decide(delta["mean"], criteria) if delta["mean"] is not None else None
        by_arm = {
            slot["arm"]: planned["compositions"][slot["composition_digest"]] for slot in reversed(planned["slots"])
        }
        left_comp = by_arm.get(left, {})
        right_comp = by_arm.get(right, {})
        if kind == "before_after":
            changed = ["phase"]
        else:
            changed = sorted(
                key
                for key in set(left_comp) | set(right_comp)
                if key not in ("seed", "composition_digest") and left_comp.get(key) != right_comp.get(key)
            )

    if len(compared) > 1:
        verdict = "inconclusive"
        problems = [f"mixed_tiers: the compared arms have evidence tiers {sorted(compared)}"]
    elif any(TIERS.index(tier) > TIERS.index(expected) for tier in compared):
        verdict = "inconclusive"
        problems = [f"weaker_evidence: the experiment expects {expected}, the runs are {sorted(compared)}"]
    elif missing or not has_values:
        verdict = "inconclusive"
        problems = [f"not_judged_slots: {missing} slot value(s) not judged"]
    else:
        verdict = on_values

    item_intervals = {
        name: sorted(entry["item_intervals"], key=lambda item: item["seed"])
        for name, entry in sorted(groups.items())
        if entry["item_intervals"]
    }
    run_ids = sorted({run_id for group in groups.values() for run_id in group["runs"].values()})
    return {
        "schema": "autolab.conclusion.v1",
        "exp_id": exp_id,
        "plan_digest": planned["plan_digest"],
        "criteria": criteria,
        "evidence_tier": expected,
        "tier": weakest(*compared) if compared else None,
        "arms": arms,
        "delta": delta,
        "item_intervals": item_intervals,
        "changed": changed,
        "criteria_on_values": on_values,
        "verdict": verdict,
        "problems": problems,
        "run_ids": run_ids,
        "final": final,
        "rows_digest": digest_of(sorted(run_ids)),
    }
