"""Stage 4 (Compete & Ablation): Fair same-environment grid/tournament/ablation competition & marginal deltas.

INPUT : (home, tournament_id, benchmark@v, runtime@v, baseline, combinations, seeds, strategy, granted_by)
OUTPUT: autolab_chimera.tournament.v1 record (autolab.review.v1 verdicts, leaderboard, marginal_ablation_delta)
GUARDS: Hard-pins extra_env={"AUTOLAB_EVAL_SCOPE": "dev"}; ZERO direct SQLite (autolab.pipeline & review only)
MODULE_VERSION 1.1
"""

from __future__ import annotations

import math
import re
import time
from pathlib import Path
from typing import Any

from autolab import pipeline as core_pipeline
from autolab.digest import digest_of

from . import guards, recombine, store

MODULE_VERSION = "1.2"
TOURNAMENT_SCHEMA = "autolab_chimera.tournament.v1"
STRATEGIES = ("grid", "tournament", "ablation")


def tournament_record_path(home: Path | str, tournament_id: str) -> Path:
    tid = store.validate_id(tournament_id, field="tournament_id")
    return store.tournaments_dir(home) / f"{tid}.json"


def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _oriented_score(val: Any, higher_is_better: bool) -> tuple[int, float]:
    if not _is_finite(val):
        return (0, 0.0)
    return (1, float(val) if higher_is_better else -float(val))


def _sanitize_exp_name(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw.strip().lower()).strip("._-")[:56]
    return slug if slug and slug[0].isalnum() else f"ch-{slug or 'run'}"


def _resolve_benchmark_meta(
    lab: core_pipeline.Lab,
    benchmark_pin: str,
    evaluator: str | None,
    metric: str | None,
    higher_is_better: bool | None,
) -> dict[str, Any]:
    bm_map = {s["pin"]: s for s in core_pipeline.specs(lab, "benchmark")}
    if benchmark_pin not in bm_map:
        raise store.ChimeraError("unknown_benchmark", f"benchmark {benchmark_pin!r} is not registered in ledger")
    summ = bm_map[benchmark_pin].get("summary") or {}
    evals = summ.get("evaluators") or []
    eff_eval = evaluator or (evals[0] if evals else None)
    if not eff_eval or (evals and eff_eval not in evals):
        raise store.ChimeraError("unknown_evaluator", f"evaluator {eff_eval!r} not in benchmark {benchmark_pin!r}")
    prim = ((summ.get("metrics") or {}).get("primary")) or {}
    eff_metric = metric or prim.get("name")
    if not eff_metric:
        raise store.ChimeraError("missing_metric", f"cannot resolve primary metric for benchmark {benchmark_pin!r}")
    if higher_is_better is None:
        eff_hib = bool(prim.get("higher_is_better", True))
    else:
        eff_hib = bool(higher_is_better)
    tier = str(summ.get("evidence_tier") or "smoke")
    return {
        "benchmark_pin": benchmark_pin, "benchmark_digest": bm_map[benchmark_pin]["digest"],
        "evaluator": eff_eval, "metric": eff_metric, "higher_is_better": eff_hib, "evidence_tier": tier,
    }


def _check_combo_hardware(home: Path | str, combo: dict[str, Any], artifacts: Path | str | None) -> None:
    ey = recombine.combination_executor_dir(home, combo["combo_id"]) / "executor.yaml"
    if ey.is_file() and not ey.is_symlink():
        import yaml
        doc = yaml.safe_load(ey.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("params"), dict):
            guards.assert_no_hardware_gate(home, combo_params=doc["params"], store_root=artifacts)


def _ensure_registered(lab: core_pipeline.Lab, home: Path | str, combo: dict[str, Any]) -> str:
    exec_dir = recombine.combination_executor_dir(home, combo["combo_id"])
    if exec_dir.is_symlink() or not exec_dir.is_dir():
        raise store.ChimeraError("symlink_forbidden", f"Invalid or symlink combination dir: {exec_dir}")
    exec_yaml = exec_dir / "executor.yaml"
    if exec_yaml.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink executor.yaml forbidden: {exec_yaml}")
    if not exec_yaml.is_file():
        raise store.ChimeraError("missing_executor_yaml", f"combination executor.yaml missing: {exec_yaml}")
    res = core_pipeline.register(lab, [exec_yaml])
    raw_pin = str(res[0]["pin"])
    return raw_pin.split(":", 1)[1] if ":" in raw_pin else raw_pin


