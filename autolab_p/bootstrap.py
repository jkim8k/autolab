"""Overview storage, Problem enrichment, one-shot setup_problem, sim onboarding, and backup helpers.

MODULE_VERSION 1.0 (extracted from pipeline.py to satisfy P7 650-line module cap)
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
from . import sim as sim_module
from . import templates as templates_module

MODULE_VERSION = "1.0"
OVERVIEW_SCHEMA = "autolab_p.experiment_overview.v1"
ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST = "autolab_p.environments_backup.v1", "environments_manifest.json"
OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST = "autolab_p.overviews_backup.v1", "overviews_manifest.json"
PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST = "autolab_p.problems_backup.v1", "problems_manifest.json"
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


def enrich_exp_for_problem(lab, row, inspect_fn):
    phys = inspect_fn(lab, row["exp_id"])
    best_arm_mean = best_arm_name = None
    comp = core_pipeline.compare(lab.core, row["exp_id"], record=False)
    arm_pairs = [
        (aname, float(a["mean"]))
        for aname, a in (comp.get("arms") or {}).items()
        if isinstance(a.get("mean"), (int, float)) and not isinstance(a.get("mean"), bool)
    ]
    if arm_pairs:
        best_arm_name, best_arm_mean = max(arm_pairs, key=lambda pair: pair[1])
    held_out_score = gen_gap = None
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
    for hk in ("held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1"):
        if hk in sec_avg:
            held_out_score = sec_avg[hk]
            break
    if "generalization_gap" in sec_avg:
        gen_gap = sec_avg["generalization_gap"]
    envs = sorted((phys.get("environments") or {}).keys())
    runs = phys.get("runs") or []
    is_phys = bool(envs or any(r.get("safety") or r.get("episodes") for r in runs))
    interventions = [x for x in (phys.get("interventions") or []) if x and x != "not_triggered"]
    rewards = [
        float((r.get("episodes") or {})["mean_reward"])
        for r in runs if isinstance((r.get("episodes") or {}).get("mean_reward"), (int, float))
    ]
    mean_reward = round(sum(rewards) / len(rewards), 4) if rewards else sec_avg.get("mean_reward")
    ov = get_experiment_overview(lab, row["exp_id"])
    return {
        **row, "best_arm_mean": best_arm_mean, "mean_reward": mean_reward,
        "held_out_score": held_out_score, "generalization_gap": gen_gap, "secondary_metrics": sec_avg,
        "domain": "physical" if is_phys else "non_physical", "environments": envs,
        "intervention_triggered": bool(interventions), "total_violations": phys.get("total_violations", 0),
        "overview_summary": (ov or {}).get("summary"),
    }


def compose_setup_overview(lab, exp_id, template_info, inspect_fn, lang="en"):
    tr = core_pipeline.trace(lab.core, exp_id)
    comp = core_pipeline.compare(lab.core, exp_id, record=False)
    enriched = enrich_exp_for_problem(lab, {
        "exp_id": exp_id, "benchmark": (tr.get("specs") or {}).get("benchmark"),
        "verdict": comp.get("verdict"), "tier": comp.get("tier"),
    }, inspect_fn)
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
            f"미공개 평가 점수 {ho_txt} · 일반화 격차 {gap_txt} 기록."
            if isinstance(ho, (int, float)) else "고정 평가 기준에서 초기 기준선 비교 완료."
        )
        summary = f"[{fam}] 초기 기준선 실험 완료 — `{crit.get('metric')}` 차이 {d_txt} ({v_ko}). {pers}"
        bg = f"원샷 세팅으로 `{bm}` 고정 평가 기준을 등록하고 초기 기준선을 검증했습니다. {anti}"
        cmp_s = f"비교 기준: `{crit.get('compare') or crit.get('metric')}` (통과 `{crit.get('supported_if') or '-'}`)."
        find_s = f"최고 비교군 평균 {enriched.get('best_arm_mean')}, 미공개 평가 {ho_txt}, 일반화 격차 {gap_txt}."
        nxt = "외부 AI 백엔드(`--agent-mode codex|gemini|openai`)를 연결해 후속 가설 구현과 자율 실험을 진행하세요."
    else:
        pers = (
            f"Held-out score {ho_txt}, generalization gap {gap_txt}."
            if isinstance(ho, (int, float)) else "Baseline verified against the immutable benchmark."
        )
        summary = f"[{fam}] Initial baseline complete — `{crit.get('metric')}` delta {d_txt} ({v_en}). {pers}"
        bg = f"Bootstrapped via one-shot setup on immutable benchmark `{bm}`. {anti}"
        cmp_k = crit.get("compare") or crit.get("metric")
        cmp_s = f"Comparison: `{cmp_k}` (supported_if `{crit.get('supported_if') or '-'}`)."
        find_s = f"Best arm mean {enriched.get('best_arm_mean')}, held-out {ho_txt}, generalization gap {gap_txt}."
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
    overview_saved = False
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
            )
        else:
            done = core_pipeline.run_experiment(
                lab.core, entry_exp, planned["plan_digest"], granted_by,
                actor=actor, surface=surface or f"autolab-p setup {MODULE_VERSION}",
            )
        baseline_exp_id, verdict = done["exp_id"], done.get("verdict")
        problems_module.attach_experiment(lab.home, prob["problem_id"], baseline_exp_id)
        compose_setup_overview(lab, baseline_exp_id, tpl_meta, inspect_fn, lang=lang)
        overview_saved = True
        enriched = enrich_exp_for_problem(lab, {"exp_id": baseline_exp_id}, inspect_fn)
        primary_metric = (done.get("criteria") or {}).get("metric")
        primary_score = enriched.get("best_arm_mean")
        held_out_score = enriched.get("held_out_score")
        gen_gap = enriched.get("generalization_gap")

    return {
        "problem_id": prob["problem_id"], "title": prob["title"], "goal": prob["goal"], "domain": prob["domain"],
        "template_id": template_id, "workspace_dir": str(ws), "entry_exp": copied.get("entry_exp"),
        "pool_initialized": pool_initialized, "template_installed": tpl_installed,
        "registered_environments": [r["pin"] for r in reg_envs], "registered_specs": [r["pin"] for r in reg_specs],
        "baseline_exp_id": baseline_exp_id, "verdict": verdict, "primary_metric": primary_metric,
        "primary_score": primary_score, "held_out_score": held_out_score, "generalization_gap": gen_gap,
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


def verify_tree(out, sub_name, schema_id, manifest_name, err_code):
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
