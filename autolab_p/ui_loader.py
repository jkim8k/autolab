"""Read-only Studio ViewData loader (aggregates pipeline, metrics_index, resume, projects & telemetry; zero HTML).

INPUT : (PhysLab, route params, query, lang, agent_enabled, backend_info)
OUTPUT: (ViewData dict, api_doc dict)
ROLE  : Separates all ledger/filesystem/nvidia-smi reads from pure ui_views.* HTML rendering
MODULE_VERSION 2.0 (2.0: Studio v4.0 problem subtabs, resume_state on problem, Home card state merge)
"""

import math
import shutil
import subprocess
from pathlib import Path

from . import (
    agent, pipeline, projects as projects_module, resume as resume_module, robodojo_adapter,
)
from .ui_common import FILTER_ALLOWED, PAGE_SIZE, STUDIO_VERSION, Refused

MODULE_VERSION = "2.0"
_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif"})
_MIN_METRIC_TOKENS = ("gap", "latency", "violation", "ungrounded", "tool_calls", "error")


def _module_versions():
    return {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": STUDIO_VERSION}


def safe_auto_session(home, warnings=None):
    try:
        return agent.load_auto_session(home)
    except agent.AutoModeError as err:
        if err.reason != "corrupt_auto_session":
            raise
        if warnings is not None:
            warnings.append({
                "path": str(err.detail.get("path") or "auto_runs/latest.json"),
                "error": f"{err.reason}: {err}",
            })
        return None


def _safe_overview(lab, exp_id, warnings=None):
    try:
        return pipeline.get_experiment_overview(lab, exp_id)
    except pipeline.PhysError as err:
        if err.reason != "corrupt_overview":
            raise
        if warnings is not None:
            warnings.append({
                "path": str(err.detail.get("path") or f"overviews/{exp_id}.json"),
                "error": f"{err.reason}: {err}",
            })
        return None


def _extract_secondary_by_arm(traced):
    buckets = {}
    for r in traced.get("runs") or []:
        if r.get("stage") != "eval":
            continue
        sec = (r.get("metrics") or {}).get("secondary")
        if not isinstance(sec, dict):
            continue
        arm = str(r.get("slot") or "run").split("/", 1)[0]
        arm_b = buckets.setdefault(arm, {})
        for k, v in sec.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                arm_b.setdefault(k, []).append(float(v))
    return {
        arm: {k: round(sum(vs) / len(vs), 4) for k, vs in sorted(b.items()) if vs}
        for arm, b in buckets.items()
        if b
    }


def _extract_drilldown(lab, target, *, page=1, page_size=40):
    exp_id = target["exp_id"] if isinstance(target, dict) else target
    return pipeline.exp_failures(lab, exp_id, page=page, page_size=page_size)


def _sort_and_paginate(items, query, *, score_fn, created_fn, viol_fn, higher_is_better=True):
    query = query or {}
    sort_k = next((v for v in query.get("sort", ()) if v in FILTER_ALLOWED["sort"]), "newest")
    raw_pg = (query.get("page") or ["1"])[0]
    page_num = int(raw_pg) if str(raw_pg).isascii() and str(raw_pg).isdigit() and int(raw_pg) >= 1 else 1
    ordered = list(items)
    if sort_k == "best":
        def _best_key(r):
            sc = score_fn(r)
            if sc is None:
                return (0, 0.0, created_fn(r))
            return (1, float(sc) if higher_is_better else -float(sc), created_fn(r))
        ordered.sort(key=_best_key, reverse=True)
    elif sort_k == "violations":
        ordered.sort(key=lambda r: (int(viol_fn(r) or 0), created_fn(r)), reverse=True)
    else:
        ordered.sort(key=created_fn, reverse=True)
    total = len(ordered)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page_num = min(page_num, total_pages)
    start = (page_num - 1) * PAGE_SIZE
    paged = ordered[start : start + PAGE_SIZE]
    meta = {
        "sort": sort_k, "page": page_num, "total_pages": total_pages,
        "total_count": total, "page_size": PAGE_SIZE,
    }
    return paged, meta


def _query_live_gpus():
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"available": False, "status": "static_only", "gpus": {}, "error": None}
    try:
        q_gpu = subprocess.run(
            [
                smi, "--query-gpu=uuid,memory.used,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, timeout=5,
        )
        if q_gpu.returncode != 0:
            err_msg = (q_gpu.stderr or q_gpu.stdout or f"exit {q_gpu.returncode}").strip()[:200]
            return {"available": False, "status": "query_failed", "gpus": {}, "error": err_msg}
        gpus = {}
        for line in q_gpu.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5 or not parts[0]:
                continue
            gpus[parts[0]] = {
                "mem_used_mib": int(float(parts[1])),
                "mem_total_mib": int(float(parts[2])),
                "util_pct": int(float(parts[3])),
                "temp_c": int(float(parts[4])),
                "procs": 0,
            }
        q_app = subprocess.run(
            [smi, "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        if q_app.returncode == 0:
            for line in q_app.stdout.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2 and parts[0] in gpus:
                    gpus[parts[0]]["procs"] += 1
        return {"available": True, "status": "live", "gpus": gpus, "error": None}
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        return {"available": False, "status": "query_failed", "gpus": {}, "error": f"{type(err).__name__}: {err}"}


def enrich_exp(lab, row):
    phys = pipeline.inspect_physical(lab, row["exp_id"])
    envs = sorted((phys.get("environments") or {}).keys())
    is_phys = bool(envs or any(r.get("safety") or r.get("episodes") for r in (phys.get("runs") or [])))
    interventions = [x for x in (phys.get("interventions") or []) if x and x != "not_triggered"]
    return {
        **row, "domain": "physical" if is_phys else "non_physical", "environments": envs,
        "interventions": phys.get("interventions") or [], "intervention_triggered": bool(interventions),
        "total_violations": phys.get("total_violations", 0),
    }


def load_problems(lab, query=None, *, agent_enabled=False):
    query = query or {}
    q_raw = ((query.get("q") or [""])[0] or "").strip()[:80]
    f_dom = next((v for v in query.get("domain", ()) if v in FILTER_ALLOWED["domain"]), None)
    has_db = pipeline.has_ledger(lab)
    corrupt_warnings = []
    all_probs = pipeline.list_problems(lab, errors=corrupt_warnings)
    shown = pipeline.list_problems(lab, domain=f_dom, query=q_raw, errors=[])
    ext_counts = {}
    for rec in (
        projects_module.list_imports(lab.home, errors=corrupt_warnings)
        + projects_module.list_project_runs(lab.home, errors=corrupt_warnings)
        + robodojo_adapter.list_robodojo_evals(lab.home, errors=corrupt_warnings)
    ):
        rpid = rec.get("problem_id")
        if rpid:
            ext_counts[rpid] = ext_counts.get(rpid, 0) + 1
    for p in all_probs:
        p["external_run_count"] = ext_counts.get(p["problem_id"], 0)
    for p in shown:
        p["external_run_count"] = ext_counts.get(p["problem_id"], 0)
    resume_cards = []
    resume_by_pid = {}
    attention = []
    attention_by_pid = {}
    for p in shown:
        pid = p["problem_id"]
        rst = resume_module.research_resume(lab, pid, apply=False, errors=corrupt_warnings)
        rc = {**rst, "title": p.get("title") or pid}
        resume_cards.append(rc)
        resume_by_pid[pid] = rc
        exps = p.get("experiments") or []
        if exps and has_db:
            lat_eid = exps[-1]["exp_id"]
            dd = _extract_drilldown(lab, lat_eid, page=1, page_size=1)
            has_infra = bool((rst.get("outcomes") or {}).get("infra_error"))
            if dd["total_failures"] > 0 or dd["incomplete_aggregation"] or has_infra:
                att_row = {
                    "exp_id": lat_eid,
                    "problem_id": pid,
                    "problem_title": p.get("title") or pid,
                    "total_failures": dd["total_failures"],
                    "incomplete_aggregation": dd["incomplete_aggregation"],
                    "verdict": exps[-1].get("verdict"),
                    "state": rst.get("state"),
                }
                attention.append(att_row)
                attention_by_pid[pid] = att_row
    view_data = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "all_problems": all_probs, "problems": shown,
        "resume_cards": resume_cards, "resume_by_pid": resume_by_pid,
        "attention_failures": attention, "attention_by_pid": attention_by_pid,
        "corrupt_warnings": corrupt_warnings,
        "pool_cfg": pipeline.pool_config(lab),
        "q": q_raw, "domain": f_dom, "agent_enabled": bool(agent_enabled),
    }
    api_doc = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "problems": shown, "resume_cards": resume_cards, "attention_failures": attention,
        "corrupt_warnings": corrupt_warnings,
        "module_versions": _module_versions(),
    }
    return view_data, api_doc


def load_problem(
    lab, problem_id, query=None, *, agent_enabled=False, manage_enabled=False, backend_info=None, csrf_token="",
):
    query = query or {}
    corrupt_warnings = []
    prob = pipeline.get_problem(lab, problem_id, errors=corrupt_warnings)
    resume_state = resume_module.research_resume(lab, problem_id, apply=False, errors=corrupt_warnings)
    auto_sess = safe_auto_session(lab.home, corrupt_warnings)
    cinfo = agent.champion_params(prob.get("workspace_dir")) if agent_enabled else None
    exps = prob.get("experiments") or []
    paged_exps, pg = _sort_and_paginate(
        exps, query,
        score_fn=lambda r: r.get("score"),
        created_fn=lambda r: (float(r.get("created_at") or 0.0), int(r.get("index") or 0)),
        viol_fn=lambda r: r.get("total_violations", 0),
        higher_is_better=bool(prob.get("higher_is_better", True)),
    )
    dec_q = ((query.get("q") or [""])[0] or "").strip()[:80]
    req_tab = ((query.get("tab") or [""])[0] or "").strip()
    if req_tab in FILTER_ALLOWED["tab"]:
        active_tab = req_tab
    elif dec_q:
        active_tab = "decisions"
    else:
        active_tab = "overview"
    all_decs = pipeline.list_decisions(lab, problem_id, include_drafts=False)
    if dec_q:
        ql = dec_q.lower()
        decs = [
            d for d in all_decs
            if ql in " ".join(
                str(d.get(k) or "") for k in ("action", "target_pin", "reason", "actor", "conditions")
            ).lower()
        ]
    else:
        decs = all_decs
    imports_list = projects_module.list_imports(lab.home, problem_id, errors=corrupt_warnings)
    project_runs = projects_module.list_project_runs(lab.home, problem_id, errors=corrupt_warnings)
    rd_evals = robodojo_adapter.list_robodojo_evals(lab.home, problem_id, errors=corrupt_warnings)
    rd_scope = robodojo_adapter.verification_scope()
    msg_trace = pipeline.verify_message_chain(lab.home, problem_id)
    eff_manage = bool(manage_enabled or agent_enabled)
    view_data = {
        "problem": prob, "resume_state": resume_state, "active_tab": active_tab,
        "paged_experiments": paged_exps, "pagination": pg,
        "auto_session": auto_sess, "champion_params": cinfo,
        "decisions": decs, "all_decisions_count": len(all_decs), "dec_q": dec_q,
        "imports": imports_list, "project_runs": project_runs,
        "robodojo_evals": rd_evals, "robodojo_scope": rd_scope,
        "corrupt_warnings": corrupt_warnings, "message_trace": msg_trace, "csrf_token": csrf_token,
        "agent_enabled": bool(agent_enabled), "manage_enabled": eff_manage, "backend_info": backend_info,
    }
    api_doc = {
        "problem": prob, "resume_state": resume_state, "auto_session": auto_sess, "pagination": pg,
        "decisions": decs, "imports": imports_list, "project_runs": project_runs,
        "robodojo_evals": rd_evals, "robodojo_scope": rd_scope,
        "corrupt_warnings": corrupt_warnings, "message_trace": msg_trace,
    }
    return view_data, api_doc


def _build_case_diff_and_media(base_cases, cand_cases):
    all_ids = sorted(set(base_cases) | set(cand_cases))
    all_rows, regressions, media_pairs = [], [], []
    for cid in all_ids:
        bc, cc = base_cases.get(cid), cand_cases.get(cid)
        b_ok = bool(bc["passed"]) if bc else False
        c_ok = bool(cc["passed"]) if cc else False
        row = {
            "case_id": cid,
            "baseline_passed": b_ok,
            "candidate_passed": c_ok,
            "candidate_detail": (cc or {}).get("detail") or "",
            "baseline_run_id": (bc or {}).get("run_id"),
            "candidate_run_id": (cc or {}).get("run_id"),
            "baseline_has_trajectory": bool((bc or {}).get("has_trajectory")),
            "candidate_has_trajectory": bool((cc or {}).get("has_trajectory")),
        }
        all_rows.append(row)
        if bc and cc and b_ok and not c_ok:
            regressions.append(row)
        bm = ((bc or {}).get("media") or [None])[0]
        cm = ((cc or {}).get("media") or [None])[0]
        if bm or cm:
            media_pairs.append({"case_id": cid, "baseline_media": bm, "candidate_media": cm})
    return all_rows, regressions, media_pairs


def load_compare(lab, problem_id, query=None, lang="en"):
    query = query or {}
    corrupt_warnings = []
    prob = pipeline.get_problem(lab, problem_id, errors=corrupt_warnings)
    exps = prob.get("experiments") or []
    regressions_only = (query.get("regressions") or [""])[0] == "1"
    allow_single_ba = len(exps) == 1 and exps[0].get("design") == "before_after"
    if len(exps) < 2 and not allow_single_ba:
        return (
            {"problem": prob, "exp_a": None, "exp_b": None, "review": None, "regressions_only": regressions_only},
            {"problem_id": problem_id, "exp_a": None, "exp_b": None, "review": None},
        )
    by_id = {r["exp_id"]: r for r in exps}
    aid = ((query.get("a") or [""])[0] or "").strip() or exps[0]["exp_id"]
    bid = ((query.get("b") or [""])[0] or "").strip() or exps[-1]["exp_id"]
    if aid not in by_id or bid not in by_id:
        raise Refused(404, f"experiment not found in problem {problem_id}")

    def _hydrate(eid):
        row = dict(by_id[eid])
        traced = pipeline.trace(lab, eid)
        saved = _safe_overview(lab, eid, corrupt_warnings)
        ov = saved or agent.compose_detailed_overview(lab, eid, lang)
        row["secondary_by_arm"] = _extract_secondary_by_arm(traced)
        cmp_s = str(row.get("compare") or "")
        if not cmp_s and isinstance(traced.get("conclusion"), dict):
            cmp_s = str((traced["conclusion"].get("criteria") or {}).get("compare") or "")
        row["compare"] = cmp_s
        row["target_arm"] = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else None
        row["specs"] = traced.get("specs") or {}
        row["saved_overview"] = saved
        row["overview"] = ov
        return row

    exp_a, exp_b = _hydrate(aid), _hydrate(bid)
    rev_a = pipeline.review(lab, aid, problem_id=problem_id)
    rev_b = pipeline.review(lab, bid, problem_id=problem_id)
    if aid == bid:
        review_doc = rev_b
        crit_cmp = str(exp_b.get("compare") or "")
        if " - " in crit_cmp:
            c_arm, b_arm = [x.strip() for x in crit_cmp.split(" - ", 1)]
        elif exp_b.get("design") == "before_after":
            c_arm, b_arm = "after", "before"
        else:
            c_arm, b_arm = None, None
        base_cases = pipeline.exp_case_outcomes(lab, aid, arm=b_arm)
        cand_cases = pipeline.exp_case_outcomes(lab, bid, arm=c_arm)
    else:
        p_key = ((rev_b.get("primary") or {}).get("key")) or prob.get("metric") or "score"
        pa_prim, pb_prim = rev_a.get("primary") or {}, rev_b.get("primary") or {}
        rev_dir = pb_prim.get("direction") or pa_prim.get("direction")
        if rev_dir in ("max", "min"):
            p_dir = rev_dir
        elif ("direction" in pb_prim and pb_prim["direction"] is None) and (
            "direction" in pa_prim and pa_prim["direction"] is None
        ):
            p_dir = None
        else:
            p_dir = "max" if prob.get("higher_is_better", True) else "min"
        ca, cb = rev_a.get("candidate") or {}, rev_b.get("candidate") or {}
        doc_a = (pipeline.exp_document(lab, aid) or {}).get("exp") or {}
        doc_b = (pipeline.exp_document(lab, bid) or {}).get("exp") or {}
        bm_a, bm_b = dict(ca.get("metrics") or {}), dict(cb.get("metrics") or {})
        if p_key not in bm_a and exp_a.get("metric") == p_key and isinstance(exp_a.get("best_arm_mean"), (int, float)):
            bm_a[p_key] = float(exp_a["best_arm_mean"])
        if p_key not in bm_b and exp_b.get("metric") == p_key and isinstance(exp_b.get("best_arm_mean"), (int, float)):
            bm_b[p_key] = float(exp_b["best_arm_mean"])
        extra_issues = []
        ma, mb = exp_a.get("metric"), exp_b.get("metric")
        if ma and mb and ma != mb:
            extra_issues.append(f"primary_metric_mismatch: baseline={ma!r} != candidate={mb!r}")
        m_specs = [{"key": p_key, "direction": p_dir, "primary": True}]
        for sk in sorted((set(bm_a) | set(bm_b)) - {p_key}):
            sdir = "min" if any(tok in sk.lower() for tok in _MIN_METRIC_TOKENS) else "max"
            m_specs.append({"key": sk, "direction": sdir})
        both_container = rev_a.get("isolation") == "container" and rev_b.get("isolation") == "container"
        eff_iso = "container" if both_container else "unverified_host"
        eval_a = (doc_a.get("criteria") or {}).get("evaluator")
        eval_b = (doc_b.get("criteria") or {}).get("evaluator")
        ds_a = doc_a.get("benchmark") or (exp_a.get("specs") or {}).get("benchmark")
        ds_b = doc_b.get("benchmark") or (exp_b.get("specs") or {}).get("benchmark")
        seeds_a = len(doc_a.get("seeds") or ()) or 1
        seeds_b = len(doc_b.get("seeds") or ()) or 1
        ru_a = ca.get("reused_from") or []
        ru_b = cb.get("reused_from") or []
        pin_a = ca.get("pin") or doc_a.get("executor") or (exp_a.get("specs") or {}).get("executor") or aid
        pin_b = cb.get("pin") or doc_b.get("executor") or (exp_b.get("specs") or {}).get("executor") or bid
        review_doc = pipeline.compare_runs(
            {
                "id": aid, "pin": pin_a, "metrics": bm_a, "evaluator": eval_a, "dataset": ds_a,
                "outcomes": ca.get("outcomes") or {},
                "reused_from": list(ru_a) if isinstance(ru_a, list) else ru_a,
                "seed_count": seeds_a,
                "isolation": rev_a.get("isolation") or "unverified_host",
                "evidence_refs": rev_a.get("evidence_refs") or [],
            },
            {
                "id": bid, "pin": pin_b, "metrics": bm_b, "evaluator": eval_b, "dataset": ds_b,
                "outcomes": cb.get("outcomes") or {},
                "reused_from": list(ru_b) if isinstance(ru_b, list) else ru_b,
                "seed_count": seeds_b,
                "isolation": rev_b.get("isolation") or "unverified_host",
                "evidence_refs": rev_b.get("evidence_refs") or [],
            },
            metric_specs=m_specs,
            prior_holds=pipeline.prior_hold_decisions(lab, problem_id),
            evaluation_mode="pre_registered",
            isolation=eff_iso,
            extra_comparability_issues=extra_issues,
        )
        base_cases = pipeline.exp_case_outcomes(lab, aid, arm=exp_a.get("target_arm"))
        cand_cases = pipeline.exp_case_outcomes(lab, bid, arm=exp_b.get("target_arm"))
    all_cases, regressions, media_pairs = _build_case_diff_and_media(base_cases, cand_cases)
    view_data = {
        "problem": prob, "exp_a": exp_a, "exp_b": exp_b, "review": review_doc,
        "regressions_only": regressions_only, "all_cases": all_cases,
        "regression_cases": regressions, "media_pairs": media_pairs,
    }
    api_doc = {
        "problem_id": problem_id, "exp_a": exp_a, "exp_b": exp_b, "review": review_doc,
        "regressions_only": regressions_only, "regression_cases": regressions, "media_pairs": media_pairs,
    }
    return view_data, api_doc


def load_experiments(lab, query=None):
    query = query or {}
    q_raw = ((query.get("q") or [""])[0] or "").strip()[:80]
    q_low = q_raw.lower()
    fkeys = ("state", "verdict", "tier", "domain")
    f = {k: next((v for v in query.get(k, ()) if v in FILTER_ALLOWED[k]), None) for k in fkeys}
    has_db = pipeline.has_ledger(lab)
    all_rows = [enrich_exp(lab, r) for r in pipeline.experiments(lab)]
    q_fields = ("exp_id", "hypothesis", "benchmark", "executor", "environments")
    matched = [
        r for r in all_rows
        if all(not f[k] or r.get(k) == f[k] for k in f)
        and (not q_low or q_low in " ".join(str(r.get(k) or "") for k in q_fields).lower())
    ]

    def _row_score(r):
        if isinstance(r.get("delta_mean"), (int, float)):
            return r["delta_mean"]
        return r.get("single_mean") if isinstance(r.get("single_mean"), (int, float)) else None

    shown, pg = _sort_and_paginate(
        matched, query,
        score_fn=_row_score,
        created_fn=lambda r: float(r.get("created_at") or 0.0),
        viol_fn=lambda r: r.get("total_violations", 0),
    )
    view_data = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "all_rows": all_rows, "experiments": shown, "pagination": pg,
        "pool_cfg": pipeline.pool_config(lab), "q": q_raw, "filters": f,
    }
    api_doc = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "experiments": shown, "pagination": pg, "module_versions": _module_versions(),
    }
    return view_data, api_doc


