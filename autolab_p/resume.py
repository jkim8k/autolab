"""Research state restoration & crash-safe slot-level resume (autolab.research_state.v1, P1/P3 compliant).

INPUT : (PhysLab, problem_id, apply=False, detach=False)
OUTPUT: autolab.research_state.v1 (0-write by default; apply=True resumes ONLY infra_error + pending slots)
GUARDS: Never re-runs completed valid slots (success or task_failure), refuses stopped jobs, enforces budget
MODULE_VERSION 1.0 (1.0: read-only research_resume, live reattach, infra_error/pending recovery, budget guard)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import agent_loop, decisions, pipeline
from .agent_backends import AutoModeError
from .agent_sandbox import assert_sim_only_workspace

MODULE_VERSION = "1.0"
RESEARCH_STATE_SCHEMA = "autolab.research_state.v1"


def _load_problem_jobs(home: Path | str, problem_id: str) -> list[dict[str, Any]]:
    root = agent_loop.jobs_dir(home)
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            raise AutoModeError(
                "corrupt_job_record", f"Corrupt job record {path}: {err}", {"path": str(path)},
            ) from err
        if isinstance(doc, dict) and doc.get("problem_id") == problem_id:
            found.append(doc)
    found.sort(key=lambda d: (float(d.get("created_at") or 0.0), str(d.get("job_id") or "")))
    return found


def _sum_outcomes(rev: dict[str, Any]) -> dict[str, int]:
    total = {"success": 0, "task_failure": 0, "infra_error": 0, "pending": 0}
    sides = ("candidate",) if rev.get("design_kind") == "single" else ("baseline", "candidate")
    for side in sides:
        out = (rev.get(side) or {}).get("outcomes") or {}
        for k in total:
            total[k] += int(out.get(k) or 0)
    return total


def _latest_job_event(events: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for ev in events:
        if ev.get("kind") in ("request_submitted", "request_started", "run", "job_finished"):
            det = ev.get("detail") or {}
            keys = ("job_id", "request_id", "code_parent", "baseline_pin", "candidate_pin", "evaluation_scope", "pid")
            for k in keys:
                if det.get(k) is not None:
                    out[k] = det[k]
    return out


def _build_state(lab: pipeline.PhysLab, problem_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    try:
        prob = pipeline.get_problem(lab, problem_id)
    except pipeline.PhysError as err:
        if err.reason == "unknown_problem":
            raise AutoModeError("unknown_problem", f"Problem {problem_id!r} not found") from err
        raise

    jobs = _load_problem_jobs(lab.home, problem_id)
    latest_job = jobs[-1] if jobs else None
    exps = prob.get("experiments") or []
    exp_id = (
        latest_job["exp_id"]
        if latest_job and latest_job.get("exp_id")
        else (exps[-1]["exp_id"] if exps else None)
    )
    holds = decisions.prior_hold_decisions(lab.home, problem_id)
    approved = prob.get("approved_baseline")

    known_exps = {e["exp_id"] for e in pipeline.experiments(lab)} if pipeline.has_ledger(lab) else set()
    if not exp_id or exp_id not in known_exps:
        return {
            "schema": RESEARCH_STATE_SCHEMA,
            "problem_id": problem_id,
            "approved_baseline": approved,
            "code_parent": (latest_job or {}).get("code_parent") or prob.get("code_parent"),
            "candidate": (latest_job or {}).get("candidate_pin") or prob.get("candidate"),
            "best_observed": prob.get("best_observed"),
            "latest_run": prob.get("latest_run"),
            "evaluation_scope": (latest_job or {}).get("evaluation_scope") or "development",
            "job_id": (latest_job or {}).get("job_id"),
            "request_id": (latest_job or {}).get("request_id"),
            "exp_id": None,
            "state": "idle",
            "planned": 0,
            "outcomes": {"success": 0, "task_failure": 0, "infra_error": 0, "pending": 0},
            "eligible_to_resume": 0,
            "budget": None,
            "isolation": "unverified_host",
            "isolation_unverified": True,
            "next_action": "ready_for_candidate",
            "prior_hold_conditions": holds,
            "evidence_refs": [],
        }, latest_job

    st = pipeline.status(lab, exp_id)
    rev = pipeline.review(lab, exp_id, problem_id=problem_id)
    evs = pipeline.events_all(lab, exp_id=exp_id)
    ev_meta = _latest_job_event(evs)
    alive = pipeline.is_exp_active(lab, exp_id)
    budget = pipeline.exp_budget(lab, exp_id)
    outcomes = _sum_outcomes(rev)
    planned = sum(outcomes.values())

    if alive:
        state, eligible, next_action = "running", 0, "wait_running"
    elif st.get("state") == "stopped":
        state, eligible, next_action = "stopped", 0, "stopped_by_user"
    elif st.get("state") == "done" and st.get("conclusion") is not None:
        state, eligible, next_action = "done", 0, "review_comparison"
    else:
        state = "interrupted"
        if budget.get("exhausted"):
            eligible, next_action = 0, "budget_exhausted"
        else:
            eligible = outcomes["infra_error"] + outcomes["pending"]
            next_action = "review_resume_plan" if eligible > 0 else "review_comparison"

    job_id = (latest_job or {}).get("job_id") or ev_meta.get("job_id")
    request_id = (latest_job or {}).get("request_id") or ev_meta.get("request_id")
    code_parent = (latest_job or {}).get("code_parent") or ev_meta.get("code_parent") or prob.get("code_parent")
    candidate_pin = (
        (latest_job or {}).get("candidate_pin")
        or ev_meta.get("candidate_pin")
        or prob.get("candidate")
        or (rev.get("candidate") or {}).get("pin")
    )
    ev_refs = [x for x in (rev.get("review_id"), f"exp:{exp_id}", *(rev.get("evidence_refs") or [])[:12]) if x]
    doc = {
        "schema": RESEARCH_STATE_SCHEMA,
        "problem_id": problem_id,
        "approved_baseline": approved,
        "code_parent": code_parent,
        "candidate": candidate_pin,
        "best_observed": prob.get("best_observed"),
        "latest_run": prob.get("latest_run"),
        "evaluation_scope": (
            (latest_job or {}).get("evaluation_scope") or ev_meta.get("evaluation_scope") or "development"
        ),
        "job_id": job_id,
        "request_id": request_id,
        "exp_id": exp_id,
        "state": state,
        "planned": planned,
        "outcomes": outcomes,
        "eligible_to_resume": eligible,
        "budget": budget,
        "review_id": rev.get("review_id"),
        "isolation": rev.get("isolation") or "unverified_host",
        "isolation_unverified": bool(rev.get("isolation_unverified", True)),
        "next_action": next_action,
        "prior_hold_conditions": rev.get("prior_hold_conditions") or [],
        "evidence_refs": ev_refs,
    }
    return doc, latest_job


def research_resume(
    lab: pipeline.PhysLab,
    problem_id: str,
    *,
    apply: bool = False,
    detach: bool = False,
    granted_by: str = "owner",
    actor: str = "autolab-p",
    lang: str = "en",
) -> dict[str, Any]:
    """Inspect (0-write default) or apply crash-safe resume for a research Problem."""
    state_doc, latest_job = _build_state(lab, problem_id)
    if not apply:
        return state_doc

    st = state_doc["state"]
    if st == "running":
        return {**state_doc, "reattached": True, "resumed": False}
    if st in ("done", "idle"):
        return {**state_doc, "resumed": False}
    if st == "stopped":
        raise AutoModeError(
            "resume_refused_stopped",
            f"Experiment {state_doc['exp_id']!r} was explicitly stopped by user; automatic resume is forbidden.",
            {"problem_id": problem_id, "exp_id": state_doc["exp_id"]},
        )
    if (state_doc.get("budget") or {}).get("exhausted") or state_doc["eligible_to_resume"] <= 0:
        raise AutoModeError(
            "budget_exceeded",
            f"Cannot resume {state_doc['exp_id']!r}: wall-time budget exhausted or 0 eligible slots.",
            {"problem_id": problem_id, "exp_id": state_doc["exp_id"], "budget": state_doc.get("budget")},
        )

    writer = agent_loop.writable_lab(lab)
    exp_id = state_doc["exp_id"]
    exp_info = pipeline.exp_document(writer, exp_id)
    exp_arg: Any = None
    is_phys = False
    if latest_job and latest_job.get("exp_yaml") and Path(latest_job["exp_yaml"]).is_file():
        exp_path = Path(latest_job["exp_yaml"])
        assert_sim_only_workspace(ws=exp_path.parent)
        exp_arg = exp_path
        is_phys = bool(latest_job.get("is_physical"))
    else:
        exp_arg = exp_info["exp"]

    run_fn = pipeline.run_physical if is_phys else pipeline.core_run
    prev_eligible = state_doc["eligible_to_resume"]
    resumed_res = run_fn(
        writer,
        exp_arg,
        exp_info["plan_digest"],
        granted_by,
        detach=detach,
        actor=actor,
        surface=f"autolab-p resume {MODULE_VERSION}",
        job_id=state_doc.get("job_id"),
        retry_infra_errors=True,
    )
    if detach:
        after, _ = _build_state(writer, problem_id)
        return {**after, "resumed": True, "resumed_slots": prev_eligible, "detached_job": resumed_res}

    after, _ = _build_state(writer, problem_id)
    return {**after, "resumed": True, "resumed_slots": prev_eligible}
