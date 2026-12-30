"""Pure Studio page view renderers (Problems, Problem Workspace, Experiments, Pool, Specs, Templates).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 1.0
"""

import json
from pathlib import Path

from .ui_agent_view import auto_control_html, ho_chip, render_agent
from .ui_charts import problem_trend_chart
from .ui_common import (
    DASH,
    FILTER_ALLOWED,
    I18N,
    STUDIO_VERSION,
    ai_connect_card,
    axes_dots,
    badge,
    card,
    chips,
    cli_design_guide_card,
    delta_bar,
    e,
    folded,
    kpi,
    link,
    live_gpu_cell,
    num,
    pager_html,
    select_html,
    short,
    table,
    tr,
    vram_bar,
    when,
    with_lang,
)
from .ui_compare import render_compare
from .ui_detail import render_exp, render_run
from .ui_v08 import (
    render_home_resume_panel, render_problem_roles_and_decisions, render_robodojo_scope_card,
)

MODULE_VERSION = "1.3"
__all__ = [
    "MODULE_VERSION", "render_agent", "render_compare", "render_exp", "render_experiments",
    "render_pool", "render_problem", "render_problems", "render_run",
    "render_specs", "render_templates",
]


def _empty_onboard(home_str, kpis, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    cta = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
        for lbl, u, on in (
            (t("cta_agent"), "/agent", True), (t("cta_templates"), "/templates", False),
            (t("cta_pool"), "/pool", False), (t("cta_specs"), "/specs", False),
        )
    ) + "</div>"
    qs = "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\nautolab-p ui --agent --agent-mode codex"
    onboard = card(
        t("empty_home_title"),
        f'<p>{e(t("empty_home_p1"))}</p><p class="muted">{e(t("empty_home_p2"))}</p>{cta}<pre>{e(qs)}</pre>',
        cls="hero",
    )
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · {e(t("footer_home"))} '
        f'<code>{e(home_str)}</code> · JSON: <a href="/api/problems">/api/problems</a> · '
        '<a href="/api/experiments">/api/experiments</a></footer>'
    )
    return kpis + onboard + foot


