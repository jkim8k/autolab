"""Physical AI orchestration layer over autolab.pipeline: 4-axis binding, clearance gate, sim onboarding, inspection.

MODULE_VERSION 2.5 (2.4: Problem store; 2.5: one-shot setup_problem + held_out/generalization_gap metrics)
"""

import json
import os
import platform
import re
import shutil
import tempfile
import time
from pathlib import Path

import yaml
from autolab import pipeline as core_pipeline
from autolab import spec as core_spec
from autolab.digest import canonical, digest_of
from autolab.store import file_sha256

from . import adapters as adapters_module
from . import env as env_module
from . import problems as problems_module
from . import rollout as rollout_module
from . import room as room_module
from . import safety as safety_module
from . import scaffold as scaffold_module
from . import sim as sim_module
from . import templates as templates_module

MODULE_VERSION = "2.5"
DEFAULT_HOME = core_pipeline.DEFAULT_HOME
ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST = "autolab_p.environments_backup.v1", "environments_manifest.json"
OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST = "autolab_p.overviews_backup.v1", "overviews_manifest.json"
PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST = "autolab_p.problems_backup.v1", "problems_manifest.json"
OVERVIEW_SCHEMA = "autolab_p.experiment_overview.v1"
_EXP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
rpc = core_pipeline.rpc
CORE_MODULE_VERSIONS = core_pipeline.MODULE_VERSIONS
MODULE_VERSIONS = {
    "env": env_module.MODULE_VERSION,
    "safety": safety_module.MODULE_VERSION,
    "rollout": rollout_module.MODULE_VERSION,
    "room": room_module.MODULE_VERSION,
    "scaffold": scaffold_module.MODULE_VERSION,
    "templates": templates_module.MODULE_VERSION,
    "problems": problems_module.MODULE_VERSION,
    "sim": sim_module.MODULE_VERSION,
    "adapters": adapters_module.MODULE_VERSION,
    "pipeline": MODULE_VERSION,
}


class PhysError(RuntimeError):
    def __init__(self, reason, message, detail=None):
        self.reason, self.detail = reason, dict(detail or {})
        super().__init__(message)


class PhysLab:
    def __init__(self, home=None, pool=None, artifacts=None, *, read_only=False, allow_missing=False):
        self.core = core_pipeline.Lab(home, pool, artifacts, read_only=read_only, allow_missing=allow_missing)
        self.home, self.read_only = self.core.home, read_only

    @property
    def pool(self):
        return self.core.pool


def has_ledger(lab):
    return core_pipeline.has_ledger(lab.core)


def overviews_dir(home):
    return Path(home) / "overviews"


def set_experiment_overview(
    lab,
    exp_id,
    *,
    summary,
    background="",
    comparison="",
    findings="",
    next_steps="",
    code_diff="",
    author="i-agent",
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
        "schema": OVERVIEW_SCHEMA,
        "exp_id": exp_id,
        "summary": summary.strip(),
        **{k: v.strip() for k, v in fields.items()},
        **({"code_diff": code_diff} if code_diff.strip() else {}),
        "author": author.strip(),
        "updated_at": time.time(),
    }
    target = overviews_dir(lab.home) / f"{exp_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ov-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(doc))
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
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != OVERVIEW_SCHEMA or doc.get("exp_id") != exp_id:
        return None
    return doc


def create_problem(
    lab, title, goal="", *, template_id=None, problem_id=None, description="", domain=None, source=None
):
    return problems_module.create_problem(
        lab.home,
        title,
        goal,
        template_id=template_id,
        problem_id=problem_id,
        description=description,
        domain=domain,
        source=source,
    )


def attach_experiment_to_problem(lab, problem_id, exp_id):
    return problems_module.attach_experiment(lab.home, problem_id, exp_id)