def load_exp(lab, exp_id, lang="en", *, agent_enabled=False, query=None, csrf_token=""):
    query = query or {}
    raw_fp = (query.get("fail_page") or ["1"])[0]
    fail_page = int(raw_fp) if str(raw_fp).isascii() and str(raw_fp).isdigit() and int(raw_fp) >= 1 else 1
    status = pipeline.status(lab, exp_id)
    compared = pipeline.compare(lab, exp_id, record=False)
    traced = pipeline.trace(lab, exp_id)
    phys = pipeline.inspect_physical(lab, exp_id)
    by_id = {r["run_id"]: r for r in traced["runs"]}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    corrupt_warnings = []
    saved = _safe_overview(lab, exp_id, corrupt_warnings)
    ov = saved or agent.compose_detailed_overview(lab, exp_id, lang)
    parent = pipeline.find_problem_for_experiment(lab, exp_id, errors=corrupt_warnings)
    parent_pid = (parent or {}).get("problem_id")
    rev = pipeline.review(lab, exp_id, problem_id=parent_pid)
    decs = pipeline.list_decisions(lab, parent_pid) if parent_pid else []
    msg_trace = pipeline.verify_message_chain(lab.home, parent_pid or exp_id)
    bridges = sorted({
        br for r in (traced.get("runs") or [])
        for br in ((r.get("environment") or {}).get("bridges") or [])
    })
    env_specs = {}
    for pin in sorted((phys.get("environments") or {}).keys()):
        try:
            env_specs[pin] = pipeline.resolve_env(lab, pin)["spec"]
        except pipeline.env_module.EnvError as err:
            if err.reason != "unknown_environment":
                raise
            env_specs[pin] = {"error": f"{err.reason}: {err}"}
    sec_by_arm = _extract_secondary_by_arm(traced)
    drilldown = _extract_drilldown(lab, exp_id, page=fail_page, page_size=40)
    view_data = {
        "exp_id": exp_id, "status": status, "compare": compared, "review": rev, "trace": traced,
        "physical": phys, "rows": rows, "saved_overview": saved, "overview": ov,
        "problem": parent, "decisions": decs, "bridges": bridges, "env_specs": env_specs,
        "secondary_by_arm": sec_by_arm, "drilldown": drilldown,
        "message_trace": msg_trace, "corrupt_warnings": corrupt_warnings, "csrf_token": csrf_token,
        "agent_enabled": bool(agent_enabled),
    }
    api_doc = {
        "status": status, "compare": compared, "review": rev, "trace": traced, "physical": phys,
        "secondary_by_arm": sec_by_arm, "drilldown": drilldown, "message_trace": msg_trace,
        "corrupt_warnings": corrupt_warnings,
        "overview": saved or {**ov, "auto_generated": True}, "problem": parent,
    }
    return view_data, api_doc