def render_problems(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    all_probs, shown = data["all_problems"], data["problems"]
    has_db, home_str = data["ledger_initialized"], data["home"]
    q_raw, f_dom = data.get("q", ""), data.get("domain")
    agent_enabled = bool(data.get("agent_enabled"))
    pool_cfg = data.get("pool_cfg")
    all_exps = [ex for p in all_probs for ex in (p.get("experiments") or [])]
    nodes = (pool_cfg or {}).get("nodes") or []
    gpu_cnt = sum(len(n.get("allow_gpus") or []) for n in nodes)
    phys_p = sum(1 for p in all_probs if p.get("domain") == "physical")
    sup_e = sum(1 for r in all_exps if r.get("verdict") in ("supported", "measured"))
    int_e = sum(1 for r in all_exps if r.get("intervention_triggered"))
    viol_e = sum(r.get("total_violations", 0) for r in all_exps)
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    pool_name = (pool_cfg or {}).get("name") or t("unconfigured")
    pool_sub = t("sub_pool_inspect", name=e(pool_name), gpu=e(gpu_cnt), href=e(with_lang("/pool", lang, prop)))
    split_sub = e(t("sub_phys_split", phys=phys_p, non_phys=len(all_probs) - phys_p))
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_problems"), e(len(all_probs)), split_sub)
        + kpi(t("kpi_experiments"), e(len(all_exps)), e(t("sub_sup_of", sup=sup_e)))
        + kpi(t("kpi_interlocks"), e(int_e), e(t("sub_violations", n=viol_e)))
        + kpi(t("kpi_pool"), e(pool_lbl), pool_sub)
        + "</div>"
    )
    if not has_db and not all_probs:
        return t("title_home"), _empty_onboard(home_str, kpis, lang, prop), (), "experiments"
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    search = (
        f'<form class="searchbar" method="get" action="/">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_prob_ph"))}">'
        + select_html("domain", FILTER_ALLOWED["domain"], f_dom, t("opt_domains"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/", lang, prop))}">{e(t("btn_reset"))}</a>'
        + f'<a class="btn" href="{e(with_lang("/experiments", lang, prop))}">{e(t("btn_flat_table"))}</a></form>'
    )
    cards = []
    for p in shown:
        pid, is_phys = p["problem_id"], p.get("domain") == "physical"
        dom_b = badge(t("domain_physical" if is_phys else "domain_non_physical"), key=p.get("domain"))
        src_cls = "info" if p.get("auto_synthesized") else "ok"
        src_lbl = t("prob_cli_grouped" if p.get("auto_synthesized") else "prob_ws_linked")
        src_b = f'<span class="b {src_cls}">{e(src_lbl)}</span>'
        pins = []
        if p.get("benchmark_pin"):
            pins.append((t("prob_bm_fixed"), f'<code>{e(p["benchmark_pin"])}</code>'))
        if p.get("environment_pin"):
            pins.append((t("prob_env_pin"), f'<code>{e(p["environment_pin"])}</code>'))
        champ, latest = p.get("champion"), p.get("latest")
        if champ:
            cs = num(champ["score"], 3, sign=bool(champ.get("score_is_delta")))
            champ_v = f'#{champ["index"]} · {cs} <span class="b ok">{e(t("prob_champ_badge"))}</span>'
        else:
            champ_v = DASH
        if latest:
            ls = num(latest["score"], 3, sign=bool(latest.get("score_is_delta")))
            lat_v = f'#{latest["index"]} · {b(latest.get("verdict"))} {ls}'
        else:
            lat_v = DASH
        mini = (
            '<div class="prob-kpis">'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_exps"))}</div>'
            f'<div class="val-sm">{e(p["experiment_count"])}</div></div>'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_champ"))}</div>'
            f'<div class="val-sm">{champ_v}</div></div>'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_latest"))}</div>'
            f'<div class="val-sm">{lat_v}</div></div></div>'
        )
        exps, rows_h = p.get("experiments") or [], []
        if len(exps) > 5:
            more_l = link("problem", pid, e(t("prob_more_exps", n=len(exps) - 5)), lang, prop)
            rows_h.append(f'<div class="sub">{more_l}</div>')
        for ex in exps[-5:]:
            s_val = num(ex["score"], 3, sign=bool(ex.get("score_is_delta"))) if ex.get("score") is not None else DASH
            saf_b = b("applied" if ex.get("intervention_triggered") else "not_triggered") if is_phys else ""
            star_b = f'<span class="b ok">{e(t("prob_champ_badge"))}</span>' if ex.get("is_champion") else ""
            disp, eid = ex.get("display_title") or ex["exp_id"], ex["exp_id"]
            ec = " champ" if ex.get("is_champion") else ""
            exp_lnk = link("exp", eid, e(disp), lang, prop)
            rows_h.append(
                f'<div class="exp-node{ec}"><span class="exp-idx">#{ex["index"]}</span>'
                f'<span class="exp-node-title" title="{e(eid)}">{exp_lnk}</span>'
                f'<code class="exp-hash" title="{e(eid)}">{e(eid[-8:])}</code>'
                f'{b(ex.get("verdict"))} <b>{s_val}</b> {saf_b} {star_b}</div>'
            )
        if rows_h:
            tree_h = f'<div class="exp-tree">{"".join(rows_h)}</div>'
        else:
            tree_h = f'<p class="muted">{e(t("prob_no_exps"))}</p>'
        open_href = with_lang(f"/problem/{pid}", lang, prop)
        ws_btn = f'<a class="btn" href="{e(open_href)}#auto-mode">{e(t("prob_auto_btn"))}</a>' if agent_enabled else ""
        p_cls = " phys-prob" if is_phys else ""
        open_btn = f'<a class="btn primary" href="{e(open_href)}">{e(t("btn_open_problem"))} →</a>'
        cards.append(
            f'<section class="card prob-card{p_cls}"><div class="row">{dom_b} {src_b} {chips(pins)}</div>'
            f'<div class="prob-title">{link("problem", pid, e(p["title"]), lang, prop)}</div>'
            f'<p class="prob-goal">{e(p.get("goal") or "")}</p>{mini}{tree_h}'
            f'<div class="prob-foot">{ws_btn}{open_btn}</div></section>'
        )
    if cards:
        grid = f'<div class="prob-grid">{"".join(cards)}</div>'
    else:
        grid = card("", f'<p class="muted">{e(t("empty_problems"))}</p>')
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · {e(t("footer_home"))} <code>{e(home_str)}</code> · '
        'JSON: <a href="/api/problems">/api/problems</a> · <a href="/api/experiments">/api/experiments</a> · '
        '<a href="/api/pool">/api/pool</a> · <a href="/api/specs">/api/specs</a> · '
        '<a href="/api/templates">/api/templates</a></footer>'
    )
    resume_h = render_home_resume_panel(
        data.get("resume_cards") or [], data.get("attention_failures") or [], lang=lang, prop=prop,
    )
    body = resume_h + kpis + search + cli_design_guide_card(lang, compact=True) + grid + foot
    return t("title_home"), body, (), "experiments"


def render_problem(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    prob = data["problem"]
    problem_id, is_phys = prob["problem_id"], prob.get("domain") == "physical"
    auto_sess = data.get("auto_session")
    agent_enabled = bool(data.get("agent_enabled"))
    backend_info = data.get("backend_info")
    dom_b = badge(t("domain_physical" if is_phys else "domain_non_physical"), key=prob.get("domain"))
    pins = []
    if prob.get("benchmark_pin"):
        pins.append((t("prob_bm_fixed"), f'<code>{e(prob["benchmark_pin"])}</code>'))
    if prob.get("environment_pin"):
        pins.append((t("prob_env_pin"), f'<code>{e(prob["environment_pin"])}</code>'))
    if prob.get("workspace_dir"):
        ws_p = Path(prob["workspace_dir"])
        ws_lbl = f"{ws_p.parent.name}/{ws_p.name}"
        pins.append((t("prob_ws_linked"), f'<code title="{e(str(ws_p))}">{e(ws_lbl)}</code>'))
    champ = prob.get("champion")
    if champ:
        saf_b = b("not_triggered" if champ.get("safe") else "applied") if is_phys else ""
        cmr = champ.get("mean_reward")
        rew_b = ""
        if isinstance(cmr, (int, float)):
            rew_b = f'<span class="chip">{e(t("prob_mean_reward", val=f"{cmr:.3f}"))}</span>'
        ho_b = ho_chip(champ.get("held_out_score"), champ.get("generalization_gap"), lang)
        ex_b = ""
        if champ.get("executor"):
            ex_b = f'<span class="chip">{e(t("b_executor"))} <b>{e(champ["executor"])}</b></span>'
        cs = num(champ["score"], 4, sign=bool(champ.get("score_is_delta")))
        ceid = champ["exp_id"]
        c_lnk = link("exp", ceid, f"<code>{e(ceid)}</code>", lang, prop)
        champ_html = (
            f'<div class="champ-box"><h3>{e(t("prob_champ_title"))}</h3><div class="row">'
            f'<span class="b ok">{e(t("prob_champ_badge"))}</span> <b>#{champ["index"]}</b> {c_lnk} '
            f'<b>{cs}</b> {ho_b} {rew_b} {b(champ.get("verdict"))} {saf_b} {ex_b}</div></div>'
        )
    else:
        champ_html = f'<p class="muted">{e(t("prob_champ_empty"))}</p>'
    desc_p = f'<p class="muted">{e(prob["description"])}</p>' if prob.get("description") else ""
    hero_inner = (
        f'<div class="row">{dom_b} {chips(pins)}</div>'
        f'<p class="ov-summary">{e(prob.get("goal") or "")}</p>{desc_p}{champ_html}'
    )
    hero = card("", hero_inner, cls="hero")
    trend_card = card(t("prob_trend_title", metric=prob.get("metric") or "score"), problem_trend_chart(prob, lang))
    auto_card, is_running = auto_control_html(
        auto_sess, lang, prop, problem=prob, return_to="problem",
        agent_enabled=agent_enabled, backend_info=backend_info,
    )
    action_url, lang_in = with_lang("/agent", lang, prop), f'<input type="hidden" name="lang" value="{e(lang)}">'
    connected = bool((backend_info or {}).get("connected"))
    cinfo = data.get("champion_params")
    param_box = ""
    if cinfo:
        p_chips = chips((k, e(v)) for k, v in sorted((cinfo.get("params") or {}).items()))
        p_title = e(t("prob_param_title", pin=cinfo["pin"]))
        param_box = f'<div class="param-box"><h3>{p_title}</h3><div class="row">{p_chips or DASH}</div></div>'
    if not agent_enabled:
        hyp_inner = f'<p class="muted">{e(t("prob_ro_hint"))}</p>'
    elif is_running:
        cur_r, max_r = (auto_sess or {}).get("current_round", 0), (auto_sess or {}).get("max_rounds", 0)
        hyp_inner = f'<div class="alert">{e(t("auto_running_form_locked", cur=cur_r, max=max_r))}</div>'
    elif not connected:
        hyp_inner = ai_connect_card(lang) + param_box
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
    ws_grid = f'<div class="grid-2" id="workspace-agent">{card(t("prob_hyp_card"), hyp_inner)}{auto_card}</div>'

    def exp_cell(r):
        ov_s = (r.get("overview_summary") or r.get("hypothesis") or "").strip().replace("**", "").replace("`", "")
        lead = (ov_s[:150].rsplit(" ", 1)[0] + "…") if len(ov_s) > 150 else ov_s
        star = f' <span class="b ok">{e(t("prob_champ_badge"))}</span>' if r.get("is_champion") else ""
        rmr = r.get("mean_reward")
        rew = ""
        if isinstance(rmr, (int, float)):
            rew = f' <span class="chip">{e(t("prob_mean_reward", val=f"{rmr:.3f}"))}</span>'
        ho_v = r.get("held_out_score")
        ho_c = (" " + ho_chip(ho_v, r.get("generalization_gap"), lang)) if isinstance(ho_v, (int, float)) else ""
        sub = f'<div class="sub">{e(lead)}</div>' if lead else ""
        el = link("exp", r["exp_id"], lang=lang, prop=prop)
        return f'<span class="exp-idx">#{r["index"]}</span> {el}{star}{ho_c}{rew}{sub}'

    def score_cell(r):
        if r.get("delta_mean") is not None:
            return delta_bar(r["delta_mean"], signed=True)
        return delta_bar(r["single_mean"], signed=False) if r.get("single_mean") is not None else DASH

    def int_cell(r):
        return b("applied" if r.get("intervention_triggered") else "not_triggered") if is_phys else DASH

    cols = [
        (t("col_experiment"), exp_cell, "wrap"),
        (t("col_delta_score"), score_cell, "num"),
        (t("col_verdict"), lambda r: b(r.get("verdict"))),
        (t("col_intervention"), int_cell),
        (t("col_tier"), lambda r: b(r.get("tier"))),
        (t("col_runs"), lambda r: e(r.get("runs")), "num"),
        (t("col_created"), lambda r: when(r.get("created_at"))),
    ]
    all_exps = prob.get("experiments") or []
    paged_exps = (
        data.get("paged_experiments") if data.get("paged_experiments") is not None else list(reversed(all_exps))
    )
    pg = data.get("pagination") or {"sort": "newest", "page": 1, "total_pages": 1, "total_count": len(all_exps)}
    p_lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    cmp_bar = ""
    if len(all_exps) >= 2:
        def _eopts(sel_id):
            return "".join(
                f'<option value="{e(r["exp_id"])}"{" selected" if r["exp_id"] == sel_id else ""}>'
                f'#{e(r["index"])} · {e(r["exp_id"][-8:])}</option>'
                for r in reversed(all_exps)
            )
        opt_a, opt_b = _eopts(all_exps[0]["exp_id"]), _eopts(all_exps[-1]["exp_id"])
        cmp_bar = (
            f'<form class="cmp-bar" method="get" action="/problem/{e(problem_id)}/compare">{p_lang_in}'
            f'<span class="cmp-sel">{e(t("cmp_select_a"))}<select name="a">{opt_a}</select></span>'
            f'<span class="cmp-sel">{e(t("cmp_select_b"))}<select name="b">{opt_b}</select></span>'
            f'<button class="btn" type="submit">{e(t("btn_compare"))}</button></form>'
        )
    sort_bar = (
        f'<form class="cmp-bar" method="get" action="/problem/{e(problem_id)}">{p_lang_in}'
        + select_html("sort", FILTER_ALLOWED["sort"], pg.get("sort"), t("opt_sort"), lang)
        + f'<button class="btn" type="submit">{e(t("btn_filter"))}</button></form>'
    ) if all_exps else ""
    pager = pager_html(
        f"/problem/{problem_id}", {"sort": pg.get("sort")},
        pg.get("page", 1), pg.get("total_pages", 1), pg.get("total_count", len(all_exps)), lang, prop,
    )
    child_card = card(
        t("prob_child_list", n=prob["experiment_count"]),
        cmp_bar + sort_bar + table(paged_exps, cols, t("prob_no_exps")) + pager,
    )
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'JSON: <a href="/api/problems/{e(problem_id)}">/api/problems/{e(problem_id)}</a> · '
        '<a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    v08_h = render_problem_roles_and_decisions(
        prob, data.get("decisions") or [], data.get("imports") or [], data.get("project_runs") or [],
        robodojo_evals=data.get("robodojo_evals") or [], robodojo_scope=data.get("robodojo_scope"),
        manage_enabled=bool(data.get("manage_enabled")), dec_q=data.get("dec_q") or "", lang=lang, prop=prop,
    )
    return (
        t("title_problem", title=prob["title"]),
        hero + v08_h + trend_card + ws_grid + child_card + foot,
        (("", "", prob["title"]),),
        "experiments",
    )


def render_experiments(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    all_rows, shown = data["all_rows"], data["experiments"]
    has_db, home_str = data["ledger_initialized"], data["home"]
    q_raw, f, pool_cfg = data.get("q", ""), data.get("filters") or {}, data.get("pool_cfg")
    nodes = (pool_cfg or {}).get("nodes") or []
    sup_cnt = sum(r.get("verdict") in ("supported", "measured") for r in all_rows)
    phys_cnt = sum(1 for r in all_rows if r.get("domain") == "physical")
    run_cnt = sum(r.get("state") == "running" for r in all_rows)
    done_cnt = sum(r.get("state") == "done" for r in all_rows)
    int_cnt = sum(1 for r in all_rows if r.get("intervention_triggered"))
    viol_cnt = sum(r.get("total_violations", 0) for r in all_rows)
    pct_tot = round(100 * sup_cnt / len(all_rows)) if all_rows else 0
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    pool_sub = t(
        "sub_pool_inspect",
        name=e((pool_cfg or {}).get("name") or t("unconfigured")),
        gpu=e(sum(len(n.get("allow_gpus") or []) for n in nodes)),
        href=e(with_lang("/pool", lang, prop)),
    )
    split_sub = e(t("sub_phys_split", phys=phys_cnt, non_phys=len(all_rows) - phys_cnt))
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_experiments"), e(len(all_rows)), split_sub)
        + kpi(t("kpi_running"), e(run_cnt), e(t("sub_done", n=done_cnt)))
        + kpi(t("kpi_sup_meas"), e(sup_cnt), e(t("sub_pct_total", pct=pct_tot)))
        + kpi(t("kpi_interlocks"), e(int_cnt), e(t("sub_violations", n=viol_cnt)))
        + kpi(t("kpi_pool"), e(pool_lbl), pool_sub)
        + "</div>"
    )
    if not has_db:
        return t("title_home"), _empty_onboard(home_str, kpis, lang, prop), (), "experiments"
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    pg = data.get("pagination") or {"sort": "newest", "page": 1, "total_pages": 1, "total_count": len(shown)}
    sbar = (
        f'<form class="searchbar" method="get" action="/experiments">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_ph"))}">'
        + select_html("domain", FILTER_ALLOWED["domain"], f.get("domain"), t("opt_domains"), lang)
        + select_html("verdict", FILTER_ALLOWED["verdict"], f.get("verdict"), t("opt_verdicts"), lang)
        + select_html("state", FILTER_ALLOWED["state"], f.get("state"), t("opt_states"), lang)
        + select_html("tier", FILTER_ALLOWED["tier"], f.get("tier"), t("opt_tiers"), lang)
        + select_html("sort", FILTER_ALLOWED["sort"], pg.get("sort"), t("opt_sort"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/experiments", lang, prop))}">{e(t("btn_reset"))}</a>'
        + f'<a class="btn" href="{e(with_lang("/", lang, prop))}">← {e(t("btn_back_problems"))}</a></form>'
    )

    def _d_cell(r):
        if isinstance(r.get("delta_mean"), (int, float)):
            return delta_bar(r["delta_mean"], True)
        return delta_bar(r["single_mean"], False) if isinstance(r.get("single_mean"), (int, float)) else DASH

    def _dom_cell(r):
        return badge(t("domain_physical" if r["domain"] == "physical" else "domain_non_physical"), key=r["domain"])

    def _env_cell(r):
        return "".join(f'<span class="chip">{e(pin)}</span>' for pin in r["environments"]) or DASH

    cols = [
        (
            t("col_experiment"),
            lambda r: link("exp", r["exp_id"], lang=lang, prop=prop)
            + (f'<div class="sub">{e((r.get("hypothesis") or "")[:140])}</div>' if r.get("hypothesis") else ""),
            "wrap",
        ),
        (t("col_domain"), _dom_cell),
        (t("col_environment"), _env_cell),
        (t("col_delta_score"), _d_cell, "num"),
        (t("col_verdict"), lambda r: b(r.get("verdict"))),
        (t("col_5axes"), lambda r: axes_dots(r.get("axes_sample") or {})),
        (t("col_tier"), lambda r: b(r.get("tier"))),
        (t("col_runs"), lambda r: e(r.get("runs")), "num"),
        (t("col_created"), lambda r: when(r.get("created_at"))),
    ]
    pager = pager_html(
        "/experiments", {**f, "q": q_raw, "sort": pg.get("sort")},
        pg.get("page", 1), pg.get("total_pages", 1), pg.get("total_count", len(shown)), lang, prop,
    )
    tbl_inner = f'<div class="legend">{e(t("axes_legend"))}</div>' + table(shown, cols, t("empty_exps")) + pager
    tbl = card(t("card_experiments", n=pg.get("total_count", len(shown))), tbl_inner)
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · '
        'JSON: <a href="/api/experiments">/api/experiments</a></footer>'
    )
    title = t("title_experiments_flat")
    return title, kpis + sbar + tbl + foot, (("", "", title),), "experiments"


def render_pool(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    cfg, ps = data.get("cfg"), data.get("pool_status")
    live_gpu = data.get("live_gpu") or {"available": False, "status": "static_only", "gpus": {}, "error": None}
    if not cfg or not ps:
        inner = (
            f'<p>{e(t("pool_setup_p1"))}</p><p class="muted">{e(t("pool_setup_p2"))}</p>'
            "<pre>autolab-p pool init</pre>"
        )
        return t("title_pool"), card(t("card_pool_setup"), inner), (), "pool"
    cfg_nodes, nodes = {n["name"]: n for n in cfg.get("nodes") or []}, ps.get("nodes") or []
    devs = [d for n in nodes for d in (n.get("devices") or [])]
    gpu_n = sum(d.get("accelerator") == "nvidia" for d in devs)
    cpu_n = sum(d.get("accelerator") == "cpu" for d in devs)
    lg_status = live_gpu.get("status")
    lg_pill = (
        f'<span class="b ok">{e(t("gpu_live_ok"))}</span>' if lg_status == "live"
        else f'<span class="b bad">{e(t("gpu_query_failed"))}</span>' if lg_status == "query_failed"
        else f'<span class="b info">{e(t("gpu_static_only"))}</span>'
    )
    lg_err = (
        f'<div class="alert"><b>{e(t("gpu_query_failed"))}</b> {e(live_gpu["error"])}</div>'
        if live_gpu.get("error") else ""
    )
    live_map = live_gpu.get("gpus") or {}
    appr = b((ps.get("approval") or {}).get("default") or "-")
    body = (
        lg_err + '<div class="grid">'
        + kpi(t("kpi_pool"), e(ps.get("pool")), f"approval {appr} · {lg_pill}")
        + kpi(t("kpi_nodes"), e(len(nodes)), e(t("sub_reachable", n=sum(not n.get("error") for n in nodes))))
        + kpi(t("kpi_accelerators"), e(len(devs)), e(t("sub_gpu_cpu", gpu=gpu_n, cpu=cpu_n)))
        + "</div>"
    )
    for n in nodes:
        host, allow = n.get("host") or {}, n.get("allow_gpus")
        bridges = sorted(((cfg_nodes.get(n.get("node")) or {}).get("allow_bridges") or {}).keys())
        mem = f'{host["memory_mib"] / 1024:.1f} GiB' if isinstance(host.get("memory_mib"), (int, float)) else "-"
        meta = [
            ("transport", e(n.get("transport"))), ("arch", e(host.get("machine") or "-")),
            ("RAM", e(mem)), ("venvs", e(len(n.get("venvs") or []))),
        ]
        if bridges:
            meta.append(("allow_bridges", " ".join(badge(br, key="phys") for br in bridges)))
        dcols = [
            (t("col_device"), lambda d: short(d.get("uuid"), 22)),
            (t("col_accelerator"), lambda d: b(d.get("accelerator"))),
            (t("col_model"), lambda d: e(d.get("name") or "-")),
            (t("col_vram"), lambda d: vram_bar(d.get("memory_mib"))),
            (t("col_live_gpu"), lambda d: live_gpu_cell(d, live_map, lg_status, lang), "wrap"),
            (
                t("col_status"),
                lambda d, a=allow: b("ready") if (d.get("accelerator") == "cpu" or not a)
                else b("allowed" if d.get("uuid") in a else "excluded"),
            ),
            (t("col_driver"), lambda d: e(d.get("driver") or "-")),
        ]
        alert = f'<div class="alert"><b>unreachable</b> {e(n["error"])}</div>' if n.get("error") else ""
        n_tbl = table(n.get("devices") or [], dcols, t("empty_devs"))
        body += card(t("card_node", node=n.get("node")), f'{alert}<div class="row">{chips(meta)}</div>' + n_tbl)
    foot = '<footer>JSON: <a href="/api/pool">/api/pool</a></footer>'
    return t("title_pool"), body + folded(t("fold_pool"), ps) + foot, (), "pool"


def render_specs(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    shown, f_kind, versions = data["specs"], data.get("kind"), data.get("versions") or {}
    lang_map = I18N.get(lang, I18N["en"])
    pills = [(t("pill_all"), "/specs", f_kind is None)] + [
        (lang_map.get(f"b_{k}", k.capitalize()), f"/specs?kind={k}", f_kind == k)
        for k in FILTER_ALLOWED["kind"]
    ]
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>' for lbl, u, on in pills
    ) + "</div>"

    def sum_cell(r):
        s, kind, ko, items = (r.get("summary") or {}), r.get("kind"), lang == "ko", []
        if kind == "benchmark":
            prim = ((s.get("metrics") or {}).get("primary") or {})
            if prim.get("name"):
                items.append(("주 지표" if ko else "Primary", e(prim["name"])))
            if (s.get("metrics") or {}).get("secondary"):
                items.append(("보조 지표" if ko else "Secondary", e(", ".join(map(str, s["metrics"]["secondary"][:5])))))
        elif kind == "executor":
            p_str = ", ".join(
                f"{k}={v.get('default')}"
                for k, v in sorted((s.get("params") or {}).items())
                if k != "autolab_p_env" and isinstance(v, dict) and "default" in v
            )
            if p_str:
                items.append(("파라미터" if ko else "Params", e(p_str)))
        elif kind == "runtime" and s.get("provides"):
            items.append(("제공" if ko else "Provides", e(", ".join(map(str, s["provides"])))))
        elif kind == "environment":
            env_m = (
                ("mode", "모드", "Mode"), ("simulator", "시뮬레이터", "Simulator"),
                ("embodiment", "로봇", "Embodiment"), ("on_violation", "위반 시", "On Violation"),
            )
            for k, lk, le in env_m:
                if s.get(k):
                    items.append((lk if ko else le, e(s[k])))
        if s.get("evidence_tier"):
            items.append(("평가 단계" if ko else "Level", b(s["evidence_tier"])))
        raw = ""
        if any(isinstance(v, (dict, list)) for v in s.values()):
            raw_json = e(json.dumps(s, indent=1, sort_keys=True, ensure_ascii=False))
            raw = f'<details><summary>{e(t("spec_raw_fold"))}</summary><pre>{raw_json}</pre></details>'
        return chips(items) + raw

    cols = [
        (t("col_pin"), lambda r: f"<code>{e(r.get('pin'))}</code>"),
        (t("col_kind"), lambda r: b(r.get("kind"))),
        (t("col_summary"), sum_cell, "wrap"),
        (t("col_digest"), lambda r: short(r.get("digest"))),
        (t("col_registered"), lambda r: when(r.get("registered_at"))),
    ]
    ver_chips = chips((k, e(v)) for k, v in sorted(versions.items()))
    v_sum = e(t("fold_versions", n=len(versions)))
    ver_fold = f'<details><summary>{v_sum}</summary><div class="row">{ver_chips}</div></details>'
    foot = (
        '<footer>JSON: <a href="/api/specs">/api/specs</a> '
        '<a href="/api/environments">/api/environments</a></footer>'
    )
    reg_card = card(t("card_registry", n=len(shown)), table(shown, cols, t("empty_specs")))
    return t("title_specs"), fbar + reg_card + ver_fold + foot, (), "specs"


def render_templates(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    catalog, f_cat, inst_only = data["catalog"], data.get("category"), bool(data.get("installed_only"))
    items = catalog.get("templates") or []
    pills = (
        (t("pill_all_n", n=10), "/templates", not f_cat and not inst_only),
        (t("pill_starters_n", n=5), "/templates?category=starters", f_cat == "starters" and not inst_only),
        (t("pill_benchmarks_n", n=5), "/templates?category=benchmarks", f_cat == "benchmarks" and not inst_only),
        (t("pill_installed_only"), "/templates?installed=1", inst_only),
    )
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>' for lbl, u, on in pills
    ) + "</div>"

    def render_cards(group):
        cards = []
        for tpl in group:
            st_b = b("installed") if tpl.get("installed") else b("available", key="na")
            def_b = b("default", key="info") if tpl.get("default") else ""
            dom_k = tpl.get("domain") or "non_physical"
            dom_b = badge(t("domain_physical" if dom_k == "physical" else "domain_non_physical"), key=dom_k)
            fam = tpl.get("benchmark_family") or ""
            is_2d = tpl.get("example_scope") == "self_contained_2d_smoke"
            fam_lbl = t("rd_2d_label") if is_2d else fam
            fam_cls = "info" if is_2d else "phys"
            fam_b = f'<span class="b {fam_cls}">{e(fam_lbl)}</span>' if (
                fam_lbl and tpl.get("category") == "benchmarks"
            ) else ""
            est_s = tpl.get("est_seconds")
            unit = "초" if lang == "ko" else "s"
            time_b = f'<span class="chip">~{e(est_s)}{unit}</span>' if isinstance(est_s, (int, float)) else ""
            anti_h = ""
            if tpl.get("anti_maxing"):
                anti_h = f'<div class="anti-max"><b>{e(t("tpl_anti_lbl"))}:</b> {e(tpl.get("anti_maxing"))}</div>'
            swaps = "".join(
                f'<div class="swap-row"><code>{e(sp["path"] if isinstance(sp, dict) else sp)}</code></div>'
                for sp in (tpl.get("swap_points") or [])[:3]
            )
            cards.append(
                f'<section class="card tpl-card"><div class="row">{st_b} {def_b} {dom_b} {fam_b} {time_b}</div>'
                f'<div class="tpl-title">{e(tpl.get("name"))}</div>'
                f'<div class="sub"><code>{e(tpl.get("id"))}</code> · entry <code>{e(tpl.get("entry_exp"))}</code></div>'
                f'{anti_h}' + (f'<div class="swap-list">{swaps}</div>' if swaps else "")
                + f'<div class="tpl-cmd">autolab-p setup {e(tpl["id"])} --run-baseline</div></section>'
            )
        if cards:
            return f'<div class="tpl-grid">{"".join(cards)}</div>'
        return f'<p class="muted">{e(t("empty_tpls"))}</p>'

    starters = [x for x in items if x.get("category") == "starters"]
    benches = [x for x in items if x.get("category") == "benchmarks"]
    kpis = (
        '<div class="grid">'
        + kpi(
            t("kpi_catalog"), e(catalog.get("count", 0)),
            e(t("sub_installed_local", n=catalog.get("installed_count", 0))),
        )
        + kpi(t("kpi_starters"), e(len(starters)), e(t("sub_starters_desc")))
        + kpi(t("kpi_benchmarks"), e(len(benches)), e(t("sub_benchmarks_desc")))
        + "</div>"
    )
    secs = ""
    if benches or f_cat == "benchmarks":
        secs += f'<h2>{e(t("sec_bench_tpl", n=len(benches)))}</h2>' + render_cards(benches)
    if starters or f_cat == "starters":
        secs += f'<h2>{e(t("sec_starter_tpl", n=len(starters)))}</h2>' + render_cards(starters)
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        'JSON: <a href="/api/templates">/api/templates</a></footer>'
    )
    rd_h = render_robodojo_scope_card(data.get("robodojo_scope"), lang=lang)
    body = kpis + rd_h + cli_design_guide_card(lang, compact=False) + fbar + secs + foot
    return t("title_templates"), body, (), "templates"
