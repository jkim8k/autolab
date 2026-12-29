"""Read-only Studio ViewData loader (aggregates pipeline & agent state into plain dicts; zero HTML).

INPUT : (PhysLab, route params, query, lang, agent_enabled, backend_info)
OUTPUT: (ViewData dict, api_doc dict)
ROLE  : Separates all ledger/filesystem reads from pure ui_views.* HTML rendering
MODULE_VERSION 1.0
"""

from . import agent, pipeline
from .ui_common import FILTER_ALLOWED, STUDIO_VERSION, Refused

MODULE_VERSION = "1.0"


def _module_versions():
    return {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": STUDIO_VERSION}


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
    all_probs = pipeline.list_problems(lab)
    shown = pipeline.list_problems(lab, domain=f_dom, query=q_raw)
    view_data = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "all_problems": all_probs, "problems": shown,
        "pool_cfg": pipeline.pool_config(lab),
        "q": q_raw, "domain": f_dom, "agent_enabled": bool(agent_enabled),
    }
    api_doc = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "problems": shown, "module_versions": _module_versions(),
    }
    return view_data, api_doc


def load_problem(lab, problem_id, *, agent_enabled=False, backend_info=None):
    prob = pipeline.get_problem(lab, problem_id)
    auto_sess = agent.load_auto_session(lab.home)
    cinfo = agent.champion_params(prob.get("workspace_dir")) if agent_enabled else None
    view_data = {
        "problem": prob, "auto_session": auto_sess, "champion_params": cinfo,
        "agent_enabled": bool(agent_enabled), "backend_info": backend_info,
    }
    return view_data, {"problem": prob, "auto_session": auto_sess}


def load_experiments(lab, query=None):
    query = query or {}
    q_raw = ((query.get("q") or [""])[0] or "").strip()[:80]
    q_low = q_raw.lower()
    fkeys = ("state", "verdict", "tier", "domain")
    f = {k: next((v for v in query.get(k, ()) if v in FILTER_ALLOWED[k]), None) for k in fkeys}
    has_db = pipeline.has_ledger(lab)
    all_rows = [enrich_exp(lab, r) for r in pipeline.experiments(lab)]
    q_fields = ("exp_id", "hypothesis", "benchmark", "executor", "environments")
    shown = [
        r for r in all_rows
        if all(not f[k] or r.get(k) == f[k] for k in f)
        and (not q_low or q_low in " ".join(str(r.get(k) or "") for k in q_fields).lower())
    ]
    view_data = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "all_rows": all_rows, "experiments": shown,
        "pool_cfg": pipeline.pool_config(lab), "q": q_raw, "filters": f,
    }
    api_doc = {
        "home": str(lab.home), "ledger_initialized": has_db,
        "experiments": shown, "module_versions": _module_versions(),
    }
    return view_data, api_doc


def load_exp(lab, exp_id, lang="en", *, agent_enabled=False):
    status = pipeline.status(lab, exp_id)
    compared = pipeline.compare(lab, exp_id, record=False)
    traced = pipeline.trace(lab, exp_id)
    phys = pipeline.inspect_physical(lab, exp_id)
    by_id = {r["run_id"]: r for r in traced["runs"]}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    saved = pipeline.get_experiment_overview(lab, exp_id)
    ov = saved or agent.compose_detailed_overview(lab, exp_id, lang)
    parent = pipeline.find_problem_for_experiment(lab, exp_id)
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
    view_data = {
        "exp_id": exp_id, "status": status, "compare": compared, "trace": traced,
        "physical": phys, "rows": rows, "saved_overview": saved, "overview": ov,
        "problem": parent, "bridges": bridges, "env_specs": env_specs,
        "agent_enabled": bool(agent_enabled),
    }
    api_doc = {
        "status": status, "compare": compared, "trace": traced, "physical": phys,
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
        for item in art_files[:6]:
            p = item["path"]
            if p.endswith(".svg"):
                art_previews.append({"path": p, "is_svg": True})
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
    if not cfg:
        return {"cfg": None, "pool_status": None}, {"pool": None}
    ps = pipeline.pool_status(lab)
    return {"cfg": cfg, "pool_status": ps}, ps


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
    view_data = {
        "catalog": catalog, "category": f_cat, "installed_only": inst_only,
        "agent_enabled": bool(agent_enabled),
    }
    return view_data, catalog


def load_agent(lab, query=None, *, agent_enabled=False, backend_info=None):
    query = query or {}
    backend = backend_info or agent.resolve_backend("none")
    history, auto_sess = agent.load_history(lab.home), agent.load_auto_session(lab.home)
    ws_probs = [p for p in pipeline.list_problems(lab) if p.get("workspace_dir")] if agent_enabled else []
    prefill = ((query.get("prompt") or [""])[0] or "").strip()[:400]
    view_data = {
        "agent_enabled": bool(agent_enabled), "backend_info": backend,
        "history": history, "auto_session": auto_sess, "workspace_problems": ws_probs,
        "prefill": prefill, "chat_file": agent.CHAT_FILE, "chat_path": str(agent.chat_path(lab.home)),
    }
    api_doc = {
        "agent_enabled": bool(agent_enabled), "backend": backend["label"],
        "connected": backend["connected"], "history": history, "auto_session": auto_sess,
    }
    return view_data, api_doc
