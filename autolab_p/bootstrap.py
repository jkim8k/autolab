"""Overview storage, Problem enrichment, one-shot setup_problem, sim onboarding, and backup helpers.

MODULE_VERSION 1.3 (1.2: decisions/jobs backup; 1.3: strict manifests, jobs/messages backup, durable overview fsync)
"""

import json
import math
import os
import platform
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath

import yaml
from autolab import pipeline as core_pipeline
from autolab import spec as core_spec
from autolab.digest import canonical, digest_of
from autolab.store import file_sha256

from . import adapters as adapters_module
from . import env as env_module
from . import problems as problems_module
from . import sim as sim_module
from . import templates as templates_module

MODULE_VERSION = "1.3"
OVERVIEW_SCHEMA = "autolab_p.experiment_overview.v1"
ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST = "autolab_p.environments_backup.v1", "environments_manifest.json"
OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST = "autolab_p.overviews_backup.v1", "overviews_manifest.json"
PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST = "autolab_p.problems_backup.v1", "problems_manifest.json"
DEC_BACKUP_SCHEMA, DEC_BACKUP_MANIFEST = "autolab_p.decisions_backup.v1", "decisions_manifest.json"
IMP_BACKUP_SCHEMA, IMP_BACKUP_MANIFEST = "autolab_p.imports_backup.v1", "imports_manifest.json"
PRUN_BACKUP_SCHEMA, PRUN_BACKUP_MANIFEST = "autolab_p.project_runs_backup.v1", "project_runs_manifest.json"
AUTO_BACKUP_SCHEMA, AUTO_BACKUP_MANIFEST = "autolab_p.auto_runs_backup.v1", "auto_runs_manifest.json"
RD_BACKUP_SCHEMA, RD_BACKUP_MANIFEST = "autolab_p.robodojo_evals_backup.v1", "robodojo_evals_manifest.json"
CERT_BACKUP_SCHEMA, CERT_BACKUP_MANIFEST = "autolab_p.certifications_backup.v1", "certifications_manifest.json"
JOBS_BACKUP_SCHEMA, JOBS_BACKUP_MANIFEST = "autolab_p.jobs_backup.v1", "jobs_manifest.json"
MSG_BACKUP_SCHEMA, MSG_BACKUP_MANIFEST = "autolab_p.messages_backup.v1", "messages_manifest.json"
CHAT_BACKUP_SCHEMA, CHAT_BACKUP_MANIFEST = "autolab_p.studio_chat_backup.v1", "studio_chat_manifest.json"
_EXP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class PhysError(RuntimeError):
    def __init__(self, reason, message, detail=None):
        self.reason, self.detail = reason, dict(detail or {})
        super().__init__(message)


def overviews_dir(home):
    return Path(home) / "overviews"


def set_experiment_overview(
    lab, exp_id, *, summary, background="", comparison="", findings="", next_steps="", code_diff="", author="i-agent",
):
    if not isinstance(exp_id, str) or not _EXP_ID_RE.fullmatch(exp_id):
        raise PhysError("bad_exp_id", f"malformed exp_id: {exp_id!r}")
    core_pipeline.status(lab.core, exp_id)
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 1000:
        raise PhysError("invalid_overview", "summary must be a non-empty string (<= 1000 chars)")
    fields = {"background": background, "comparison": comparison, "findings": findings, "next_steps": next_steps}
    for key, val in fields.items():
        if not isinstance(val, str) or len(val) > 4000:
            raise PhysError("invalid_overview", f"{key} must be a string (<= 4000 chars)")
    if not isinstance(code_diff, str) or len(code_diff) > 16000:
        raise PhysError("invalid_overview", "code_diff must be a string (<= 16000 chars)")
    if not isinstance(author, str) or not author.strip() or len(author) > 80:
        raise PhysError("invalid_overview", "author must be a non-empty string (<= 80 chars)")
    doc = {
        "schema": OVERVIEW_SCHEMA, "exp_id": exp_id, "summary": summary.strip(),
        **{k: v.strip() for k, v in fields.items()},
        **({"code_diff": code_diff} if code_diff.strip() else {}),
        "author": author.strip(), "updated_at": time.time(),
    }
    target = overviews_dir(lab.home) / f"{exp_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ov-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(doc))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
    return {**doc, "path": str(target)}


