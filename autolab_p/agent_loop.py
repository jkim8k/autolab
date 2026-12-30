"""Linear autonomous experimentation loop & 3 atomic research operations (P1/P3/P7/P8).

INPUT : (PhysLab, problem_id, BackendSpec, goal, max_rounds) -> Atomic Ops & AutoSession
OUTPUT: Observation -> BackendProposal -> StagedCandidate -> RunOutcome -> AutoSession
GUARDS: hardware_in_loop fail-closed, immutable benchmark@v SHA-256, max_rounds 1..5, stop_event
MODULE_VERSION 1.3 (1.2: research_charter & type hints; 1.3: 5-role split, review kernel, detached request_id)
"""

from __future__ import annotations

from dataclasses import dataclass
import json, os, tempfile, threading, time, uuid
from pathlib import Path
from typing import Any

import yaml

from . import pipeline
from .agent_backends import AutoModeError, BackendSpec, request_hypothesis_patch, resolve_backend
from .agent_sandbox import (
    StagedCandidate, WorkspaceSpecs, _DictAccessMixin, assert_sim_only_workspace,
    champion_params, read_champion_sources_detail, read_research_charter, record_workspace_champion,
    resolve_champion_executor, sanitize_project_name, scan_workspace_specs, stage_candidate,
)

MODULE_VERSION = "1.3"
CHAT_FILE = "studio_chat.jsonl"
_MAX_EXCERPT_BYTES = 4096
_FORBIDDEN_EXCERPT_KEYS = frozenset({
    "gold", "expect", "expected", "answer", "full_test",
    "gt_split", "gt_obstacle_center", "privileged_state", "sim_handle",
})
_AUTO_LOCK = threading.Lock()
_ACTIVE_WORKERS: dict[str, dict[str, Any]] = {}

__all__ = [
    "CHAT_FILE", "MODULE_VERSION", "Observation", "RunOutcome", "StagedCandidate", "WorkspaceSpecs",
    "append_history", "assert_sim_only_workspace", "atomic_json", "auto_dir", "champion_params",
    "chat_path", "clear_history", "compose_detailed_overview", "design_label", "extract_generalization",
    "fmt_num", "intervention_label", "jobs_dir", "load_auto_session", "load_history", "observe_problem",
    "persuasiveness_note", "prepare_problem_workspace", "register_workspace_base", "run_candidate",
    "sanitize_project_name", "scan_workspace_specs", "shutdown_auto_workers", "stage_candidate",
    "start_auto", "stop_auto", "verdict_label", "writable_lab",
]


@dataclass(frozen=True)
class Observation(_DictAccessMixin):
    problem_id: str
    problem: dict[str, Any]
    workspace: Path
    specs: WorkspaceSpecs
    context: dict[str, Any]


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


def chat_path(home: Path | str) -> Path:
    return Path(home) / CHAT_FILE


def auto_dir(home: Path | str) -> Path:
    return Path(home) / "auto_runs"


def jobs_dir(home: Path | str) -> Path:
    return Path(home) / "jobs"


