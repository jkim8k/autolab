"""Single-source-of-truth experiment comparison & review calculator (autolab.review.v1, domain-neutral I2).

MODULE_VERSION 1.2 (1.1: fail-closed gates; 1.2: strict seed metric/not_judged, full secondary & isolation guards)
"""

from __future__ import annotations

import math
from typing import Any

from .digest import digest_of

MODULE_VERSION = "1.3"
REVIEW_SCHEMA = "autolab.review.v1"
_INFRA_STATES = frozenset({"refused", "lost", "residual", "cancelled"})
_INFRA_LAUNCH = frozenset({"refused", "timeout", "crashed"})
_FORBIDDEN_FIELDS = frozenset({
    "log_tail", "raw_logs", "gold", "full_test", "expect", "expected", "secret", "api_key",
})


def _finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _norm_direction(raw: Any) -> str | None:
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("max", "min"):
            return low
    return None


def classify_slot(
    eval_row: dict[str, Any] | None,
    exec_row: dict[str, Any] | None = None,
    *,
    controller_alive: bool = False,
    audit_ok: dict[str, bool] | None = None,
) -> str:
    """Classify one slot into 'success', 'task_failure', 'infra_error', or 'pending' (fail-closed)."""
    if eval_row is None:
        if exec_row is None:
            return "pending"
        st = exec_row.get("state")
        if st == "running":
            return "pending" if controller_alive else "infra_error"
        exec_ok = (
            st == "ended"
            and exec_row.get("exit_code") == 0
            and not exec_row.get("timed_out")
            and exec_row.get("collection") == "collected"
        )
        if exec_ok and audit_ok is not None and not audit_ok.get(exec_row["run_id"], False):
            return "infra_error"
        return "pending" if exec_ok else "infra_error"
    est = eval_row.get("state")
    if est == "running":
        return "pending" if controller_alive else "infra_error"
    if (
        est in _INFRA_STATES
        or est != "ended"
        or eval_row.get("launch") in _INFRA_LAUNCH
        or eval_row.get("exit_code") != 0
        or eval_row.get("timed_out")
        or eval_row.get("collection") != "collected"
        or eval_row.get("official") == "not_judged"
        or not eval_row.get("metrics")
    ):
        return "infra_error"
    if audit_ok is not None:
        ids = [eval_row["run_id"]] + ([eval_row["input_run"]] if eval_row.get("input_run") else [])
        if not all(audit_ok.get(rid, False) for rid in ids):
            return "infra_error"
    return "task_failure" if (eval_row.get("task") == "failure" or eval_row.get("official") == "failure") else "success"


def _norm_outcomes(raw: dict[str, Any] | None) -> dict[str, int]:
    src = raw if isinstance(raw, dict) else {}
    return {
        "success": int(src.get("success") or 0),
        "task_failure": int(src.get("task_failure") or 0),
        "infra_error": int(src.get("infra_error") or 0),
        "pending": int(src.get("pending") or 0),
    }


def _denominator_info(outcomes: dict[str, int]) -> dict[str, Any]:
    valid = outcomes["success"] + outcomes["task_failure"]
    excluded_reasons = {
        k: outcomes[k] for k in ("infra_error", "pending") if outcomes[k] > 0
    }
    excluded = sum(excluded_reasons.values())
    return {
        "planned": valid + excluded,
        "valid_denominator": valid,
        "zero_denominator": valid == 0,
        "excluded_count": excluded,
        "excluded_reasons": excluded_reasons,
        "denominator_disclosed": True,
        "incomplete": excluded > 0,
    }


