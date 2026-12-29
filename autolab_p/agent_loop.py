"""Linear autonomous experimentation loop & 3 atomic research operations (P1/P3/P7/P8).

INPUT : (PhysLab, problem_id, BackendSpec, goal, max_rounds) -> Atomic Ops & AutoSession
OUTPUT: Observation -> BackendProposal -> StagedCandidate -> RunOutcome -> AutoSession
GUARDS: hardware_in_loop fail-closed, immutable benchmark@v SHA-256, max_rounds 1..5, stop_event
MODULE_VERSION 1.0
"""

from dataclasses import asdict, dataclass
import json
import os
import tempfile
import threading
import time
from pathlib import Path

import yaml

from . import pipeline
from .agent_backends import AutoModeError, request_hypothesis_patch, resolve_backend
from .agent_sandbox import (
    StagedCandidate,
    WorkspaceSpecs,
    assert_sim_only_workspace,
    champion_params,
    read_champion_sources,
    sanitize_project_name,
    scan_workspace_specs,
    stage_candidate,
)

MODULE_VERSION = "1.0"
CHAT_FILE = "studio_chat.jsonl"
_MAX_EXCERPT_BYTES = 4096
_AUTO_LOCK = threading.Lock()
_ACTIVE_WORKERS = {}

__all__ = [
    "CHAT_FILE", "MODULE_VERSION", "Observation", "RunOutcome", "StagedCandidate", "WorkspaceSpecs",
    "append_history", "assert_sim_only_workspace", "atomic_json", "auto_dir", "champion_params",
    "chat_path", "clear_history", "compose_detailed_overview", "design_label",
    "extract_generalization", "fmt_num", "intervention_label",
    "load_auto_session", "load_history", "observe_problem", "persuasiveness_note",
    "prepare_problem_workspace", "register_workspace_base", "run_candidate", "sanitize_project_name",
    "scan_workspace_specs", "shutdown_auto_workers", "stage_candidate", "start_auto", "stop_auto",
    "verdict_label", "writable_lab",
]


class _DictAccessMixin:
    def __getitem__(self, key):
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class Observation(_DictAccessMixin):
    problem_id: str
    problem: dict
    workspace: Path
    specs: WorkspaceSpecs
    context: dict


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
    secondary: dict
    persuasiveness: str
    total_violations: int
    interventions: list[str]
    prev_pin: str
    new_pin: str
    edit_summary: str
    code_diff: str


def chat_path(home):
    return Path(home) / CHAT_FILE


def auto_dir(home):
    return Path(home) / "auto_runs"


def atomic_json(target, doc):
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


def load_history(home, limit=40):
    path = chat_path(home)
    if not path.is_file():
        return []
    rows = []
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


def append_history(home, entry):
    path = chat_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def clear_history(home):
    path = chat_path(home)
    if path.is_file():
        path.unlink()
    return {"cleared": True, "path": str(path)}


def verdict_label(verdict, lang):
    ko = {"supported": "가설 통과", "measured": "결과 기록", "not_supported": "가설 기각", "inconclusive": "판단 보류"}
    en = {"supported": "Passed", "measured": "Recorded", "not_supported": "Rejected", "inconclusive": "Inconclusive"}
    return (ko if lang == "ko" else en).get(verdict, str(verdict or "-"))


def intervention_label(val, lang):
    ko = {"not_triggered": "발동 없음 (안전 정상)", "applied": "안전 개입 발동", "armed": "안전 감시 중", "observed": "관찰 기록"}
    en = {"not_triggered": "Safe (no interlock)", "applied": "Safety Stopped", "armed": "Armed", "observed": "Observed"}
    return (ko if lang == "ko" else en).get(str(val or ""), str(val or "-"))


def design_label(kind, lang):
    ko = {"ab": "A/B 비교", "before_after": "전후 비교", "single": "단일 측정", "grid": "격자 비교"}
    en = {"ab": "A/B comparison", "before_after": "Before/After", "single": "Single run", "grid": "Grid"}
    return (ko if lang == "ko" else en).get(str(kind or ""), str(kind or "-"))


