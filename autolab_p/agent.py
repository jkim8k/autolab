"""Agent-native Studio bridge: explicit UI actions + 100% frontier LLM tool/CLI delegation (ZERO NL intent if-trees).

INPUT : (PhysLab, raw user message | explicit UI action, BackendSpec mode/cmd)
OUTPUT: AgentReply dict (reply, backend, connected, tool_calls, links, pending_run, code_diff)
DESIGN: Zero natural-language keyword routers; frontier LLM chooses tools directly; honest ai_backend_required when none
MODULE_VERSION 2.0
"""

import json
import time

from . import pipeline
from .agent_backends import (
    AGENT_MODES,
    AutoModeError,
    invoke_openai_tools,
    invoke_text,
    request_hypothesis_patch,
    resolve_backend,
)
from .agent_loop import (
    CHAT_FILE,
    append_history,
    assert_not_cert_target,
    assert_sim_only_workspace,
    champion_params,
    chat_path,
    clear_history,
    compose_detailed_overview,
    filter_non_cert_experiments,
    fmt_num,
    inspect_exp_failures,
    ledger_executor_versions,
    load_auto_session,
    load_history,
    observe_problem,
    register_workspace_base,
    run_candidate,
    sanitize_project_name,
    shutdown_auto_workers,
    stage_candidate,
    start_auto,
    stop_auto,
    writable_lab,
)
from .agent_sandbox import load_workspace_champion, truncate_text

MODULE_VERSION = "2.0"
_MAX_TURNS = 80
_STR, _OBJ, _BOOL, _INT = {"type": "string"}, {"type": "object"}, {"type": "boolean"}, {"type": "integer"}

__all__ = [
    "AGENT_MODES", "AutoModeError", "CHAT_FILE", "MODULE_VERSION", "champion_params", "chat", "chat_path",
    "clear_history", "compose_detailed_overview", "inspect_exp_failures", "load_auto_session",
    "load_history", "load_workspace_champion", "observe_problem", "resolve_backend", "run_candidate",
    "shutdown_auto_workers", "stage_candidate", "start_auto", "stop_auto", "writable_lab",
]

_LLM_TOOL_DEFS = (
    ("problem_list", "List research Problems with grouped experiments and champion metrics.",
     {"type": "object", "properties": {}}),
    ("exp_list", "List recent experiments and verdicts.", {"type": "object", "properties": {}}),
    ("exp_compare", "Compare arms and verdict for an experiment.",
     {"type": "object", "properties": {"exp_id": _STR}, "required": ["exp_id"]}),
    ("exp_review", "Single-source read-only review (autolab.review.v1) for an experiment.",
     {"type": "object", "properties": {"exp_id": _STR, "problem_id": _STR}, "required": ["exp_id"]}),
    ("exp_failures", "Structured dev-only per-case failures & regression diff (eval_report.json or episodes.jsonl).",
     {"type": "object", "properties": {"exp_id": _STR, "baseline_exp_id": _STR, "max_cases": _INT},
      "required": ["exp_id"]}),
    ("phys_inspect", "Inspect safety envelope, episodes, and interventions for an experiment.",
     {"type": "object", "properties": {"target": _STR}, "required": ["target"]}),
    ("pool_status", "Inspect configured compute pool nodes and GPUs.", {"type": "object", "properties": {}}),
    ("template_list", "List the 10 modular starter & benchmark templates.", {"type": "object", "properties": {}}),
    ("template_copy", "Copy an installed template into <home>/projects/<name> with namespaced pins.",
     {"type": "object", "properties": {"template_id": _STR, "name": _STR}, "required": ["template_id"]}),
    ("setup_problem", "One-shot bootstrap: pool init, template install, Problem create, optional dev baseline.",
     {"type": "object", "properties": {"template_id": _STR, "title": _STR, "goal": _STR, "problem_id": _STR,
                                       "run_baseline": _BOOL, "lang": _STR}}),
    ("problem_observe", "Atomic Op 1: inspect Problem sources, params, 3-way pointers, metrics & failures.",
     {"type": "object", "properties": {"problem_id": _STR, "pin": _STR, "include_sources": _BOOL},
      "required": ["problem_id"]}),
    ("candidate_stage", "Atomic Op 2: validate & stage cand-v<N+1>/ files, search-replace patches, or params.",
     {"type": "object", "properties": {"problem_id": _STR, "files": _OBJ, "patches": _OBJ,
                                       "param_updates": _OBJ, "hypothesis": _STR, "parent_pin": _STR,
                                       "baseline_pin": _STR}, "required": ["problem_id"]}),
    ("candidate_run", "Atomic Op 3: register, execute (pass stage_id or cand_yaml/exp_yaml), verify & save overview.",
     {"type": "object", "properties": {"problem_id": _STR, "stage_id": _STR, "cand_yaml": _STR, "exp_yaml": _STR,
                                       "prev_pin": _STR, "new_pin": _STR, "edit_summary": _STR, "code_diff": _STR},
      "required": ["problem_id"]}),
    ("exp_set_overview", "Write a detailed experiment overview.",
     {"type": "object", "properties": {"exp_id": _STR, "summary": _STR}, "required": ["exp_id", "summary"]}),
    ("decision_draft", "Propose a non-binding adopt/reject/hold draft for human review (never mutates baseline).",
     {"type": "object", "properties": {"problem_id": _STR, "action": _STR, "exp_id": _STR, "reason": _STR,
                                       "target_pin": _STR}, "required": ["problem_id", "action", "exp_id", "reason"]}),
    ("chimera_brief", "Read-only 1-call Chimera briefing: slots, combos, winner, ablation & untried set (0-SQLite).",
     {"type": "object", "properties": {"tournament_id": _STR, "problem_id": _STR, "max_untried": _INT}}),
)


