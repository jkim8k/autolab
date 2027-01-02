"""LLM-First Chimera briefing & Problem pin inheritance (RO, ZERO SQLite, pure set-difference).

INPUT : (home, optional tournament_id, optional problem_id, max_untried)
OUTPUT: autolab_chimera.brief.v1 compact JSON or resolved {benchmark_pin, runtime_pin, baseline}
MODULE_VERSION 1.0
"""

from __future__ import annotations

import itertools
import json
import math
import os
import stat
from pathlib import Path
from typing import Any

import yaml

from . import collect, compete, components, guards, recombine, store

MODULE_VERSION = "1.3"
BRIEF_SCHEMA = "autolab_chimera.brief.v1"
PROBLEM_SCHEMA = "autolab_p.problem.v1"
DECISION_SCHEMA = "autolab_p.decision.v1"
MAX_UNTRIED_LIMIT = 256


def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _read_problem_and_baseline(home: Path | str, problem_id: str) -> dict[str, Any]:
    """Read <home>/problems/<pid>.json + reconcile latest committed adopt decision (RO, 0-SQLite)."""
    pid = store.validate_id(problem_id, field="problem_id")
    store.assert_not_claude(pid, field="problem_id")
    home_p = Path(home)
    p_dir = guards.assert_no_symlink_ancestors(home_p, "problems")
    p_path = p_dir / f"{pid}.json"
    if p_path.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink problem record forbidden: {p_path}")
    if not p_path.is_file():
        raise store.ChimeraError("unknown_problem", f"Problem {pid!r} not found in {home_p}", {"problem_id": pid})
    doc = store.read_json(p_path)
    if doc.get("schema") != PROBLEM_SCHEMA or doc.get("problem_id") != pid:
        raise store.ChimeraError("corrupt_problem", f"Invalid problem record: {p_path}", {"problem_id": pid})

    approved = doc.get("approved_baseline")
    latest_act: dict[str, str] = {}
    d_dir = guards.assert_no_symlink_ancestors(home_p, "decisions")
    d_path = d_dir / f"{pid}.jsonl"
    if d_path.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink decision log forbidden: {d_path}")
    if d_path.is_file():
        try:
            lines = d_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as err:
            raise store.ChimeraError("corrupt_decision_log", f"Cannot read {d_path}: {err}") from err
        for lineno, raw in enumerate(lines, 1):
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError as err:
                raise store.ChimeraError("corrupt_decision_log", f"Corrupt JSON {d_path}:{lineno}: {err}") from err
            if not isinstance(rec, dict) or rec.get("schema") != DECISION_SCHEMA:
                raise store.ChimeraError("corrupt_decision_log", f"Invalid decision entry {d_path}:{lineno}")
            tpin = rec.get("target_pin")
            if isinstance(tpin, str) and tpin.strip():
                latest_act[tpin.strip()] = str(rec.get("action") or "")
            if rec.get("action") == "adopt":
                nb = rec.get("new_baseline")
                approved = str(nb).strip() if isinstance(nb, str) and nb.strip() else None

    out = dict(doc)
    out["approved_baseline"] = str(approved).strip() if isinstance(approved, str) and approved.strip() else None
    out["_rejected_pins"] = sorted(p for p, act in latest_act.items() if act == "reject")
    return out


def _read_workspace_champion(
    home: Path | str, workspace_dir: Any, *, store_root: Path | str | None = None,
) -> str | None:
    if not isinstance(workspace_dir, str) or not workspace_dir.strip() or "\x00" in workspace_dir:
        return None
    ws = Path(workspace_dir)
    if ws.is_symlink() or not ws.is_dir():
        return None
    store.assert_not_private_home_path(home, ws, store_root=store_root)
    cp = ws / ".autolab_champion.json"
    if cp.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink champion record forbidden: {cp}")
    if not cp.is_file():
        return None
    doc = store.read_json(cp)
    pin = doc.get("champion_pin")
    return pin.strip() if isinstance(pin, str) and pin.strip() else None


def _best_dev_candidate(
    home: Path | str, prob: dict[str, Any], *, store_root: Path | str | None = None,
) -> str | None:
    """Resolve non-rejected dev exploration leader from problem record or workspace champion file."""
    rejected = set(prob.get("_rejected_pins") or ())
    raw_leader = prob.get("exploration_leader")
    explicit_leader = raw_leader.strip() if isinstance(raw_leader, str) and raw_leader.strip() else None
    leader = explicit_leader or _read_workspace_champion(home, prob.get("workspace_dir"), store_root=store_root)
    return leader if (leader and leader not in rejected) else None