def load_run(lab, run_id):
    traced = pipeline.trace(lab, run_id)
    if "run" not in traced:
        raise Refused(404, f"no run {run_id}")
    run = traced["run"]
    phys_run = (pipeline.inspect_physical(lab, run_id).get("runs") or [{}])[0]
    log_doc, log_err = None, None
    try:
        log_doc = pipeline.run_log(lab, run_id, tail_bytes=16384)
    except Exception as err:
        log_err = str(err)
    art_files, art_previews, art_err = [], [], None
    try:
        art_files = (pipeline.artifact_read(lab, run_id) or {}).get("files") or []
        for item in art_files[:8]:
            p = item["path"]
            suf = Path(p).suffix.lower()
            if suf in _VIDEO_EXTS:
                art_previews.append({"path": p, "is_video": True})
            elif suf == ".svg":
                art_previews.append({"path": p, "is_svg": True})
            elif suf in _IMAGE_EXTS:
                art_previews.append({"path": p, "is_image": True})
            else:
                try:
                    art = pipeline.artifact_read(lab, run_id, path=p, max_bytes=8192)
                    art_previews.append({
                        "path": p, "is_svg": False, "size": art["size"],
                        "is_binary": art["is_binary"], "text": art.get("text"),
                    })
                except Exception as err:
                    art_previews.append({"path": p, "is_svg": False, "error": str(err)})
    except Exception as err:
        art_err = str(err)
    view_data = {
        "run_id": run_id, "run": run, "physical": phys_run,
        "log": log_doc, "log_error": log_err,
        "artifact_files": art_files, "artifact_previews": art_previews, "artifacts_error": art_err,
    }
    return view_data, {"run": run, "physical": phys_run}