def _run_tool(calls, name, args, fn):
    try:
        res = fn()
        calls.append({"tool": name, "args": args, "ok": True})
        return res, None
    except Exception as err:
        reason = getattr(err, "reason", None) or type(err).__name__
        calls.append({"tool": name, "args": args, "ok": False, "error": f"{reason}: {err}"})
        return None, (reason, str(err))


def _dispatch_llm_tool(lab, name, args, lang):
    try:
        if name == "problem_list":
            return pipeline.list_problems(lab), True
        if name == "exp_list":
            return filter_non_cert_experiments(lab, pipeline.experiments(lab)), True
        if name == "exp_compare":
            assert_not_cert_target(lab, args["exp_id"])
            return pipeline.compare(lab, args["exp_id"], record=False), True
        if name == "exp_review":
            assert_not_cert_target(lab, args["exp_id"])
            return pipeline.review(lab, args["exp_id"], problem_id=args.get("problem_id")), True
        if name == "exp_failures":
            assert_not_cert_target(lab, args["exp_id"])
            if args.get("baseline_exp_id"):
                assert_not_cert_target(lab, args["baseline_exp_id"])
            return inspect_exp_failures(
                lab, args["exp_id"], baseline_exp_id=args.get("baseline_exp_id"),
                max_cases=int(args.get("max_cases", 50)),
            ), True
        if name == "phys_inspect":
            assert_not_cert_target(lab, args["target"])
            return pipeline.inspect_physical(lab, args["target"]), True
        if name == "pool_status":
            return (pipeline.pool_status(lab) if pipeline.pool_config(lab) else {"pool": None}), True
        if name == "template_list":
            return pipeline.list_templates(home=lab.home), True
        if name == "template_copy":
            pname = sanitize_project_name(args.get("name") or "", "my-project")
            dest = lab.home / "projects" / pname
            return pipeline.copy_template(args["template_id"], dest, name=pname, force=True, home=lab.home), True
        if name == "setup_problem":
            kw = {"template_id": args["template_id"]} if args.get("template_id") else {}
            return pipeline.setup_problem(
                writable_lab(lab), **kw, title=args.get("title"), goal=args.get("goal"),
                problem_id=args.get("problem_id"), run_baseline=args.get("run_baseline") is True,
                lang=args.get("lang") or lang, actor="studio:openai-tool",
                surface=f"autolab-p studio-agent {MODULE_VERSION}",
            ), True
        if name == "problem_observe":
            return observe_problem(
                lab,
                args["problem_id"],
                pin=args.get("pin"),
                include_sources=args.get("include_sources", True) is not False,
            ).context, True
        if name == "candidate_stage":
            obs = observe_problem(lab, args["problem_id"])
            st = stage_candidate(
                obs.workspace,
                obs.specs,
                files=args.get("files") or {},
                patches=args.get("patches") or {},
                param_updates=args.get("param_updates") or {},
                hypothesis=args.get("hypothesis") or "",
                parent_pin=args.get("parent_pin") or obs.context["next_parent"],
                baseline_pin=args.get("baseline_pin"),
                approved_baseline=obs.problem.get("approved_baseline"),
                existing_versions=ledger_executor_versions(lab, obs.specs),
                excluded_pins=obs.context["rejected_pins"],
            )
            return {
                "stage_id": st.stage_id,
                "stage_manifest": str(st.stage_manifest) if st.stage_manifest else None,
                "cand_yaml": str(st.cand_yaml),
                "exp_yaml": str(st.exp_yaml),
                "approved_baseline": obs.context["approved_baseline"],
                "best_dev_candidate": obs.context["best_dev_candidate"],
                "next_parent": obs.context["next_parent"],
                "prev_pin": st.prev_pin,
                "new_pin": st.new_pin,
                "code_parent": st.code_parent,
                "baseline_pin": st.baseline_pin,
                "candidate_pin": st.candidate_pin,
                "edit_summary": st.edit_summary,
                "code_diff": st.code_diff,
            }, True
        if name == "candidate_run":
            out = run_candidate(
                lab, args, args["problem_id"], lang=lang, actor="studio:openai-tool", author="ai:openai",
            )
            return (out.to_dict() if hasattr(out, "to_dict") else out), True
        if name == "exp_set_overview":
            assert_not_cert_target(lab, args["exp_id"])
            draft = compose_detailed_overview(lab, args["exp_id"], lang)
            if args.get("summary"):
                draft["summary"] = args["summary"]
            return pipeline.set_experiment_overview(lab, args["exp_id"], author="ai:openai", **draft), True
        if name == "decision_draft":
            assert_not_cert_target(lab, args["exp_id"])
            return pipeline.propose_decision_draft(
                writable_lab(lab), args["problem_id"], action=args["action"], exp_id=args["exp_id"],
                reason=args["reason"], target_pin=args.get("target_pin"), actor="studio:openai-tool",
            ), True
        if name == "chimera_brief":
            from autolab_chimera.brief import chimera_brief
            return chimera_brief(
                lab.home, tournament_id=args.get("tournament_id"), problem_id=args.get("problem_id"),
                max_untried=int(args.get("max_untried", 16)),
            ), True
        return {"error": f"unknown tool: {name}"}, False
    except Exception as err:
        return {"error": getattr(err, "reason", type(err).__name__), "message": str(err)}, False