def _suggested_baseline(
    home: Path | str, prob: dict[str, Any], *, store_root: Path | str | None = None,
) -> str | None:
    """Resolve non-binding candidate baseline in order: approved_baseline -> best_dev_candidate -> code_parent."""
    approved = prob.get("approved_baseline")
    if isinstance(approved, str) and approved.strip():
        return approved.strip()
    leader = _best_dev_candidate(home, prob, store_root=store_root)
    if leader:
        return leader
    rejected = set(prob.get("_rejected_pins") or ())
    code_parent = prob.get("code_parent")
    if isinstance(code_parent, str) and code_parent.strip() and code_parent.strip() not in rejected:
        return code_parent.strip()
    return None


def _scan_workspace_pins(
    home: Path | str, workspace_dir: Any, *, store_root: Path | str | None = None,
) -> tuple[str | None, str | None]:
    """Read-only non-symlink YAML scan of workspace_dir for benchmark@v and runtime@v pins."""
    if not isinstance(workspace_dir, str) or not workspace_dir.strip() or "\x00" in workspace_dir:
        return None, None
    ws = Path(workspace_dir)
    if ws.is_symlink() or not ws.is_dir():
        return None, None
    store.assert_not_private_home_path(home, ws, store_root=store_root)
    bm_pin: str | None = None
    rt_pin: str | None = None
    exp_bm: str | None = None
    exp_rt: str | None = None
    for root_s, dirs, files in os.walk(ws, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        rp = Path(root_s)
        for d in list(dirs):
            if (rp / d).is_symlink():
                dirs.remove(d)
        for fn in sorted(files):
            if not fn.endswith((".yaml", ".yml")):
                continue
            fp = rp / fn
            try:
                st = os.lstat(fp)
            except OSError as err:
                raise store.ChimeraError("invalid_workspace_spec", f"Cannot stat {fp}: {err}") from err
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            try:
                doc = yaml.safe_load(fp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as err:
                raise store.ChimeraError("invalid_workspace_spec", f"Unreadable YAML {fp}: {err}") from err
            if not isinstance(doc, dict):
                continue
            sc = doc.get("schema")
            if sc == "autolab.benchmark.v1" and not bm_pin and doc.get("name") and doc.get("version") is not None:
                bm_pin = f"{doc['name']}@{doc['version']}"
            elif sc == "autolab.runtime.v1" and not rt_pin and doc.get("name") and doc.get("version") is not None:
                rt_pin = f"{doc['name']}@{doc['version']}"
            elif sc == "autolab.exp.v1":
                if not exp_bm and isinstance(doc.get("benchmark"), str) and doc["benchmark"].strip():
                    exp_bm = doc["benchmark"].strip()
                if not exp_rt and isinstance(doc.get("runtime"), str) and doc["runtime"].strip():
                    exp_rt = doc["runtime"].strip()
    return bm_pin or exp_bm, rt_pin or exp_rt


def resolve_problem_pins(
    home: Path | str,
    problem_id: str,
    *,
    benchmark_pin: str | None = None,
    runtime_pin: str | None = None,
    baseline: str | None = None,
    store_root: Path | str | None = None,
) -> dict[str, Any]:
    """Inherit missing benchmark/runtime/baseline pins from <home>/problems/<pid>.json & workspace (fail-closed)."""
    prob = _read_problem_and_baseline(home, problem_id)
    guards.assert_no_hardware_gate(
        home, workspace_dir=prob.get("workspace_dir"),
        environment_pin=prob.get("environment_pin"), store_root=store_root,
    )
    ws_bm, ws_rt = _scan_workspace_pins(home, prob.get("workspace_dir"), store_root=store_root)
    raw_bm = benchmark_pin.strip() if isinstance(benchmark_pin, str) and benchmark_pin.strip() else None
    raw_rt = runtime_pin.strip() if isinstance(runtime_pin, str) and runtime_pin.strip() else None
    raw_base = baseline.strip() if isinstance(baseline, str) and baseline.strip() else None

    eff_bm = raw_bm or (prob.get("benchmark_pin") or None) or ws_bm
    eff_rt = raw_rt or (prob.get("runtime_pin") or None) or ws_rt
    eff_base = raw_base or prob.get("approved_baseline")

    missing = [
        name for name, val in (("benchmark", eff_bm), ("runtime", eff_rt), ("baseline", eff_base))
        if not (isinstance(val, str) and val.strip())
    ]
    if missing:
        detail: dict[str, Any] = {"problem_id": prob["problem_id"], "missing": missing}
        if missing == ["baseline"]:
            sug = _suggested_baseline(home, prob, store_root=store_root)
            if sug:
                detail["suggested_baseline"] = sug
                detail["hint"] = (
                    f"No human-approved baseline yet for {prob['problem_id']!r}. "
                    f"Pass baseline={sug!r} explicitly to chimera_compete, "
                    "or record an explicit human adopt decision first."
                )
        raise store.ChimeraError(
            "missing_inherited_pin",
            f"Problem {prob['problem_id']!r} cannot resolve required pin(s): {', '.join(missing)}",
            detail,
        )
    inherited = [
        name for name, raw in (("benchmark", raw_bm), ("runtime", raw_rt), ("baseline", raw_base))
        if raw is None
    ]
    return {
        "problem_id": prob["problem_id"], "benchmark_pin": str(eff_bm).strip(),
        "runtime_pin": str(eff_rt).strip(), "baseline": str(eff_base).strip(), "inherited": inherited,
    }


def _safe_load_dir(
    home: Path, sub: str, loader: Any, warnings: list[str], scope: str,
) -> list[dict[str, Any]]:
    try:
        directory = guards.assert_no_symlink_ancestors(home, "chimera", sub)
    except store.ChimeraError as err:
        warnings.append(f"{scope}: {err}")
        return []
    if not directory.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(directory.glob("*.json")):
        try:
            out.append(loader(p))
        except (store.ChimeraError, OSError, ValueError, KeyError, TypeError) as err:
            warnings.append(f"{scope}/{p.name}: {err}")
    return out


def _ablation_ranking(tour: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(tour, dict):
        return {"positive": [], "negative": [], "neutral": [], "insufficient_pairs": []}
    hib = bool(tour.get("higher_is_better", True))
    pos: list[tuple[float, dict[str, Any]]] = []
    neg: list[tuple[float, dict[str, Any]]] = []
    neu: list[dict[str, Any]] = []
    insuff: list[dict[str, Any]] = []
    for row in tour.get("marginal_ablation_delta") or ():
        if row.get("status") != "ok" or not _is_finite(row.get("mean_delta")):
            insuff.append(row)
            continue
        md = float(row["mean_delta"])
        gain = md if hib else -md
        if gain > 0.0:
            pos.append((-gain, row))
        elif gain < 0.0:
            neg.append((gain, row))
        else:
            neu.append(row)
    pos.sort(key=lambda pair: (pair[0], pair[1].get("slot", ""), pair[1].get("component", "")))
    neg.sort(key=lambda pair: (pair[0], pair[1].get("slot", ""), pair[1].get("component", "")))
    return {"positive": [r for _, r in pos], "negative": [r for _, r in neg],
            "neutral": neu, "insufficient_pairs": insuff}


def _resolve_slot_order(slots: dict[str, list[str]], combinations: list[dict[str, Any]]) -> list[str]:
    active = set(slots)
    ordered: list[str] = []
    seen: set[str] = set()
    chron = sorted(
        combinations,
        key=lambda c: (
            float(c["created_at"]) if _is_finite(c.get("created_at")) else 0.0,
            str(c.get("combo_id") or ""),
        ),
    )
    for combo in chron:
        for sl in combo.get("slot_order") or ():
            if isinstance(sl, str) and sl in active and sl not in seen:
                ordered.append(sl)
                seen.add(sl)
    for sl in sorted(active - seen):
        ordered.append(sl)
    return ordered


def _compute_untried(
    slots: dict[str, list[str]], combinations: list[dict[str, Any]], max_untried: int,
    slot_order: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int, bool]:
    slot_names = list(slot_order) if slot_order is not None else sorted(slots)
    if not slot_names:
        return [], 0, False
    total = math.prod(len(slots[sl]) for sl in slot_names)
    tried: set[tuple[str, ...]] = set()
    for combo in combinations:
        smap = combo.get("slot_map") or {}
        if isinstance(smap, dict) and set(smap) == set(slot_names):
            tried.add(tuple(str(smap[sl]) for sl in slot_names))
    untried: list[dict[str, Any]] = []
    truncated = False
    for tup in itertools.product(*(slots[sl] for sl in slot_names)):
        if tup in tried:
            continue
        if len(untried) >= max_untried:
            truncated = True
            break
        untried.append({"components": list(tup), "slot_map": dict(zip(slot_names, tup))})
    return untried, total, truncated


def chimera_brief(
    home: Path | str,
    *,
    tournament_id: str | None = None,
    problem_id: str | None = None,
    max_untried: int = 16,
    store_root: Path | str | None = None,
) -> dict[str, Any]:
    """1-call compact LLM research briefing (RO, 0-SQLite, pure mathematical set-difference)."""
    if isinstance(max_untried, bool) or not isinstance(max_untried, int) or not (0 <= max_untried <= MAX_UNTRIED_LIMIT):
        raise store.ChimeraError(
            "invalid_max_untried", f"max_untried must be an integer in [0, {MAX_UNTRIED_LIMIT}], got {max_untried!r}",
        )
    warnings: list[str] = []
    home_p = Path(home)
    sources = _safe_load_dir(
        home_p, "sources", lambda p: collect.get_source(home_p, p.stem, verify_files=False), warnings, "sources",
    )
    comps = _safe_load_dir(
        home_p, "components",
        lambda p: components.get_component(home_p, store.read_json(p).get("pin"), verify_files=False),
        warnings, "components",
    )
    combos = _safe_load_dir(
        home_p, "combinations",
        lambda p: recombine.get_combination(home_p, p.stem, verify_files=False), warnings, "combinations",
    )
    tours = _safe_load_dir(
        home_p, "tournaments", lambda p: compete.get_tournament(home_p, p.stem), warnings, "tournaments",
    )
    tours.sort(
        key=lambda r: (
            float(r["created_at"]) if _is_finite(r.get("created_at")) else 0.0,
            str(r.get("tournament_id") or ""),
        ),
        reverse=True,
    )

    target_tour = compete.get_tournament(home_p, tournament_id) if tournament_id is not None else (
        tours[0] if tours else None
    )

    slots: dict[str, list[str]] = {}
    for comp in comps:
        slots.setdefault(comp["slot"], []).append(comp["pin"])
    for sl in slots:
        slots[sl] = sorted(set(slots[sl]))

    slot_order = _resolve_slot_order(slots, combos)
    untried, total_cart, truncated = _compute_untried(slots, combos, max_untried, slot_order)

    tour_summary: dict[str, Any] | None = None
    if target_tour is not None:
        w = target_tour.get("winner") if isinstance(target_tour.get("winner"), dict) else {}
        tour_summary = {
            "tournament_id": target_tour["tournament_id"], "strategy": target_tour["strategy"],
            "evaluation_scope": target_tour["evaluation_scope"], "benchmark_pin": target_tour["benchmark_pin"],
            "runtime_pin": target_tour["runtime_pin"], "primary_metric": target_tour["primary_metric"],
            "higher_is_better": target_tour["higher_is_better"], "winner": w.get("combo_id"),
            "winner_score": w.get("primary_score"), "winner_delta": w.get("delta_vs_baseline"),
            "can_propose_adopt": guards.is_adoptable_winner(w),
            "next_certify_command": target_tour.get("next_certify_command"),
        }

    prob_summary: dict[str, Any] | None = None
    if problem_id is not None:
        prob = _read_problem_and_baseline(home_p, problem_id)
        ws_bm, ws_rt = _scan_workspace_pins(home_p, prob.get("workspace_dir"), store_root=store_root)
        best_dev = _best_dev_candidate(home_p, prob, store_root=store_root)
        suggested = _suggested_baseline(home_p, prob, store_root=store_root)
        prob_summary = {
            "problem_id": prob["problem_id"],
            "title": prob.get("title"),
            "domain": prob.get("domain"),
            "approved_baseline": prob.get("approved_baseline"),
            "best_dev_candidate": best_dev,
            "next_parent": suggested,
            "suggested_baseline": suggested,
            "benchmark_pin": prob.get("benchmark_pin") or ws_bm,
            "runtime_pin": prob.get("runtime_pin") or ws_rt,
        }

    out: dict[str, Any] = {
        "schema": BRIEF_SCHEMA,
        "counts": {
            "sources": len(sources), "components": len(comps), "slots": len(slots),
            "combinations": len(combos), "tournaments": len(tours),
        },
        "slot_order": slot_order,
        "slots": slots,
        "combinations": [
            {
                "combo_id": c["combo_id"], "composed_from": c["composed_from"],
                "slot_map": c["slot_map"], "licenses": c["licenses"], "executor_pin": c["executor_pin"],
            }
            for c in combos
        ],
        "latest_tournament": tour_summary, "ablation_ranking": _ablation_ranking(target_tour),
        "untried_combinations": untried, "total_cartesian_size": total_cart, "untried_truncated": truncated,
    }
    if prob_summary is not None:
        out["problem"] = prob_summary
    if warnings:
        out["corrupt_warnings"] = warnings
    return out