def _metric_row(
    spec: dict[str, Any],
    base_metrics: dict[str, Any],
    cand_metrics: dict[str, Any],
    comparable: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    key = str(spec["key"])
    direction = _norm_direction(spec.get("direction"))
    bval = base_metrics.get(key)
    cval = cand_metrics.get(key)
    b_ok, c_ok = _finite(bval), _finite(cval)
    delta = round(float(cval) - float(bval), 8) if (b_ok and c_ok) else None
    rel_delta: float | None = None
    rel_note: str | None = None
    if b_ok and c_ok:
        if float(bval) == 0.0:
            rel_note = "baseline_zero"
        else:
            rel_delta = round((float(cval) - float(bval)) / abs(float(bval)), 6)

    if not comparable or delta is None:
        outcome, symbol = "inconclusive", "?"
    elif direction is None:
        outcome, symbol = "unscored_direction", "~"
    elif delta == 0.0:
        outcome, symbol = "tied", "="
    elif (direction == "max" and delta > 0.0) or (direction == "min" and delta < 0.0):
        outcome, symbol = "improved", "+"
    else:
        outcome, symbol = "regressed", "-"

    violations: list[dict[str, Any]] = []
    missing_c: list[dict[str, Any]] = []
    has_constraint = any(spec.get(ck) is not None for ck in ("maximum", "minimum", "minimum_delta"))

    if spec.get("maximum") is not None:
        if not _finite(spec["maximum"]):
            missing_c.append({"metric": key, "kind": "maximum", "limit": None, "reason": "constraint_limit_non_finite"})
        elif not c_ok:
            missing_c.append({
                "metric": key, "kind": "maximum", "limit": float(spec["maximum"]),
                "reason": "candidate_value_missing_or_non_finite",
            })
        elif float(cval) > float(spec["maximum"]):
            violations.append({
                "metric": key, "kind": "maximum", "limit": float(spec["maximum"]), "observed": float(cval),
            })

    if spec.get("minimum") is not None:
        if not _finite(spec["minimum"]):
            missing_c.append({"metric": key, "kind": "minimum", "limit": None, "reason": "constraint_limit_non_finite"})
        elif not c_ok:
            missing_c.append({
                "metric": key, "kind": "minimum", "limit": float(spec["minimum"]),
                "reason": "candidate_value_missing_or_non_finite",
            })
        elif float(cval) < float(spec["minimum"]):
            violations.append({
                "metric": key, "kind": "minimum", "limit": float(spec["minimum"]), "observed": float(cval),
            })

    if spec.get("minimum_delta") is not None:
        if not _finite(spec["minimum_delta"]):
            missing_c.append({
                "metric": key, "kind": "minimum_delta", "limit": None, "reason": "constraint_limit_non_finite",
            })
        elif delta is None:
            missing_c.append({
                "metric": key, "kind": "minimum_delta", "limit": float(spec["minimum_delta"]),
                "reason": "baseline_or_candidate_value_missing_or_non_finite",
            })
        elif direction is None:
            missing_c.append({
                "metric": key, "kind": "minimum_delta", "limit": float(spec["minimum_delta"]),
                "reason": "direction_unspecified",
            })
        else:
            signed_gain = delta if direction == "max" else -delta
            req = float(spec["minimum_delta"])
            if signed_gain < req:
                violations.append({
                    "metric": key, "kind": "minimum_delta", "limit": req, "observed": round(signed_gain, 8),
                })

    c_status = (
        "violated" if violations else (
            "unmeasured" if missing_c else ("satisfied" if has_constraint else "none")
        )
    )
    row = {
        "key": key,
        "primary": bool(spec.get("primary")),
        "direction": direction,
        "unit": spec.get("unit"),
        "baseline": float(bval) if b_ok else None,
        "candidate": float(cval) if c_ok else None,
        "delta": delta,
        "relative_delta": rel_delta,
        "relative_delta_note": rel_note,
        "outcome_label": outcome,
        "symbol": symbol,
        "constraint_status": c_status,
        "constraint_violations": violations,
        "missing_constraints": missing_c,
    }
    return row, violations, missing_c


def _duplicates(items: list[str]) -> list[str]:
    seen: set[str] = set()
    dups: set[str] = set()
    for item in items:
        if item in seen:
            dups.add(item)
        else:
            seen.add(item)
    return sorted(dups)


def _sample_analysis(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    expected_samples: list[str] | tuple[str, ...] | None,
) -> tuple[bool, dict[str, Any] | None, list[str]]:
    b_scores = baseline.get("sample_scores") if isinstance(baseline.get("sample_scores"), dict) else {}
    c_scores = candidate.get("sample_scores") if isinstance(candidate.get("sample_scores"), dict) else {}
    b_ids = baseline.get("sample_ids")
    if b_ids is None and b_scores:
        b_ids = list(b_scores)
    c_ids = candidate.get("sample_ids")
    if c_ids is None and c_scores:
        c_ids = list(c_scores)
    if expected_samples is None and b_ids is None and c_ids is None:
        return False, None, []

    one_sided = expected_samples is None and ((b_ids is None) != (c_ids is None))
    b_list = [str(x) for x in (b_ids or [])]
    c_list = [str(x) for x in (c_ids or [])]
    exp_list = [str(x) for x in expected_samples] if expected_samples is not None else None
    b_dups = _duplicates(b_list)
    c_dups = _duplicates(c_list)
    exp_dups = _duplicates(exp_list) if exp_list is not None else []

    b_set = set(b_list)
    c_set = set(c_list)
    req_set = set(exp_list) if exp_list is not None else (b_set | c_set)
    miss_b = sorted(req_set - b_set)
    miss_c = sorted(req_set - c_set)
    extra_b = sorted(b_set - req_set)
    extra_c = sorted(c_set - req_set)
    set_mismatch = bool(miss_b or miss_c or extra_b or extra_c or b_set != c_set)

    issues: list[str] = []
    if one_sided:
        issues.append("sample_ids_one_sided")
    if b_dups or c_dups or exp_dups:
        issues.append("duplicate_sample_ids")
    if set_mismatch or issues:
        issues.append("sample_mismatch")
    if not issues:
        return False, None, []

    common = sorted(b_set & c_set)
    paired = [s for s in common if _finite(b_scores.get(s)) and _finite(c_scores.get(s))]
    b_vals = [float(b_scores[s]) for s in paired]
    c_vals = [float(c_scores[s]) for s in paired]
    b_mean = round(sum(b_vals) / len(b_vals), 6) if b_vals else None
    c_mean = round(sum(c_vals) / len(c_vals), 6) if c_vals else None
    delta = round(c_mean - b_mean, 6) if (b_mean is not None and c_mean is not None) else None
    return True, {
        "exploratory_only": True,
        "common_count": len(common),
        "paired_count": len(paired),
        "common_samples": common[:64],
        "expected_count": len(req_set),
        "one_sided": one_sided,
        "duplicate_in_baseline": b_dups,
        "duplicate_in_candidate": c_dups,
        "missing_in_baseline": miss_b,
        "missing_in_candidate": miss_c,
        "extra_in_baseline": extra_b,
        "extra_in_candidate": extra_c,
        "baseline_mean": b_mean,
        "candidate_mean": c_mean,
        "delta": delta,
    }, issues


def _attach_prior_holds(
    prior_holds: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    metric_keys: set[str],
) -> list[dict[str, Any]]:
    out = []
    for item in prior_holds or ():
        if not isinstance(item, dict):
            continue
        conds = [str(c) for c in (item.get("conditions") or []) if str(c).strip()]
        checks = [
            {
                "condition": cond,
                "status": (
                    "checkable_in_current_review"
                    if any(k in cond for k in metric_keys) else "manual_check_required"
                ),
            }
            for cond in conds
        ]
        out.append({
            "decision_id": item.get("decision_id"),
            "review_id": item.get("review_id"),
            "reason": str(item.get("reason") or ""),
            "ts": item.get("ts"),
            "conditions": conds,
            "condition_checks": checks,
        })
    return out


def _sanitize_refs(refs: Any) -> list[str]:
    out = []
    for r in refs or ():
        s = str(r).strip()
        if s and len(s) <= 200 and s not in out:
            out.append(s)
    return out


def _sanitize_metrics_map(raw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if isinstance(v, float) and not math.isfinite(v):
            out[str(k)] = None
        else:
            out[str(k)] = v
    return out


def _resolve_isolation(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    explicit: str | None,
) -> str:
    b_iso = baseline.get("isolation")
    c_iso = candidate.get("isolation")
    if explicit is not None:
        if explicit != "container":
            return "unverified_host"
        if (b_iso is not None and b_iso != "container") or (c_iso is not None and c_iso != "container"):
            return "unverified_host"
        return "container"
    return "container" if (b_iso == "container" and c_iso == "container") else "unverified_host"


def compare_runs(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    metric_specs: list[dict[str, Any]] | None = None,
    expected_samples: list[str] | tuple[str, ...] | None = None,
    prior_holds: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    evaluation_mode: str = "pre_registered",
    reused_info: list[dict[str, Any]] | None = None,
    isolation: str | None = None,
    extra_comparability_issues: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Pure comparison kernel implementing fail-closed evidence gates (autolab.review.v1)."""
    base_metrics = dict(baseline.get("metrics") or {})
    cand_metrics = dict(candidate.get("metrics") or {})
    comp_issues: list[str] = list(extra_comparability_issues or ())

    specs = list(metric_specs or [])
    if not specs:
        keys = sorted(set(base_metrics) | set(cand_metrics))
        b_dir = _norm_direction(baseline.get("direction"))
        c_dir = _norm_direction(candidate.get("direction"))
        if b_dir and c_dir and b_dir != c_dir:
            comp_issues.append(f"direction_mismatch: baseline={b_dir!r} != candidate={c_dir!r}")
            default_dir = None
        else:
            default_dir = b_dir or c_dir
        specs = [{"key": k, "direction": default_dir, "primary": idx == 0} for idx, k in enumerate(keys)]
    elif not any(s.get("primary") for s in specs):
        specs[0] = {**specs[0], "primary": True}

    for field in ("evaluator", "dataset", "aggregation"):
        bv, cv = baseline.get(field), candidate.get(field)
        if (bv or cv) and bv != cv:
            comp_issues.append(f"{field}_mismatch: baseline={bv!r} != candidate={cv!r}")
    if evaluation_mode == "post_hoc":
        if not baseline.get("evaluator") or not candidate.get("evaluator"):
            comp_issues.append("evaluator_unspecified_post_hoc")
        if not baseline.get("dataset") or not candidate.get("dataset"):
            comp_issues.append("dataset_unspecified_post_hoc")

    sample_mismatch, exploratory, sample_issues = _sample_analysis(baseline, candidate, expected_samples)
    for si in sample_issues:
        if si not in comp_issues:
            comp_issues.append(si)
    comparable = not comp_issues

    metric_rows: list[dict[str, Any]] = []
    all_violations: list[dict[str, Any]] = []
    all_missing_c: list[dict[str, Any]] = []
    for sp in specs:
        row, viols, miss_c = _metric_row(sp, base_metrics, cand_metrics, comparable)
        metric_rows.append(row)
        all_violations.extend(viols)
        all_missing_c.extend(miss_c)

    primary = next((r for r in metric_rows if r["primary"]), metric_rows[0] if metric_rows else None)
    base_out = _norm_outcomes(baseline.get("outcomes"))
    cand_out = _norm_outcomes(candidate.get("outcomes"))
    base_den = _denominator_info(base_out)
    cand_den = _denominator_info(cand_out)

    reused_runs: list[dict[str, Any]] = list(reused_info or [])
    for side_name, side in (("baseline", baseline), ("candidate", candidate)):
        rf = side.get("reused_from")
        if isinstance(rf, str) and rf:
            reused_runs.append({"side": side_name, "reused_from": rf})
        elif isinstance(rf, (list, tuple)):
            for rid in rf:
                if rid:
                    reused_runs.append({"side": side_name, "reused_from": str(rid)})

    base_total_seeds = int(baseline.get("seed_count") or 0)
    cand_total_seeds = int(candidate.get("seed_count") or 0)
    base_reused_n = sum(1 for r in reused_runs if r.get("side") == "baseline")
    cand_reused_n = sum(1 for r in reused_runs if r.get("side") == "candidate")
    indep_base = (
        int(baseline["independent_seeds"])
        if baseline.get("independent_seeds") is not None else max(0, base_total_seeds - base_reused_n)
    )
    indep_cand = (
        int(candidate["independent_seeds"])
        if candidate.get("independent_seeds") is not None else max(0, cand_total_seeds - cand_reused_n)
    )
    cand_seed_tracked = (
        (candidate.get("independent_seeds") is not None)
        or (candidate.get("seed_count") is not None)
        or (cand_reused_n > 0)
    )
    reused_only = bool(cand_reused_n > 0 and indep_cand <= 0)
    no_indep_cand = bool(cand_seed_tracked and indep_cand <= 0)

    primary_outcome = primary["outcome_label"] if primary else "inconclusive"
    single_arm = (
        baseline.get("id") is None and baseline.get("pin") is None and baseline.get("arm") is None
        and not base_metrics and sum(base_out.values()) == 0
    )
    incomplete_any = (cand_den["incomplete"] if single_arm else (base_den["incomplete"] or cand_den["incomplete"]))
    zero_den_any = (
        cand_den["zero_denominator"] if single_arm else (base_den["zero_denominator"] or cand_den["zero_denominator"])
    )

    reasons = list(comp_issues)
    if single_arm:
        reasons.append("single_arm_no_baseline")
    if incomplete_any:
        reasons.append("incomplete_outcomes")
    if zero_den_any:
        reasons.append("zero_valid_denominator")
    if all_missing_c:
        reasons.append("missing_constraints")
    if all_violations:
        reasons.append("constraint_violated")
    if primary_outcome == "unscored_direction":
        reasons.append("direction_unspecified")
    if reused_only:
        reasons.append("reused_only")
    elif no_indep_cand:
        reasons.append("no_independent_candidate_seeds")

    if single_arm or not comparable or incomplete_any or zero_den_any:
        verdict = "inconclusive"
    elif all_violations:
        verdict = "constraint_violated"
    elif all_missing_c or primary_outcome in ("inconclusive", "unscored_direction"):
        verdict = "inconclusive"
    else:
        verdict = primary_outcome

    auto_adopt_allowed = False  # Human explicit adopt decision is always required; never auto-adopt!
    constraints_ok = (not all_violations) and (not all_missing_c)
    eff_iso = _resolve_isolation(baseline, candidate, isolation)
    iso_unverified = eff_iso != "container"

    ev_refs = _sanitize_refs(
        list(baseline.get("evidence_refs") or []) + list(candidate.get("evidence_refs") or [])
    )
    holds = _attach_prior_holds(prior_holds, {r["key"] for r in metric_rows})
    can_propose = (
        comparable
        and constraints_ok
        and not incomplete_any
        and not zero_den_any
        and not no_indep_cand
        and primary_outcome == "improved"
    )
    body = {
        "schema": REVIEW_SCHEMA,
        "evaluation_mode": evaluation_mode,
        "comparable": comparable,
        "comparability_issues": comp_issues,
        "sample_mismatch": sample_mismatch,
        "exploratory_intersection": exploratory,
        "baseline": {
            "id": baseline.get("id") or baseline.get("pin") or baseline.get("arm"),
            "pin": baseline.get("pin"),
            "metrics": _sanitize_metrics_map(base_metrics),
            "outcomes": base_out,
            "denominator": base_den,
            "reused": base_reused_n > 0,
            "reused_from": [r["reused_from"] for r in reused_runs if r.get("side") == "baseline"],
            "independent_seeds": indep_base,
        },
        "candidate": {
            "id": candidate.get("id") or candidate.get("pin") or candidate.get("arm"),
            "pin": candidate.get("pin"),
            "metrics": _sanitize_metrics_map(cand_metrics),
            "outcomes": cand_out,
            "denominator": cand_den,
            "reused": cand_reused_n > 0,
            "reused_from": [r["reused_from"] for r in reused_runs if r.get("side") == "candidate"],
            "independent_seeds": indep_cand,
        },
        "metrics": metric_rows,
        "primary": primary,
        "primary_outcome": primary_outcome,
        "constraint_violations": all_violations,
        "missing_constraints": all_missing_c,
        "constraints_ok": constraints_ok,
        "incomplete": incomplete_any,
        "zero_denominator": zero_den_any,
        "reused": bool(reused_runs),
        "reused_only": reused_only,
        "reused_runs": reused_runs,
        "prior_hold_conditions": holds,
        "verdict": verdict,
        "reasons": reasons,
        "auto_adopt_allowed": auto_adopt_allowed,
        "can_propose_adopt": can_propose,
        "isolation": eff_iso,
        "isolation_unverified": iso_unverified,
        "evidence_refs": ev_refs,
    }
    return {**body, "review_id": "rev-" + digest_of(body)[:16]}


def _is_container_run(row: dict[str, Any]) -> bool:
    if row.get("mode") == "test-double":
        return False
    env = row.get("environment") or {}
    bnd = row.get("binding") or {}
    return env.get("isolation") == "container" and bnd.get("runtime") == "container"


def review_experiment(
    planned: dict[str, Any],
    exp_id: str,
    rows: list[dict[str, Any]],
    rows_by_id: dict[str, dict[str, Any]],
    audit_ok: dict[str, bool],
    *,
    conclusion: dict[str, Any] | None = None,
    reused_events: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    prior_holds: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    higher_is_better: bool | None = True,
    constraints: list[dict[str, Any]] | None = None,
    expected_samples: list[str] | tuple[str, ...] | None = None,
    controller_alive: bool = False,
) -> dict[str, Any]:
    """Compute canonical autolab.review.v1 from an experiment's ledger runs and conclusion."""
    criteria = planned["criteria"]
    kind = planned["exp"]["design"]["kind"]
    last = {
        (r["slot"], r["stage"], r["evaluator"], r["phase"]): r
        for r in sorted(rows, key=lambda r: r["attempt"])
    }
    if kind == "single":
        cand_arm, base_arm = "run", None
    else:
        cmp_s = str(criteria.get("compare") or "")
        parts = [p.strip() for p in cmp_s.split(" - ")] if " - " in cmp_s else ["candidate", "baseline"]
        cand_arm, base_arm = parts[0], parts[1]

    arm_outcomes: dict[str, dict[str, int]] = {}
    arm_sec: dict[str, dict[str, list[float]]] = {}
    arm_prim: dict[str, list[float]] = {}
    arm_pins: dict[str, str | None] = {}
    arm_runs: dict[str, list[str]] = {}
    reused_by_slot = {
        str((ev.get("detail") or {}).get("slot") or ""): ev.get("run_id")
        for ev in reused_events if ev.get("kind") == "exec_reused"
    }
    reused_info: list[dict[str, Any]] = []
    isolation_runs: list[dict[str, Any]] = []
    seen_iso_ids: set[str] = set()

    def _track_iso(r: dict[str, Any] | None) -> None:
        if isinstance(r, dict) and r.get("run_id") and r["run_id"] not in seen_iso_ids:
            seen_iso_ids.add(r["run_id"])
            isolation_runs.append(r)

    for slot in planned["slots"]:
        sname = f"{slot['arm']}/{slot['seed']}"
        exec_row = last.get((sname, "exec", "", ""))
        phases = ["before", "after"] if kind == "before_after" else [""]
        comp = planned["compositions"].get(slot["composition_digest"]) or {}
        for phase in phases:
            arm = phase if kind == "before_after" else slot["arm"]
            comp_ex = comp.get("executor")
            arm_pins.setdefault(arm, comp_ex.get("pin") if isinstance(comp_ex, dict) else comp_ex)
            eval_row = last.get((sname, "eval", criteria["evaluator"], phase))
            slot_exec = (None if eval_row is not None else exec_row) if phase == "before" else exec_row
            bucket = classify_slot(eval_row, slot_exec, controller_alive=controller_alive, audit_ok=audit_ok)
            pval = None
            m = (eval_row.get("metrics") or {}) if (eval_row and isinstance(eval_row.get("metrics"), dict)) else {}
            if bucket in ("success", "task_failure"):
                prim_m = m.get("primary") if isinstance(m.get("primary"), dict) else {}
                pval = (
                    prim_m.get("value") if prim_m.get("name") == criteria["metric"]
                    else (m.get("secondary") or {}).get(criteria["metric"])
                )
                arm_conc = ((conclusion or {}).get("arms") or {}).get(arm) or {}
                nj_map = arm_conc.get("not_judged") if isinstance(arm_conc.get("not_judged"), dict) else {}
                seed_nj = (str(slot["seed"]) in nj_map) or (slot["seed"] in nj_map)
                if not _finite(pval) or seed_nj:
                    bucket = "infra_error"
            out_d = arm_outcomes.setdefault(arm, {"success": 0, "task_failure": 0, "infra_error": 0, "pending": 0})
            out_d[bucket] += 1
            for r in (slot_exec, eval_row):
                if not r:
                    continue
                arm_runs.setdefault(arm, []).append(r["run_id"])
                _track_iso(r)
            if eval_row and eval_row.get("input_run"):
                in_row = rows_by_id.get(eval_row["input_run"])
                _track_iso(in_row)
            if sname in reused_by_slot and phase != "before":
                reused_rid = reused_by_slot[sname]
                _track_iso(rows_by_id.get(reused_rid))
                side = "candidate" if arm == cand_arm else ("baseline" if arm == base_arm else arm)
                reused_info.append({"side": side, "slot": sname, "reused_from": reused_rid})
            if bucket in ("success", "task_failure") and _finite(pval):
                arm_prim.setdefault(arm, []).append(float(pval))
                for sk, sv in (m.get("secondary") or {}).items():
                    if _finite(sv):
                        arm_sec.setdefault(arm, {}).setdefault(sk, []).append(float(sv))

    def _side_doc(arm: str | None) -> dict[str, Any]:
        if arm is None:
            return {
                "id": None, "pin": None,
                "evaluator": criteria["evaluator"],
                "dataset": planned["exp"].get("benchmark"),
                "aggregation": "mean_over_seeds",
                "metrics": {}, "outcomes": _norm_outcomes(None), "seed_count": 0,
            }
        m_map: dict[str, float] = {}
        valid_vals = arm_prim.get(arm) or []
        valid_seed_n = len(valid_vals)
        if valid_vals:
            m_map[criteria["metric"]] = round(sum(valid_vals) / valid_seed_n, 6)
        elif (
            _norm_outcomes(arm_outcomes.get(arm))["success"] + _norm_outcomes(arm_outcomes.get(arm))["task_failure"] > 0
            and conclusion and arm in (conclusion.get("arms") or {})
            and _finite(conclusion["arms"][arm].get("mean"))
        ):
            m_map[criteria["metric"]] = round(float(conclusion["arms"][arm]["mean"]), 6)
        for sk, vs in sorted((arm_sec.get(arm) or {}).items()):
            if valid_seed_n > 0 and len(vs) == valid_seed_n:
                m_map[sk] = round(sum(vs) / len(vs), 6)
        return {
            "id": arm,
            "arm": arm,
            "pin": arm_pins.get(arm),
            "evaluator": criteria["evaluator"],
            "dataset": planned["exp"].get("benchmark"),
            "aggregation": "mean_over_seeds",
            "metrics": m_map,
            "outcomes": _norm_outcomes(arm_outcomes.get(arm)),
            "seed_count": len(arm_prim.get(arm) or []),
            "evidence_refs": sorted(set(arm_runs.get(arm) or [])),
        }

    base_doc = _side_doc(base_arm)
    cand_doc = _side_doc(cand_arm)
    p_dir = None if higher_is_better is None else ("max" if higher_is_better else "min")
    mspecs: list[dict[str, Any]] = [{"key": criteria["metric"], "direction": p_dir, "primary": True}]
    key_idx: dict[str, int] = {criteria["metric"]: 0}
    for c_spec in constraints or ():
        if isinstance(c_spec, dict) and c_spec.get("key"):
            k = str(c_spec["key"])
            if k in key_idx:
                idx = key_idx[k]
                mspecs[idx] = {**mspecs[idx], **c_spec, "primary": idx == 0}
            else:
                key_idx[k] = len(mspecs)
                mspecs.append({**c_spec, "primary": False})
    for sec_key in sorted((set(base_doc["metrics"]) | set(cand_doc["metrics"])) - set(key_idx)):
        key_idx[sec_key] = len(mspecs)
        mspecs.append({"key": sec_key, "direction": None, "primary": False})

    extra_issues = [
        p for p in ((conclusion or {}).get("problems") or ())
        if isinstance(p, str) and (p.startswith("mixed_tiers") or p.startswith("weaker_evidence"))
    ]
    iso = "container" if (isolation_runs and all(_is_container_run(r) for r in isolation_runs)) else "unverified_host"
    rev = compare_runs(
        base_doc,
        cand_doc,
        metric_specs=mspecs,
        expected_samples=expected_samples,
        prior_holds=prior_holds,
        evaluation_mode="pre_registered",
        reused_info=reused_info,
        isolation=iso,
        extra_comparability_issues=extra_issues,
    )
    return {
        **rev,
        "exp_id": exp_id,
        "plan_digest": planned["plan_digest"],
        "design_kind": kind,
        "baseline_arm": base_arm,
        "candidate_arm": cand_arm,
        "item_intervals": (conclusion or {}).get("item_intervals") or {},
        "judge_verdict": (conclusion or {}).get("verdict"),
    }