def _ai_required_reply(lang):
    if lang == "ko":
        msg = (
            "[ai_backend_required] 외부 AI 백엔드가 연결되어 있지 않습니다.\n"
            "- 연결 방법: `autolab-p ui --agent --agent-mode codex` (또는 `gemini` · `openai` · `--agent-cmd \"...\"`)\n"
            "- 또는 **Codex CLI (`codex`)** / **Gemini CLI (`gemini`)** 에서 43개 `autolab-p-mcp` 및 12개 "
            "`autolab-chimera-mcp` 도구를 직접 호출하세요 (MITNC-1.0 라이선스에 따라 Claude Code 금지)."
        )
    else:
        msg = (
            "[ai_backend_required] No external AI backend is connected.\n"
            "- Restart Studio with `autolab-p ui --agent --agent-mode codex` "
            "(or `gemini` / `openai` / `--agent-cmd \"...\"`).\n"
            "- Or invoke the 43 `autolab-p-mcp` and 12 `autolab-chimera-mcp` tools directly from "
            "**Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** (Claude Code prohibited under MITNC-1.0)."
        )
    return msg, [{"href": "/", "label": "문제 · 실험" if lang == "ko" else "Problems"}], None, ""


def _action_implement_hypothesis(lab, prompt, lang, calls, backend, args):
    if not backend.connected:
        return _ai_required_reply(lang)
    try:
        obs = observe_problem(lab, args.get("problem_id") or None, goal_or_hypothesis=prompt)
    except AutoModeError as err:
        return f"Workspace error ({err.reason}): {err}", [{"href": "/", "label": "Problems"}], None, ""
    run_now = bool(args.get("run_now"))
    assert_sim_only_workspace(ws=obs.workspace)
    prop, err = _run_tool(
        calls, f"ai:{backend.kind}", {"problem_id": obs.problem_id},
        lambda: request_hypothesis_patch(backend, obs.context, lang=lang),
    )
    if err:
        return f"AI patch synthesis failed ({err[0]}): {err[1]}", [], None, ""
    staged, err_s = _run_tool(
        calls, "candidate_stage", {"problem_id": obs.problem_id},
        lambda: stage_candidate(
            obs.workspace, obs.specs, proposal=prop,
            parent_pin=obs.context["champion_pin"],
            approved_baseline=obs.problem.get("approved_baseline"),
            existing_versions=ledger_executor_versions(lab, obs.specs),
            excluded_pins=obs.context["rejected_pins"],
        ),
    )
    if err_s:
        return f"Patch refused ({err_s[0]}): {err_s[1]}", [], None, ""
    if run_now:
        out, err_r = _run_tool(
            calls, "candidate_run", {"problem_id": obs.problem_id, "pin": staged.new_pin},
            lambda: run_candidate(
                lab, staged, obs.problem_id, lang=lang, actor="studio:i-agent",
                surface=f"autolab-p studio-agent {MODULE_VERSION}", author=f"ai:{backend.kind}",
            ),
        )
        if err_r:
            return f"Run failed ({err_r[0]}): {err_r[1]}", [], None, staged.code_diff
        d_txt = fmt_num(out.delta, sign=True)
        if lang == "ko":
            msg = (
                f"후보 `{out.new_pin}` 적용 및 `{out.prev_pin}` 대비 완료 — **{out.verdict_label}** (차이 {d_txt}).\n"
                f"- 변경: {out.edit_summary}" + (f"\n- 일반화 판정: {out.persuasiveness}" if out.persuasiveness else "")
            )
        else:
            msg = (
                f"Applied `{out.new_pin}` vs `{out.prev_pin}` — **{out.verdict_label}** (delta {d_txt}).\n"
                f"- Changes: {out.edit_summary}"
                + (f"\n- Generalization: {out.persuasiveness}" if out.persuasiveness else "")
            )
        links = [
            {"href": f"/exp/{out.exp_id}", "label": f"실험 상세: {out.exp_id}" if lang == "ko" else f"Open {out.exp_id}"},
            {"href": f"/problem/{obs.problem_id}", "label": obs.problem["title"]},
        ]
        return msg, links, None, out.code_diff
    writer = writable_lab(lab)
    register_workspace_base(writer, obs.workspace)
    pipeline.register(writer, [staged.cand_yaml])
    plan_fn = pipeline.plan_physical if staged.is_physical else pipeline.core_plan
    planned, err_p = _run_tool(
        calls, "phys_plan" if staged.is_physical else "exp_plan", {"exp": str(staged.exp_yaml)},
        lambda: plan_fn(writer, staged.exp_yaml),
    )
    if err_p:
        return f"Plan failed ({err_p[0]}): {err_p[1]}", [], None, staged.code_diff
    dg = planned["plan_digest"]
    pend = {
        "exp_path": str(staged.exp_yaml), "plan_digest": dg,
        "clearance_required": bool(planned.get("clearance_required")),
        "problem_id": obs.problem_id, "is_physical": staged.is_physical, "code_diff": staged.code_diff,
    }
    msg = (
        f"후보 `{staged.new_pin}` 패치 및 계획 완료 (`{dg[:16]}…`). 변경: {staged.edit_summary}."
        if lang == "ko"
        else f"Staged `{staged.new_pin}` (`{dg[:16]}…`). Changes: {staged.edit_summary}."
    )
    return msg, [{"href": f"/problem/{obs.problem_id}", "label": obs.problem["title"]}], pend, staged.code_diff