def get_experiment_overview(lab, exp_id):
    if not isinstance(exp_id, str) or not _EXP_ID_RE.fullmatch(exp_id):
        return None
    path = overviews_dir(lab.home) / f"{exp_id}.json"
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise PhysError("corrupt_overview", f"Corrupt overview file {path}: {err}", {"path": str(path)}) from err
    if not isinstance(doc, dict) or doc.get("schema") != OVERVIEW_SCHEMA or doc.get("exp_id") != exp_id:
        raise PhysError(
            "corrupt_overview", f"Overview file {path} has invalid schema or exp_id", {"path": str(path)}
        )
    return doc


def _bm_higher_is_better(lab, bm_pin):
    if not bm_pin:
        return True
    for s in core_pipeline.specs(lab.core, "benchmark"):
        if s.get("pin") == bm_pin:
            prim = ((s.get("summary") or {}).get("metrics") or {}).get("primary") or {}
            return bool(prim.get("higher_is_better", True))
    return True


def _latest_runs_only(runs):
    picked = {}
    for order, r in enumerate(runs or ()):
        if r.get("state") == "refused":
            continue
        slot = str(r.get("slot") or "")
        key = (slot, str(r.get("stage") or ""), str(r.get("evaluator") or ""), str(r.get("phase") or "")) if slot else (
            "__run__", str(r.get("run_id") or order),
        )
        raw_att = r.get("attempt")
        att = int(raw_att) if isinstance(raw_att, int) and not isinstance(raw_att, bool) else -1
        prev = picked.get(key)
        if prev is None or (att, order) >= (prev[0], prev[1]):
            picked[key] = (att, order, r)
    return [entry[2] for entry in sorted(picked.values(), key=lambda x: x[1])]


