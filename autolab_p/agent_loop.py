"""Linear autonomous experimentation loop & 3 atomic research operations (P1/P3/P7/P8).

INPUT : (PhysLab, problem_id, BackendSpec, goal, max_rounds) -> Atomic Ops & AutoSession
OUTPUT: Observation -> BackendProposal -> StagedCandidate -> RunOutcome -> AutoSession
GUARDS: hardware_in_loop fail-closed, immutable benchmark@v SHA-256, home flock, zero held-out leak
MODULE_VERSION 1.6 (1.5: causal envelope; 1.6: dev scope pin, eval-stage preference, excluded_pins, on_exp_started)
"""

from __future__ import annotations

from dataclasses import dataclass
import fcntl, json, os, threading, time, uuid
from pathlib import Path
from typing import Any

from . import pipeline
from .agent_backends import AutoModeError, BackendSpec, request_hypothesis_patch, resolve_backend
from .agent_ops import (
    CHAT_FILE, append_history, arm_matches, assert_inside_workspace, assert_not_cert_target,
    atomic_json, auto_dir, benchmark_digest, cert_exp_ids, chat_path, clear_history,
    compose_detailed_overview, extract_generalization, failure_excerpt,
    filter_non_cert_experiments, inspect_exp_failures, jobs_dir, latest_runs, ledger_executor_versions,
    load_history, persuasiveness_note, prepare_problem_workspace, register_workspace_base,
    rejected_pins, safe_mcp_artifact, source_file_index, writable_lab,
)
from .agent_sandbox import (
    StagedCandidate, WorkspaceSpecs, _DictAccessMixin, assert_sim_only_workspace,
    champion_params, load_stage_manifest, load_workspace_champion, read_champion_sources_detail,
    read_executor_sources_detail, read_research_charter, record_workspace_champion,
    resolve_champion_executor, sanitize_dev_record, sanitize_project_name,
    scan_workspace_specs, stage_candidate, truncate_text, update_stage_manifest,
)

MODULE_VERSION = "1.8"
_AUTO_LOCK = threading.RLock()
_ACTIVE_WORKERS: dict[str, dict[str, Any]] = {}
verdict_label = pipeline.label_verdict
intervention_label = pipeline.label_intervention
design_label = pipeline.label_design
fmt_num = pipeline.format_num
_failure_excerpt = failure_excerpt
_benchmark_digest = benchmark_digest

__all__ = [
    "CHAT_FILE", "MODULE_VERSION", "Observation", "RunOutcome", "StagedCandidate", "WorkspaceSpecs",
    "append_history", "assert_not_cert_target", "assert_sim_only_workspace", "atomic_json", "auto_dir",
    "champion_params", "chat_path", "clear_history", "compose_detailed_overview", "design_label",
    "extract_generalization", "filter_non_cert_experiments", "fmt_num", "inspect_exp_failures",
    "intervention_label", "jobs_dir",
    "ledger_executor_versions", "load_auto_session", "load_history", "observe_problem",
    "persuasiveness_note", "prepare_problem_workspace", "record_stage_message",
    "register_workspace_base", "run_candidate", "safe_mcp_artifact", "sanitize_project_name", "scan_workspace_specs",
    "shutdown_auto_workers", "stage_candidate", "start_auto", "stop_auto", "verdict_label", "writable_lab",
]


@dataclass(frozen=True)
class Observation(_DictAccessMixin):
    problem_id: str
    problem: dict[str, Any]
    workspace: Path
    specs: WorkspaceSpecs
    context: dict[str, Any]
    msg_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True)
class RunOutcome(_DictAccessMixin):
    exp_id: str
    verdict: str | None
    verdict_label: str
    score: float | None
    delta: float | None
    mean_reward: float | None
    held_out_score: float | None
    generalization_gap: float | None
    secondary: dict[str, Any]
    persuasiveness: str
    total_violations: int
    interventions: list[str]
    prev_pin: str
    new_pin: str
    edit_summary: str
    code_diff: str
    candidate_score: float | None = None
    baseline_score: float | None = None
    code_parent: str = ""
    baseline_pin: str = ""
    candidate_pin: str = ""
    review_id: str | None = None
    isolation: str = "unverified_host"
    isolation_unverified: bool = True
    msg_id: str | None = None
    review_msg_id: str | None = None
    trace_id: str | None = None
    stage_id: str = ""
    approved_baseline: str | None = None
    best_dev_candidate: str | None = None
    next_parent: str | None = None
    promoted: bool = False
    promoted_to_dev_leader: bool = False
    approved_baseline_unchanged: bool = True