def _action_author_overview(lab, lang, calls, args):
    exps, _ = _run_tool(calls, "exp_list", {}, lambda: filter_non_cert_experiments(lab, pipeline.experiments(lab)))
    if not exps:
        return ("개요를 작성할 실험이 없습니다." if lang == "ko" else "No experiments yet."), [], None, ""
    tid = args.get("exp_id") or exps[0]["exp_id"]
    assert_not_cert_target(lab, tid)
    draft, err = _run_tool(calls, "exp_trace", {"target": tid}, lambda: compose_detailed_overview(lab, tid, lang))
    if err:
        return f"Overview failed ({err[0]}): {err[1]}", [], None, ""
    saved, err2 = _run_tool(
        calls, "exp_set_overview", {"exp_id": tid},
        lambda: pipeline.set_experiment_overview(lab, tid, author="i-agent", **draft),
    )
    if err2:
        return f"Save failed ({err2[0]}): {err2[1]}", [], None, ""
    msg = f"실험 `{tid}` 개요 저장 완료: {saved['summary']}" if lang == "ko" else f"Saved overview for `{tid}`."
    return msg, [{"href": f"/exp/{tid}#overview", "label": tid}], None, ""


def _action_approve_run(lab, lang, calls, args):
    from pathlib import Path

    ep, dg, pid = args.get("exp_path") or "", args.get("plan_digest") or "", (args.get("problem_id") or "").strip()
    if not ep or not dg:
        return ("계획 정보가 부족합니다." if lang == "ko" else "Missing plan info."), [], None, ""
    if not pid:
        return "Run refused (missing_problem_id): approve_run requires a valid problem_id", [], None, ""
    writer = writable_lab(lab)
    prob = pipeline.get_problem(writer, pid)
    if not prob.get("workspace_dir") or not Path(prob["workspace_dir"]).is_dir():
        return "Run refused (no_problem_workspace): missing problem workspace", [], None, ""
    ws = Path(prob["workspace_dir"]).resolve()
    try:
        Path(ep).resolve().relative_to(ws)
    except ValueError:
        return f"Run refused (sandbox_path_violation): {ep} escapes workspace", [], None, ""
    assert_sim_only_workspace(ws=ws)
    is_phys = str(args.get("is_physical", "1")).lower() not in ("0", "false", "no")
    fn = pipeline.run_physical if is_phys else pipeline.core_run
    surf = f"autolab-p ui {MODULE_VERSION}"
    res, err = _run_tool(
        calls, "phys_run" if is_phys else "exp_run", {"exp": ep},
        lambda: fn(
            writer, ep, dg, "owner", detach=False, actor="studio:i-agent",
            surface=surf, extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
        ),
    )
    if err:
        return f"Run refused ({err[0]}): {err[1]}", [], None, ""
    eid = res["exp_id"]
    if args.get("problem_id"):
        _, attach_err = _run_tool(
            calls, "problem_attach", {"problem_id": args["problem_id"], "exp_id": eid},
            lambda: pipeline.attach_experiment_to_problem(writer, args["problem_id"], eid),
        )
        if attach_err:
            err_msg = (
                f"실험 `{eid}`은 완료됐으나 문제 `{args['problem_id']}` 연결 실패 ({attach_err[0]}): {attach_err[1]}"
                if lang == "ko"
                else f"Run `{eid}` completed, but attach to `{args['problem_id']}` failed "
                f"({attach_err[0]}): {attach_err[1]}"
            )
            return err_msg, [{"href": f"/exp/{eid}", "label": eid}], None, ""
    safe_diff = truncate_text(args.get("code_diff") or "", 16000)
    _run_tool(
        calls, "exp_set_overview", {"exp_id": eid},
        lambda: pipeline.set_experiment_overview(
            writer, eid, code_diff=safe_diff, author="i-agent",
            **compose_detailed_overview(writer, eid, lang),
        ),
    )
    msg = f"실험 `{eid}` 실행 및 개요 저장 완료." if lang == "ko" else f"Completed `{eid}` and saved overview."
    return msg, [{"href": f"/exp/{eid}", "label": eid}], None, ""