def enrich_exp_for_problem(lab, row, inspect_fn, *, errors=None):
    phys = inspect_fn(lab, row["exp_id"])
    tr = core_pipeline.trace(lab.core, row["exp_id"])
    bm_pin = row.get("benchmark") or (tr.get("specs") or {}).get("benchmark")
    hib = _bm_higher_is_better(lab, bm_pin)
    best_arm_mean = best_arm_name = None
    comp = core_pipeline.compare(lab.core, row["exp_id"], record=False)
    arms_map = comp.get("arms") or {}
    cmp_s = str((comp.get("criteria") or {}).get("compare") or "")
    left_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else None
    if left_arm and left_arm in arms_map and isinstance(arms_map[left_arm].get("mean"), (int, float)):
        best_arm_name, best_arm_mean = left_arm, float(arms_map[left_arm]["mean"])
    elif not left_arm:
        arm_pairs = [
            (aname, float(a["mean"]))
            for aname, a in arms_map.items()
            if isinstance(a.get("mean"), (int, float)) and not isinstance(a.get("mean"), bool)
        ]
        if arm_pairs:
            best_arm_name, best_arm_mean = (max if hib else min)(arm_pairs, key=lambda pair: pair[1])
    held_out_score = gen_gap = None
    latest_tr = _latest_runs_only(tr.get("runs") or [])
    evals = [
        r for r in latest_tr
        if r.get("stage") == "eval" and isinstance((r.get("metrics") or {}).get("secondary"), dict)
    ]
    if best_arm_name:
        target_evals = [
            r for r in evals
            if str(r.get("slot") or "").startswith(f"{best_arm_name}/") or str(r.get("phase") or "") == best_arm_name
        ]
    else:
        target_evals = [] if left_arm else evals
    buckets = {}
    for r in target_evals:
        for k, v in (r["metrics"]["secondary"] or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                buckets.setdefault(k, []).append(float(v))
    sec_avg = {k: round(sum(vs) / len(vs), 4) for k, vs in buckets.items() if vs}
    for hk in ("held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1"):
        if hk in sec_avg:
            held_out_score = sec_avg[hk]
            break
    gen_gap = sec_avg.get("generalization_gap")
    envs, runs = sorted((phys.get("environments") or {}).keys()), _latest_runs_only(phys.get("runs") or [])
    target_runs = (
        [
            r for r in runs
            if str(r.get("slot") or "").startswith(f"{best_arm_name}/") or str(r.get("phase") or "") == best_arm_name
        ]
        if best_arm_name else ([] if left_arm else runs)
    )
    is_phys = bool(envs or any(r.get("safety") or r.get("episodes") for r in runs))
    interventions = [x for x in (phys.get("interventions") or []) if x and x != "not_triggered"]
    rewards = [
        float((r.get("episodes") or {})["mean_reward"])
        for r in target_runs if isinstance((r.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    mean_reward = round(sum(rewards) / len(rewards), 4) if rewards else sec_avg.get("mean_reward")
    try:
        ov = get_experiment_overview(lab, row["exp_id"])
    except PhysError as err:
        if errors is None or err.reason != "corrupt_overview":
            raise
        errors.append({"path": str(err.detail.get("path") or row["exp_id"]), "error": f"{err.reason}: {err}"})
        ov = None
    return {
        **row, "best_arm_mean": best_arm_mean, "mean_reward": mean_reward, "higher_is_better": hib,
        "held_out_score": held_out_score, "generalization_gap": gen_gap, "secondary_metrics": sec_avg,
        "domain": "physical" if is_phys else "non_physical", "environments": envs,
        "intervention_triggered": bool(interventions), "total_violations": phys.get("total_violations", 0),
        "overview_summary": (ov or {}).get("summary"),
    }


def _fmt_num(val, sign=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "-"
    return f"{val:+.4f}" if sign else f"{val:.4f}"


def _v_label(verdict, lang):
    ko = {"supported": "가설 통과", "measured": "결과 기록", "not_supported": "가설 기각", "inconclusive": "판단 보류"}
    en = {"supported": "Passed", "measured": "Recorded", "not_supported": "Rejected", "inconclusive": "Inconclusive"}
    return (ko if lang == "ko" else en).get(str(verdict or ""), str(verdict or "-"))


def _i_label(val, lang):
    ko = {"not_triggered": "발동 없음 (안전 정상)", "applied": "안전 개입 발동", "armed": "안전 감시 중", "observed": "관찰 기록"}
    en = {"not_triggered": "Safe (no interlock)", "applied": "Safety Stopped", "armed": "Armed", "observed": "Observed"}
    return (ko if lang == "ko" else en).get(str(val or ""), str(val or "-"))


def _d_label(kind, lang):
    ko = {"ab": "A/B 비교", "before_after": "전후 비교", "single": "단일 측정", "grid": "격자 비교"}
    en = {"ab": "A/B comparison", "before_after": "Before/After", "single": "Single run", "grid": "Grid"}
    return (ko if lang == "ko" else en).get(str(kind or ""), str(kind or "-"))


def compose_detailed_overview(lab, exp_id, inspect_fn, pers_note_fn, lang="ko"):
    traced = core_pipeline.trace(lab.core, exp_id)
    comp = core_pipeline.compare(lab.core, exp_id, record=False)
    phys = inspect_fn(lab, exp_id)
    specs, design = traced.get("specs") or {}, traced.get("design") or {}
    dkind, crit, delta = design.get("kind") or "ab", comp.get("criteria") or {}, comp.get("delta") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    arms_j, verdict = comp.get("arms") or {}, _v_label(comp.get("verdict"), lang)
    hyp, desc = (traced.get("hypothesis") or "").strip(), (traced.get("description") or "").strip()
    envs, ints = sorted((phys.get("environments") or {}).keys()), phys.get("interventions") or []
    viols, eps = phys.get("total_violations", 0), phys.get("total_episodes", 0)
    arm_lines = [
        f"{a}: {(c or {}).get('executor') or specs.get('executor') or '-'}"
        for a, c in (design.get("arms") or {}).items()
    ] or [f"{dkind}: {specs.get('executor') or '-'}"]
    arm_scores = [f"{a}={_fmt_num(v.get('mean'))} (n={len(v.get('values') or {})})" for a, v in arms_j.items()]
    pers = pers_note_fn(exp_id, lang)
    bm, metric_name = specs.get("benchmark") or "-", crit.get("metric")
    ci_str = f"[{_fmt_num(iv.get('low'))}, {_fmt_num(iv.get('high'))}]"
    d_s, s_mean = _fmt_num(delta.get("mean"), sign=True), _fmt_num(next(iter(arms_j.values()), {}).get("mean"))
    ko = lang == "ko"
    if crit.get("compare"):
        summary = (
            f"평가 기준 `{bm}`의 `{metric_name}` 비교 결과 {d_s}로 **{verdict}** 판정." if ko
            else f"On `{bm}` (`{metric_name}`), `{crit.get('compare')}` achieved {d_s} ({verdict})."
        )
    else:
        summary = (
            f"평가 기준 `{bm}`의 `{metric_name}` 단일 측정 평균 {s_mean} ({verdict})." if ko
            else f"Single measurement on `{bm}` (`{metric_name}`): {s_mean} ({verdict})."
        )
    summary = f"{summary} {pers}".strip() if pers else summary
    bg = " ".join(p for p in (
        (f"가설: {hyp}" if ko else f"Hypothesis: {hyp}") if hyp else "",
        (f"설명: {desc}" if ko else f"Description: {desc}") if desc else "",
        f"실행 환경 `{specs.get('runtime') or '-'}`, 평가 기준 `{bm}`." if ko
        else f"Runtime `{specs.get('runtime') or '-'}`, benchmark `{bm}`.",
    ) if p)
    cmp_p = f"비교 방식 {_d_label(dkind, 'ko')}" if ko else f"Design {_d_label(dkind, 'en')}"
    cmp_s = f"{cmp_p} — " + " vs ".join(arm_lines)
    find_p = f"판정: {verdict}. 비교군 평균: " if ko else f"Verdict: {verdict}. Arms: "
    find_s = f"{find_p}{', '.join(arm_scores) or '-'}."
    if crit.get("compare"):
        find_s += f" 차이 {d_s} (95% 신뢰구간 {ci_str})." if ko else f" Delta {d_s} (95% CI {ci_str})."
    if pers:
        find_s += f" {pers}"
    if envs or eps or viols:
        int_s = ", ".join(_i_label(x, lang) for x in ints) or "-"
        find_s += (
            f" 에피소드 {eps}건, 안전 점검 [{int_s}], 위반 {viols}건." if ko
            else f" {eps} episodes, safety [{int_s}], {viols} violations."
        )
    next_s = (
        (
            "안전 경계 위반을 제거한 `@v+1` 후보를 재검증하세요." if ko
            else "Tighten safety margins in a `@v+1` candidate to eliminate violations."
        ) if viols > 0 else (
            "외부 AI 백엔드(`--agent-mode codex|gemini|openai`)로 후속 가설 코드 패치와 자율 실험을 진행하세요." if ko
            else "Connect an AI backend (`--agent-mode codex|gemini|openai`) for follow-up code patches or Auto Mode."
        )
    )
    return {"summary": summary, "background": bg, "comparison": cmp_s, "findings": find_s, "next_steps": next_s}


def compose_setup_overview(lab, exp_id, template_info, inspect_fn, lang="en"):
    tr = core_pipeline.trace(lab.core, exp_id)
    comp = core_pipeline.compare(lab.core, exp_id, record=False)
    enriched = enrich_exp_for_problem(lab, {
        "exp_id": exp_id, "benchmark": (tr.get("specs") or {}).get("benchmark"),
        "verdict": comp.get("verdict"), "tier": comp.get("tier"),
    }, inspect_fn)
    crit = comp.get("criteria") or {}
    delta = (comp.get("delta") or {}).get("mean")
    bm = (tr.get("specs") or {}).get("benchmark") or "-"
    fam = (template_info or {}).get("benchmark_family") or bm
    anti = (template_info or {}).get("anti_maxing") or ""
    d_txt = f"{delta:+.4f}" if isinstance(delta, (int, float)) else "-"
    v_lbl = _v_label(comp.get("verdict"), lang)
    if lang == "ko":
        pers = "개발 분할(dev) 기준선 비교 완료 (최종 인증은 autolab-p certify로 별도 수행)."
        summary = f"[{fam}] 초기 기준선 실험 완료 — `{crit.get('metric')}` 차이 {d_txt} ({v_lbl}). {pers}"
        bg = f"원샷 세팅으로 `{bm}` 고정 평가 기준을 등록하고 초기 기준선을 검증했습니다. {anti}"
        cmp_s = f"비교 기준: `{crit.get('compare') or crit.get('metric')}` (통과 `{crit.get('supported_if') or '-'}`)."
        find_s = f"최고 비교군 개발 평가 평균 {enriched.get('best_arm_mean')}."
        nxt = "외부 AI 백엔드(`--agent-mode codex|gemini|openai`)를 연결해 후속 가설 구현과 자율 실험을 진행하세요."
    else:
        pers = "Dev baseline verified against the immutable benchmark (run autolab-p certify for final certification)."
        summary = f"[{fam}] Initial baseline complete — `{crit.get('metric')}` delta {d_txt} ({v_lbl}). {pers}"
        bg = f"Bootstrapped via one-shot setup on immutable benchmark `{bm}`. {anti}"
        cmp_k = crit.get("compare") or crit.get("metric")
        cmp_s = f"Comparison: `{cmp_k}` (supported_if `{crit.get('supported_if') or '-'}`)."
        find_s = f"Best arm dev mean {enriched.get('best_arm_mean')}."
        nxt = (
            "Launch Studio with an AI backend (`autolab-p ui --agent --agent-mode codex|gemini|openai`) "
            "to run open-ended Auto Mode."
        )
    return set_experiment_overview(
        lab, exp_id, summary=summary, background=bg, comparison=cmp_s,
        findings=find_s, next_steps=nxt, author="i-agent:setup",
    )


def setup_problem(
    lab, *, plan_phys_fn, run_phys_fn, inspect_fn,
    template_id="benchmarks/01-swe-agent-harness", title=None, goal=None, problem_id=None,
    description="", run_baseline=False, lang="en", source=None, archive=None, ref="main",
    granted_by="owner", actor="cli:autolab-p", surface=None,
):
    home = Path(lab.home)
    pool_initialized = False
    if not getattr(lab.core, "_pool_explicit", False) and not (home / "pool.yaml").is_file():
        core_pipeline.pool_init(home)
        pool_initialized = True
    tpl_meta = templates_module.catalog_entry(template_id)
    tpl_installed = False
    local_tpl = home / "tutorials" / template_id / "template.yaml"
    if not local_tpl.is_file() and source is None:
        repo_tuts = Path(__file__).resolve().parents[1] / "tutorials"
        if (repo_tuts / template_id / "template.yaml").is_file():
            templates_module.install_templates([template_id], source=repo_tuts, home=home)
            tpl_installed = True
        elif archive is not None:
            templates_module.install_templates([template_id], archive=archive, home=home)
            tpl_installed = True
        elif tpl_meta is not None:
            templates_module.install_templates([template_id], ref=ref, home=home)
            tpl_installed = True
    elif not local_tpl.is_file() and source is not None:
        templates_module.install_templates([template_id], source=source, home=home)
        tpl_installed = True

    eff_title = (title or "").strip() or (tpl_meta["name"] if tpl_meta else template_id.split("/")[-1])
    eff_goal = (goal or "").strip() or (
        f"Validate hypotheses on {tpl_meta['benchmark_family']} with low generalization gap ({tpl_meta['anti_maxing']})"
        if tpl_meta else f"Iteratively test hypotheses on {template_id}"
    )
    prob = problems_module.create_problem(
        lab.home, eff_title, eff_goal, template_id=template_id, problem_id=problem_id,
        description=description, source=source,
    )
    ws = Path(prob["workspace_dir"])
    copied = prob.get("copied") or {}
    reg_cfg = copied.get("register") or {"environments": [], "specs": []}
    env_paths = [ws / rel for rel in (reg_cfg.get("environments") or []) if (ws / rel).is_file()]
    spec_paths = [ws / rel for rel in (reg_cfg.get("specs") or []) if (ws / rel).is_file()]
    reg_envs = [env_module.register_env(lab.home, item) for item in env_paths] if env_paths else []
    reg_specs = core_pipeline.register(lab.core, spec_paths) if spec_paths else []

    baseline_exp_id = verdict = primary_metric = primary_score = held_out_score = gen_gap = None
    baseline_score = candidate_score = best_dev_candidate = None
    overview_saved = False
    exec_pins = [r["pin"] for r in reg_specs if r.get("kind") == "executor" and r.get("pin")]
    fallback_parent = exec_pins[-1] if exec_pins else None
    if run_baseline:
        entry_exp = ws / (copied.get("entry_exp") or "exp.yaml")
        is_phys = prob.get("domain") == "physical" or bool(reg_envs)
        planned = plan_phys_fn(lab, entry_exp) if is_phys else core_pipeline.plan(lab.core, entry_exp)
        if planned.get("clearance_required"):
            raise PhysError(
                "hardware_clearance_required",
                "setup_problem --run-baseline refuses clearance-gated hardware experiments; run manually",
            )
        if is_phys:
            done = run_phys_fn(
                lab, entry_exp, planned["plan_digest"], granted_by, detach=False,
                actor=actor, surface=surface or f"autolab-p setup {MODULE_VERSION}",
                extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
            )
        else:
            done = core_pipeline.run_experiment(
                lab.core, entry_exp, planned["plan_digest"], granted_by,
                actor=actor, surface=surface or f"autolab-p setup {MODULE_VERSION}",
                extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
            )
        baseline_exp_id, verdict = done["exp_id"], done.get("verdict")
        problems_module.attach_experiment(lab.home, prob["problem_id"], baseline_exp_id)
        compose_setup_overview(lab, baseline_exp_id, tpl_meta, inspect_fn, lang=lang)
        overview_saved = True
        enriched = enrich_exp_for_problem(lab, {"exp_id": baseline_exp_id}, inspect_fn)
        arms_j = done.get("arms") or {}
        cmp_done = str((done.get("criteria") or {}).get("compare") or "")
        if " - " in cmp_done:
            c_arm, b_arm = [part.strip() for part in cmp_done.split(" - ", 1)]
            c_val = (arms_j.get(c_arm) or {}).get("mean")
            b_val = (arms_j.get(b_arm) or {}).get("mean")
            if isinstance(c_val, (int, float)) and not isinstance(c_val, bool):
                candidate_score = float(c_val)
            if isinstance(b_val, (int, float)) and not isinstance(b_val, bool):
                baseline_score = float(b_val)
        else:
            s_val = (arms_j.get("run") or next(iter(arms_j.values()), {})).get("mean")
            if isinstance(s_val, (int, float)) and not isinstance(s_val, bool):
                baseline_score = float(s_val)
        if verdict in ("supported", "measured"):
            edoc = yaml.safe_load(entry_exp.read_text(encoding="utf-8")) or {}
            design = edoc.get("design") or {}
            cmp_s = str((edoc.get("criteria") or {}).get("compare") or "")
            left = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else ""
            arms = design.get("arms") or {}
            win_pin = (arms.get(left) or {}).get("executor") if (left and isinstance(arms.get(left), dict)) else None
            win_pin = win_pin or edoc.get("executor")
            if win_pin:
                best_dev_candidate = str(win_pin)
                champ_doc = {"champion_pin": best_dev_candidate, "exp_id": baseline_exp_id}
                raw_c = json.dumps(champ_doc, indent=2, sort_keys=True)
                (ws / ".autolab_champion.json").write_text(raw_c + "\n", encoding="utf-8")
        primary_metric = (done.get("criteria") or {}).get("metric")
        primary_score = enriched.get("best_arm_mean")
        held_out_score = enriched.get("held_out_score")
        gen_gap = enriched.get("generalization_gap")

    approved_baseline = prob.get("approved_baseline")
    next_parent = approved_baseline or best_dev_candidate or fallback_parent
    return {
        "problem_id": prob["problem_id"],
        "title": prob["title"],
        "goal": prob["goal"],
        "domain": prob["domain"],
        "template_id": template_id,
        "workspace_dir": str(ws),
        "entry_exp": copied.get("entry_exp"),
        "pool_initialized": pool_initialized,
        "template_installed": tpl_installed,
        "registered_environments": [r["pin"] for r in reg_envs],
        "registered_specs": [r["pin"] for r in reg_specs],
        "approved_baseline": approved_baseline,
        "best_dev_candidate": best_dev_candidate,
        "next_parent": next_parent,
        "baseline_exp_id": baseline_exp_id,
        "verdict": verdict,
        "primary_metric": primary_metric,
        "primary_score": primary_score,
        "baseline_score": baseline_score,
        "candidate_score": candidate_score,
        "held_out_score": held_out_score,
        "generalization_gap": gen_gap,
        "overview_saved": overview_saved,
        "next_steps": [
            f"autolab-p ui --agent --agent-mode codex  # open /problem/{prob['problem_id']}",
            "Connect codex / gemini / openai backend to run open-ended autonomous experiments",
        ],
    }


def onboard_sim(
    lab, *, engine, name, out_dir, python_path=None, image=None, version="1",
    accelerator="auto", arch=None, gpu_access=None, provides=None, tier="real",
    register=False, provision_node=None,
):
    if engine not in sim_module.ENGINES:
        raise PhysError("bad_engine", f"engine must be one of {', '.join(sim_module.ENGINES)}")
    if bool(python_path) == bool(image):
        raise PhysError("bad_onboard_source", "provide exactly one of python_path or image")
    defaults = {
        "mujoco": {"python3", "mujoco"},
        "isaacsim": {"python3", "isaacsim"},
        "isaaclab": {"python3", "isaacsim", "isaaclab"},
    }
    eff_provides = defaults[engine] | set(provides or ())
    eff_accel = ("cpu" if engine == "mujoco" else "nvidia") if accelerator == "auto" else accelerator
    pin, warnings = f"{name}@{version}", []
    if python_path:
        probed = adapters_module.probe_runtime_env(engine=engine, python_path=python_path)
        warnings.extend(probed["warnings"])
        if "autolab_p" in probed["packages"]:
            eff_provides.add("autolab_p")
        captured = core_pipeline.capture_runtime(
            name, probed["python_path"], out_dir, version=str(version),
            accelerator=eff_accel, arch=arch, provides=sorted(eff_provides), tier=tier,
        )
        rt_yaml = captured["runtime_yaml"]
        reg = core_pipeline.register(lab.core, [rt_yaml]) if (register or provision_node) else None
        prov = (
            core_pipeline.provision_runtime(lab.core, pin, provision_node, variant=0, from_python=probed["python_path"])
            if provision_node else None
        )
        return {
            "engine": engine, "mode": "venv", "pin": pin, "runtime_yaml": rt_yaml,
            "captured": captured, "registered": reg, "provisioned": prov, "warnings": warnings,
        }
    if not adapters_module.PINNED_IMAGE_RE.fullmatch(image):
        raise PhysError("unpinned_image", "container image must be pinned by immutable @sha256:<64-hex> digest")
    arch_val = arch or adapters_module.ARCH_MAP.get(platform.machine(), "x86_64")
    match = {"accelerator": eff_accel, **({"arch": arch_val} if arch_val in ("x86_64", "aarch64") else {})}
    eff_gpu_acc = gpu_access or ("gpus" if eff_accel == "nvidia" else "none")
    variants = [{"match": match, "kind": "container", "image": image, "gpu_access": eff_gpu_acc}]
    if eff_accel == "nvidia":
        variants.append({
            "match": {**match, "accelerator": "cpu"}, "kind": "container", "image": image, "gpu_access": "none",
        })
    rt_doc = core_spec.validate(
        {
            "schema": "autolab.runtime.v1", "name": name, "version": str(version),
            "evidence_tier": tier, "variants": variants, "provides": sorted(eff_provides),
        },
        "runtime",
    )
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    rt_yaml = out_path / "runtime.yaml"
    rt_yaml.write_text(yaml.safe_dump(rt_doc, sort_keys=False), encoding="utf-8")
    if provision_node:
        warnings.append(f"container runtime {pin} does not require venv provisioning on {provision_node}")
    return {
        "engine": engine, "mode": "container", "pin": pin, "runtime_yaml": str(rt_yaml), "spec": rt_doc,
        "registered": core_pipeline.register(lab.core, [rt_yaml]) if register else None,
        "provisioned": None, "warnings": warnings,
    }


def backup_tree(src_root, out, sub_name, schema_id, manifest_name):
    entries = []
    if src_root.is_dir():
        for src in sorted(src_root.rglob("*")):
            if src.is_file() and not src.is_symlink():
                rel = src.relative_to(src_root).as_posix()
                dst = out / sub_name / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                entries.append({"path": rel, "sha256": file_sha256(dst), "size": dst.stat().st_size})
    body = {"schema": schema_id, "files": entries}
    manifest = {**body, "manifest_digest": digest_of(body)}
    (out / manifest_name).write_bytes(canonical(manifest))
    return manifest


def _safe_manifest_rel(raw_path, err_code):
    if not isinstance(raw_path, str) or not raw_path or "\\" in raw_path or "\x00" in raw_path:
        raise PhysError(err_code, f"unsafe manifest path: {raw_path!r}")
    pp = PurePosixPath(raw_path)
    if pp.is_absolute() or any(part in ("", ".", "..") for part in pp.parts):
        raise PhysError(err_code, f"path traversal in manifest: {raw_path!r}")
    return pp.as_posix()


def _load_verified_manifest(out, schema_id, manifest_name, err_code):
    mpath = out / manifest_name
    if mpath.is_symlink() or not mpath.is_file():
        raise PhysError(err_code, f"missing required manifest: {manifest_name}")
    try:
        doc = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise PhysError(err_code, f"unreadable {manifest_name}: {err}") from None
    unsigned = {k: v for k, v in doc.items() if k != "manifest_digest"}
    if doc.get("schema") != schema_id or doc.get("manifest_digest") != digest_of(unsigned):
        raise PhysError(err_code, f"{manifest_name} digest mismatch")
    if not isinstance(doc.get("files"), list):
        raise PhysError(err_code, f"{manifest_name} missing files list")
    return doc["files"]


def _verify_manifest_entry(base_dir, item, err_code, label, expected_rel=None):
    if not isinstance(item, dict):
        raise PhysError(err_code, f"malformed entry in {label} manifest")
    rel = _safe_manifest_rel(item.get("path"), err_code)
    if expected_rel is not None and rel != expected_rel:
        raise PhysError(err_code, f"unexpected path {rel!r} in {label} manifest (expected {expected_rel!r})")
    t = (base_dir / rel).resolve()
    try:
        t.relative_to(base_dir)
    except ValueError as err:
        raise PhysError(err_code, f"{label} manifest path escapes root: {rel}") from err
    bad = (
        (base_dir / rel).is_symlink() or not t.is_file()
        or t.stat().st_size != item.get("size") or file_sha256(t) != item.get("sha256")
    )
    if bad:
        raise PhysError(err_code, f"{label} backup file missing or tampered: {rel}")
    return rel


def verify_tree(out, sub_name, schema_id, manifest_name, err_code):
    out = Path(out).resolve()
    files = _load_verified_manifest(out, schema_id, manifest_name, err_code)
    base_dir = (out / sub_name).resolve()
    declared = set()
    for item in files:
        rel = _verify_manifest_entry(base_dir, item, err_code, sub_name)
        if rel in declared:
            raise PhysError(err_code, f"duplicate manifest entry in {manifest_name}: {rel}")
        declared.add(rel)
    sub_path = out / sub_name
    if sub_path.exists() or sub_path.is_symlink():
        if sub_path.is_symlink() or not sub_path.is_dir():
            raise PhysError(err_code, f"{sub_name} backup path is not a directory")
        for actual in sorted(sub_path.rglob("*")):
            if actual.is_symlink():
                raise PhysError(err_code, f"symlink forbidden in {sub_name} backup: {actual.relative_to(sub_path)}")
            if actual.is_file() and actual.relative_to(sub_path).as_posix() not in declared:
                raise PhysError(err_code, f"unregistered file in {sub_name} backup: {actual.relative_to(sub_path)}")
    return len(files)


def backup_file(src_file, out, rel_name, schema_id, manifest_name):
    entries = []
    if src_file.is_file() and not src_file.is_symlink():
        dst = out / rel_name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dst)
        entries.append({"path": rel_name, "sha256": file_sha256(dst), "size": dst.stat().st_size})
    body = {"schema": schema_id, "files": entries}
    manifest = {**body, "manifest_digest": digest_of(body)}
    (out / manifest_name).write_bytes(canonical(manifest))
    return manifest


def verify_file(out, schema_id, manifest_name, err_code, expected_rel=None):
    out = Path(out).resolve()
    files = _load_verified_manifest(out, schema_id, manifest_name, err_code)
    declared = {_verify_manifest_entry(out, item, err_code, manifest_name, expected_rel) for item in files}
    if expected_rel is not None and expected_rel not in declared:
        cand = out / expected_rel
        if cand.exists() or cand.is_symlink():
            raise PhysError(err_code, f"unregistered backup file: {expected_rel}")
    return len(files)


_BACKUP_TREE_SPECS = (
    ("environments", ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST, "env_backup_invalid"),
    ("overviews", OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST, "overview_backup_invalid"),
    ("problems", PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST, "problem_backup_invalid"),
    ("decisions", DEC_BACKUP_SCHEMA, DEC_BACKUP_MANIFEST, "decisions_backup_invalid"),
    ("imports", IMP_BACKUP_SCHEMA, IMP_BACKUP_MANIFEST, "imports_backup_invalid"),
    ("project_runs", PRUN_BACKUP_SCHEMA, PRUN_BACKUP_MANIFEST, "project_runs_backup_invalid"),
    ("auto_runs", AUTO_BACKUP_SCHEMA, AUTO_BACKUP_MANIFEST, "auto_runs_backup_invalid"),
    ("robodojo_evals", RD_BACKUP_SCHEMA, RD_BACKUP_MANIFEST, "robodojo_evals_backup_invalid"),
    ("certifications", CERT_BACKUP_SCHEMA, CERT_BACKUP_MANIFEST, "certifications_backup_invalid"),
    ("jobs", JOBS_BACKUP_SCHEMA, JOBS_BACKUP_MANIFEST, "jobs_backup_invalid"),
    ("messages", MSG_BACKUP_SCHEMA, MSG_BACKUP_MANIFEST, "messages_backup_invalid"),
)


def backup_extras(home, out):
    home, out = Path(home), Path(out)
    res = {f"{sub}_backup": backup_tree(home / sub, out, sub, sc, mf) for sub, sc, mf, _ in _BACKUP_TREE_SPECS}
    res["studio_chat_backup"] = backup_file(
        home / "studio_chat.jsonl", out, "studio_chat.jsonl", CHAT_BACKUP_SCHEMA, CHAT_BACKUP_MANIFEST,
    )
    return res


def verify_extras(out):
    out = Path(out)
    res = {}
    for sub, sc, mf, err in _BACKUP_TREE_SPECS:
        res[f"{sub}_ok"], res[f"{sub}_files"] = True, verify_tree(out, sub, sc, mf, err)
    res["studio_chat_ok"] = True
    res["studio_chat_files"] = verify_file(
        out, CHAT_BACKUP_SCHEMA, CHAT_BACKUP_MANIFEST, "studio_chat_backup_invalid", expected_rel="studio_chat.jsonl",
    )
    return res