def record_stage_message(
    lab: pipeline.PhysLab,
    problem_id: str,
    staged: StagedCandidate | dict[str, Any],
    *,
    parent_msg_id: str | None = None,
    producer: str = "agent_sandbox.stage_candidate",
) -> dict[str, Any]:
    """Emit a 'stage' message envelope linked to an observation or proposal parent."""
    tid = pipeline.trace_id_for(problem_id)
    eff_parent = parent_msg_id
    if eff_parent is None:
        prev = (
            pipeline.latest_message(lab.home, tid, kind="proposal")
            or pipeline.latest_message(lab.home, tid, kind="observation")
        )
        eff_parent = prev["msg_id"] if prev else None
    cand_pin = str(staged.get("candidate_pin") or staged.get("new_pin") or "candidate")
    env = pipeline.emit_message(
        lab.home,
        trace_id=tid,
        producer=producer,
        kind="stage",
        subject_id=cand_pin,
        payload={
            "problem_id": problem_id,
            "stage_id": staged.get("stage_id") or "",
            "code_parent": staged.get("code_parent"),
            "baseline_pin": staged.get("baseline_pin") or staged.get("prev_pin"),
            "candidate_pin": cand_pin,
            "edit_summary": staged.get("edit_summary") or "",
        },
        parent_msg_id=eff_parent,
        deduplicate=True,
    )
    manifest_p = staged.get("stage_manifest")
    if manifest_p and Path(manifest_p).is_file():
        update_stage_manifest(manifest_p, {"msg_id": env["msg_id"], "trace_id": env["trace_id"]})
    return env


# === ATOMIC RESEARCH OP 1: observe_problem ===
def observe_problem(
    lab: pipeline.PhysLab,
    problem_id: str | None = None,
    *,
    goal_or_hypothesis: str = "",
    previous_rounds: list[dict[str, Any]] | None = None,
    champion_pin: str | None = None,
    pin: str | None = None,
    include_sources: bool = True,
) -> Observation:
    """Atomic Op 1 (Read-Only): zero held-out/certification leakage; exposes 3-way canonical pointers."""
    _, prob, ws = prepare_problem_workspace(lab, problem_id=problem_id, register=False)
    specs = scan_workspace_specs(ws)
    pid = prob["problem_id"]
    approved = prob.get("approved_baseline")
    rejected = rejected_pins(lab, pid)
    ws_leader = load_workspace_champion(ws)
    exploration_leader = ws_leader if (ws_leader and ws_leader not in rejected) else None
    default_parent_exec = resolve_champion_executor(specs, approved or exploration_leader, excluded_pins=rejected)
    next_parent = default_parent_exec["pin"]

    explicit_pin = pin.strip() if isinstance(pin, str) and pin.strip() else None
    if explicit_pin is not None:
        champ_pin, declared_params, src_files, truncated_files = read_executor_sources_detail(specs, explicit_pin)
    else:
        eff_src_pin = champion_pin or approved or exploration_leader
        champ_pin, declared_params, src_files, truncated_files = read_champion_sources_detail(
            specs, eff_src_pin, excluded_pins=rejected,
        )

    cert_eids = cert_exp_ids(lab.home)
    dev_exps = [e for e in (prob.get("experiments") or []) if e.get("exp_id") not in cert_eids]
    recent_exps: list[dict[str, Any]] = []
    for exp in dev_exps[-3:]:
        eid = exp["exp_id"]
        gen = extract_generalization(lab, eid)
        rev = pipeline.review(lab, eid, problem_id=pid)
        prim = rev.get("primary") or {}
        recent_exps.append({
            "exp_id": eid,
            "verdict": exp.get("verdict"),
            "review_id": rev.get("review_id"),
            "candidate_score": prim.get("candidate"),
            "baseline_score": prim.get("baseline"),
            "best_arm_mean": exp.get("best_arm_mean"),
            "secondary": sanitize_dev_record(gen.get("secondary") or {}),
            "total_violations": exp.get("total_violations", 0),
            "isolation": rev.get("isolation"),
            "isolation_unverified": rev.get("isolation_unverified"),
        })

    latest_excerpt = failure_excerpt(lab, recent_exps[-1]["exp_id"]) if recent_exps else ""
    rkeys = ("round", "new_pin", "hypothesis", "verdict", "score", "delta")
    ctx: dict[str, Any] = {
        "problem": {"id": pid, "title": prob["title"], "goal": prob.get("goal") or ""},
        "goal_or_hypothesis": goal_or_hypothesis or prob.get("goal") or prob["title"],
        "research_charter": read_research_charter(ws),
        "approved_baseline": approved,
        "best_dev_candidate": exploration_leader,
        "next_parent": next_parent,
        "exploration_leader": exploration_leader,
        "rejected_pins": sorted(rejected),
        "code_parent": prob.get("code_parent") or next_parent,
        "candidate": prob.get("candidate"),
        "best_observed": sanitize_dev_record(prob.get("best_observed")),
        "latest_run": sanitize_dev_record(prob.get("latest_run")),
        "prior_hold_conditions": pipeline.prior_hold_decisions(lab, pid),
        "benchmark_pin": specs.benchmark,
        "primary_metric": specs.metric,
        "environment_pin": specs.environment,
        "champion_pin": champ_pin,
        "inspected_pin": champ_pin,
        "available_pins": [entry["pin"] for entry in specs.executors],
        "declared_params": declared_params,
        "source_files": src_files if include_sources else {},
        "sources_omitted": not include_sources,
        **({"source_file_index": source_file_index(src_files)} if not include_sources else {}),
        "truncated_files": truncated_files,
        "source_truncated": bool(truncated_files),
        "recent_experiments": recent_exps,
        "latest_failure_excerpt": latest_excerpt,
        "previous_rounds": [{k: r.get(k) for k in rkeys} for r in (previous_rounds or [])[-4:]],
    }
    tid = pipeline.trace_id_for(pid)
    obs_msg_id: str | None = None
    if not lab.read_only:
        obs_env = pipeline.emit_message(
            lab.home,
            trace_id=tid,
            producer="agent_loop.observe_problem",
            kind="observation",
            subject_id=pid,
            payload={
                "problem_id": pid,
                "benchmark_pin": specs.benchmark,
                "champion_pin": champ_pin,
                "approved_baseline": approved,
                "best_dev_candidate": exploration_leader,
                "next_parent": next_parent,
                "exploration_leader": exploration_leader,
                "recent_exp_ids": [e["exp_id"] for e in recent_exps],
            },
        )
        obs_msg_id = obs_env["msg_id"]
    ctx["msg_id"] = obs_msg_id
    ctx["trace_id"] = tid
    return Observation(
        problem_id=pid, problem=prob, workspace=ws, specs=specs,
        context=ctx, msg_id=obs_msg_id, trace_id=tid,
    )