def atomic_json(target: Path, doc: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ag-", dir=str(target.parent))
    try:
        raw = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw.encode("utf-8"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_history(home: Path | str, limit: int = 40) -> list[dict[str, Any]]:
    path = chat_path(home)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as err:
            raise AutoModeError(
                "corrupt_chat_history", f"Corrupt JSON at {path}:{lineno}: {err}", {"path": str(path), "line": lineno}
            ) from err
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            rows.append(item)
    return rows[-limit:] if limit else rows


def append_history(home: Path | str, entry: dict[str, Any]) -> None:
    path = chat_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def clear_history(home: Path | str) -> dict[str, Any]:
    path = chat_path(home)
    if path.is_file():
        path.unlink()
    return {"cleared": True, "path": str(path)}


verdict_label = pipeline.label_verdict
intervention_label = pipeline.label_intervention
design_label = pipeline.label_design
fmt_num = pipeline.format_num


def writable_lab(lab: pipeline.PhysLab) -> pipeline.PhysLab:
    pool_arg = lab.core._pool_path if getattr(lab.core, "_pool_explicit", False) else None
    if pool_arg is None and not (Path(lab.home) / "pool.yaml").is_file():
        pipeline.pool_init(lab.home)
    return pipeline.PhysLab(lab.home, pool_arg)


def register_workspace_base(writer: pipeline.PhysLab, ws: Path | str) -> None:
    ws = Path(ws)
    env_files, core_files = [], []
    for yp in sorted(ws.rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError("invalid_workspace_spec", f"Unreadable YAML {yp}: {err}", {"path": str(yp)}) from err
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        if sc == "autolab_p.environment.v1":
            env_files.append(yp)
        elif sc in ("autolab.runtime.v1", "autolab.executor.v1", "autolab.benchmark.v1"):
            core_files.append(yp)
    if env_files:
        pipeline.register_env(writer, env_files)
    if core_files:
        pipeline.register(writer, core_files)


def prepare_problem_workspace(
    lab: pipeline.PhysLab, *, problem_id: str | None = None, register: bool = True,
) -> tuple[pipeline.PhysLab, dict[str, Any], Path]:
    writer = writable_lab(lab) if register else lab
    prob = None
    if problem_id:
        try:
            prob = pipeline.get_problem(writer, problem_id)
        except pipeline.PhysError as err:
            if err.reason != "unknown_problem":
                raise
            raise AutoModeError(
                "unknown_problem",
                f"Problem {problem_id!r} was not found. Create it first in Codex CLI or Gemini CLI.",
            ) from err
    else:
        prob = next(
            (i for i in pipeline.list_problems(writer) if i.get("workspace_dir") and Path(i["workspace_dir"]).is_dir()),
            None,
        )
    if prob and prob.get("workspace_dir") and Path(prob["workspace_dir"]).is_dir():
        ws = Path(prob["workspace_dir"])
        if register:
            register_workspace_base(writer, ws)
        return writer, prob, ws
    raise AutoModeError(
        "no_problem_workspace",
        "No problem workspace found. Create one first in Codex CLI or Gemini CLI via setup_problem / problem_create.",
    )


def extract_generalization(
    lab: pipeline.PhysLab, exp_id: str, target_arm: str | None = None,
) -> dict[str, Any]:
    tr = pipeline.trace(lab, exp_id)
    if target_arm is None:
        conc = tr.get("conclusion") if isinstance(tr.get("conclusion"), dict) else {}
        crit = conc.get("criteria") if isinstance(conc.get("criteria"), dict) else None
        if crit is None:
            crit = (pipeline.compare(lab, exp_id, record=False) or {}).get("criteria") or {}
        cmp_s = str(crit.get("compare") or "")
        target_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else None
    evals = [
        r for r in (tr.get("runs") or [])
        if r.get("stage") == "eval" and isinstance((r.get("metrics") or {}).get("secondary"), dict)
    ]
    if target_arm:
        evals = [r for r in evals if str(r.get("slot") or "").startswith(f"{target_arm}/")] or evals
    buckets: dict[str, list[float]] = {}
    for r in evals:
        for k, v in (r["metrics"]["secondary"] or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                buckets.setdefault(k, []).append(float(v))
    sec = {k: round(sum(vs) / len(vs), 4) for k, vs in buckets.items() if vs}
    ho_keys = ("held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1")
    dev_keys = ("dev_score", "dev_resolve_rate", "dev_accuracy", "dev_success", "dev_f1")
    return {
        "dev_score": next((sec[k] for k in dev_keys if k in sec), None),
        "held_out_score": next((sec[k] for k in ho_keys if k in sec), None),
        "generalization_gap": sec.get("generalization_gap"),
        "secondary": sec,
    }


def persuasiveness_note(gen: dict[str, Any], lang: str = "ko") -> str:
    ho, gap = gen.get("held_out_score"), gen.get("generalization_gap")
    if ho is None or gap is None:
        return ""
    ko = lang == "ko"
    if ho < 0.2:
        return (
            f"저성능 미입증 경고: 미공개 평가 점수가 {ho:.3f}(격차 {gap:+.3f})로 낮아 가설 효과가 입증되지 않았습니다." if ko
            else f"Low-performance warning: held-out score is only {ho:.3f} (gap {gap:+.3f}); not persuasive yet."
        )
    if gap > 0.15:
        return (
            f"과적합 주의: 미공개 평가({ho:.3f})의 일반화 격차가 {gap:+.3f}로 큽니다 — 일반화 구조를 보강하세요." if ko
            else f"Generalization warning: unseen held-out ({ho:.3f}) lags dev by {gap:+.3f}; tighten generalization."
        )
    return (
        f"가설 설득력 확인: 미공개 평가 점수 {ho:.3f}, 일반화 격차 {gap:+.3f}로 과적합 없이 일반화되었습니다." if ko
        else f"Hypothesis persuasive: unseen held-out {ho:.3f} with tight generalization gap {gap:+.3f}."
    )


def _benchmark_digest(lab: pipeline.PhysLab, bm_pin: str | None) -> str | None:
    return next((s.get("digest") for s in pipeline.specs(lab, "benchmark") if s.get("pin") == bm_pin), None)


def _sanitize_dev_record(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if k not in _FORBIDDEN_EXCERPT_KEYS}


def _failure_excerpt(lab: pipeline.PhysLab, exp_id: str) -> str:
    """Fail-closed dev-only failure excerpt (blocks held_out/perturbed items & gold/expect keys)."""
    tr = pipeline.trace(lab, exp_id)
    for r in reversed(tr.get("runs") or []):
        rid = r.get("run_id")
        if not rid:
            continue
        arts = {f["path"] for f in (pipeline.artifact_read(lab, rid).get("files") or [])}
        if "eval_report.json" in arts:
            art = pipeline.artifact_read(lab, rid, path="eval_report.json", max_bytes=131072)
            if not art.get("is_binary") and art.get("text") and not art.get("truncated"):
                doc = json.loads(art["text"])
                raw_recs = doc.get("dev_records") if isinstance(doc, dict) else None
                if not isinstance(raw_recs, list) and isinstance(doc, dict) and isinstance(doc.get("records"), list):
                    raw_recs = doc["records"]
                if isinstance(raw_recs, list):
                    safe = [
                        _sanitize_dev_record(x) for x in raw_recs
                        if isinstance(x, dict) and x.get("split") == "dev"
                    ]
                    txt = json.dumps({"dev_records": safe}, ensure_ascii=False, indent=1)
                    return f"[{r.get('slot')}/eval_report.json:dev]\n" + txt[:_MAX_EXCERPT_BYTES]
        if "episodes.jsonl" in arts:
            art = pipeline.artifact_read(lab, rid, path="episodes.jsonl", max_bytes=32768)
            if not art.get("is_binary") and art.get("text"):
                lines = art["text"].splitlines()
                if art.get("truncated") and lines and not art["text"].endswith(("\n", "\r")):
                    lines = lines[:-1]
                safe_eps = [
                    _sanitize_dev_record(ep) for ln in lines if ln.strip()
                    for ep in (json.loads(ln),)
                    if isinstance(ep, dict) and ep.get("split") not in ("held_out", "perturbed")
                ]
                if safe_eps:
                    txt = "\n".join(json.dumps(e, ensure_ascii=False) for e in safe_eps)
                    return f"[{r.get('slot')}/episodes.jsonl:dev]\n" + txt[:_MAX_EXCERPT_BYTES]
        if "safety.json" in arts:
            art = pipeline.artifact_read(lab, rid, path="safety.json", max_bytes=_MAX_EXCERPT_BYTES)
            if not art.get("is_binary") and art.get("text"):
                return f"[{r.get('slot')}/safety.json]\n" + art["text"][:_MAX_EXCERPT_BYTES]
    return ""


# === ATOMIC RESEARCH OP 1: observe_problem ===
def observe_problem(
    lab: pipeline.PhysLab, problem_id: str | None = None, *, goal_or_hypothesis: str = "",
    previous_rounds: list[dict[str, Any]] | None = None, champion_pin: str | None = None,
) -> Observation:
    """Atomic Op 1 (Read-Only): (PhysLab, problem_id) -> Observation with 5 independent roles."""
    _, prob, ws = prepare_problem_workspace(lab, problem_id=problem_id, register=False)
    specs = scan_workspace_specs(ws)
    pid = prob["problem_id"]
    approved = prob.get("approved_baseline")
    eff_src_pin = champion_pin or approved
    champ_pin, declared_params, src_files, truncated_files = read_champion_sources_detail(specs, eff_src_pin)
    recent_exps: list[dict[str, Any]] = []
    for exp in (prob.get("experiments") or [])[-3:]:
        eid = exp["exp_id"]
        gen = extract_generalization(lab, eid)
        rev = pipeline.review(lab, eid, problem_id=pid)
        prim = rev.get("primary") or {}
        recent_exps.append({
            "exp_id": eid, "verdict": exp.get("verdict"), "review_id": rev.get("review_id"),
            "candidate_score": prim.get("candidate"), "baseline_score": prim.get("baseline"),
            "best_arm_mean": exp.get("best_arm_mean"), "held_out_score": gen.get("held_out_score"),
            "generalization_gap": gen.get("generalization_gap"), "secondary": gen.get("secondary") or {},
            "total_violations": exp.get("total_violations", 0),
            "isolation": rev.get("isolation"), "isolation_unverified": rev.get("isolation_unverified"),
        })
    latest_excerpt = _failure_excerpt(lab, recent_exps[-1]["exp_id"]) if recent_exps else ""
    rkeys = ("round", "new_pin", "hypothesis", "verdict", "score", "delta", "held_out_score", "generalization_gap")
    ctx: dict[str, Any] = {
        "problem": {"id": pid, "title": prob["title"], "goal": prob.get("goal") or ""},
        "goal_or_hypothesis": goal_or_hypothesis or prob.get("goal") or prob["title"],
        "research_charter": read_research_charter(ws), "approved_baseline": approved,
        "code_parent": prob.get("code_parent") or champ_pin, "candidate": prob.get("candidate"),
        "best_observed": prob.get("best_observed"), "latest_run": prob.get("latest_run"),
        "prior_hold_conditions": pipeline.prior_hold_decisions(lab, pid),
        "benchmark_pin": specs.benchmark, "primary_metric": specs.metric, "environment_pin": specs.environment,
        "champion_pin": champ_pin, "declared_params": declared_params, "source_files": src_files,
        "truncated_files": truncated_files, "source_truncated": bool(truncated_files),
        "recent_experiments": recent_exps, "latest_failure_excerpt": latest_excerpt,
        "previous_rounds": [{k: r.get(k) for k in rkeys} for r in (previous_rounds or [])[-4:]],
    }
    return Observation(problem_id=pid, problem=prob, workspace=ws, specs=specs, context=ctx)


def compose_detailed_overview(lab: pipeline.PhysLab, exp_id: str, lang: str = "ko") -> dict[str, str]:
    return pipeline.compose_detailed_overview(
        lab, exp_id, lambda eid, lg: persuasiveness_note(extract_generalization(lab, eid), lg), lang=lang,
    )


# === ATOMIC RESEARCH OP 3: run_candidate ===
def run_candidate(
    lab: pipeline.PhysLab, staged: StagedCandidate | dict[str, Any], problem_id: str, *, lang: str = "ko",
    granted_by: str = "owner", actor: str = "autolab-p", surface: str | None = None, author: str = "i-agent",
    detach: bool = False, request_id: str | None = None, evaluation_scope: str = "development",
) -> RunOutcome | dict[str, Any]:
    """Atomic Op 3: (PhysLab, StagedCandidate, problem_id) -> RunOutcome (sync) or job handle (detach=True)."""
    writer = writable_lab(lab)
    if request_id and (existing := pipeline.find_request(writer, request_id)) is not None:
        return {**existing, "started": False, "deduplicated": True}
    ws = Path(staged["cand_yaml"]).resolve().parents[1]
    assert_sim_only_workspace(ws=ws)
    register_workspace_base(writer, ws)
    specs = scan_workspace_specs(ws)
    bm_before = _benchmark_digest(writer, specs.benchmark)
    pipeline.register(writer, [Path(staged["cand_yaml"])])
    is_phys = bool(staged.get("is_physical", specs.is_physical))
    plan_fn = pipeline.plan_physical if is_phys else pipeline.core_plan
    run_fn = pipeline.run_physical if is_phys else pipeline.core_run
    planned = plan_fn(writer, Path(staged["exp_yaml"]))
    if planned.get("clearance_required"):
        raise AutoModeError("auto_mode_hardware_forbidden", "hardware clearance required; autonomous run refused")

    eid = planned["exp_id"]
    base_pin = str(staged.get("baseline_pin") or staged.get("prev_pin") or "")
    cand_pin = str(staged.get("candidate_pin") or staged.get("new_pin") or "")
    code_parent = str(staged.get("code_parent") or base_pin)
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    role_meta = {
        "problem_id": problem_id, "code_parent": code_parent, "baseline_pin": base_pin,
        "candidate_pin": cand_pin, "evaluation_scope": evaluation_scope,
    }
    job_rec = {
        "schema": "autolab_p.job.v1", "job_id": job_id, "request_id": request_id, "exp_id": eid,
        "plan_digest": planned["plan_digest"], "exp_yaml": str(Path(staged["exp_yaml"]).resolve()),
        "cand_yaml": str(Path(staged["cand_yaml"]).resolve()), "is_physical": is_phys,
        "edit_summary": str(staged.get("edit_summary") or ""),
        "code_diff": str(staged.get("code_diff") or ""), "created_at": time.time(), **role_meta,
    }
    pipeline.attach_experiment_to_problem(writer, problem_id, eid)
    pipeline.update_problem_roles(writer, problem_id, code_parent=code_parent, candidate=cand_pin)
    atomic_json(jobs_dir(writer.home) / f"{job_id}.json", job_rec)

    surf = surface or f"autolab-p atomic {MODULE_VERSION}"
    if detach:
        launched = run_fn(
            writer, Path(staged["exp_yaml"]), planned["plan_digest"], granted_by, detach=True,
            actor=actor, surface=surf, request_id=request_id, job_id=job_id, job_meta=role_meta,
        )
        return {**launched, **role_meta}

    done = run_fn(
        writer, Path(staged["exp_yaml"]), planned["plan_digest"], granted_by, detach=False,
        actor=actor, surface=surf, request_id=request_id, job_id=job_id,
    )
    if bm_before and _benchmark_digest(writer, specs.benchmark) != bm_before:
        raise AutoModeError("benchmark_mutated", f"immutable benchmark {specs.benchmark} digest changed")
    eid = done["exp_id"]
    draft = compose_detailed_overview(writer, eid, lang)
    pipeline.set_experiment_overview(writer, eid, code_diff=staged.get("code_diff") or "", author=author, **draft)
    comp, phys = pipeline.compare(writer, eid, record=False), pipeline.inspect_physical(writer, eid)
    rev = pipeline.review(writer, eid, problem_id=problem_id)
    delta_m = (comp.get("delta") or {}).get("mean")
    cmp_s = str((comp.get("criteria") or {}).get("compare") or "")
    cand_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else "run"
    base_arm = cmp_s.split(" - ")[1].strip() if " - " in cmp_s else None
    arms_j = comp.get("arms") or {}
    c_raw = (arms_j.get(cand_arm) or {}).get("mean")
    b_raw = (arms_j.get(base_arm) or {}).get("mean") if base_arm else None
    cand_score = float(c_raw) if isinstance(c_raw, (int, float)) and not isinstance(c_raw, bool) else None
    base_score = float(b_raw) if isinstance(b_raw, (int, float)) and not isinstance(b_raw, bool) else None
    all_phys_runs = phys.get("runs") or []
    cand_runs = [rr for rr in all_phys_runs if str(rr.get("slot") or "").startswith(f"{cand_arm}/")] or all_phys_runs
    ep_rews = [
        float((rr.get("episodes") or {})["mean_reward"])
        for rr in cand_runs if isinstance((rr.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    cand_viols = sum(int((rr.get("safety") or {}).get("violation_count") or 0) for rr in cand_runs)
    # Workspace-only hint; NEVER mutates problem.approved_baseline!
    if comp.get("verdict") in ("supported", "measured") and cand_viols == 0 and cand_pin:
        record_workspace_champion(ws, cand_pin, exp_id=eid)
    gen = extract_generalization(writer, eid, target_arm=cand_arm)
    return RunOutcome(
        exp_id=eid, verdict=comp.get("verdict"), verdict_label=verdict_label(comp.get("verdict"), lang),
        score=cand_score, delta=delta_m, mean_reward=round(sum(ep_rews) / len(ep_rews), 4) if ep_rews else None,
        held_out_score=gen.get("held_out_score"), generalization_gap=gen.get("generalization_gap"),
        secondary=gen.get("secondary") or {}, persuasiveness=persuasiveness_note(gen, lang),
        total_violations=cand_viols, interventions=phys.get("interventions") or [],
        prev_pin=base_pin, new_pin=cand_pin, edit_summary=str(staged.get("edit_summary") or ""),
        code_diff=str(staged.get("code_diff") or ""), candidate_score=cand_score, baseline_score=base_score,
        code_parent=code_parent, baseline_pin=base_pin, candidate_pin=cand_pin, review_id=rev.get("review_id"),
        isolation=str(rev.get("isolation") or "unverified_host"),
        isolation_unverified=bool(rev.get("isolation_unverified", True)),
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
    atomic_json(auto_dir(home) / f"{session['session_id']}.json", session)
    atomic_json(auto_dir(home) / "latest.json", session)


def _round_chat_msg(lang: str, r_idx: int, max_r: int, label: str, out: RunOutcome, hyp: str) -> str:
    d_s = fmt_num(out.delta, sign=True)
    if lang == "ko":
        tail = f"\n- 일반화 판정: {out.persuasiveness}" if out.persuasiveness else ""
        head = f"[자율 실험 {r_idx}/{max_r} · {label}] `{out.new_pin}` — **{out.verdict_label}**"
        return f"{head} (차이 {d_s}, 위반 {out.total_violations}건)\n- 가설: {hyp}\n- 변경: {out.edit_summary}{tail}"
    tail = f"\n- Generalization: {out.persuasiveness}" if out.persuasiveness else ""
    head = f"[Auto Mode {r_idx}/{max_r} · {label}] `{out.new_pin}` — **{out.verdict_label}**"
    v_txt = f"(delta {d_s}, violations {out.total_violations})"
    return f"{head} {v_txt}\n- Hypothesis: {hyp}\n- Patch: {out.edit_summary}{tail}"


def _auto_worker(
    home: Path | str, pool_arg: Path | str | None, session: dict[str, Any],
    stop_event: threading.Event, lang: str, backend: BackendSpec,
) -> None:
    """Straight 5-step linear loop: observe -> propose -> stage -> run -> record."""
    key = str(Path(home).resolve())
    try:
        writer, pid = pipeline.PhysLab(home, pool_arg), session["problem_id"]
        for r_idx in range(1, session["max_rounds"] + 1):
            if stop_event.is_set():
                session["status"], session["stop_requested"] = "stopped", True
                break
            obs = observe_problem(
                writer, pid, goal_or_hypothesis=session.get("goal") or "",
                previous_rounds=session["rounds"], champion_pin=session.get("champion_pin"),
            )
            r_entry: dict[str, Any] = {
                "round": r_idx, "status": "running", "analysis": "", "hypothesis": "", "started_at": time.time(),
            }
            session["current_round"] = r_idx
            session["rounds"].append(r_entry)
            _save_auto_session(home, session)
            proposal = request_hypothesis_patch(backend, obs.context, lang=lang)
            r_entry["analysis"], r_entry["hypothesis"] = proposal.analysis, proposal.hypothesis
            _save_auto_session(home, session)
            staged = stage_candidate(
                obs.workspace, obs.specs, proposal=proposal, round_idx=r_idx, champion_pin=session.get("champion_pin"),
            )
            outcome = run_candidate(
                writer, staged, pid, lang=lang, actor=f"studio:auto:{backend.kind}",
                surface=f"autolab-p auto-mode {MODULE_VERSION}", author=f"ai:{backend.kind}",
            )
            r_entry.update({"status": "done", **outcome.to_dict(), "finished_at": time.time()})
            if outcome.verdict == "supported" and outcome.total_violations == 0:
                session["champion_pin"], session["champion_exp_id"] = outcome.new_pin, outcome.exp_id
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
        if session["status"] == "running":
            session["status"] = "done"
    except Exception as err:
        session["status"], session["error"] = "failed", f"{getattr(err, 'reason', type(err).__name__)}: {err}"
    finally:
        session["finished_at"] = time.time()
        _save_auto_session(home, session)
        with _AUTO_LOCK:
            cur = _ACTIVE_WORKERS.get(key)
            if cur and cur["session_id"] == session["session_id"]:
                _ACTIVE_WORKERS.pop(key, None)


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
    with _AUTO_LOCK:
        if (active := _ACTIVE_WORKERS.get(key)) and active["thread"].is_alive():
            raise AutoModeError("auto_mode_already_running", "An Auto Mode session is already running for this home")
    if template_id:
        assert_sim_only_workspace(template_id=template_id, home=lab.home)
    _, prob, ws = prepare_problem_workspace(lab, problem_id=problem_id, register=False)
    assert_sim_only_workspace(ws=ws)
    writer = writable_lab(lab)
    register_workspace_base(writer, ws)
    specs = scan_workspace_specs(ws)
    sid = f"auto-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.getpid()}"
    pool_arg = writer.core._pool_path if getattr(writer.core, "_pool_explicit", False) else None
    session: dict[str, Any] = {
        "schema": "autolab_p.auto_session.v1", "session_id": sid, "status": "running", "backend": backend.label,
        "problem_id": prob["problem_id"], "problem_title": prob["title"], "domain": prob["domain"],
        "template_id": prob.get("template_id") or template_id, "workspace_dir": str(ws),
        "goal": (goal or "").strip() or prob.get("goal") or prob["title"], "max_rounds": rounds_n,
        "current_round": 0, "champion_pin": resolve_champion_executor(specs)["pin"] if specs.executors else None,
        "champion_exp_id": None, "stop_requested": False, "rounds": [], "started_at": time.time(),
        "finished_at": None, "error": None,
    }
    _save_auto_session(lab.home, session)
    stop_event = threading.Event()
    thr = threading.Thread(
        target=_auto_worker, args=(lab.home, pool_arg, session, stop_event, lang, backend),
        name=f"autolab-auto-{sid}", daemon=True,
    )
    with _AUTO_LOCK:
        _ACTIVE_WORKERS[key] = {"session_id": sid, "thread": thr, "stop_event": stop_event}
    thr.start()
    return session


def stop_auto(home: Path | str) -> dict[str, Any]:
    with _AUTO_LOCK:
        if active := _ACTIVE_WORKERS.get(str(Path(home).resolve())):
            active["stop_event"].set()
    sess = load_auto_session(home)
    if sess and sess.get("status") == "running":
        sess["stop_requested"] = True
        _save_auto_session(home, sess)
    return {"stop_requested": True, "session": sess}


def shutdown_auto_workers(home: Path | str | None = None, timeout: float = 15) -> None:
    key = str(Path(home).resolve()) if home else None
    with _AUTO_LOCK:
        items = [_ACTIVE_WORKERS[key]] if (key and key in _ACTIVE_WORKERS) else list(_ACTIVE_WORKERS.values())
    for item in items:
        item["stop_event"].set()
    for item in items:
        item["thread"].join(timeout)
