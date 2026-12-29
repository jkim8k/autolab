"""Read-only Studio ViewData loader (aggregates pipeline, live GPU telemetry & agent state; zero HTML).

INPUT : (PhysLab, route params, query, lang, agent_enabled, backend_info)
OUTPUT: (ViewData dict, api_doc dict)
ROLE  : Separates all ledger/filesystem/nvidia-smi reads from pure ui_views.* HTML rendering
MODULE_VERSION 1.1
"""

import json
import math
import shutil
import subprocess

from . import agent, pipeline
from .ui_common import FILTER_ALLOWED, PAGE_SIZE, STUDIO_VERSION, Refused

MODULE_VERSION = "1.1"
_MAX_DRILLDOWN_ROWS = 40


def _module_versions():
    return {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": STUDIO_VERSION}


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


def _extract_drilldown(lab, traced):
    failures, total_eval = [], 0
    for r in traced.get("runs") or []:
        rid = r.get("run_id")
        if not rid:
            continue
        slot = str(r.get("slot") or "")
        files = {
            f["path"] for f in (pipeline.artifact_read(lab, rid).get("files") or [])
            if isinstance(f, dict) and f.get("path")
        }
        if "eval_report.json" in files:
            art = pipeline.artifact_read(lab, rid, path="eval_report.json", max_bytes=131072)
            if not art.get("is_binary") and art.get("text"):
                doc = json.loads(art["text"])
                recs = doc.get("records") if isinstance(doc, dict) else None
                if isinstance(recs, list):
                    total_eval += len(recs)
                    for rec in recs:
                        if not isinstance(rec, dict):
                            continue
                        bad = (
                            rec.get("passed") is False
                            or rec.get("correct") is False
                            or rec.get("grounded") is False
                            or (isinstance(rec.get("f1"), (int, float)) and rec["f1"] < 0.8)
                            or bool(rec.get("error"))
                        )
                        if bad and len(failures) < _MAX_DRILLDOWN_ROWS:
                            parts = []
                            if rec.get("error"):
                                parts.append(str(rec["error"]))
                            if "pred" in rec and "gold" in rec:
                                parts.append(f"pred={rec['pred']!r} vs gold={rec['gold']!r}")
                            if isinstance(rec.get("f1"), (int, float)):
                                parts.append(f"f1={rec['f1']:.3f}")
                            if rec.get("grounded") is False:
                                parts.append("ungrounded")
                            if "outcome" in rec and "expected" in rec and rec["outcome"] != rec["expected"]:
                                parts.append(f"outcome={rec['outcome']!r} vs expected={rec['expected']!r}")
                            failures.append({
                                "slot": slot, "run_id": rid,
                                "id": str(rec.get("id") or rec.get("task_id") or "-"),
                                "split": str(rec.get("split") or ""),
                                "detail": "; ".join(parts) or "failed",
                            })
        if "episodes.jsonl" in files:
            art = pipeline.artifact_read(lab, rid, path="episodes.jsonl", max_bytes=131072)
            if not art.get("is_binary") and art.get("text"):
                for idx, raw in enumerate(art["text"].splitlines(), 1):
                    if not raw.strip():
                        continue
                    ep = json.loads(raw)
                    if not isinstance(ep, dict):
                        continue
                    total_eval += 1
                    viols = int(ep.get("safety_violations") or 0)
                    colls = int(ep.get("collision_steps") or 0)
                    failed_ep = (
                        ep.get("reached") is False
                        or ep.get("success") is False
                        or viols > 0
                        or colls > 0
                    )
                    if failed_ep and len(failures) < _MAX_DRILLDOWN_ROWS:
                        ep_id = str(ep.get("capability") or ep.get("episode_id") or f"ep-{idx}")
                        if ep.get("capability"):
                            ep_id = f"{ep['capability']}#{idx}"
                        bits = []
                        if viols > 0:
                            bits.append(f"violations={viols}")
                        if colls > 0:
                            bits.append(f"collisions={colls}")
                        if ep.get("reached") is False or ep.get("success") is False:
                            bits.append("not_reached")
                        if isinstance(ep.get("reward"), (int, float)):
                            bits.append(f"reward={ep['reward']:.3f}")
                        failures.append({
                            "slot": slot, "run_id": rid, "id": ep_id,
                            "split": str(ep.get("split") or ""),
                            "detail": ", ".join(bits) or "episode_failed",
                        })
    return {"total_evaluated": total_eval, "failure_count": len(failures), "failures": failures}


def _sort_and_paginate(items, query, *, score_fn, created_fn, viol_fn):
    query = query or {}
    sort_k = next((v for v in query.get("sort", ()) if v in FILTER_ALLOWED["sort"]), "newest")
    raw_pg = (query.get("page") or ["1"])[0]
    page_num = int(raw_pg) if str(raw_pg).isascii() and str(raw_pg).isdigit() and int(raw_pg) >= 1 else 1
    ordered = list(items)
    if sort_k == "best":
        ordered.sort(
            key=lambda r: (
                score_fn(r) is not None,
                float(score_fn(r)) if score_fn(r) is not None else -1e9,
                created_fn(r),
            ),
            reverse=True,
        )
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


def load_problem(lab, problem_id, query=None, *, agent_enabled=False, backend_info=None):
    prob = pipeline.get_problem(lab, problem_id)
    auto_sess = agent.load_auto_session(lab.home)
    cinfo = agent.champion_params(prob.get("workspace_dir")) if agent_enabled else None
    exps = prob.get("experiments") or []
    paged_exps, pg = _sort_and_paginate(
        exps, query,
        score_fn=lambda r: r.get("score"),
        created_fn=lambda r: (float(r.get("created_at") or 0.0), int(r.get("index") or 0)),
        viol_fn=lambda r: r.get("total_violations", 0),
    )
    view_data = {
        "problem": prob, "paged_experiments": paged_exps, "pagination": pg,
        "auto_session": auto_sess, "champion_params": cinfo,
        "agent_enabled": bool(agent_enabled), "backend_info": backend_info,
    }
    return view_data, {"problem": prob, "auto_session": auto_sess, "pagination": pg}


def load_compare(lab, problem_id, query=None, lang="en"):
    query = query or {}
    prob = pipeline.get_problem(lab, problem_id)
    exps = prob.get("experiments") or []
    if len(exps) < 2:
        return {"problem": prob, "exp_a": None, "exp_b": None}, {"problem_id": problem_id, "exp_a": None, "exp_b": None}
    by_id = {r["exp_id"]: r for r in exps}
    aid = ((query.get("a") or [""])[0] or "").strip() or exps[0]["exp_id"]
    bid = ((query.get("b") or [""])[0] or "").strip() or exps[-1]["exp_id"]
    if aid not in by_id or bid not in by_id:
        raise Refused(404, f"experiment not found in problem {problem_id}")

    def _hydrate(eid):
        row = dict(by_id[eid])
        traced = pipeline.trace(lab, eid)
        saved = pipeline.get_experiment_overview(lab, eid)
        ov = saved or agent.compose_detailed_overview(lab, eid, lang)
        row["secondary_by_arm"] = _extract_secondary_by_arm(traced)
        row["specs"] = traced.get("specs") or {}
        row["saved_overview"] = saved
        row["overview"] = ov
        return row

    exp_a, exp_b = _hydrate(aid), _hydrate(bid)
    view_data = {"problem": prob, "exp_a": exp_a, "exp_b": exp_b}
    api_doc = {"problem_id": problem_id, "exp_a": exp_a, "exp_b": exp_b}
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
    sec_by_arm = _extract_secondary_by_arm(traced)
    drilldown = _extract_drilldown(lab, traced)
    view_data = {
        "exp_id": exp_id, "status": status, "compare": compared, "trace": traced,
        "physical": phys, "rows": rows, "saved_overview": saved, "overview": ov,
        "problem": parent, "bridges": bridges, "env_specs": env_specs,
        "secondary_by_arm": sec_by_arm, "drilldown": drilldown,
        "agent_enabled": bool(agent_enabled),
    }
    api_doc = {
        "status": status, "compare": compared, "trace": traced, "physical": phys,
        "secondary_by_arm": sec_by_arm, "drilldown": drilldown,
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