def _hydrate_staged_payload(ws: Path, staged: StagedCandidate | dict[str, Any]) -> dict[str, Any]:
    """Merge caller-provided staged args with <cand_dir>/stage_manifest.json for lossless inheritance."""
    raw = staged.to_dict() if hasattr(staged, "to_dict") else dict(staged)
    cand_yaml_raw = str(raw.get("cand_yaml") or "").strip() or None
    exp_yaml_raw = str(raw.get("exp_yaml") or "").strip() or None
    if cand_yaml_raw is not None:
        assert_inside_workspace(Path(cand_yaml_raw), ws, "cand_yaml")
    if exp_yaml_raw is not None:
        assert_inside_workspace(Path(exp_yaml_raw), ws, "exp_yaml")
    stage_id = str(raw.get("stage_id") or "").strip() or None
    manifest = load_stage_manifest(ws, cand_yaml=cand_yaml_raw, stage_id=stage_id)
    merged = dict(manifest or {})
    for key, val in raw.items():
        if val is None or val == "":
            continue
        merged[key] = val
    if not merged.get("cand_yaml") or not merged.get("exp_yaml"):
        raise AutoModeError(
            "missing_stage_target",
            "candidate_run requires stage_id (from candidate_stage) or both cand_yaml and exp_yaml",
        )
    return merged