def _enrich_exp_for_problem(lab, row):
    try:
        phys = inspect_physical(lab, row["exp_id"])
    except Exception:
        phys = {"environments": {}, "interventions": [], "total_violations": 0, "runs": []}
    best_arm_mean = None
    best_arm_name = None
    try:
        comp = core_pipeline.compare(lab.core, row["exp_id"], record=False)
        arm_pairs = [
            (aname, float(a["mean"]))
            for aname, a in (comp.get("arms") or {}).items()
            if isinstance(a.get("mean"), (int, float)) and not isinstance(a.get("mean"), bool)
        ]
        if arm_pairs:
            best_arm_name, best_arm_mean = max(arm_pairs, key=lambda pair: pair[1])
    except Exception:
        pass
    held_out_score = None
    gen_gap = None
    sec_avg = {}
    try:
        tr = core_pipeline.trace(lab.core, row["exp_id"])
        evals = [
            r for r in (tr.get("runs") or [])
            if r.get("stage") == "eval" and isinstance((r.get("metrics") or {}).get("secondary"), dict)
        ]
        target_evals = (
            [r for r in evals if str(r.get("slot") or "").startswith(f"{best_arm_name}/")]
            if best_arm_name else evals
        ) or evals
        buckets = {}
        for r in target_evals:
            for k, v in (r["metrics"]["secondary"] or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    buckets.setdefault(k, []).append(float(v))
        sec_avg = {k: round(sum(vs) / len(vs), 4) for k, vs in buckets.items() if vs}
        for hk in (
            "held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1",
        ):
            if hk in sec_avg:
                held_out_score = sec_avg[hk]
                break
        if "generalization_gap" in sec_avg:
            gen_gap = sec_avg["generalization_gap"]
    except Exception:
        pass
    envs = sorted((phys.get("environments") or {}).keys())
    runs = phys.get("runs") or []
    is_phys = bool(envs or any(r.get("safety") or r.get("episodes") for r in runs))
    interventions = [x for x in (phys.get("interventions") or []) if x and x != "not_triggered"]
    rewards = [
        float((r.get("episodes") or {})["mean_reward"])
        for r in runs
        if isinstance((r.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    mean_reward = round(sum(rewards) / len(rewards), 4) if rewards else sec_avg.get("mean_reward")
    ov = get_experiment_overview(lab, row["exp_id"])
    return {
        **row,
        "best_arm_mean": best_arm_mean,
        "mean_reward": mean_reward,
        "held_out_score": held_out_score,
        "generalization_gap": gen_gap,
        "secondary_metrics": sec_avg,
        "domain": "physical" if is_phys else "non_physical",
        "environments": envs,
        "intervention_triggered": bool(interventions),
        "total_violations": phys.get("total_violations", 0),
        "overview_summary": (ov or {}).get("summary"),
    }


def list_problems(lab, *, domain=None, query=None):
    rows = [_enrich_exp_for_problem(lab, r) for r in core_pipeline.experiments(lab.core)]
    items = problems_module.assemble_problems(lab.home, rows)
    if domain in ("physical", "non_physical"):
        items = [p for p in items if p.get("domain") == domain]
    q = (query or "").strip().lower()
    if q:
        items = [
            p for p in items
            if q in " ".join(
                str(p.get(k) or "") for k in ("problem_id", "title", "goal", "benchmark_pin", "environment_pin")
            ).lower()
            or any(q in str(e.get("exp_id") or "").lower() for e in p.get("experiments") or [])
        ]
    return items


def get_problem(lab, problem_id):
    for item in list_problems(lab):
        if item["problem_id"] == problem_id:
            return item
    raise PhysError("unknown_problem", f"problem {problem_id!r} not found")


def find_problem_for_experiment(lab, exp_id):
    for item in list_problems(lab):
        for exp in item.get("experiments") or []:
            if exp["exp_id"] == exp_id:
                return {
                    "problem_id": item["problem_id"],
                    "title": item["title"],
                    "exp_index": exp["index"],
                    "experiment_count": item["experiment_count"],
                }
    return None


def register_env(lab, paths):
    items = [paths] if isinstance(paths, (str, Path, dict)) else list(paths)
    if not items:
        raise PhysError("no_environments", "provide at least one environment spec")
    return [env_module.register_env(lab.home, item) for item in items]


def list_envs(lab):
    return env_module.list_envs(lab.home)


def resolve_env(lab, pin):
    return env_module.resolve_env(lab.home, pin)


def sync_env_assets(path):
    return env_module.sync_env_assets(path)


def _load_exp(exp):
    if exp is None:
        return None
    if isinstance(exp, dict):
        return json.loads(json.dumps(exp))
    path = Path(exp)
    if not path.is_file():
        raise PhysError("missing_exp", f"experiment file not found: {path}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise PhysError("invalid_exp", f"{path} must contain a YAML/JSON mapping")
    return doc


def _assert_env_param(exec_pin, exec_params, env_pin):
    if exec_pin not in exec_params:
        raise PhysError("unknown_executor", f"executor {exec_pin} is not registered")
    rule = exec_params[exec_pin].get(env_module.ENV_PARAM_KEY)
    if not isinstance(rule, dict) or rule.get("type") != "string":
        msg = (
            f"executor {exec_pin} must declare param '{env_module.ENV_PARAM_KEY}' "
            f"(type: string) to bind environment {env_pin}"
        )
        raise PhysError("executor_missing_env_param", msg, {"executor": exec_pin, "environment": env_pin})


def _prepare_launch(lab, exp=None, *, environment=None, modules=None, options=None):
    exp_doc, env_arg = _load_exp(exp), environment
    if exp_doc is not None and "environment" in exp_doc:
        embedded = exp_doc.pop("environment")
        if env_arg is None and embedded is not None:
            env_arg = embedded
    if env_arg is None:
        return exp_doc, options, {}
    if isinstance(env_arg, str):
        rec = env_module.resolve_env(lab.home, env_arg)
        per_arm, resolved = None, {rec["pin"]: rec}
    elif (
        isinstance(env_arg, dict)
        and env_arg
        and all(isinstance(k, str) and isinstance(v, str) for k, v in env_arg.items())
    ):
        per_arm = {arm: env_module.resolve_env(lab.home, pin) for arm, pin in env_arg.items()}
        resolved = {rec["pin"]: rec for rec in per_arm.values()}
    else:
        raise PhysError("bad_environment", "environment must be 'name@version' or {arm: 'name@version'}")
    merged_options = json.loads(json.dumps(options)) if options else {}
    design_kind = (
        (exp_doc.get("design") or {}).get("kind") if exp_doc is not None else merged_options.get("design", "ab")
    )
    default_exec = (modules or {}).get("executor") or (exp_doc or {}).get("executor")
    exec_params = {
        s["pin"]: (s.get("summary") or {}).get("params") or {} for s in core_pipeline.specs(lab.core, "executor")
    }
    if design_kind == "ab":
        arms = (
            (exp_doc.get("design") or {}).get("arms") or {}
            if exp_doc is not None
            else {"base": {"executor": None}, "treat": {}}
        )
        mod_arms = (modules or {}).get("arms") or {}
        eff_exec = {
            a: (mod_arms[a] if a in mod_arms else (c["executor"] if "executor" in c else default_exec))
            for a, c in arms.items()
        }
        arm_params = dict(merged_options.get("arm_params") or {})
        if per_arm is not None:
            unknown = sorted(set(per_arm) - set(arms))
            if unknown:
                raise PhysError("unknown_arm", f"environment arms {unknown} are not arms of this ab design")
            pairs = list(per_arm.items())
        else:
            rec = next(iter(resolved.values()))
            pairs = [(a, rec) for a, epin in sorted(eff_exec.items()) if epin]
            if not pairs:
                raise PhysError("no_executor_for_environment", f"no arm executor available to bind {rec['pin']}")
        for arm, rec in pairs:
            if not eff_exec.get(arm):
                raise PhysError("arm_has_no_executor", f"arm {arm} has no executor to bind {rec['pin']}")
            _assert_env_param(eff_exec[arm], exec_params, rec["pin"])
            enc = env_module.encode_env_param(rec, lab.home)
            arm_params[arm] = {**(arm_params.get(arm) or {}), env_module.ENV_PARAM_KEY: enc}
        merged_options["arm_params"] = arm_params
    else:
        if per_arm is not None:
            raise PhysError("bad_environment", "per-arm environment map requires design ab")
        rec = next(iter(resolved.values()))
        if not default_exec:
            raise PhysError(
                "no_executor_for_environment", f"design {design_kind} needs an executor to bind {rec['pin']}"
            )
        _assert_env_param(default_exec, exec_params, rec["pin"])
        enc = env_module.encode_env_param(rec, lab.home)
        merged_options["params"] = {**(merged_options.get("params") or {}), env_module.ENV_PARAM_KEY: enc}
    return exp_doc, merged_options or None, resolved


def _env_summary(resolved):
    return {
        pin: {
            "digest": rec["digest"],
            "mode": rec["spec"]["mode"],
            "simulator": rec["spec"]["simulator"]["engine"],
            "embodiment": rec["spec"]["embodiment"]["kind"],
            "on_violation": rec["spec"]["safety"]["on_violation"],
            "clearance_required": safety_module.clearance_required(rec["spec"]),
        }
        for pin, rec in sorted(resolved.items())
    }


def plan_physical(lab, exp=None, *, environment=None, modules=None, options=None, target=None, require_modules=None):
    clean_exp, merged_options, resolved = _prepare_launch(
        lab, exp, environment=environment, modules=modules, options=options
    )
    planned = core_pipeline.plan(
        lab.core, clean_exp, modules=modules, options=merged_options, target=target, require_modules=require_modules
    )
    envs = _env_summary(resolved)
    return {
        **planned,
        "environments": envs,
        "clearance_required": any(i["clearance_required"] for i in envs.values()),
        "autolab_p_modules": MODULE_VERSIONS,
    }


def run_physical(
    lab,
    exp=None,
    plan_digest=None,
    granted_by=None,
    *,
    environment=None,
    modules=None,
    options=None,
    target=None,
    require_modules=None,
    hardware_clearance=None,
    detach=False,
    actor="autolab-p",
    surface=None,
    **kwargs,
):
    clean_exp, merged_options, resolved = _prepare_launch(
        lab, exp, environment=environment, modules=modules, options=options
    )
    clearances = {}
    for pin, rec in sorted(resolved.items()):
        cleared = safety_module.require_clearance(rec["spec"], hardware_clearance)
        if cleared is not None:
            clearances[pin] = cleared
    fn = core_pipeline.start_detached if detach else core_pipeline.run_experiment
    res = fn(
        lab.core,
        clean_exp,
        plan_digest,
        granted_by,
        modules=modules,
        options=merged_options,
        target=target,
        require_modules=require_modules,
        actor=actor,
        surface=surface or f"autolab-p {MODULE_VERSION}",
        **kwargs,
    )
    return {**res, "environments": _env_summary(resolved), "hardware_clearance": clearances or None}


def _read_art(lab, run_id, path):
    art = core_pipeline.artifact_read(lab.core, run_id, path=path, max_bytes=262144)
    return None if art["is_binary"] or art["truncated"] else art["text"]


def _inspect_one_run(lab, run):
    rid = run["run_id"]
    files = {f["path"] for f in (core_pipeline.artifact_read(lab.core, rid).get("files") or [])}
    info = {
        **{k: run.get(k) for k in ("run_id", "slot", "stage", "evaluator", "state", "intervention")},
        "artifacts": sorted(files),
        "safety": None,
        "episodes": None,
        "trajectory": None,
        "room_messages": None,
    }
    if "safety.json" in files:
        txt = _read_art(lab, rid, "safety.json")
        if txt is not None:
            sdoc = json.loads(txt)
            info["safety"] = {
                "intervention": sdoc.get("intervention"),
                "steps_checked": sdoc.get("steps_checked"),
                "violation_count": sdoc.get("violation_count"),
                "violated_episodes": sdoc.get("violated_episodes") or [],
            }
    if "episodes.jsonl" in files:
        txt = _read_art(lab, rid, "episodes.jsonl")
        if txt is not None:
            eps = [json.loads(line) for line in txt.splitlines() if line.strip()]
            n, succ = len(eps), sum(1 for e in eps if e.get("success"))
            info["episodes"] = {
                "count": n,
                "success_count": succ,
                "success_rate": (succ / n) if n else None,
                "mean_reward": (sum(float(e.get("reward", 0.0)) for e in eps) / n) if n else None,
            }
    if "trajectory.json" in files:
        txt = _read_art(lab, rid, "trajectory.json")
        if txt is not None:
            tdoc = json.loads(txt)
            info["trajectory"] = {
                "env_pin": tdoc.get("env_pin"),
                "env_digest": tdoc.get("env_digest"),
                "episode_count": len(tdoc.get("episodes") or []),
            }
    if "room.jsonl" in files:
        txt = _read_art(lab, rid, "room.jsonl")
        if txt is not None:
            info["room_messages"] = sum(1 for line in txt.splitlines() if line.strip())
    return info


def inspect_physical(lab, target):
    traced = core_pipeline.trace(lab.core, target)
    if "run" in traced:
        r = traced["run"]
        return {
            "target": target,
            "kind": "run",
            "exp_id": r.get("exp_id"),
            "intervention": r.get("intervention"),
            "runs": [_inspect_one_run(lab, r)],
        }
    runs = [_inspect_one_run(lab, r) for r in traced.get("runs") or []]
    envs = {
        r["trajectory"]["env_pin"]: r["trajectory"].get("env_digest")
        for r in runs
        if (r.get("trajectory") or {}).get("env_pin")
    }
    return {
        "target": target,
        "kind": "experiment",
        "exp_id": traced.get("exp_id"),
        "verdict": (traced.get("conclusion") or {}).get("verdict"),
        "environments": envs,
        "interventions": sorted({r["intervention"] for r in runs if r.get("intervention")}),
        "total_episodes": sum((r["episodes"] or {}).get("count", 0) for r in runs),
        "total_violations": sum((r["safety"] or {}).get("violation_count", 0) for r in runs),
        "runs": runs,
    }


def init_project(engine, out_dir, *, name=None, scene=None, dof=7, timestep_s=None, episodes=20, runtime_pin=None):
    return scaffold_module.scaffold_project(
        engine,
        out_dir,
        name=name,
        scene=scene,
        dof=dof,
        timestep_s=timestep_s,
        episodes=episodes,
        runtime_pin=runtime_pin,
    )


def list_templates(*, category=None, domain=None, installed_only=False, source=None, home=DEFAULT_HOME):
    return templates_module.list_templates(
        category=category, domain=domain, installed_only=installed_only, source=source, home=home
    )


def _compose_setup_overview(lab, exp_id, template_info, lang="en"):
    tr = core_pipeline.trace(lab.core, exp_id)
    comp = core_pipeline.compare(lab.core, exp_id, record=False)
    enriched = _enrich_exp_for_problem(lab, {
        "exp_id": exp_id, "benchmark": (tr.get("specs") or {}).get("benchmark"),
        "verdict": comp.get("verdict"), "tier": comp.get("tier"),
    })
    crit = comp.get("criteria") or {}
    delta = (comp.get("delta") or {}).get("mean")
    ho, gap = enriched.get("held_out_score"), enriched.get("generalization_gap")
    bm = (tr.get("specs") or {}).get("benchmark") or "-"
    fam = (template_info or {}).get("benchmark_family") or bm
    anti = (template_info or {}).get("anti_maxing") or ""
    d_txt = f"{delta:+.4f}" if isinstance(delta, (int, float)) else "-"
    ho_txt = f"{ho:.3f}" if isinstance(ho, (int, float)) else "-"
    gap_txt = f"{gap:+.3f}" if isinstance(gap, (int, float)) else "-"
    v_raw = comp.get("verdict")
    v_ko = {"supported": "가설 통과", "measured": "결과 기록", "not_supported": "가설 기각", "inconclusive": "판단 보류"}.get(
        v_raw, str(v_raw or "-")
    )
    v_en_map = {
        "supported": "Passed", "measured": "Recorded",
        "not_supported": "Rejected", "inconclusive": "Inconclusive",
    }
    v_en = v_en_map.get(v_raw, str(v_raw or "-"))
    if lang == "ko":
        pers = (
            f"보지 못한 held-out 점수 {ho_txt} · 일반화 격차 {gap_txt} 기록."
            if isinstance(ho, (int, float)) else "고정 평가 기준에서 초기 기준선 비교 완료."
        )
        summary = f"[{fam}] 초기 기준선 실험 완료 — `{crit.get('metric')}` 차이 {d_txt} ({v_ko}). {pers}"
        bg = f"원샷 세팅으로 `{bm}` 고정 벤치마크를 등록하고 초기 기준선을 검증했습니다. {anti}"
        cmp_s = f"비교 기준: `{crit.get('compare') or crit.get('metric')}` (통과 `{crit.get('supported_if') or '-'}`)."
        find_s = f"최고 arm 평균 {enriched.get('best_arm_mean')}, held-out {ho_txt}, 일반화 격차 {gap_txt}."
        nxt = (
            "Studio UI(`autolab-p ui --agent`)에서 가설을 입력하거나 오토모드를 시작해 "
            "@v+1 후보로 일반화 성능을 개선하세요."
        )
    else:
        pers = (
            f"Held-out score {ho_txt}, generalization gap {gap_txt}."
            if isinstance(ho, (int, float)) else "Baseline verified against the immutable benchmark."
        )
        summary = (
            f"[{fam}] Initial baseline complete — `{crit.get('metric')}` delta {d_txt} "
            f"({v_en}). {pers}"
        )
        bg = f"Bootstrapped via one-shot setup on immutable benchmark `{bm}`. {anti}"
        cmp_s = (
            f"Comparison: `{crit.get('compare') or crit.get('metric')}` "
            f"(supported_if `{crit.get('supported_if') or '-'}`)."
        )
        find_s = f"Best arm mean {enriched.get('best_arm_mean')}, held-out {ho_txt}, generalization gap {gap_txt}."
        nxt = (
            "Launch Studio (`autolab-p ui --agent`) to test follow-up hypotheses or "
            "run Auto Mode to improve held-out generalization."
        )
    return set_experiment_overview(
        lab, exp_id, summary=summary, background=bg, comparison=cmp_s,
        findings=find_s, next_steps=nxt, author="i-agent:setup",
    )


def setup_problem(
    lab,
    *,
    template_id="benchmarks/01-swe-agent-harness",
    title=None,
    goal=None,
    problem_id=None,
    description="",
    run_baseline=False,
    lang="en",
    source=None,
    archive=None,
    ref="main",
    granted_by="owner",
    actor="cli:autolab-p",
    surface=None,
):
    """One-shot zero-friction setup: pool init -> template ensure -> problem_create -> register -> optional baseline."""
    home = Path(lab.home)
    pool_initialized = False
    if not getattr(lab.core, "_pool_explicit", False) and not (home / "pool.yaml").is_file():
        pool_init(home)
        pool_initialized = True
    tpl_meta = templates_module.catalog_entry(template_id)
    tpl_installed = False
    local_tpl = home / "tutorials" / template_id / "template.yaml"
    if not local_tpl.is_file() and source is None:
        repo_tuts = Path(__file__).resolve().parents[1] / "tutorials"
        if (repo_tuts / template_id / "template.yaml").is_file():
            install_templates([template_id], source=repo_tuts, home=home)
            tpl_installed = True
        elif archive is not None:
            install_templates([template_id], archive=archive, home=home)
            tpl_installed = True
        elif tpl_meta is not None:
            install_templates([template_id], ref=ref, home=home)
            tpl_installed = True
    elif not local_tpl.is_file() and source is not None:
        install_templates([template_id], source=source, home=home)
        tpl_installed = True

    eff_title = (title or "").strip() or (tpl_meta["name"] if tpl_meta else template_id.split("/")[-1])
    eff_goal = (goal or "").strip() or (
        f"Validate hypotheses on {tpl_meta['benchmark_family']} with low generalization gap ({tpl_meta['anti_maxing']})"
        if tpl_meta else f"Iteratively test hypotheses on {template_id}"
    )
    prob = create_problem(
        lab, eff_title, eff_goal, template_id=template_id, problem_id=problem_id,
        description=description, source=source,
    )
    ws = Path(prob["workspace_dir"])
    copied = prob.get("copied") or {}
    reg_cfg = copied.get("register") or {"environments": [], "specs": []}
    env_paths = [ws / rel for rel in (reg_cfg.get("environments") or []) if (ws / rel).is_file()]
    spec_paths = [ws / rel for rel in (reg_cfg.get("specs") or []) if (ws / rel).is_file()]
    reg_envs = register_env(lab, env_paths) if env_paths else []
    reg_specs = register(lab, spec_paths) if spec_paths else []

    baseline_exp_id = verdict = primary_metric = primary_score = held_out_score = gen_gap = None
    overview_saved = False
    if run_baseline:
        entry_exp = ws / (copied.get("entry_exp") or "exp.yaml")
        is_phys = prob.get("domain") == "physical" or bool(reg_envs)
        planned = (plan_physical if is_phys else core_plan)(lab, entry_exp)
        if planned.get("clearance_required"):
            raise PhysError(
                "hardware_clearance_required",
                "setup_problem --run-baseline refuses clearance-gated hardware experiments; "
                "run manually with clearance",
            )
        done = (run_physical if is_phys else core_run)(
            lab, entry_exp, planned["plan_digest"], granted_by, detach=False,
            actor=actor, surface=surface or f"autolab-p setup {MODULE_VERSION}",
        )
        baseline_exp_id = done["exp_id"]
        verdict = done.get("verdict")
        attach_experiment_to_problem(lab, prob["problem_id"], baseline_exp_id)
        _compose_setup_overview(lab, baseline_exp_id, tpl_meta, lang=lang)
        overview_saved = True
        enriched = _enrich_exp_for_problem(lab, {"exp_id": baseline_exp_id})
        primary_metric = (done.get("criteria") or {}).get("metric")
        primary_score = enriched.get("best_arm_mean")
        held_out_score = enriched.get("held_out_score")
        gen_gap = enriched.get("generalization_gap")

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
        "baseline_exp_id": baseline_exp_id,
        "verdict": verdict,
        "primary_metric": primary_metric,
        "primary_score": primary_score,
        "held_out_score": held_out_score,
        "generalization_gap": gen_gap,
        "overview_saved": overview_saved,
        "next_steps": [
            f"autolab-p ui --agent  # open /problem/{prob['problem_id']}",
            "Submit a hypothesis or launch Auto Mode (1-5 rounds) inside Studio UI",
        ],
    }


def install_templates(targets, *, source=None, archive=None, ref="main", force=False, home=DEFAULT_HOME):
    return templates_module.install_templates(
        targets, source=source, archive=archive, ref=ref, force=force, home=home
    )


def copy_template(template_id, dest_dir, *, name=None, force=False, source=None, home=DEFAULT_HOME):
    return templates_module.copy_template(template_id, dest_dir, name=name, force=force, source=source, home=home)


def probe_sim(*, engine="auto", python_path=None, image=None):
    return adapters_module.probe_runtime_env(engine=engine, python_path=python_path, image=image)


def onboard_sim(
    lab,
    *,
    engine,
    name,
    out_dir,
    python_path=None,
    image=None,
    version="1",
    accelerator="auto",
    arch=None,
    gpu_access=None,
    provides=None,
    tier="real",
    register=False,
    provision_node=None,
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
            name,
            probed["python_path"],
            out_dir,
            version=str(version),
            accelerator=eff_accel,
            arch=arch,
            provides=sorted(eff_provides),
            tier=tier,
        )
        rt_yaml = captured["runtime_yaml"]
        reg = core_pipeline.register(lab.core, [rt_yaml]) if (register or provision_node) else None
        prov = (
            core_pipeline.provision_runtime(
                lab.core, pin, provision_node, variant=0, from_python=probed["python_path"]
            )
            if provision_node
            else None
        )
        return {
            "engine": engine,
            "mode": "venv",
            "pin": pin,
            "runtime_yaml": rt_yaml,
            "captured": captured,
            "registered": reg,
            "provisioned": prov,
            "warnings": warnings,
        }
    if not adapters_module.PINNED_IMAGE_RE.fullmatch(image):
        raise PhysError("unpinned_image", "container image must be pinned by immutable @sha256:<64-hex> digest")
    arch_val = arch or adapters_module.ARCH_MAP.get(platform.machine(), "x86_64")
    match = {"accelerator": eff_accel, **({"arch": arch_val} if arch_val in ("x86_64", "aarch64") else {})}
    variants = [
        {
            "match": match,
            "kind": "container",
            "image": image,
            "gpu_access": gpu_access or ("gpus" if eff_accel == "nvidia" else "none"),
        }
    ]
    if eff_accel == "nvidia":
        variants.append(
            {"match": {**match, "accelerator": "cpu"}, "kind": "container", "image": image, "gpu_access": "none"}
        )
    rt_doc = core_spec.validate(
        {
            "schema": "autolab.runtime.v1",
            "name": name,
            "version": str(version),
            "evidence_tier": tier,
            "variants": variants,
            "provides": sorted(eff_provides),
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
        "engine": engine,
        "mode": "container",
        "pin": pin,
        "runtime_yaml": str(rt_yaml),
        "spec": rt_doc,
        "registered": core_pipeline.register(lab.core, [rt_yaml]) if register else None,
        "provisioned": None,
        "warnings": warnings,
    }


def _backup_tree(src_root, out, sub_name, schema_id, manifest_name):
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


def _verify_tree(out, sub_name, schema_id, manifest_name, err_code):
    mpath = out / manifest_name
    if not mpath.is_file():
        return 0
    try:
        doc = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise PhysError(err_code, f"unreadable {manifest_name}: {err}") from None
    unsigned = {k: v for k, v in doc.items() if k != "manifest_digest"}
    if doc.get("schema") != schema_id or doc.get("manifest_digest") != digest_of(unsigned):
        raise PhysError(err_code, f"{manifest_name} digest mismatch")
    files = doc.get("files") or []
    for item in files:
        t = out / sub_name / item["path"]
        if t.is_symlink() or not t.is_file() or t.stat().st_size != item["size"] or file_sha256(t) != item["sha256"]:
            raise PhysError(err_code, f"{sub_name} backup file missing or tampered: {item['path']}")
    return len(files)


def backup(lab, out, with_artifacts=True):
    out = Path(out)
    core_manifest = core_pipeline.backup(lab.core, out, with_artifacts=with_artifacts)
    env_manifest = _backup_tree(
        env_module.env_dir(lab.home), out, "environments", ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST,
    )
    ov_manifest = _backup_tree(overviews_dir(lab.home), out, "overviews", OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST)
    prob_manifest = _backup_tree(
        problems_module.problems_dir(lab.home), out, "problems", PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST,
    )
    return {
        **core_manifest,
        "environments_backup": env_manifest,
        "overviews_backup": ov_manifest,
        "problems_backup": prob_manifest,
    }


def verify(out):
    out = Path(out)
    core_res = core_pipeline.backup_verify(out)
    env_n = _verify_tree(out, "environments", ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST, "env_backup_invalid")
    ov_n = _verify_tree(out, "overviews", OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST, "overview_backup_invalid")
    prob_n = _verify_tree(out, "problems", PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST, "problem_backup_invalid")
    return {
        **core_res,
        "environments_ok": True,
        "environments_files": env_n,
        "overviews_ok": True,
        "overviews_files": ov_n,
        "problems_ok": True,
        "problems_files": prob_n,
    }


def pool_config(lab):
    return lab.pool


def pool_status(lab):
    return core_pipeline.pool_status(lab.core)


def pool_init(home=DEFAULT_HOME, out=None, **kw):
    return core_pipeline.pool_init(home, out, **kw)


def specs(lab, kind=None):
    return core_pipeline.specs(lab.core, kind)


def register(lab, paths):
    return core_pipeline.register(lab.core, paths)


def core_plan(lab, exp=None, **kw):
    return core_pipeline.plan(lab.core, exp, **kw)


def core_run(lab, exp=None, plan_digest=None, granted_by=None, *, detach=True, actor="autolab-p", surface=None, **kw):
    fn = core_pipeline.start_detached if detach else core_pipeline.run_experiment
    return fn(
        lab.core, exp, plan_digest, granted_by, actor=actor, surface=surface or f"autolab-p {MODULE_VERSION}", **kw
    )


def capture_runtime(name, python_path, out_dir, **kw):
    return core_pipeline.capture_runtime(name, python_path, out_dir, **kw)


def capture_cache(name, ref, src_dir, **kw):
    return core_pipeline.capture_cache(name, ref, src_dir, **kw)


def provision_runtime(lab, pin, node_name, **kw):
    return core_pipeline.provision_runtime(lab.core, pin, node_name, **kw)


def provision_cache(lab, pin, cache_name, node_name, src_dir, **kw):
    return core_pipeline.provision_cache(lab.core, pin, cache_name, node_name, src_dir, **kw)


def experiments(lab, state=None, verdict=None, limit=None):
    return core_pipeline.experiments(lab.core, state=state, verdict=verdict, limit=limit)


def status(lab, exp_id, wait_seconds=0):
    return core_pipeline.status(lab.core, exp_id, wait_seconds)


def cancel(lab, target):
    return core_pipeline.cancel(lab.core, target)


def compare(lab, exp_id, record=False):
    return core_pipeline.compare(lab.core, exp_id, record=record)


def trace(lab, target):
    return core_pipeline.trace(lab.core, target)


def run_log(lab, run_id, tail_bytes=16384):
    return core_pipeline.run_log(lab.core, run_id, tail_bytes=tail_bytes)


def artifact_read(lab, run_id, path=None, max_bytes=32768):
    return core_pipeline.artifact_read(lab.core, run_id, path=path, max_bytes=max_bytes)


def record_call(lab, caller, tool, arguments, outcome):
    return core_pipeline.record_call(lab.core, caller, tool, arguments, outcome)