def chat(lab, message, *, lang="en", mode="auto", cmd=None, action=None, action_args=None):
    """Explicit UI actions -> atomic ops; natural-language prompts -> 100% frontier LLM (zero NL if-routing)."""
    text = (message or "").strip()[:2000]
    if action == "clear":
        clear_history(lab.home)
        return {"cleared": True, "backend": resolve_backend(mode, cmd).label, "history": []}
    if action == "start_auto":
        args = action_args or {}
        sess = start_auto(
            lab, problem_id=args.get("problem_id") or None, template_id=args.get("template_id") or None,
            goal=args.get("goal") or text, max_rounds=args.get("max_rounds", 3), lang=lang, mode=mode, cmd=cmd,
        )
        return {"auto_session": sess, "backend": sess["backend"]}
    if action == "stop_auto":
        return stop_auto(lab.home)
    if not text and action not in ("approve_run", "author_overview"):
        raise ValueError("empty message")
    backend = resolve_backend(mode, cmd)
    args = action_args or {}
    user_text = text or f"{action}: {args.get('exp_id') or args.get('exp_path') or ''}"
    append_history(lab.home, {"role": "user", "text": user_text, "lang": lang, "ts": time.time()})
    calls = []
    if action == "implement_hypothesis":
        reply, links, pending, code_diff = _action_implement_hypothesis(lab, user_text, lang, calls, backend, args)
    elif action == "author_overview":
        reply, links, pending, code_diff = _action_author_overview(lab, lang, calls, args)
    elif action == "approve_run":
        reply, links, pending, code_diff = _action_approve_run(lab, lang, calls, args)
    elif not backend.connected:
        reply, links, pending, code_diff = _ai_required_reply(lang)
    else:
        probs = [
            {"id": p["problem_id"], "title": p["title"], "exps": p["experiment_count"]}
            for p in pipeline.list_problems(lab)[:8]
        ]
        ctx_s = json.dumps({"home": str(lab.home), "problems": probs}, ensure_ascii=False)
        lang_name = "Korean" if lang == "ko" else "English"
        sys_p = (
            f"You are AutoLab Studio i-agent. Reply clearly in {lang_name}. "
            f"Use AutoLab tools directly to inspect, stage, run, and summarize experiments. Context: {ctx_s}"
        )
        try:
            if backend.kind == "openai":
                reply, t_exec = invoke_openai_tools(
                    backend, sys_p, user_text, _LLM_TOOL_DEFS,
                    lambda n, a: _dispatch_llm_tool(lab, n, a, lang),
                )
                calls.extend(t_exec or [{"tool": "ai:openai", "args": {"lang": lang}, "ok": True}])
            else:
                reply = invoke_text(backend, sys_p, user_text, timeout=120)
                calls.append({"tool": f"ai:{backend.kind}", "args": {"lang": lang}, "ok": True})
        except AutoModeError as err:
            reply = f"AI backend error ({err.reason}): {err}"
            calls.append({"tool": f"ai:{backend.kind}", "args": {"lang": lang}, "ok": False, "error": str(err)})
        links, pending, code_diff = [], None, ""
    entry = {
        "role": "assistant", "text": reply, "lang": lang, "ts": time.time(),
        "backend": backend.label, "tool_calls": calls, "links": links,
        "pending_run": pending, **({"code_diff": code_diff} if code_diff else {}),
    }
    append_history(lab.home, entry)
    return {
        "reply": reply, "backend": backend.label, "connected": backend.connected, "tool_calls": calls,
        "links": links, "pending_run": pending, "code_diff": code_diff,
        "history_count": len(load_history(lab.home, limit=_MAX_TURNS)),
    }