# === ATOMIC RESEARCH OP 3: run_candidate ===
def run_candidate(
    lab: pipeline.PhysLab,
    staged: StagedCandidate | dict[str, Any],
    problem_id: str,
    *,
    lang: str = "ko",
    granted_by: str = "owner",
    actor: str = "autolab-p",
    surface: str | None = None,
    author: str = "i-agent",
    detach: bool = False,
    request_id: str | None = None,
    evaluation_scope: str = "development",
    parent_msg_id: str | None = None,
    on_exp_started: Any = None,
) -> RunOutcome | dict[str, Any]:
    """Atomic Op 3: validates workspace ownership, dev scope, inherits stage_manifest, and records overview."""
    if evaluation_scope != "development":
        raise AutoModeError(
            "invalid_evaluation_scope",
            f"run_candidate permits evaluation_scope='development' only, got {evaluation_scope!r}; "
            "use autolab-p certify for final_certification",
            {"evaluation_scope": evaluation_scope},
        )
    writer = writable_lab(lab)
    if request_id and (existing := pipeline.find_request(writer, request_id)) is not None:
        return {**existing, "started": False, "deduplicated": True}
    prob = pipeline.get_problem(writer, problem_id)
    if not prob.get("workspace_dir") or not Path(prob["workspace_dir"]).is_dir():
        raise AutoModeError("no_problem_workspace", f"problem {problem_id!r} has no valid workspace_dir")
    ws = Path(prob["workspace_dir"]).resolve()
    hydrated = _hydrate_staged_payload(ws, staged)
    cand_p = assert_inside_workspace(Path(hydrated["cand_yaml"]), ws, "cand_yaml")
    exp_p = assert_inside_workspace(Path(hydrated["exp_yaml"]), ws, "exp_yaml")
    assert_sim_only_workspace(ws=ws)
    register_workspace_base(writer, ws)
    specs = scan_workspace_specs(ws)
    bm_before = benchmark_digest(writer, specs.benchmark, ws)
    pipeline.register(writer, [cand_p])
    is_phys = bool(hydrated.get("is_physical", specs.is_physical))
    plan_fn = pipeline.plan_physical if is_phys else pipeline.core_plan
    run_fn = pipeline.run_physical if is_phys else pipeline.core_run
    planned = plan_fn(writer, exp_p)
    if planned.get("clearance_required"):
        raise AutoModeError("auto_mode_hardware_forbidden", "hardware clearance required; autonomous run refused")

    eid = planned["exp_id"]
    stage_id = str(hydrated.get("stage_id") or "")
    base_pin = str(hydrated.get("baseline_pin") or hydrated.get("prev_pin") or "")
    cand_pin = str(hydrated.get("candidate_pin") or hydrated.get("new_pin") or "")
    code_parent = str(hydrated.get("code_parent") or base_pin)
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    role_meta = {
        "problem_id": problem_id,
        "stage_id": stage_id,
        "code_parent": code_parent,
        "baseline_pin": base_pin,
        "candidate_pin": cand_pin,
        "evaluation_scope": evaluation_scope,
    }
    safe_diff = truncate_text(hydrated.get("code_diff") or "", 16000)
    edit_summary = str(hydrated.get("edit_summary") or "")
    job_rec = {
        "schema": "autolab_p.job.v1",
        "job_id": job_id,
        "request_id": request_id,
        "exp_id": eid,
        "plan_digest": planned["plan_digest"],
        "exp_yaml": str(exp_p),
        "cand_yaml": str(cand_p),
        "is_physical": is_phys,
        "edit_summary": edit_summary,
        "code_diff": safe_diff,
        "created_at": time.time(),
        **role_meta,
    }
    surf = surface or f"autolab-p atomic {MODULE_VERSION}"
    tid = pipeline.trace_id_for(problem_id)
    stage_mid = parent_msg_id or hydrated.get("msg_id")
    if not stage_mid:
        existing_stage = pipeline.latest_message(writer.home, tid, kind="stage", subject_id=cand_pin or eid)
        stage_mid = (
            existing_stage["msg_id"] if existing_stage else record_stage_message(writer, problem_id, hydrated)["msg_id"]
        )
    plan_env = pipeline.emit_message(
        writer.home,
        trace_id=tid,
        producer="agent_loop.run_candidate",
        kind="plan",
        subject_id=eid,
        payload={
            "exp_id": eid,
            "plan_digest": planned["plan_digest"],
            "baseline_pin": base_pin,
            "candidate_pin": cand_pin,
        },
        parent_msg_id=stage_mid,
        deduplicate=True,
    )
    approved_now = prob.get("approved_baseline")
    rejected_now = rejected_pins(writer, problem_id)
    if detach:
        launched = run_fn(
            writer, exp_p, planned["plan_digest"], granted_by, detach=True,
            actor=actor, surface=surf, request_id=request_id, job_id=job_id, job_meta=role_meta,
            extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
        )
        pipeline.attach_experiment_to_problem(writer, problem_id, eid)
        pipeline.update_problem_roles(writer, problem_id, code_parent=code_parent, candidate=cand_pin)
        job_env = pipeline.emit_message(
            writer.home, trace_id=tid, producer="agent_loop.run_candidate", kind="job", subject_id=eid,
            payload={"job_id": job_id, "exp_id": eid, "request_id": request_id, "candidate_pin": cand_pin},
            parent_msg_id=plan_env["msg_id"],
        )
        job_rec["msg_id"], job_rec["parent_msg_id"], job_rec["trace_id"] = job_env["msg_id"], plan_env["msg_id"], tid
        atomic_json(jobs_dir(writer.home) / f"{job_id}.json", job_rec)
        ws_leader_cur = load_workspace_champion(ws)
        best_dev_cur = ws_leader_cur if (ws_leader_cur and ws_leader_cur not in rejected_now) else None
        return {
            **launched,
            **role_meta,
            "approved_baseline": approved_now,
            "best_dev_candidate": best_dev_cur,
            "next_parent": approved_now or best_dev_cur or code_parent,
            "approved_baseline_unchanged": True,
            "msg_id": job_env["msg_id"],
            "trace_id": tid,
        }

    if callable(on_exp_started):
        on_exp_started(eid)
    done = run_fn(
        writer, exp_p, planned["plan_digest"], granted_by, detach=False,
        actor=actor, surface=surf, request_id=request_id, job_id=job_id,
        extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
    )
    eid = done["exp_id"]
    pipeline.attach_experiment_to_problem(writer, problem_id, eid)
    pipeline.update_problem_roles(writer, problem_id, code_parent=code_parent, candidate=cand_pin)
    run_env = pipeline.emit_message(
        writer.home, trace_id=tid, producer="agent_loop.run_candidate", kind="run", subject_id=eid,
        payload={"job_id": job_id, "exp_id": eid, "verdict": done.get("verdict"), "candidate_pin": cand_pin},
        parent_msg_id=plan_env["msg_id"],
    )
    job_rec["msg_id"], job_rec["parent_msg_id"], job_rec["trace_id"] = run_env["msg_id"], plan_env["msg_id"], tid
    atomic_json(jobs_dir(writer.home) / f"{job_id}.json", job_rec)
    if benchmark_digest(writer, specs.benchmark, ws) != bm_before:
        raise AutoModeError("benchmark_mutated", f"immutable benchmark {specs.benchmark} digest changed")
    draft = compose_detailed_overview(writer, eid, lang)
    pipeline.set_experiment_overview(writer, eid, code_diff=safe_diff, author=author, **draft)
    comp, phys = pipeline.compare(writer, eid, record=False), pipeline.inspect_physical(writer, eid)
    rev = pipeline.review(writer, eid, problem_id=problem_id)
    rev_env = pipeline.emit_message(
        writer.home, trace_id=tid, producer="pipeline.review", kind="review",
        subject_id=str(rev.get("review_id") or eid),
        payload={
            "exp_id": eid, "review_id": rev.get("review_id"),
            "verdict": rev.get("verdict"), "candidate_pin": cand_pin,
        },
        parent_msg_id=run_env["msg_id"], deduplicate=True,
    )
    delta_m = (comp.get("delta") or {}).get("mean")
    cmp_s = str((comp.get("criteria") or {}).get("compare") or "")
    cand_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else "run"
    base_arm = cmp_s.split(" - ")[1].strip() if " - " in cmp_s else None
    arms_j = comp.get("arms") or {}
    c_raw = (arms_j.get(cand_arm) or {}).get("mean")
    b_raw = (arms_j.get(base_arm) or {}).get("mean") if base_arm else None
    cand_score = float(c_raw) if isinstance(c_raw, (int, float)) and not isinstance(c_raw, bool) else None
    base_score = float(b_raw) if isinstance(b_raw, (int, float)) and not isinstance(b_raw, bool) else None
    cand_runs = [rr for rr in latest_runs(phys.get("runs") or []) if arm_matches(rr, cand_arm)]
    eval_cand = [
        rr for rr in cand_runs
        if rr.get("stage") == "eval" and (rr.get("safety") is not None or rr.get("episodes") is not None)
    ]
    agg_runs = eval_cand if eval_cand else cand_runs
    ep_rews = [
        float((rr.get("episodes") or {})["mean_reward"])
        for rr in agg_runs if isinstance((rr.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    cand_viols = sum(int((rr.get("safety") or {}).get("violation_count") or 0) for rr in agg_runs)
    safety_ok = (not is_phys) or (
        any(rr.get("safety") is not None for rr in agg_runs) and not phys.get("incomplete_aggregation")
    )
    promoted = bool(
        comp.get("verdict") == "supported" and cand_score is not None
        and cand_viols == 0 and safety_ok and cand_pin
    )
    if promoted:
        record_workspace_champion(ws, cand_pin, exp_id=eid)
    ws_leader_after = load_workspace_champion(ws)
    best_dev_after = ws_leader_after if (ws_leader_after and ws_leader_after not in rejected_now) else None
    next_parent_after = approved_now or best_dev_after or code_parent
    gen = extract_generalization(writer, eid, target_arm=cand_arm)
    return RunOutcome(
        exp_id=eid,
        verdict=comp.get("verdict"),
        verdict_label=verdict_label(comp.get("verdict"), lang),
        score=cand_score,
        delta=delta_m,
        mean_reward=round(sum(ep_rews) / len(ep_rews), 4) if ep_rews else None,
        held_out_score=None,
        generalization_gap=None,
        secondary=sanitize_dev_record(gen.get("secondary") or {}),
        persuasiveness="",
        total_violations=cand_viols,
        interventions=phys.get("interventions") or [],
        prev_pin=base_pin,
        new_pin=cand_pin,
        edit_summary=edit_summary,
        code_diff=safe_diff,
        candidate_score=cand_score,
        baseline_score=base_score,
        code_parent=code_parent,
        baseline_pin=base_pin,
        candidate_pin=cand_pin,
        review_id=rev.get("review_id"),
        isolation=str(rev.get("isolation") or "unverified_host"),
        isolation_unverified=bool(rev.get("isolation_unverified", True)),
        msg_id=run_env["msg_id"],
        review_msg_id=rev_env["msg_id"],
        trace_id=tid,
        stage_id=stage_id,
        approved_baseline=approved_now,
        best_dev_candidate=best_dev_after,
        next_parent=next_parent_after,
        promoted=promoted,
        promoted_to_dev_leader=promoted,
        approved_baseline_unchanged=True,
    )


def load_auto_session(home: Path | str, session_id: str | None = None) -> dict[str, Any] | None:
    target = (auto_dir(home) / f"{session_id}.json") if session_id else (auto_dir(home) / "latest.json")
    if not target.is_file():
        return None
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AutoModeError("corrupt_auto_session", f"Corrupt {target}: {err}", {"path": str(target)}) from err
    if not isinstance(doc, dict):
        raise AutoModeError("corrupt_auto_session", f"Non-object JSON in {target}", {"path": str(target)})
    return doc


def _save_auto_session(home: Path | str, session: dict[str, Any]) -> None:
    with _AUTO_LOCK:
        atomic_json(auto_dir(home) / f"{session['session_id']}.json", session)
        atomic_json(auto_dir(home) / "latest.json", session)


def _round_chat_msg(lang: str, r_idx: int, max_r: int, label: str, out: RunOutcome, hyp: str) -> str:
    d_s = fmt_num(out.delta, sign=True)
    if lang == "ko":
        head = f"[자율 실험 {r_idx}/{max_r} · {label}] `{out.new_pin}` — **{out.verdict_label}**"
        return f"{head} (차이 {d_s}, 위반 {out.total_violations}건)\n- 가설: {hyp}\n- 변경: {out.edit_summary}"
    head = f"[Auto Mode {r_idx}/{max_r} · {label}] `{out.new_pin}` — **{out.verdict_label}**"
    return f"{head} (delta {d_s}, violations {out.total_violations})\n- Hypothesis: {hyp}\n- Patch: {out.edit_summary}"


def _release_lock_fd(fd: int | None) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _auto_worker(
    home: Path | str, pool_arg: Path | str | None, session: dict[str, Any],
    stop_event: threading.Event, lang: str, backend: BackendSpec, lock_fd: int,
) -> None:
    """Per-round isolated 5-step loop: observe -> propose -> stage -> run -> record."""
    key = str(Path(home).resolve())
    any_ok = False
    try:
        writer, pid = pipeline.PhysLab(home, pool_arg), session["problem_id"]
        for r_idx in range(1, session["max_rounds"] + 1):
            if stop_event.is_set():
                session["status"], session["stop_requested"] = "stopped", True
                break
            r_entry: dict[str, Any] = {
                "round": r_idx, "status": "running", "analysis": "", "hypothesis": "", "started_at": time.time(),
            }
            session["current_round"] = r_idx
            session["rounds"].append(r_entry)
            _save_auto_session(home, session)
            try:
                obs = observe_problem(
                    writer, pid, goal_or_hypothesis=session.get("goal") or "",
                    previous_rounds=session["rounds"][:-1], champion_pin=session.get("exploration_leader"),
                )
                proposal = request_hypothesis_patch(backend, obs.context, lang=lang)
                prop_env = pipeline.emit_message(
                    writer.home, trace_id=pipeline.trace_id_for(pid), producer=f"agent_backends.{backend.kind}",
                    kind="proposal", subject_id=f"{pid}-r{r_idx}",
                    payload={"round": r_idx, "hypothesis": proposal.hypothesis, "backend": backend.kind},
                    parent_msg_id=obs.msg_id,
                )
                r_entry["analysis"], r_entry["hypothesis"] = proposal.analysis, proposal.hypothesis
                _save_auto_session(home, session)
                staged = stage_candidate(
                    obs.workspace, obs.specs, proposal=proposal, round_idx=r_idx,
                    parent_pin=obs.context["champion_pin"],
                    approved_baseline=obs.problem.get("approved_baseline"),
                    existing_versions=ledger_executor_versions(writer, obs.specs),
                    excluded_pins=obs.context["rejected_pins"],
                )
                st_env = record_stage_message(writer, pid, staged, parent_msg_id=prop_env["msg_id"])

                def _set_active_exp(eid_val: str | None) -> None:
                    with _AUTO_LOCK:
                        if cur := _ACTIVE_WORKERS.get(key):
                            cur["active_exp_id"] = eid_val

                try:
                    outcome = run_candidate(
                        writer, staged, pid, lang=lang, actor=f"studio:auto:{backend.kind}",
                        surface=f"autolab-p auto-mode {MODULE_VERSION}", author=f"ai:{backend.kind}",
                        parent_msg_id=st_env["msg_id"], on_exp_started=_set_active_exp,
                    )
                finally:
                    _set_active_exp(None)
                r_entry.update({"status": "done", **outcome.to_dict(), "finished_at": time.time()})
                any_ok = True
                if outcome.promoted:
                    session["exploration_leader"] = outcome.new_pin
                    session["champion_pin"], session["champion_exp_id"] = outcome.new_pin, outcome.exp_id
                if stop_event.is_set():
                    session["stop_requested"] = True
                _save_auto_session(home, session)
                msg = _round_chat_msg(lang, r_idx, session["max_rounds"], backend.label, outcome, proposal.hypothesis)
                append_history(home, {
                    "role": "assistant", "text": msg, "lang": lang, "ts": time.time(), "backend": backend.label,
                    "tool_calls": [
                        {"tool": f"ai:{backend.kind}", "args": {"pin": outcome.new_pin}, "ok": True},
                        {"tool": "candidate_run", "args": {"exp_id": outcome.exp_id}, "ok": True},
                    ],
                    "links": [
                        {"href": f"/exp/{outcome.exp_id}", "label": f"Round {r_idx}: {outcome.exp_id}"},
                        {"href": f"/problem/{pid}", "label": session["problem_title"]},
                    ],
                    "code_diff": outcome.code_diff,
                })
            except Exception as r_err:
                r_entry["status"] = "failed"
                r_entry["error"] = f"{getattr(r_err, 'reason', type(r_err).__name__)}: {r_err}"
                r_entry["finished_at"] = time.time()
                session["error"] = r_entry["error"]
                _save_auto_session(home, session)
        if session["status"] == "running":
            session["status"] = "done" if (any_ok or not session["rounds"]) else "failed"
    except Exception as err:
        session["status"], session["error"] = "failed", f"{getattr(err, 'reason', type(err).__name__)}: {err}"
    finally:
        with _AUTO_LOCK:
            if stop_event.is_set():
                session["stop_requested"] = True
                if session.get("status") == "running":
                    session["status"] = "stopped"
            session["finished_at"] = time.time()
            _save_auto_session(home, session)
            cur = _ACTIVE_WORKERS.get(key)
            if cur and cur["session_id"] == session["session_id"]:
                _ACTIVE_WORKERS.pop(key, None)
        _release_lock_fd(lock_fd)


def start_auto(
    lab: pipeline.PhysLab, *, problem_id: str | None = None, template_id: str | None = None,
    goal: str = "", max_rounds: int = 3, lang: str = "ko", mode: str = "auto", cmd: str | None = None,
) -> dict[str, Any]:
    backend = resolve_backend(mode, cmd)
    if not backend.connected:
        raise AutoModeError(
            "ai_backend_required",
            "Auto Mode requires a real external AI backend (no scripted fallback). "
            "Restart with 'autolab-p ui --agent --agent-mode codex|gemini|openai|command'.",
            {"backend": backend.label},
        )
    try:
        rounds_n = max(1, min(5, int(max_rounds)))
    except (TypeError, ValueError) as err:
        raise AutoModeError("invalid_max_rounds", f"max_rounds must be 1..5, got {max_rounds!r}") from err

    key = str(Path(lab.home).resolve())
    sid = f"auto-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:12]}"
    stop_event = threading.Event()
    auto_dir(lab.home).mkdir(parents=True, exist_ok=True)
    lock_path = auto_dir(lab.home) / ".auto.lock"
    lock_fd: int | None = None
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active and (active["thread"] is None or active["thread"].is_alive()):
            raise AutoModeError("auto_mode_already_running", "An Auto Mode session is already running for this home")
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            os.close(fd)
            raise AutoModeError(
                "auto_mode_already_running", "An Auto Mode session lock is held by another process for this home"
            ) from err
        lock_fd = fd
        _ACTIVE_WORKERS[key] = {
            "session_id": sid, "thread": None, "stop_event": stop_event,
            "lock_fd": lock_fd, "active_exp_id": None, "pool_arg": None,
        }

    try:
        if template_id:
            assert_sim_only_workspace(template_id=template_id, home=lab.home)
        _, prob, ws = prepare_problem_workspace(lab, problem_id=problem_id, register=False)
        assert_sim_only_workspace(ws=ws)
        writer = writable_lab(lab)
        register_workspace_base(writer, ws)
        specs = scan_workspace_specs(ws)
        rejected = rejected_pins(writer, prob["problem_id"])
        approved = prob.get("approved_baseline")
        init_leader = (
            resolve_champion_executor(specs, approved, excluded_pins=rejected)["pin"] if specs.executors else None
        )
        pool_arg = (
            writer.core._pool_static if writer.core._pool_static is not None
            else (writer.core._pool_path if getattr(writer.core, "_pool_explicit", False) else None)
        )
        session: dict[str, Any] = {
            "schema": "autolab_p.auto_session.v1", "session_id": sid, "status": "running", "backend": backend.label,
            "problem_id": prob["problem_id"], "problem_title": prob["title"], "domain": prob["domain"],
            "template_id": prob.get("template_id") or template_id, "workspace_dir": str(ws),
            "goal": (goal or "").strip() or prob.get("goal") or prob["title"], "max_rounds": rounds_n,
            "current_round": 0, "approved_baseline": approved, "exploration_leader": init_leader,
            "champion_pin": init_leader, "champion_exp_id": None, "stop_requested": False,
            "rounds": [], "started_at": time.time(), "finished_at": None, "error": None,
        }
        _save_auto_session(lab.home, session)
        thr = threading.Thread(
            target=_auto_worker, args=(lab.home, pool_arg, session, stop_event, lang, backend, lock_fd),
            name=f"autolab-auto-{sid}", daemon=True,
        )
        with _AUTO_LOCK:
            _ACTIVE_WORKERS[key]["pool_arg"] = pool_arg
            _ACTIVE_WORKERS[key]["thread"] = thr
        thr.start()
        return session
    except Exception:
        with _AUTO_LOCK:
            cur = _ACTIVE_WORKERS.get(key)
            if cur and cur["session_id"] == sid:
                _ACTIVE_WORKERS.pop(key, None)
        _release_lock_fd(lock_fd)
        raise


def stop_auto(home: Path | str) -> dict[str, Any]:
    key = str(Path(home).resolve())
    cancel_eid = None
    pool_arg = None
    live = False
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active and (active["thread"] is None or active["thread"].is_alive()):
            active["stop_event"].set()
            cancel_eid = active.get("active_exp_id")
            pool_arg = active.get("pool_arg")
            live = True
        sess = load_auto_session(home)
        if sess and sess.get("status") == "running":
            sess["stop_requested"] = True
            if not live:
                lock_path = auto_dir(home) / ".auto.lock"
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                else:
                    try:
                        sess["status"] = "stopped"
                        sess["finished_at"] = time.time()
                    finally:
                        _release_lock_fd(fd)
            _save_auto_session(home, sess)
    if cancel_eid:
        wlab = pipeline.PhysLab(home, pool_arg, allow_missing=True)
        if pipeline.has_ledger(wlab):
            try:
                pipeline.cancel(wlab, cancel_eid)
            except (LookupError, pipeline.core_pipeline.LedgerError) as err:
                if isinstance(err, pipeline.core_pipeline.LedgerError) and (
                    getattr(err, "reason", None) not in ("unknown_experiment", "unknown_run")
                ):
                    raise
    return {"stop_requested": True, "session": sess}


def shutdown_auto_workers(home: Path | str | None = None, timeout: float = 15) -> None:
    key = str(Path(home).resolve()) if home else None
    with _AUTO_LOCK:
        items = [_ACTIVE_WORKERS[key]] if (key and key in _ACTIVE_WORKERS) else list(_ACTIVE_WORKERS.values())
    for item in items:
        item["stop_event"].set()
    for item in items:
        if item["thread"] is not None:
            item["thread"].join(timeout)
