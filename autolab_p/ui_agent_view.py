"""Pure Studio Agent Chat & Auto Mode view renderers.

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab) | HTML fragments
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 1.0
"""

import json

from .ui_common import (
    STUDIO_VERSION,
    ai_connect_card,
    badge,
    card,
    diff_details,
    e,
    fmt_chat_text,
    link,
    num,
    tr,
    when,
    with_lang,
)

MODULE_VERSION = "1.1"


def ho_chip(ho_v, gap_v, lang):
    if not isinstance(ho_v, (int, float)):
        return ""
    ho_lbl, gap_lbl = tr(lang, "chip_held_out"), tr(lang, "chip_gap")
    gs = f" · {gap_lbl} {gap_v:+.3f}" if isinstance(gap_v, (int, float)) else ""
    return f'<span class="chip">{e(ho_lbl)} <b>{ho_v:.3f}</b>{e(gs)}</span>'


def auto_rounds_html(sess, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    rounds = (sess or {}).get("rounds") or []
    if not rounds:
        return ""
    items = []
    for r in rounds:
        st, eid = r.get("status") or "done", r.get("exp_id")
        exp_l = link("exp", eid, f"<code>{e(eid)}</code>", lang, prop) if eid else ""
        v_b = b(r.get("verdict")) if r.get("verdict") else ""
        d_s = f'<b>{num(r.get("delta"), 4, sign=True)}</b>' if isinstance(r.get("delta"), (int, float)) else ""
        mr = r.get("mean_reward")
        rew_c = ""
        if isinstance(mr, (int, float)):
            rew_c = f'<span class="chip">{e(t("prob_mean_reward", val=f"{mr:.3f}"))}</span>'
        ho_c = ho_chip(r.get("held_out_score"), r.get("generalization_gap"), lang)
        pers_r = f'<div class="pers-note">{e(r["persuasiveness"])}</div>' if r.get("persuasiveness") else ""
        pin_c = ""
        if r.get("new_pin"):
            pin_c = f'<span class="chip">{e(r.get("prev_pin"))} → <b>{e(r.get("new_pin"))}</b></span>'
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
    agent_enabled=False, backend_info=None,
):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    is_running = bool(sess and sess.get("status") == "running")
    connected = bool((backend_info or {}).get("connected"))
    action_url = with_lang("/agent", lang, prop)
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">'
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
    err_html = f'<div class="alert"><b>error</b> {e(sess["error"])}</div>' if (sess and sess.get("error")) else ""
    form_html = ""
    if not agent_enabled:
        form_html = f'<p class="muted">{e(t("prob_ro_hint"))}</p>'
    elif is_running:
        form_html = ""
    elif not connected:
        form_html = f'<div class="alert">{e(t("ai_required_notice"))}</div>'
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
    panel = (
        f'<section class="card auto-panel" id="auto-mode">'
        f'<h2>{e(t("prob_auto_card"))}</h2>{banner}{err_html}{form_html}{sess_meta}</section>'
    )
    return panel, is_running


def render_agent(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    backend = data.get("backend_info") or {"connected": False, "label": "none"}
    history = data.get("history") or []
    auto_sess = data.get("auto_session")
    agent_enabled = bool(data.get("agent_enabled"))
    if not agent_enabled:
        cmd = "autolab-p ui --agent --agent-mode codex" + (" --lang ko" if lang == "ko" else "")
        foot = (
            f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · '
            'JSON: <a href="/api/agent">/api/agent</a> <a href="/api/agent/auto">/api/agent/auto</a></footer>'
        )
        ro_inner = f'<p>{e(t("agent_ro_p1"))}</p><p class="muted">{e(t("agent_ro_p2"))}</p><pre>{e(cmd)}</pre>'
        return t("title_agent"), card(t("agent_ro_title"), ro_inner, cls="hero") + foot, (), "agent"
    action_url, lang_in = with_lang("/agent", lang, prop), f'<input type="hidden" name="lang" value="{e(lang)}">'
    b_pill = (
        f'<span class="b ok">{e(t("mode_ai_connected", label=backend["label"]))}</span>'
        if backend.get("connected") else f'<span class="b warn">{e(t("mode_ai_disconnected"))}</span>'
    )
    bar = (
        f'<div class="chat-bar"><div class="row">{b_pill} '
        f'<span class="chip">{e(t("agent_backend"))} <b>{e(backend["label"])}</b></span></div>'
        f'<form method="post" action="{e(action_url)}">{lang_in}<input type="hidden" name="action" value="clear">'
        f'<button class="btn" type="submit">{e(t("agent_clear"))}</button></form></div>'
    )
    auto_panel, is_running = auto_control_html(
        auto_sess, lang, prop, problem=None,
        workspace_problems=data.get("workspace_problems") or (),
        return_to="agent", agent_enabled=True, backend_info=backend,
    )
    connected = bool(backend.get("connected"))
    qp_html = ""
    if connected and not is_running:
        qp_html = '<div class="quick-prompts">' + "".join(
            f'<form method="post" action="{e(action_url)}">{lang_in}<input type="hidden" name="prompt" '
            f'value="{e(t(f"qp_{i}"))}"><button type="submit">{e(t(f"qp_{i}"))}</button></form>'
            for i in range(1, 6)
        ) + "</div>"
    msgs = []
    for idx, item in enumerate(history):
        role = item.get("role", "assistant")
        anchor = ' id="latest"' if idx == len(history) - 1 else ""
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
        links = item.get("links") or []
        if links:
            extras += '<div class="msg-links">' + "".join(
                f'<a class="btn" href="{e(with_lang(lk["href"], lang, prop))}">{e(lk["label"])}</a>'
                for lk in links if isinstance(lk, dict) and lk.get("href")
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
    if msgs:
        thread = f'<div class="chat-thread">{"".join(msgs)}</div>'
    else:
        thread = card("", f'<p class="muted">{e(t("agent_empty"))}</p>', cls="hero")
    if is_running:
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        composer = f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
    elif not connected:
        composer = ai_connect_card(lang)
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
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · chat log '
        f'<code title="{e(c_path)}">{e(c_file)}</code> · '
        'JSON: <a href="/api/agent">/api/agent</a> · <a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    return t("title_agent"), bar + auto_panel + qp_html + thread + composer + foot, (), "agent"