def load_pool(lab):
    cfg = pipeline.pool_config(lab)
    live_gpu = _query_live_gpus()
    if not cfg:
        return {"cfg": None, "pool_status": None, "live_gpu": live_gpu}, {"pool": None, "live_gpu": live_gpu}
    ps = pipeline.pool_status(lab)
    return {"cfg": cfg, "pool_status": ps, "live_gpu": live_gpu}, {**ps, "live_gpu": live_gpu}


def load_specs(lab, query=None):
    f_kind = next((v for v in (query or {}).get("kind", ()) if v in FILTER_ALLOWED["kind"]), None)
    envs = [
        {
            "kind": "environment", "pin": r["pin"], "digest": r["digest"], "registered_at": r.get("registered_at"),
            "summary": {k: r.get(k) for k in ("mode", "simulator", "embodiment", "on_violation", "evidence_tier")},
        }
        for r in pipeline.list_envs(lab)
    ]
    shown = [s for s in (pipeline.specs(lab) + envs) if not f_kind or s.get("kind") == f_kind]
    return {"specs": shown, "kind": f_kind, "versions": _module_versions()}, shown


def load_templates(lab, query=None, *, agent_enabled=False):
    query = query or {}
    f_cat = next((v for v in query.get("category", ()) if v in FILTER_ALLOWED["category"]), None)
    inst_only = (query.get("installed") or [""])[0] == "1"
    catalog = pipeline.list_templates(category=f_cat, installed_only=inst_only, home=lab.home)
    rd_scope = robodojo_adapter.verification_scope()
    view_data = {
        "catalog": catalog, "category": f_cat, "installed_only": inst_only,
        "robodojo_scope": rd_scope, "agent_enabled": bool(agent_enabled),
    }
    return view_data, {**catalog, "robodojo_verification_scope": rd_scope}


def load_agent(lab, query=None, *, agent_enabled=False, backend_info=None, csrf_token=""):
    query = query or {}
    corrupt_warnings = []
    backend = backend_info or agent.resolve_backend("none")
    history, auto_sess = agent.load_history(lab.home), safe_auto_session(lab.home, corrupt_warnings)
    ws_probs = (
        [p for p in pipeline.list_problems(lab, errors=corrupt_warnings) if p.get("workspace_dir")]
        if agent_enabled else []
    )
    prefill = ((query.get("prompt") or [""])[0] or "").strip()[:400]
    view_data = {
        "agent_enabled": bool(agent_enabled), "backend_info": backend,
        "history": history, "auto_session": auto_sess, "workspace_problems": ws_probs,
        "corrupt_warnings": corrupt_warnings,
        "prefill": prefill, "chat_file": agent.CHAT_FILE, "chat_path": str(agent.chat_path(lab.home)),
        "csrf_token": csrf_token,
    }
    api_doc = {
        "agent_enabled": bool(agent_enabled), "backend": backend["label"],
        "connected": backend["connected"], "history": history, "auto_session": auto_sess,
        "corrupt_warnings": corrupt_warnings,
    }
    return view_data, api_doc