def _extract_secondary(review_doc: dict[str, Any], primary_key: str) -> dict[str, float]:
    out: dict[str, float] = {}
    cand_m = (review_doc.get("candidate") or {}).get("metrics") or {}
    for k, v in sorted(cand_m.items()):
        if k and k != primary_key and _is_finite(v):
            out[str(k)] = float(v)
    for row in review_doc.get("metrics") or ():
        k = row.get("key")
        if k and k != primary_key and k not in out and _is_finite(row.get("candidate")):
            out[str(k)] = float(row["candidate"])
    return out


def _entry_rank_key(ent: dict[str, Any], higher_is_better: bool, *, include_stage: bool) -> tuple[Any, ...]:
    st_rank = 1 if (not include_stage or ent.get("stage", "final") == "final") else 0
    adopt_rank = 1 if ent.get("can_propose_adopt") else 0
    ok_c = 1 if ent.get("constraints_ok") else 0
    complete_rank = 0 if ent.get("incomplete") else 1
    sc_ok, sc_val = _oriented_score(ent.get("primary_score"), higher_is_better)
    return (-st_rank, -adopt_rank, -ok_c, -complete_rank, -sc_ok, -sc_val, ent["combo_id"])


def _eval_one_combo(
    lab: core_pipeline.Lab,
    *,
    tournament_id: str,
    round_idx: int,
    combo: dict[str, Any],
    cand_pin: str,
    base_pin: str,
    runtime_pin: str,
    bm_meta: dict[str, Any],
    seeds: list[int],
    max_seconds_per_run: int,
    granted_by: str,
    eff_env: dict[str, str],
    user_constraints: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    hib = bm_meta["higher_is_better"]
    n_slots = len(seeds) * 2
    tag = digest_of({"t": tournament_id, "r": round_idx, "c": combo["combo_id"], "s": list(seeds)})[:6]
    exp_doc: dict[str, Any] = {
        "schema": "autolab.exp.v1",
        "name": _sanitize_exp_name(f"ch-{tournament_id[:14]}-r{round_idx}-{combo['combo_id'][:16]}-{tag}"),
        "version": "1",
        "evidence_tier": bm_meta["evidence_tier"],
        "hypothesis": f"Chimera {tournament_id} R{round_idx}: {combo['combo_id']} ({cand_pin}) vs {base_pin}",
        "runtime": runtime_pin,
        "benchmark": bm_meta["benchmark_pin"],
        "design": {
            "kind": "ab",
            "arms": {"baseline": {"executor": base_pin}, "candidate": {"executor": cand_pin}},
        },
        "seeds": list(seeds),
        "criteria": {
            "evaluator": bm_meta["evaluator"],
            "metric": bm_meta["metric"],
            "compare": "candidate - baseline",
            "supported_if": "> 0.0" if hib else "< 0.0",
            "not_supported_if": "<= 0.0" if hib else ">= 0.0",
        },
        "compute": {"max_seconds_per_run": int(max_seconds_per_run)},
        "limits": {"total_seconds": max(60, int(max_seconds_per_run) * n_slots), "max_runs": max(4, n_slots * 2)},
    }
    planned = core_pipeline.plan(lab, exp_doc)
    done = core_pipeline.run_experiment(
        lab, exp_doc, planned["plan_digest"], granted_by,
        actor="chimera", surface=f"autolab-chimera {MODULE_VERSION}",
        extra_env=eff_env, allow_exec_reuse=False,
    )
    exp_id = str(done["exp_id"])
    rev_constraints: list[dict[str, Any]] = [
        {"key": bm_meta["metric"], "direction": "max" if hib else "min"},
        *(user_constraints or ()),
    ]
    rev = core_pipeline.review(lab, exp_id, constraints=rev_constraints)
    prim = rev.get("primary") or {}
    c_score = float(prim["candidate"]) if _is_finite(prim.get("candidate")) else None
    b_score = float(prim["baseline"]) if _is_finite(prim.get("baseline")) else None
    delta = float(prim["delta"]) if _is_finite(prim.get("delta")) else None
    return {
        "combo_id": combo["combo_id"],
        "executor_pin": cand_pin,
        "composed_from": list(combo["composed_from"]),
        "slot_map": dict(combo["slot_map"]),
        "parent_sources": list(combo["parent_sources"]),
        "licenses": list(combo["licenses"]),
        "round": round_idx,
        "seeds_evaluated": list(seeds),
        "exp_id": exp_id,
        "plan_digest": planned["plan_digest"],
        "review_id": rev.get("review_id"),
        "verdict": rev.get("verdict"),
        "can_propose_adopt": bool(rev.get("can_propose_adopt")),
        "primary_metric": bm_meta["metric"],
        "primary_score": c_score,
        "baseline_score": b_score,
        "delta_vs_baseline": delta,
        "constraints_ok": bool(rev.get("constraints_ok")),
        "incomplete": bool(rev.get("incomplete")),
        "reasons": list(rev.get("reasons") or ()),
        "secondary_metrics": _extract_secondary(rev, bm_meta["metric"]),
        "review": rev,
    }


def _seeds_key(entry: dict[str, Any]) -> tuple[int, ...]:
    raw = entry.get("seeds_evaluated") or ()
    return tuple(sorted(int(s) for s in raw if isinstance(s, int) and not isinstance(s, bool)))


def compute_marginal_ablation(
    entries: list[dict[str, Any]], *, higher_is_better: bool = True,
) -> list[dict[str, Any]]:
    """Compute exact ceteris-paribus marginal_ablation_delta (identical seeds, complete & constraint-clean only)."""
    dedup: dict[tuple[tuple[tuple[str, str], ...], tuple[int, ...]], dict[str, Any]] = {}
    for ent in entries:
        smap = ent.get("slot_map")
        if (
            not isinstance(smap, dict)
            or not _is_finite(ent.get("primary_score"))
            or ent.get("incomplete")
            or ent.get("constraints_ok", True) is False
        ):
            continue
        key = (tuple(sorted(smap.items())), _seeds_key(ent))
        if key not in dedup:
            dedup[key] = ent
    valid = list(dedup.values())

    comp_slots: dict[tuple[str, str], None] = {}
    for ent in entries:
        for sl, pin in sorted((ent.get("slot_map") or {}).items()):
            comp_slots[(sl, pin)] = None

    report: list[dict[str, Any]] = []
    for sl, pin in sorted(comp_slots):
        with_list = [e for e in valid if e["slot_map"].get(sl) == pin]
        without_list = [e for e in valid if e["slot_map"].get(sl) != pin]
        best_pairs: dict[Any, tuple[tuple[int, ...], dict[str, Any], dict[str, Any]]] = {}
        for w in with_list:
            w_seeds = _seeds_key(w)
            w_other = {k: v for k, v in w["slot_map"].items() if k != sl}
            w_sig = tuple(sorted(w["slot_map"].items()))
            for wo in without_list:
                if _seeds_key(wo) != w_seeds:
                    continue
                wo_other = {k: v for k, v in wo["slot_map"].items() if k != sl}
                if w_other != wo_other:
                    continue
                pair_sig = (w_sig, tuple(sorted(wo["slot_map"].items())))
                prev = best_pairs.get(pair_sig)
                if prev is None or (len(w_seeds), w_seeds) > (len(prev[0]), prev[0]):
                    best_pairs[pair_sig] = (w_seeds, w, wo)
        pairs = [(w, wo) for _, w, wo in best_pairs.values()]
        if not pairs:
            report.append({
                "component": pin, "slot": sl, "pair_count": 0,
                "mean_delta": None, "win_rate": None, "secondary_deltas": {},
                "status": "insufficient_pairs",
            })
            continue
        deltas = [float(w["primary_score"]) - float(wo["primary_score"]) for w, wo in pairs]
        wins = sum(1 for d in deltas if (d > 0.0 if higher_is_better else d < 0.0))
        sec_buckets: dict[str, list[float]] = {}
        for w, wo in pairs:
            ws = w.get("secondary_metrics") or {}
            wos = wo.get("secondary_metrics") or {}
            for sk in sorted(set(ws) & set(wos)):
                if _is_finite(ws[sk]) and _is_finite(wos[sk]):
                    sec_buckets.setdefault(sk, []).append(float(ws[sk]) - float(wos[sk]))
        sec_deltas = {k: round(sum(vs) / len(vs), 6) for k, vs in sorted(sec_buckets.items()) if vs}
        report.append({
            "component": pin,
            "slot": sl,
            "pair_count": len(pairs),
            "mean_delta": round(sum(deltas) / len(deltas), 6),
            "win_rate": round(wins / len(deltas), 4),
            "secondary_deltas": sec_deltas,
            "status": "ok",
        })

    def _sort_key(r: dict[str, Any]) -> tuple[Any, ...]:
        if r["status"] != "ok" or not _is_finite(r["mean_delta"]):
            return (1, 0.0, r["slot"], r["component"])
        orient = -float(r["mean_delta"]) if higher_is_better else float(r["mean_delta"])
        return (0, orient, r["slot"], r["component"])

    report.sort(key=_sort_key)
    return report


def _rank_leaderboard(entries: list[dict[str, Any]], higher_is_better: bool) -> list[dict[str, Any]]:
    ordered = sorted(entries, key=lambda ent: _entry_rank_key(ent, higher_is_better, include_stage=True))
    return [
        {
            "rank": idx, "combo_id": ent["combo_id"], "executor_pin": ent["executor_pin"],
            "stage": ent.get("stage", "final"), "seeds_evaluated": ent["seeds_evaluated"],
            "composed_from": ent["composed_from"], "parent_sources": ent["parent_sources"],
            "licenses": ent["licenses"], "verdict": ent["verdict"],
            "can_propose_adopt": ent["can_propose_adopt"], "primary_score": ent["primary_score"],
            "baseline_score": ent["baseline_score"], "delta_vs_baseline": ent["delta_vs_baseline"],
            "constraints_ok": ent["constraints_ok"], "incomplete": ent["incomplete"],
            "reasons": ent["reasons"], "exp_id": ent["exp_id"], "review_id": ent["review_id"],
            "ablated_slot": ent.get("ablated_slot"),
        }
        for idx, ent in enumerate(ordered, 1)
    ]


def _validate_competition_inputs(
    *,
    tournament_id: Any,
    benchmark_pin: Any,
    runtime_pin: Any,
    baseline: Any,
    combinations: Any,
    seeds: Any,
    strategy: Any,
    top_k: Any,
    evaluator: Any,
    metric: Any,
    max_seconds_per_run: Any,
    granted_by: Any,
    extra_env: Any,
    constraints: Any,
    trace_id: Any,
) -> tuple[str, list[int], dict[str, str], list[dict[str, Any]]]:
    tid = store.validate_id(tournament_id, field="tournament_id")
    if strategy not in STRATEGIES:
        raise store.ChimeraError("invalid_strategy", f"strategy must be one of {STRATEGIES}, got {strategy!r}")
    if not isinstance(benchmark_pin, str) or not benchmark_pin.strip():
        raise store.ChimeraError("invalid_benchmark", "benchmark_pin must be a non-empty string")
    if not isinstance(runtime_pin, str) or not runtime_pin.strip():
        raise store.ChimeraError("invalid_runtime", "runtime_pin must be a non-empty string")
    if not isinstance(baseline, str) or not baseline.strip():
        raise store.ChimeraError("invalid_baseline", "baseline must be a non-empty string")
    if not isinstance(combinations, (list, tuple)) or not combinations:
        raise store.ChimeraError("missing_combinations", "compete requires at least one combination ID")
    if not isinstance(seeds, (list, tuple)) or not seeds:
        raise store.ChimeraError("invalid_seeds", "seeds must be a non-empty list of non-negative integers")
    seed_list: list[int] = []
    for s in seeds:
        if isinstance(s, bool) or not isinstance(s, int) or s < 0:
            raise store.ChimeraError("invalid_seeds", f"each seed must be a non-negative integer, got {s!r}")
        seed_list.append(s)
    if len(set(seed_list)) != len(seed_list):
        raise store.ChimeraError("invalid_seeds", f"duplicate seeds are forbidden: {seed_list}")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise store.ChimeraError("invalid_top_k", f"top_k must be integer >= 1, got {top_k!r}")
    if (
        isinstance(max_seconds_per_run, bool)
        or not isinstance(max_seconds_per_run, int)
        or max_seconds_per_run < 1
        or max_seconds_per_run > 604800
    ):
        raise store.ChimeraError(
            "invalid_max_seconds", f"max_seconds_per_run must be integer in [1, 604800], got {max_seconds_per_run!r}",
        )
    if evaluator is not None and (not isinstance(evaluator, str) or not evaluator.strip()):
        raise store.ChimeraError("invalid_evaluator", "evaluator must be a non-empty string")
    if metric is not None and (not isinstance(metric, str) or not metric.strip()):
        raise store.ChimeraError("invalid_metric", "metric must be a non-empty string")
    if not isinstance(granted_by, str) or not granted_by.strip():
        raise store.ChimeraError("missing_granted_by", "compete requires non-empty granted_by")
    if extra_env is not None:
        if not isinstance(extra_env, dict):
            raise store.ChimeraError("invalid_extra_env", "extra_env must be a dict")
        req_scope = extra_env.get("AUTOLAB_EVAL_SCOPE")
        if req_scope is not None and str(req_scope).strip().lower() != "dev":
            raise store.ChimeraError(
                "private_split_forbidden",
                f"Chimera competition is dev-only; refusing AUTOLAB_EVAL_SCOPE={req_scope!r}",
            )
    norm_constraints: list[dict[str, Any]] = []
    if constraints is not None:
        if not isinstance(constraints, (list, tuple)) or not all(isinstance(c, dict) for c in constraints):
            raise store.ChimeraError("invalid_constraints", "constraints must be a list of dicts")
        norm_constraints = [dict(c) for c in constraints]
    store.validate_trace_subject(trace_id)
    store.assert_not_claude(
        tid, benchmark_pin, runtime_pin, baseline, combinations, evaluator, metric,
        granted_by, extra_env, norm_constraints, trace_id, field="tournament",
    )
    eff_env = {**(extra_env or {}), "AUTOLAB_EVAL_SCOPE": "dev"}
    return tid, seed_list, eff_env, norm_constraints


def run_competition(
    home: Path | str,
    *,
    tournament_id: str,
    benchmark_pin: str | None = None,
    runtime_pin: str | None = None,
    baseline: str | None = None,
    combinations: list[str] | tuple[str, ...],
    seeds: list[int] | tuple[int, ...],
    strategy: str = "grid",
    top_k: int = 2,
    higher_is_better: bool | None = None,
    evaluator: str | None = None,
    metric: str | None = None,
    max_seconds_per_run: int = 60,
    granted_by: str = "owner",
    pool: Path | str | dict[str, Any] | None = None,
    artifacts: Path | str | None = None,
    extra_env: dict[str, str] | None = None,
    constraints: list[dict[str, Any]] | None = None,
    problem_id: str | None = None,
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Run fair dev-only competition (grid|tournament|ablation) over Chimera combinations via autolab.pipeline."""
    guards.assert_no_symlink_ancestors(home, "chimera", "tournaments")
    eff_prob = store.validate_id(problem_id, field="problem_id") if problem_id is not None else None
    if eff_prob is not None:
        store.assert_not_claude(eff_prob, field="problem_id")
        from . import brief as brief_mod
        if not (benchmark_pin and runtime_pin and baseline):
            pins = brief_mod.resolve_problem_pins(
                home, eff_prob, benchmark_pin=benchmark_pin, runtime_pin=runtime_pin,
                baseline=baseline, store_root=artifacts,
            )
            benchmark_pin, runtime_pin, baseline = pins["benchmark_pin"], pins["runtime_pin"], pins["baseline"]
        elif (Path(home) / "problems" / f"{eff_prob}.json").exists():
            pdoc = brief_mod._read_problem_and_baseline(home, eff_prob)
            guards.assert_no_hardware_gate(
                home, workspace_dir=pdoc.get("workspace_dir"),
                environment_pin=pdoc.get("environment_pin"), store_root=artifacts,
            )
    tid, seed_list, eff_env, user_constraints = _validate_competition_inputs(
        tournament_id=tournament_id, benchmark_pin=benchmark_pin, runtime_pin=runtime_pin,
        baseline=baseline, combinations=combinations, seeds=seeds, strategy=strategy, top_k=top_k,
        evaluator=evaluator, metric=metric, max_seconds_per_run=max_seconds_per_run,
        granted_by=granted_by, extra_env=extra_env, constraints=constraints, trace_id=trace_id,
    )
    assert isinstance(benchmark_pin, str) and isinstance(runtime_pin, str) and isinstance(baseline, str)
    rec_path = tournament_record_path(home, tid)
    with store.chimera_lock(home, f"tour-{tid}"):
        if rec_path.exists() or rec_path.is_symlink():
            raise store.ChimeraError("tournament_exists", f"tournament {tid!r} already exists (immutable)")

        lab = core_pipeline.Lab(home, pool=pool, artifacts=artifacts)
        rt_pins = {s["pin"] for s in core_pipeline.specs(lab, "runtime")}
        if runtime_pin not in rt_pins:
            raise store.ChimeraError("unknown_runtime", f"runtime {runtime_pin!r} is not registered in ledger")
        bm_meta = _resolve_benchmark_meta(lab, benchmark_pin, evaluator, metric, higher_is_better)
        hib = bm_meta["higher_is_better"]

        combo_recs: dict[str, dict[str, Any]] = {}
        combo_pins: dict[str, str] = {}
        ordered_cids: list[str] = []
        for raw_cid in combinations:
            cid = store.validate_id(raw_cid, field="combo_id")
            if cid in combo_recs:
                continue
            rec = recombine.get_combination(home, cid, verify_files=True)
            _check_combo_hardware(home, rec, artifacts)
            combo_recs[cid] = rec
            combo_pins[cid] = _ensure_registered(lab, home, rec)
            ordered_cids.append(cid)

        base_combo: dict[str, Any] | None = None
        if "@" in baseline:
            exec_pins = {s["pin"] for s in core_pipeline.specs(lab, "executor")}
            if baseline not in exec_pins:
                raise store.ChimeraError("unknown_baseline", f"baseline executor {baseline!r} is not registered")
            base_pin = baseline
        else:
            base_cid = store.validate_id(baseline, field="baseline")
            base_combo = combo_recs.get(base_cid) or recombine.get_combination(home, base_cid, verify_files=True)
            if base_cid not in combo_recs:
                _check_combo_hardware(home, base_combo, artifacts)
            base_pin = combo_pins.get(base_cid) or _ensure_registered(lab, home, base_combo)
            if strategy == "ablation" and base_cid not in combo_recs:
                combo_recs[base_cid] = base_combo
                combo_pins[base_cid] = base_pin
                ordered_cids.insert(0, base_cid)

        rounds_log: list[dict[str, Any]] = []
        final_entries: dict[str, dict[str, Any]] = {}
        screening_entries: list[dict[str, Any]] = []

        if strategy == "grid":
            r_entries = []
            for cid in ordered_cids:
                ent = _eval_one_combo(
                    lab, tournament_id=tid, round_idx=1, combo=combo_recs[cid], cand_pin=combo_pins[cid],
                    base_pin=base_pin, runtime_pin=runtime_pin, bm_meta=bm_meta, seeds=seed_list,
                    max_seconds_per_run=max_seconds_per_run, granted_by=granted_by.strip(), eff_env=eff_env,
                    user_constraints=user_constraints,
                )
                ent["stage"] = "final"
                r_entries.append(ent)
                final_entries[cid] = ent
            rounds_log.append({
                "round": 1, "stage": "final", "seeds": seed_list,
                "evaluated": [e["combo_id"] for e in r_entries],
            })

        elif strategy == "tournament":
            screen_seeds = seed_list[:1]
            r1_entries: list[dict[str, Any]] = []
            for cid in ordered_cids:
                ent = _eval_one_combo(
                    lab, tournament_id=tid, round_idx=1, combo=combo_recs[cid], cand_pin=combo_pins[cid],
                    base_pin=base_pin, runtime_pin=runtime_pin, bm_meta=bm_meta, seeds=screen_seeds,
                    max_seconds_per_run=max_seconds_per_run, granted_by=granted_by.strip(), eff_env=eff_env,
                    user_constraints=user_constraints,
                )
                r1_entries.append(ent)
            screening_entries = list(r1_entries)
            r1_ranked = sorted(r1_entries, key=lambda e: _entry_rank_key(e, hib, include_stage=False))
            promote_ids = [e["combo_id"] for e in r1_ranked[: min(top_k, len(r1_ranked))]]
            rounds_log.append({
                "round": 1, "stage": "screening", "seeds": screen_seeds,
                "evaluated": [e["combo_id"] for e in r1_entries], "promoted": promote_ids,
            })
            for ent in r1_entries:
                if ent["combo_id"] not in promote_ids:
                    ent["stage"] = "eliminated"
                    final_entries[ent["combo_id"]] = ent
            if len(seed_list) > 1:
                r2_eval: list[str] = []
                for cid in promote_ids:
                    ent2 = _eval_one_combo(
                        lab, tournament_id=tid, round_idx=2, combo=combo_recs[cid], cand_pin=combo_pins[cid],
                        base_pin=base_pin, runtime_pin=runtime_pin, bm_meta=bm_meta, seeds=seed_list,
                        max_seconds_per_run=max_seconds_per_run, granted_by=granted_by.strip(), eff_env=eff_env,
                        user_constraints=user_constraints,
                    )
                    ent2["stage"] = "final"
                    final_entries[cid] = ent2
                    r2_eval.append(cid)
                rounds_log.append({"round": 2, "stage": "final", "seeds": seed_list, "evaluated": r2_eval})
            else:
                for ent in r1_entries:
                    if ent["combo_id"] in promote_ids:
                        ent["stage"] = "final"
                        final_entries[ent["combo_id"]] = ent

        else:  # ablation
            anchor_cid = base_combo["combo_id"] if base_combo is not None else ordered_cids[0]
            anchor_slots = combo_recs[anchor_cid]["slot_map"]
            selected: list[tuple[str, str | None]] = []
            for cid in ordered_cids:
                smap = combo_recs[cid]["slot_map"]
                diffs = [sl for sl in sorted(set(anchor_slots) | set(smap)) if anchor_slots.get(sl) != smap.get(sl)]
                if len(diffs) <= 1:
                    selected.append((cid, diffs[0] if len(diffs) == 1 else None))
            if not selected:
                selected = [(cid, None) for cid in ordered_cids]
            eval_cids: list[str] = []
            for cid, diff_sl in selected:
                ent = _eval_one_combo(
                    lab, tournament_id=tid, round_idx=1, combo=combo_recs[cid], cand_pin=combo_pins[cid],
                    base_pin=base_pin, runtime_pin=runtime_pin, bm_meta=bm_meta, seeds=seed_list,
                    max_seconds_per_run=max_seconds_per_run, granted_by=granted_by.strip(), eff_env=eff_env,
                    user_constraints=user_constraints,
                )
                ent["stage"] = "final"
                ent["ablated_slot"] = diff_sl
                final_entries[cid] = ent
                eval_cids.append(cid)
            rounds_log.append({
                "round": 1, "stage": "ablation", "anchor": anchor_cid,
                "seeds": seed_list, "evaluated": eval_cids,
            })

        all_entries = [final_entries[cid] for cid in ordered_cids if cid in final_entries]
        board = _rank_leaderboard(all_entries, hib)
        ablation_rows = compute_marginal_ablation([*all_entries, *screening_entries], higher_is_better=hib)
        winner = board[0] if board else None
        cert_eligible = guards.is_adoptable_winner(winner)
        cert_target = eff_prob or "<problem_id>"
        cert_cmd = (
            f"autolab-p certify {cert_target} --pin {winner['executor_pin']} --granted-by owner"
            if cert_eligible else None
        )
        parent_msg_ids = [combo_recs[cid]["msg_id"] for cid in ordered_cids if combo_recs[cid].get("msg_id")]
        eff_trace = trace_id or next(
            (combo_recs[cid].get("trace_id") for cid in ordered_cids if combo_recs[cid].get("trace_id")),
            None,
        )
        env = store.emit_chimera_message(
            home,
            trace_subject=eff_trace,
            producer="autolab_chimera.compete",
            kind="tournament_completed",
            subject_id=tid,
            payload={
                "tournament_id": tid, "strategy": strategy, "benchmark_pin": benchmark_pin,
                "runtime_pin": runtime_pin, "baseline_pin": base_pin, "evaluation_scope": "dev",
                "winner": winner["combo_id"] if winner else None, "parent_msg_ids": parent_msg_ids,
            },
            parent_msg_id=parent_msg_ids[-1] if parent_msg_ids else None,
        )
        record: dict[str, Any] = {
            "schema": TOURNAMENT_SCHEMA, "tournament_id": tid, "problem_id": eff_prob,
            "strategy": strategy, "evaluation_scope": "dev", "benchmark_pin": benchmark_pin,
            "benchmark_digest": bm_meta["benchmark_digest"], "runtime_pin": runtime_pin,
            "evaluator": bm_meta["evaluator"], "primary_metric": bm_meta["metric"],
            "higher_is_better": hib, "baseline_pin": base_pin, "seeds": seed_list,
            "top_k": top_k if strategy == "tournament" else None, "rounds": rounds_log,
            "entries": all_entries, "leaderboard": board, "marginal_ablation_delta": ablation_rows,
            "winner": winner, "next_certify_command": cert_cmd, "parent_msg_ids": parent_msg_ids,
            "msg_id": env["msg_id"], "parent_msg_id": env["parent_msg_id"],
            "trace_id": env["trace_id"], "created_at": time.time(),
        }
        store.atomic_write_json(rec_path, record)
        return record


def get_tournament(home: Path | str, tournament_id: str) -> dict[str, Any]:
    guards.assert_no_symlink_ancestors(home, "chimera", "tournaments")
    tid = store.validate_id(tournament_id, field="tournament_id")
    rec_path = tournament_record_path(home, tid)
    if not rec_path.exists():
        raise store.ChimeraError("unknown_tournament", f"tournament {tid!r} not found", {"tournament_id": tid})
    doc = store.read_json(rec_path)
    guards.validate_tournament_record(doc, tid, rec_path)
    return doc


def get_leaderboard(home: Path | str, tournament_id: str) -> dict[str, Any]:
    doc = get_tournament(home, tournament_id)
    return {
        "schema": "autolab_chimera.leaderboard.v1",
        "tournament_id": doc["tournament_id"],
        "strategy": doc["strategy"],
        "evaluation_scope": doc["evaluation_scope"],
        "benchmark_pin": doc["benchmark_pin"],
        "runtime_pin": doc["runtime_pin"],
        "primary_metric": doc["primary_metric"],
        "higher_is_better": doc["higher_is_better"],
        "winner": doc.get("winner"),
        "leaderboard": doc.get("leaderboard") or [],
        "next_certify_command": doc.get("next_certify_command"),
    }


def get_ablation(home: Path | str, tournament_id: str) -> dict[str, Any]:
    doc = get_tournament(home, tournament_id)
    return {
        "schema": "autolab_chimera.ablation.v1",
        "tournament_id": doc["tournament_id"],
        "strategy": doc["strategy"],
        "primary_metric": doc["primary_metric"],
        "higher_is_better": doc["higher_is_better"],
        "marginal_ablation_delta": doc.get("marginal_ablation_delta") or [],
    }
