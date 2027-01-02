"""Pure Studio Agent Chat & Auto Mode view renderers.

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab) | HTML fragments
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 2.1 (2.1: Studio v5.0 above-the-fold top composer & reverse-chronological chat/auto timeline)
"""

import json

from .ui_common import (
    DASH,
    STUDIO_VERSION,
    ai_connect_card,
    badge,
    card,
    chips,
    csrf_input,
    diff_details,
    e,
    fmt_chat_text,
    is_finite_num,
    link,
    num,
    tr,
    when,
    with_lang,
)

MODULE_VERSION = "2.1"


def ho_chip(ho_v, gap_v, lang):
    if not is_finite_num(ho_v):
        return ""
    ho_lbl, gap_lbl = tr(lang, "chip_held_out"), tr(lang, "chip_gap")
    gs = f" · {gap_lbl} {gap_v:+.3f}" if is_finite_num(gap_v) else ""
    return f'<span class="chip">{e(ho_lbl)} <b>{ho_v:.3f}</b>{e(gs)}</span>'


def auto_rounds_html(sess, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    rounds = (sess or {}).get("rounds") or []
    if not rounds:
        return ""
    items = []
    for r in reversed(rounds):
        st, eid = r.get("status") or "done", r.get("exp_id")
        exp_l = link("exp", eid, f"<code>{e(eid)}</code>", lang, prop) if eid else ""
        v_b = b(r.get("verdict")) if r.get("verdict") else ""
        d_s = f'<b>{num(r.get("delta"), 4, sign=True)}</b>' if is_finite_num(r.get("delta")) else ""
        mr = r.get("mean_reward")
        rew_c = ""
        if is_finite_num(mr):
            rew_c = f'<span class="chip">{e(t("prob_mean_reward", val=f"{mr:.3f}"))}</span>'
        ho_c = ho_chip(r.get("held_out_score"), r.get("generalization_gap"), lang)
        pers_r = f'<div class="pers-note">{e(r["persuasiveness"])}</div>' if r.get("persuasiveness") else ""
        pin_c = (
            f'<span class="chip">{e(r.get("prev_pin"))} → <b>{e(r.get("new_pin"))}</b></span>'
            if r.get("new_pin") else ""
        )
        patch_r = (
            f'<div class="round-kv"><b>{e(t("auto_patch_lbl"))}:</b> <code>{e(r.get("edit_summary"))}</code></div>'
            if r.get("edit_summary") else ""
        )
        items.append(
            f'<div class="round-card {e(st)}"><div class="row"><b>{e(t("auto_round_lbl", n=r.get("round")))}</b> '
            f'{b(st)} {v_b} {d_s} {ho_c} {rew_c} {pin_c} {exp_l}</div>'
            f'<div class="round-kv"><b>{e(t("auto_analysis_lbl"))}:</b> {e(r.get("analysis") or "")}</div>'
            f'<div class="round-kv"><b>{e(t("auto_hyp_lbl"))}:</b> {e(r.get("hypothesis") or "")}</div>'
            + patch_r + pers_r + diff_details(r.get("code_diff"), lang) + "</div>"
        )
    return f'<h3>{e(t("auto_timeline_title", n=len(rounds)))}</h3><div class="round-list">{"".join(items)}</div>'


def auto_control_html(
    sess, lang, prop, *, problem=None, workspace_problems=(), return_to="agent",
    agent_enabled=False, backend_info=None, collapse_when_idle=False, csrf_token="",
):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    is_running = bool(sess and sess.get("status") == "running")
    connected = bool((backend_info or {}).get("connected"))
    action_url = with_lang("/agent", lang, prop)
    lang_in = csrf_input(csrf_token) + f'<input type="hidden" name="lang" value="{e(lang)}">'
    banner = ""
    if is_running:
        b_msg = t("auto_running_banner", cur=sess.get("current_round", 0), max=sess.get("max_rounds", 0))
        pid_in = f'<input type="hidden" name="problem_id" value="{e(problem["problem_id"])}">' if problem else ""
        banner = (
            f'<div class="auto-banner"><span>{e(b_msg)}</span>'
            f'<form class="inline-form" method="post" action="{e(action_url)}">{lang_in}'
            f'<input type="hidden" name="action" value="stop_auto">'
            f'<input type="hidden" name="return_to" value="{e(return_to)}">{pid_in}'
            f'<button class="btn bad" type="submit">{e(t("prob_auto_stop"))}</button></form></div>'
        )
    err_html = (
        f'<div class="alert"><b>{e(t("lbl_error"))}</b> {e(sess["error"])}</div>'
        if (sess and sess.get("error")) else ""
    )
    form_html = ""
    if not agent_enabled:
        form_html = f'<p class="muted">{e(t("prob_ro_hint"))}</p>'
    elif is_running:
        form_html = ""
    elif not connected:
        form_html = f'<p class="muted">{e(t("ai_required_notice"))}</p>'
    else:
        round_opts = "".join(f'<option value="{n}"{" selected" if n == 2 else ""}>{n}</option>' for n in range(1, 6))
        if problem:
            target_in = f'<input type="hidden" name="problem_id" value="{e(problem["problem_id"])}">'
            def_goal = problem.get("goal") or problem.get("title") or ""
            can_start = bool(problem.get("workspace_dir"))
        else:
            opts = [
                f'<option value="p:{e(p["problem_id"])}">[{e(t("auto_target_prefix"))}] {e(p["title"])}</option>'
                for p in workspace_problems
            ]
            target_in = (
                f'<label class="field">{e(t("auto_select_target"))}'
                f'<select name="auto_target">{"".join(opts)}</select></label>'
            )
            def_goal, can_start = "", bool(opts)
        if can_start:
            form_html = (
                f'<form method="post" action="{e(action_url)}">{lang_in}'
                f'<input type="hidden" name="action" value="start_auto">'
                f'<input type="hidden" name="return_to" value="{e(return_to)}">'
                f'<div class="form-grid">{"" if problem else target_in}'
                f'<label class="field">{e(t("prob_goal_lbl"))}<input type="text" name="goal" '
                f'value="{e(def_goal)}" placeholder="{e(t("prob_auto_goal_ph"))}"></label>'
                f'<label class="field">{e(t("prob_auto_rounds"))}'
                f'<select name="max_rounds">{round_opts}</select></label>'
                f'</div>{target_in if problem else ""}'
                f'<div class="row"><button class="btn primary" type="submit">{e(t("prob_auto_start"))}</button>'
                f'<span class="sub">{e(t("prob_auto_safety_note"))}</span></div></form>'
            )
        else:
            form_html = f'<p class="muted">{e(t("prob_auto_no_ws"))}</p>'
    show_sess = sess and (problem is None or sess.get("problem_id") == problem["problem_id"])
    sess_meta = ""
    if show_sess:
        p_lbl = e(sess.get("problem_title") or sess.get("problem_id"))
        p_lnk = link("problem", sess.get("problem_id"), p_lbl, lang, prop)
        c_pin = (
            f'<span class="chip">{e(t("chip_champion"))} <b>{e(sess["champion_pin"])}</b></span>'
            if sess.get("champion_pin") else ""
        )
        cur_r, max_r = e(sess.get("current_round")), e(sess.get("max_rounds"))
        sess_meta = (
            f'<div class="row">{b(sess.get("status"))} '
            f'<span class="chip">{e(t("chip_round"))} <b>{cur_r}/{max_r}</b></span> '
            f'{c_pin} {p_lnk}</div>' + auto_rounds_html(sess, lang, prop)
        )
    if collapse_when_idle and not is_running and not sess_meta and not err_html:
        panel = (
            f'<details id="auto-mode"><summary>{e(t("agent_auto_fold"))}</summary>'
            f"{form_html}</details>"
        )
        return panel, is_running
    panel = (
        f'<section class="card auto-panel" id="auto-mode">'
        f'<h2>{e(t("prob_auto_card"))}</h2>{banner}{err_html}{form_html}{sess_meta}</section>'
    )
    return panel, is_running


def _chat_thread_html(history, action_url, lang_in, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    msgs = []
    ordered = list(reversed(history))
    for idx, item in enumerate(ordered):
        role = item.get("role", "assistant")
        anchor = ' id="latest"' if idx == 0 else ""
        r_lbl = t("agent_role_user") if role == "user" else t("agent_role_assistant")
        b_tag = f' <span class="b info">{e(item["backend"])}</span>' if item.get("backend") else ""
        extras = diff_details(item.get("code_diff"), lang)
        tcalls = item.get("tool_calls") or []
        if tcalls:
            rows_tc = "".join(
                f'<div><span class="b {"ok" if c.get("ok") else "bad"}">{e(c.get("tool"))}</span> '
                f'<code>{e(json.dumps(c.get("args") or {}, ensure_ascii=False))}</code></div>'
                for c in tcalls
            )
            extras += f'<details><summary>{e(t("agent_tools", n=len(tcalls)))}</summary>{rows_tc}</details>'
        safe_links = [
            (u, lk.get("label") or u)
            for lk in (item.get("links") or [])
            if isinstance(lk, dict)
            for u in (str(lk.get("href") or ""),)
            if u.startswith("/") and not u.startswith("//") and "\r" not in u and "\n" not in u
        ]
        if safe_links:
            extras += '<div class="msg-links">' + "".join(
                f'<a class="btn" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
                for u, lbl in safe_links
            ) + "</div>"
        pend = item.get("pending_run")
        if isinstance(pend, dict) and pend.get("plan_digest"):
            if pend.get("clearance_required"):
                extras += f'<div class="alert">{e(t("agent_clearance_warn"))}</div>'
            else:
                is_p_s = "1" if pend.get("is_physical", True) else "0"
                extras += (
                    f'<form class="msg-links" method="post" action="{e(action_url)}">{lang_in}'
                    f'<input type="hidden" name="action" value="approve_run">'
                    f'<input type="hidden" name="exp_path" value="{e(pend.get("exp_path"))}">'
                    f'<input type="hidden" name="plan_digest" value="{e(pend.get("plan_digest"))}">'
                    f'<input type="hidden" name="problem_id" value="{e(pend.get("problem_id") or "")}">'
                    f'<input type="hidden" name="is_physical" value="{is_p_s}">'
                    f'<input type="hidden" name="code_diff" value="{e((pend.get("code_diff") or "")[:12000])}">'
                    f'<button class="btn ok" type="submit">{e(t("agent_approve_run"))}</button></form>'
                )
        msgs.append(
            f'<article class="msg {e(role)}"{anchor}><div class="msg-meta"><b>{e(r_lbl)}</b>{b_tag}'
            f'<span>{when(item.get("ts"))}</span></div><div class="msg-body">{fmt_chat_text(item.get("text"))}</div>'
            f'{extras}</article>'
        )
    return f'<div class="chat-thread">{"".join(msgs)}</div>' if msgs else ""


def render_agent(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    backend = data.get("backend_info") or {"connected": False, "label": "none"}
    history = data.get("history") or []
    auto_sess = data.get("auto_session")
    agent_enabled = bool(data.get("agent_enabled"))
    if not agent_enabled:
        foot = (
            f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
            'JSON: <a href="/api/agent">/api/agent</a> · <a href="/api/agent/auto">/api/agent/auto</a></footer>'
        )
        return (
            t("title_agent"),
            card(t("agent_ro_title"), ai_connect_card(lang, read_only=True), cls="hero") + foot,
            (),
            "agent",
        )
    csrf_tok = data.get("csrf_token") or ""
    action_url = with_lang("/agent", lang, prop)
    lang_in = csrf_input(csrf_tok) + f'<input type="hidden" name="lang" value="{e(lang)}">'
    connected = bool(backend.get("connected"))
    b_pill = (
        f'<span class="b ok">{e(t("mode_ai_connected", label=backend["label"]))}</span>'
        if connected else f'<span class="b warn">{e(t("mode_ai_disconnected"))}</span>'
    )
    clear_f = (
        f'<form method="post" action="{e(action_url)}">{lang_in}<input type="hidden" name="action" value="clear">'
        f'<button class="btn" type="submit">{e(t("agent_clear"))}</button></form>'
    ) if history else ""
    bar = f'<div class="chat-bar"><div class="row">{b_pill}</div>{clear_f}</div>'
    is_running_raw = isinstance(auto_sess, dict) and auto_sess.get("status") == "running"
    if not connected:
        c_file, c_path = data.get("chat_file", "studio_chat.jsonl"), data.get("chat_path", "studio_chat.jsonl")
        foot = (
            f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · {e(t("footer_chat_log"))} '
            f'<code title="{e(c_path)}">{e(c_file)}</code> · '
            'JSON: <a href="/api/agent">/api/agent</a> · <a href="/api/agent/auto">/api/agent/auto</a></footer>'
        )
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        lock_h = (
            f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
            if is_running_raw else ""
        )
        hist_thread = _chat_thread_html(history, action_url, lang_in, lang, prop)
        rounds_h = auto_rounds_html(auto_sess, lang, prop) if auto_sess else ""
        hist_card = card(t("prob_auto_card"), rounds_h) if rounds_h else ""
        return t("title_agent"), bar + lock_h + ai_connect_card(lang) + hist_thread + hist_card + foot, (), "agent"

    auto_panel, is_running = auto_control_html(
        auto_sess, lang, prop, problem=None,
        workspace_problems=data.get("workspace_problems") or (),
        return_to="agent", agent_enabled=True, backend_info=backend, collapse_when_idle=True,
        csrf_token=csrf_tok,
    )
    qp_html = ""
    if not is_running:
        qp_html = '<div class="quick-prompts">' + "".join(
            f'<form method="post" action="{e(action_url)}">{lang_in}<input type="hidden" name="prompt" '
            f'value="{e(t(f"qp_{i}"))}"><button type="submit">{e(t(f"qp_{i}"))}</button></form>'
            for i in range(1, 6)
        ) + "</div>"
    thread = (
        _chat_thread_html(history, action_url, lang_in, lang, prop)
        or card("", f'<p class="muted">{e(t("agent_empty"))}</p>', cls="hero")
    )
    if is_running:
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        composer = f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
    else:
        prefill = str(data.get("prefill") or "")[:400]
        composer = (
            f'<form class="chat-form" method="post" action="{e(action_url)}">{lang_in}'
            f'<input type="text" name="prompt" value="{e(prefill)}" placeholder="{e(t("agent_ph"))}" required>'
            f'<label class="chk-inline"><input type="checkbox" name="run_now" value="1"> '
            f'{e(t("prob_hyp_run_now"))}</label>'
            f'<button class="btn primary" type="submit">{e(t("agent_send"))}</button></form>'
        )
    c_file, c_path = data.get("chat_file", "studio_chat.jsonl"), data.get("chat_path", "studio_chat.jsonl")
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · {e(t("footer_chat_log"))} '
        f'<code title="{e(c_path)}">{e(c_file)}</code> · '
        'JSON: <a href="/api/agent">/api/agent</a> · <a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    top_work = f'<div class="agent-top-work">{composer}{qp_html}{auto_panel}</div>'
    return t("title_agent"), bar + top_work + thread + foot, (), "agent"


def render_problem_agent_tab(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    prob = data["problem"]
    problem_id = prob["problem_id"]
    auto_sess = data.get("auto_session")
    agent_enabled = bool(data.get("agent_enabled"))
    backend_info = data.get("backend_info")
    connected = bool((backend_info or {}).get("connected"))
    cinfo = data.get("champion_params")
    param_box = ""
    if cinfo:
        p_chips = chips((k, e(v)) for k, v in sorted((cinfo.get("params") or {}).items()))
        p_title = e(t("prob_param_title", pin=cinfo["pin"]))
        param_box = f'<div class="param-box"><h3>{p_title}</h3><div class="row">{p_chips or DASH}</div></div>'

    if not agent_enabled or not connected:
        is_running_raw = isinstance(auto_sess, dict) and auto_sess.get("status") == "running"
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        lock_h = (
            f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
            if is_running_raw else ""
        )
        guide_card = card(
            t("subtab_agent"),
            f'<p class="guide-line">{e(t("agent_tab_guide"))}</p>'
            + lock_h + ai_connect_card(lang, read_only=not agent_enabled) + param_box,
        )
        show_past = auto_sess and auto_sess.get("problem_id") == problem_id and (auto_sess.get("rounds") or [])
        past_h = card(t("prob_auto_card"), auto_rounds_html(auto_sess, lang, prop)) if show_past else ""
        return guide_card + past_h

    csrf_tok = data.get("csrf_token") or ""
    auto_card, is_running = auto_control_html(
        auto_sess, lang, prop, problem=prob, return_to="problem",
        agent_enabled=True, backend_info=backend_info, csrf_token=csrf_tok,
    )
    action_url = with_lang("/agent", lang, prop)
    lang_in = csrf_input(csrf_tok) + f'<input type="hidden" name="lang" value="{e(lang)}">'
    if is_running:
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        hyp_inner = f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
    else:
        hyp_inner = (
            f'<form method="post" action="{e(action_url)}">{lang_in}'
            f'<input type="hidden" name="action" value="implement_hypothesis">'
            f'<input type="hidden" name="problem_id" value="{e(problem_id)}">'
            '<input type="hidden" name="return_to" value="problem">'
            f'<label class="field">{e(t("card_hyp"))}'
            f'<textarea name="prompt" placeholder="{e(t("prob_hyp_ph"))}" required></textarea></label>'
            f'<div class="row"><label class="chk-inline"><input type="checkbox" name="run_now" value="1"> '
            f'{e(t("prob_hyp_run_now"))}</label>'
            f'<button class="btn primary" type="submit">{e(t("prob_hyp_submit"))}</button></div></form>{param_box}'
        )
    return (
        f'<p class="guide-line">{e(t("agent_tab_guide"))}</p>'
        f'<div class="grid-2" id="workspace-agent">{card(t("prob_hyp_card"), hyp_inner)}{auto_card}</div>'
    )