def fmt_num(val, sign=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "-"
    return f"{val:+.4f}" if sign else f"{val:.4f}"


def writable_lab(lab):
    pool_arg = lab.core._pool_path if getattr(lab.core, "_pool_explicit", False) else None
    if pool_arg is None and not (Path(lab.home) / "pool.yaml").is_file():
        pipeline.pool_init(lab.home)
    return pipeline.PhysLab(lab.home, pool_arg)


def register_workspace_base(writer, ws):
    ws = Path(ws)
    env_files, core_files = [], []
    for yp in sorted(ws.rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError(
                "invalid_workspace_spec", f"Unreadable YAML {yp}: {err}", {"path": str(yp)}
            ) from err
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


def prepare_problem_workspace(lab, *, problem_id=None, register=True):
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
        for item in pipeline.list_problems(writer):
            if item.get("workspace_dir") and Path(item["workspace_dir"]).is_dir():
                prob = item
                break
    if prob and prob.get("workspace_dir") and Path(prob["workspace_dir"]).is_dir():
        ws = Path(prob["workspace_dir"])
        if register:
            register_workspace_base(writer, ws)
        return writer, prob, ws
    raise AutoModeError(
        "no_problem_workspace",
        "No existing problem workspace is available. Define an initial problem first in Codex CLI (codex) "
        "or Gemini CLI (gemini) using autolab-p-mcp setup_problem / problem_create.",
    )


def extract_generalization(lab, exp_id, target_arm=None):
    tr = pipeline.trace(lab, exp_id)
    evals = [
        r for r in (tr.get("runs") or [])
        if r.get("stage") == "eval" and isinstance((r.get("metrics") or {}).get("secondary"), dict)
    ]
    if target_arm:
        arm_ev = [r for r in evals if str(r.get("slot") or "").startswith(f"{target_arm}/")]
        evals = arm_ev or evals
    buckets = {}
    for r in evals:
        for k, v in (r["metrics"]["secondary"] or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                buckets.setdefault(k, []).append(float(v))
    sec = {k: round(sum(vs) / len(vs), 4) for k, vs in buckets.items() if vs}
    ho_keys = ("held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1")
    dev_keys = ("dev_score", "dev_resolve_rate", "dev_accuracy", "dev_success", "dev_f1")
    ho = next((sec[k] for k in ho_keys if k in sec), None)
    dev = next((sec[k] for k in dev_keys if k in sec), None)
    return {
        "dev_score": dev, "held_out_score": ho,
        "generalization_gap": sec.get("generalization_gap"), "secondary": sec,
    }


def persuasiveness_note(gen, lang="ko"):
    ho, gap = gen.get("held_out_score"), gen.get("generalization_gap")
    if ho is None or gap is None:
        return ""
    if gap > 0.15:
        if lang == "ko":
            return f"과적합 주의: 미공개 평가({ho:.3f})의 일반화 격차가 {gap:+.3f}로 큽니다 — 일반화 구조를 보강하세요."
        return f"Generalization warning: unseen held-out ({ho:.3f}) lags dev by {gap:+.3f}; tighten generalization."
    if lang == "ko":
        return f"가설 설득력 확인: 미공개 평가 점수 {ho:.3f}, 일반화 격차 {gap:+.3f}로 과적합 없이 일반화되었습니다."
    return f"Hypothesis persuasive: unseen held-out {ho:.3f} with tight generalization gap {gap:+.3f}."


def _benchmark_digest(lab, bm_pin):
    for s in pipeline.specs(lab, "benchmark"):
        if s.get("pin") == bm_pin:
            return s.get("digest")
    return None


def _failure_excerpt(lab, exp_id):
    tr = pipeline.trace(lab, exp_id)
    for r in reversed(tr.get("runs") or []):
        rid = r.get("run_id")
        if not rid:
            continue
        arts = {f["path"] for f in (pipeline.artifact_read(lab, rid).get("files") or [])}
        for fname in ("eval_report.json", "episodes.jsonl", "safety.json"):
            if fname in arts:
                art = pipeline.artifact_read(lab, rid, path=fname, max_bytes=_MAX_EXCERPT_BYTES)
                if not art.get("is_binary") and art.get("text"):
                    return f"[{r.get('slot')}/{fname}]\n" + art["text"][:_MAX_EXCERPT_BYTES]
    return ""


# === ATOMIC RESEARCH OP 1: observe_problem ===
def observe_problem(lab, problem_id=None, *, goal_or_hypothesis="", previous_rounds=None):
    """Atomic Op 1 (Read-Only): (PhysLab, problem_id) -> Observation."""
    _, prob, ws = prepare_problem_workspace(lab, problem_id=problem_id, register=False)
    specs = scan_workspace_specs(ws)
    champ_pin, declared_params, src_files = read_champion_sources(specs)
    recent_exps = []
    for exp in (prob.get("experiments") or [])[-3:]:
        eid = exp["exp_id"]
        gen = extract_generalization(lab, eid)
        recent_exps.append({
            "exp_id": eid, "verdict": exp.get("verdict"), "best_arm_mean": exp.get("best_arm_mean"),
            "held_out_score": gen.get("held_out_score"), "generalization_gap": gen.get("generalization_gap"),
            "secondary": gen.get("secondary") or {}, "total_violations": exp.get("total_violations", 0),
        })
    latest_excerpt = _failure_excerpt(lab, recent_exps[-1]["exp_id"]) if recent_exps else ""
    rkeys = ("round", "new_pin", "hypothesis", "verdict", "score", "delta", "held_out_score", "generalization_gap")
    ctx = {
        "problem": {"id": prob["problem_id"], "title": prob["title"], "goal": prob.get("goal") or ""},
        "goal_or_hypothesis": goal_or_hypothesis or prob.get("goal") or prob["title"],
        "benchmark_pin": specs.benchmark, "primary_metric": specs.metric,
        "environment_pin": specs.environment, "champion_pin": champ_pin,
        "declared_params": declared_params, "source_files": src_files,
        "recent_experiments": recent_exps, "latest_failure_excerpt": latest_excerpt,
        "previous_rounds": [{k: r.get(k) for k in rkeys} for r in (previous_rounds or [])[-4:]],
    }
    return Observation(problem_id=prob["problem_id"], problem=prob, workspace=ws, specs=specs, context=ctx)


def compose_detailed_overview(lab, exp_id, lang="ko"):
    traced = pipeline.trace(lab, exp_id)
    comp = pipeline.compare(lab, exp_id, record=False)
    phys = pipeline.inspect_physical(lab, exp_id)
    specs, design = traced.get("specs") or {}, traced.get("design") or {}
    dkind, crit, delta = design.get("kind") or "ab", comp.get("criteria") or {}, comp.get("delta") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    arms_j, verdict = comp.get("arms") or {}, verdict_label(comp.get("verdict"), lang)
    hyp, desc = (traced.get("hypothesis") or "").strip(), (traced.get("description") or "").strip()
    envs, ints = sorted((phys.get("environments") or {}).keys()), phys.get("interventions") or []
    viols, eps = phys.get("total_violations", 0), phys.get("total_episodes", 0)
    arm_lines = [
        f"{a}: {(c or {}).get('executor') or specs.get('executor') or '-'}"
        for a, c in (design.get("arms") or {}).items()
    ] or [f"{dkind}: {specs.get('executor') or '-'}"]
    arm_scores = [f"{a}={fmt_num(v.get('mean'))} (n={len(v.get('values') or {})})" for a, v in arms_j.items()]
    best_arm = max(
        (
            (a, float(v["mean"]))
            for a, v in arms_j.items()
            if isinstance(v.get("mean"), (int, float)) and not isinstance(v.get("mean"), bool)
        ),
        key=lambda x: x[1],
        default=(None, None),
    )[0]
    gen = extract_generalization(lab, exp_id, target_arm=best_arm)
    pers = persuasiveness_note(gen, lang)
    bm, metric_name = specs.get("benchmark") or "-", crit.get("metric")
    ci_str = f"[{fmt_num(iv.get('low'))}, {fmt_num(iv.get('high'))}]"
    if lang == "ko":
        if crit.get("compare"):
            summary = f"평가 기준 `{bm}`의 `{metric_name}` 비교 결과 {fmt_num(delta.get('mean'), sign=True)}로 **{verdict}** 판정."
        else:
            s_mean = fmt_num(next(iter(arms_j.values()), {}).get("mean"))
            summary = f"평가 기준 `{bm}`의 `{metric_name}` 단일 측정 평균 {s_mean} ({verdict})."
        if pers:
            summary += f" {pers}"
        bg = " ".join(p for p in (
            f"가설: {hyp}" if hyp else "", f"설명: {desc}" if desc else "",
            f"실행 환경 `{specs.get('runtime') or '-'}`, 평가 기준 `{bm}`.",
        ) if p)
        cmp_s = f"비교 방식 {design_label(dkind, 'ko')} — " + " vs ".join(arm_lines)
        find_s = f"판정: {verdict}. 비교군 평균: {', '.join(arm_scores) or '-'}."
        if crit.get("compare"):
            find_s += f" 차이 {fmt_num(delta.get('mean'), sign=True)} (95% 신뢰구간 {ci_str})."
        if pers:
            find_s += f" {pers}"
        if envs or eps or viols:
            int_s = ", ".join(intervention_label(x, "ko") for x in ints) or "-"
            find_s += f" 에피소드 {eps}건, 안전 점검 [{int_s}], 위반 {viols}건."
        next_s = (
            "안전 경계 위반을 제거한 `@v+1` 후보를 재검증하세요." if viols > 0
            else "외부 AI 백엔드(`--agent-mode codex|gemini|openai`)로 후속 가설 코드 패치와 자율 실험을 진행하세요."
        )
    else:
        if crit.get("compare"):
            d_s = fmt_num(delta.get("mean"), sign=True)
            summary = f"On `{bm}` (`{metric_name}`), `{crit.get('compare')}` achieved {d_s} ({verdict})."
        else:
            s_mean = fmt_num(next(iter(arms_j.values()), {}).get("mean"))
            summary = f"Single measurement on `{bm}` (`{metric_name}`): {s_mean} ({verdict})."
        if pers:
            summary += f" {pers}"
        bg = " ".join(p for p in (
            f"Hypothesis: {hyp}" if hyp else "", f"Description: {desc}" if desc else "",
            f"Runtime `{specs.get('runtime') or '-'}`, benchmark `{bm}`.",
        ) if p)
        cmp_s = f"Design {design_label(dkind, 'en')} — " + " vs ".join(arm_lines)
        find_s = f"Verdict: {verdict}. Arms: {', '.join(arm_scores) or '-'}."
        if crit.get("compare"):
            find_s += f" Delta {fmt_num(delta.get('mean'), sign=True)} (95% CI {ci_str})."
        if pers:
            find_s += f" {pers}"
        if envs or eps or viols:
            int_s = ", ".join(intervention_label(x, "en") for x in ints) or "-"
            find_s += f" {eps} episodes, safety [{int_s}], {viols} violations."
        next_s = (
            "Tighten safety margins in a `@v+1` candidate to eliminate violations." if viols > 0
            else "Connect an AI backend (`--agent-mode codex|gemini|openai`) for follow-up code patches or Auto Mode."
        )
    return {"summary": summary, "background": bg, "comparison": cmp_s, "findings": find_s, "next_steps": next_s}


# === ATOMIC RESEARCH OP 3: run_candidate ===
def run_candidate(
    lab, staged, problem_id, *, lang="ko", granted_by="owner",
    actor="autolab-p", surface=None, author="i-agent",
):
    """Atomic Op 3: (PhysLab, StagedCandidate, problem_id) -> RunOutcome.

    Registers candidate, enforces hardware fail-closed, executes A/B, verifies benchmark@v digest
    unchanged, attaches experiment to Problem, and records a detailed overview.
    """
    writer = writable_lab(lab)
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
    done = run_fn(
        writer, Path(staged["exp_yaml"]), planned["plan_digest"], granted_by, detach=False,
        actor=actor, surface=surface or f"autolab-p atomic {MODULE_VERSION}",
    )
    if bm_before and _benchmark_digest(writer, specs.benchmark) != bm_before:
        raise AutoModeError("benchmark_mutated", f"immutable benchmark {specs.benchmark} digest changed")
    eid = done["exp_id"]
    pipeline.attach_experiment_to_problem(writer, problem_id, eid)
    draft = compose_detailed_overview(writer, eid, lang)
    pipeline.set_experiment_overview(writer, eid, code_diff=staged.get("code_diff") or "", author=author, **draft)
    comp = pipeline.compare(writer, eid, record=False)
    phys = pipeline.inspect_physical(writer, eid)
    delta_m = (comp.get("delta") or {}).get("mean")
    arm_means = [
        float(a["mean"])
        for a in (comp.get("arms") or {}).values()
        if isinstance(a.get("mean"), (int, float)) and not isinstance(a.get("mean"), bool)
    ]
    ep_rews = [
        float((rr.get("episodes") or {})["mean_reward"])
        for rr in (phys.get("runs") or [])
        if isinstance((rr.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    gen = extract_generalization(writer, eid, target_arm="candidate")
    return RunOutcome(
        exp_id=eid, verdict=comp.get("verdict"), verdict_label=verdict_label(comp.get("verdict"), lang),
        score=max(arm_means) if arm_means else None, delta=delta_m,
        mean_reward=round(sum(ep_rews) / len(ep_rews), 4) if ep_rews else None,
        held_out_score=gen.get("held_out_score"), generalization_gap=gen.get("generalization_gap"),
        secondary=gen.get("secondary") or {}, persuasiveness=persuasiveness_note(gen, lang),
        total_violations=phys.get("total_violations", 0), interventions=phys.get("interventions") or [],
        prev_pin=str(staged.get("prev_pin") or ""), new_pin=str(staged.get("new_pin") or ""),
        edit_summary=str(staged.get("edit_summary") or ""), code_diff=str(staged.get("code_diff") or ""),
    )


def load_auto_session(home, session_id=None):
    target = (auto_dir(home) / f"{session_id}.json") if session_id else (auto_dir(home) / "latest.json")
    if not target.is_file():
        return None
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AutoModeError(
            "corrupt_auto_session", f"Corrupt auto session file {target}: {err}", {"path": str(target)}
        ) from err
    if not isinstance(doc, dict):
        raise AutoModeError(
            "corrupt_auto_session", f"Auto session file {target} must be a JSON object", {"path": str(target)}
        )
    return doc


def _save_auto_session(home, session):
    atomic_json(auto_dir(home) / f"{session['session_id']}.json", session)
    atomic_json(auto_dir(home) / "latest.json", session)


def _auto_worker(home, pool_arg, session, stop_event, lang, backend):
    """Straight 5-step linear loop: observe -> propose -> stage -> run -> record."""
    key = str(Path(home).resolve())
    try:
        writer = pipeline.PhysLab(home, pool_arg)
        pid = session["problem_id"]
        for r_idx in range(1, session["max_rounds"] + 1):
            if stop_event.is_set():
                session["status"], session["stop_requested"] = "stopped", True
                break
            obs = observe_problem(
                writer, pid, goal_or_hypothesis=session.get("goal") or "", previous_rounds=session["rounds"],
            )
            r_entry = {"round": r_idx, "status": "running", "analysis": "", "hypothesis": "", "started_at": time.time()}
            session["current_round"] = r_idx
            session["rounds"].append(r_entry)
            _save_auto_session(home, session)

            proposal = request_hypothesis_patch(backend, obs.context, lang=lang)
            r_entry["analysis"], r_entry["hypothesis"] = proposal.analysis, proposal.hypothesis
            _save_auto_session(home, session)

            staged = stage_candidate(obs.workspace, obs.specs, proposal=proposal, round_idx=r_idx)
            outcome = run_candidate(
                writer, staged, pid, lang=lang, actor=f"studio:auto:{backend.kind}",
                surface=f"autolab-p auto-mode {MODULE_VERSION}", author=f"ai:{backend.kind}",
            )
            r_entry.update({"status": "done", **outcome.to_dict(), "finished_at": time.time()})
            if outcome.verdict == "supported" or (isinstance(outcome.delta, (int, float)) and outcome.delta >= 0):
                session["champion_pin"], session["champion_exp_id"] = outcome.new_pin, outcome.exp_id
            _save_auto_session(home, session)
            d_s = fmt_num(outcome.delta, sign=True)
            if lang == "ko":
                msg = (
                    f"[자율 실험 {r_idx}/{session['max_rounds']} · {backend.label}] `{outcome.new_pin}` — "
                    f"**{outcome.verdict_label}** (차이 {d_s}, 위반 {outcome.total_violations}건)\n"
                    f"- 가설: {proposal.hypothesis}\n- 변경: {outcome.edit_summary}"
                    + (f"\n- 일반화 판정: {outcome.persuasiveness}" if outcome.persuasiveness else "")
                )
            else:
                msg = (
                    f"[Auto Mode {r_idx}/{session['max_rounds']} · {backend.label}] `{outcome.new_pin}` — "
                    f"**{outcome.verdict_label}** (delta {d_s}, violations {outcome.total_violations})\n"
                    f"- Hypothesis: {proposal.hypothesis}\n- Patch: {outcome.edit_summary}"
                    + (f"\n- Generalization: {outcome.persuasiveness}" if outcome.persuasiveness else "")
                )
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
        session["status"] = "failed"
        session["error"] = f"{getattr(err, 'reason', type(err).__name__)}: {err}"
    finally:
        session["finished_at"] = time.time()
        _save_auto_session(home, session)
        with _AUTO_LOCK:
            cur = _ACTIVE_WORKERS.get(key)
            if cur and cur["session_id"] == session["session_id"]:
                _ACTIVE_WORKERS.pop(key, None)


def start_auto(lab, *, problem_id=None, template_id=None, goal="", max_rounds=3, lang="ko", mode="auto", cmd=None):
    backend = resolve_backend(mode, cmd)
    if not backend.connected:
        raise AutoModeError(
            "ai_backend_required",
            "Auto Mode requires a real external AI backend (no scripted fallback). "
            "Restart with 'autolab-p ui --agent --agent-mode codex|gemini|openai|command'.",
            {"backend": backend.label},
        )
    try:
        rounds_n = int(max_rounds)
    except (TypeError, ValueError) as err:
        raise AutoModeError(
            "invalid_max_rounds", f"max_rounds must be an integer between 1 and 5, got {max_rounds!r}"
        ) from err
    rounds_n = max(1, min(5, rounds_n))
    key = str(Path(lab.home).resolve())
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active and active["thread"].is_alive():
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
    session = {
        "schema": "autolab_p.auto_session.v1", "session_id": sid, "status": "running",
        "backend": backend.label, "problem_id": prob["problem_id"], "problem_title": prob["title"],
        "domain": prob["domain"], "template_id": prob.get("template_id") or template_id,
        "workspace_dir": str(ws), "goal": (goal or "").strip() or prob.get("goal") or prob["title"],
        "max_rounds": rounds_n, "current_round": 0,
        "champion_pin": specs.executors[-1]["pin"] if specs.executors else None,
        "champion_exp_id": None, "stop_requested": False, "rounds": [],
        "started_at": time.time(), "finished_at": None, "error": None,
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


def stop_auto(home):
    key = str(Path(home).resolve())
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active:
            active["stop_event"].set()
    sess = load_auto_session(home)
    if sess and sess.get("status") == "running":
        sess["stop_requested"] = True
        _save_auto_session(home, sess)
    return {"stop_requested": True, "session": sess}


def shutdown_auto_workers(home=None, timeout=15):
    with _AUTO_LOCK:
        items = (
            [_ACTIVE_WORKERS[str(Path(home).resolve())]]
            if home and str(Path(home).resolve()) in _ACTIVE_WORKERS
            else list(_ACTIVE_WORKERS.values())
        )
    for item in items:
        item["stop_event"].set()
    for item in items:
        item["thread"].join(timeout)
