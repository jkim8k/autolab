"""Research state restoration & crash-safe slot-level resume (autolab.research_state.v1, P1/P3 compliant).

INPUT : (PhysLab, problem_id, apply=False, detach=False)
OUTPUT: autolab.research_state.v1 (0-write by default; apply=True resumes ONLY retryable infra_error + pending slots)
GUARDS: Unconditional HIL/clearance detection (even without jobs), stopped-first priority, atomic lock & request_id
MODULE_VERSION 1.2 (1.1: HIL guard/atomic lock; 1.2: resolve_env spec+digest check, grid/compositions scan, dev scope)
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
from typing import Any

from . import agent_loop, decisions, pipeline
from .agent_backends import AutoModeError
from .agent_sandbox import assert_sim_only_workspace

MODULE_VERSION = "1.2"
RESEARCH_STATE_SCHEMA = "autolab.research_state.v1"
_FORBIDDEN_MODES = frozenset({"hardware_in_loop", "real_robot"})
_ENV_PARAM_KEY = "autolab_p_env"


def _load_problem_jobs(
    home: Path | str, problem_id: str, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    root = agent_loop.jobs_dir(home)
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            if errors is None:
                raise AutoModeError(
                    "corrupt_job_record", f"Corrupt job record {path}: {err}", {"path": str(path)},
                ) from err
            errors.append({"path": str(path), "error": f"{type(err).__name__}: {err}"})
            continue
        if isinstance(doc, dict) and doc.get("problem_id") == problem_id:
            found.append(doc)
    found.sort(key=lambda d: (float(d.get("created_at") or 0.0), str(d.get("job_id") or "")))
    return found


@contextmanager
def _resume_lock(home: Path | str, problem_id: str):
    lock_dir = Path(home) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(problem_id))[:64]
    lock_path = lock_dir / f"resume-{safe}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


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


def _select_latest_valid_exp(
    prob: dict[str, Any], jobs: list[dict[str, Any]], known_exps: set[str],
) -> tuple[str | None, dict[str, Any] | None]:
    job_by_exp: dict[str, dict[str, Any]] = {}
    for job in jobs:
        eid = job.get("exp_id")
        if isinstance(eid, str) and eid in known_exps:
            job_by_exp[eid] = job
    candidates: list[tuple[float, int, str]] = []
    seen: set[str] = set()
    for idx, exp in enumerate(prob.get("experiments") or ()):
        eid = exp.get("exp_id")
        if isinstance(eid, str) and eid in known_exps:
            seen.add(eid)
            ts = max(float(exp.get("created_at") or 0.0), float((job_by_exp.get(eid) or {}).get("created_at") or 0.0))
            candidates.append((ts, idx, eid))
    base_idx = len(candidates)
    for offset, (eid, job) in enumerate(job_by_exp.items()):
        if eid not in seen:
            candidates.append((float(job.get("created_at") or 0.0), base_idx + offset, eid))
    if not candidates:
        return None, (jobs[-1] if jobs else None)
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    chosen_id = candidates[-1][2]
    return chosen_id, job_by_exp.get(chosen_id)


def _check_env_spec_sim_only(spec_doc: Any, label: str) -> None:
    if not isinstance(spec_doc, dict):
        return
    mode = spec_doc.get("mode")
    req_cl = bool((spec_doc.get("safety") or {}).get("require_clearance"))
    if mode in _FORBIDDEN_MODES or req_cl:
        raise AutoModeError(
            "auto_mode_hardware_forbidden",
            f"Resume refused for {mode!r} / clearance-gated environment {label}",
            {"environment": label, "mode": mode, "require_clearance": req_cl},
        )


def _assert_resume_sim_only(
    lab: pipeline.PhysLab,
    prob: dict[str, Any],
    exp_doc: dict[str, Any],
    latest_job: dict[str, Any] | None,
    compositions: dict[str, Any] | None = None,
) -> bool:
    """Detect HIL/real_robot/clearance across workspace, exp_doc, grid, compositions & env pins."""
    ws_dir = prob.get("workspace_dir")
    if ws_dir and Path(ws_dir).is_dir():
        assert_sim_only_workspace(ws=ws_dir)
    if latest_job and latest_job.get("exp_yaml") and Path(latest_job["exp_yaml"]).is_file():
        assert_sim_only_workspace(ws=Path(latest_job["exp_yaml"]).parent)

    env_pins: set[str] = set()
    found_env = False
    raw_env = exp_doc.get("environment")
    if isinstance(raw_env, str) and raw_env.strip():
        env_pins.add(raw_env.strip())
        found_env = True
    elif isinstance(raw_env, dict):
        for v in raw_env.values():
            if isinstance(v, str) and v.strip():
                env_pins.add(v.strip())
                found_env = True
    if isinstance(prob.get("environment_pin"), str) and prob["environment_pin"].strip():
        env_pins.add(prob["environment_pin"].strip())
        found_env = True

    design = exp_doc.get("design") if isinstance(exp_doc.get("design"), dict) else {}
    env_blobs: list[Any] = []
    if isinstance(design.get("params"), dict) and _ENV_PARAM_KEY in design["params"]:
        env_blobs.append(design["params"][_ENV_PARAM_KEY])
    for cfg in (design.get("arms") or {}).values():
        if isinstance(cfg, dict) and isinstance(cfg.get("params"), dict) and _ENV_PARAM_KEY in cfg["params"]:
            env_blobs.append(cfg["params"][_ENV_PARAM_KEY])
    grid = design.get("grid") if isinstance(design.get("grid"), dict) else {}
    if _ENV_PARAM_KEY in grid:
        gval = grid[_ENV_PARAM_KEY]
        env_blobs.extend(gval if isinstance(gval, (list, tuple)) else [gval])
    for comp in (compositions or {}).values():
        if isinstance(comp, dict) and isinstance(comp.get("params"), dict) and _ENV_PARAM_KEY in comp["params"]:
            env_blobs.append(comp["params"][_ENV_PARAM_KEY])
    for raw_blob in env_blobs:
        if raw_blob is None or (isinstance(raw_blob, str) and not raw_blob.strip()):
            continue
        found_env = True
        try:
            env_obj = json.loads(raw_blob) if isinstance(raw_blob, str) else raw_blob
        except (ValueError, TypeError) as err:
            raise AutoModeError(
                "invalid_env_param", f"Unreadable {_ENV_PARAM_KEY} in experiment plan: {err}"
            ) from err
        if not isinstance(env_obj, dict):
            raise AutoModeError("invalid_env_param", f"Malformed {_ENV_PARAM_KEY} in experiment plan")
        pin = str(env_obj.get("pin") or "embedded")
        if env_obj.get("pin"):
            env_pins.add(pin)
        _check_env_spec_sim_only(env_obj.get("spec"), pin)

    for pin in sorted(env_pins):
        rec = pipeline.resolve_env(lab, pin)
        _check_env_spec_sim_only(rec.get("spec"), pin)
    return bool(found_env or (latest_job or {}).get("is_physical") or prob.get("domain") == "physical")


def _build_state(
    lab: pipeline.PhysLab, problem_id: str, *, errors: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any], str]:
    try:
        prob = pipeline.get_problem(lab, problem_id, errors=errors)
    except pipeline.PhysError as err:
        if err.reason == "unknown_problem":
            raise AutoModeError("unknown_problem", f"Problem {problem_id!r} not found") from err
        raise

    jobs = _load_problem_jobs(lab.home, problem_id, errors=errors)
    holds = decisions.prior_hold_decisions(lab.home, problem_id)
    approved = prob.get("approved_baseline")
    known_exps = {e["exp_id"] for e in pipeline.experiments(lab)} if pipeline.has_ledger(lab) else set()
    exp_id, latest_job = _select_latest_valid_exp(prob, jobs, known_exps)

    if not exp_id:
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
        }, latest_job, prob, ""

    st = pipeline.status(lab, exp_id)
    rev = pipeline.review(lab, exp_id, problem_id=problem_id)
    evs = pipeline.events_all(lab, exp_id=exp_id)
    ev_meta = _latest_job_event(evs)
    alive = pipeline.is_exp_active(lab, exp_id)
    budget = pipeline.exp_budget(lab, exp_id)
    outcomes = _sum_outcomes(rev)
    planned = sum(outcomes.values())

    if st.get("state") == "stopped":
        state, eligible, next_action = "stopped", 0, "stopped_by_user"
    elif alive:
        state, eligible, next_action = "running", 0, "wait_running"
    elif st.get("state") == "done" and st.get("conclusion") is not None:
        state, eligible, next_action = "done", 0, "review_comparison"
    else:
        state = "interrupted"
        if budget.get("exhausted"):
            eligible, next_action = 0, "budget_exhausted"
        else:
            eligible = pipeline.eligible_resume_slots(lab, exp_id, retry_infra_errors=True)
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
    return doc, latest_job, prob, str(st.get("fingerprint") or "")


def _deterministic_resume_request_id(writer: pipeline.PhysLab, exp_id: str, fingerprint: str) -> str:
    base = f"resume-{exp_id[:36]}-{fingerprint[:16]}"
    cand = base
    attempt = 1
    while True:
        existing = pipeline.find_request(writer, cand)
        if existing is None:
            return cand
        if existing.get("finished") and existing.get("state") == "failed":
            attempt += 1
            cand = f"{base}-r{attempt}"
            continue
        return cand


def research_resume(
    lab: pipeline.PhysLab,
    problem_id: str,
    *,
    apply: bool = False,
    detach: bool = False,
    granted_by: str = "owner",
    actor: str = "autolab-p",
    lang: str = "en",
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspect (0-write default) or apply crash-safe resume for a research Problem."""
    if not apply:
        state_doc, _, _, _ = _build_state(lab, problem_id, errors=errors)
        return state_doc

    writer = agent_loop.writable_lab(lab)
    with _resume_lock(writer.home, problem_id):
        state_doc, latest_job, prob, fp = _build_state(writer, problem_id)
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

        exp_id = str(state_doc["exp_id"])
        exp_info = pipeline.exp_document(writer, exp_id)
        is_phys = _assert_resume_sim_only(
            writer, prob, exp_info["exp"], latest_job, compositions=exp_info.get("compositions"),
        )
        if latest_job and latest_job.get("exp_yaml") and Path(latest_job["exp_yaml"]).is_file():
            exp_arg: Any = Path(latest_job["exp_yaml"])
        else:
            exp_arg = exp_info["exp"]

        run_fn = pipeline.run_physical if is_phys else pipeline.core_run
        prev_eligible = state_doc["eligible_to_resume"]
        req_id = _deterministic_resume_request_id(writer, exp_id, fp)
        try:
            resumed_res = run_fn(
                writer,
                exp_arg,
                exp_info["plan_digest"],
                granted_by,
                detach=detach,
                actor=actor,
                surface=f"autolab-p resume {MODULE_VERSION}",
                job_id=state_doc.get("job_id"),
                request_id=req_id,
                retry_infra_errors=True,
                refuse_if_stopped=True,
                extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
            )
        except Exception as err:
            reason = getattr(err, "reason", None)
            if reason == "experiment_stopped":
                raise AutoModeError(
                    "resume_refused_stopped",
                    f"Experiment {exp_id!r} was explicitly stopped concurrently; resume refused.",
                    {"problem_id": problem_id, "exp_id": exp_id},
                ) from err
            if reason == "exp_busy":
                after_busy, _, _, _ = _build_state(writer, problem_id)
                return {**after_busy, "reattached": True, "resumed": False}
            raise

        after, _, _, _ = _build_state(writer, problem_id)
        if isinstance(resumed_res, dict) and resumed_res.get("deduplicated"):
            return {**after, "reattached": True, "resumed": False, "request_id": req_id}
        if detach:
            return {
                **after, "resumed": True, "resumed_slots": prev_eligible,
                "detached_job": resumed_res, "request_id": req_id,
            }
        return {**after, "resumed": True, "resumed_slots": prev_eligible, "request_id": req_id}
