"""Pure Studio v5.0 page view renderers (Home, Problem Sub-Tabs, Experiments, Pool, Specs, Templates).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 2.1 (2.1: Studio v5.0 3-sec Home cards, hypothesis-first list, unified toolbar, template Start Now)
"""

import json

from .ui_agent_view import ho_chip, render_agent, render_problem_agent_tab
from .ui_charts import problem_trend_chart
from .ui_common import (
    DASH, FILTER_ALLOWED, I18N, STUDIO_VERSION, axes_dots, badge, can_compare, card, chips,
    cli_design_guide_card, corrupt_warnings_html, csrf_input, delta_bar, e, folded, human_metric,
    is_finite_num, kpi, link, live_gpu_cell, num, pager_html, select_html, short, short_pin, table,
    tr, vram_bar, when, with_lang,
)
from .ui_compare import render_compare
from .ui_detail import render_exp, render_run
from .ui_v08 import (
    fmt_budget,
    is_robodojo_problem,
    render_external_runs_cards,
    render_home_attention_strip,
    render_problem_decisions_tab,
    render_problem_header,
    render_problem_subtabs,
    render_robodojo_scope_fold,
)

MODULE_VERSION = "2.1"
_TPL_RECOMMEND = {
    "starters/01-linear-ab": "tpl_rec_fastest",
    "starters/03-reach-safety-sim": "tpl_rec_safety",
    "benchmarks/01-swe-agent-harness": "tpl_rec_agent",
    "benchmarks/05-astra-robodojo-isaac-bench": "tpl_rec_embodied",
}
__all__ = [
    "MODULE_VERSION", "render_agent", "render_compare", "render_exp", "render_experiments",
    "render_guide", "render_pool", "render_problem", "render_problems", "render_run",
    "render_specs", "render_templates",
]


def _empty_onboard(home_str, strip, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    cta = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
        for lbl, u, on in (
            (t("cta_templates"), "/templates", True), (t("cta_agent"), "/agent", False),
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
    return strip + onboard + foot


def _metric_strip(all_probs, all_exps, pool_cfg, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    nodes = (pool_cfg or {}).get("nodes") or []
    gpu_cnt = sum(len(n.get("allow_gpus") or []) for n in nodes)
    phys_p = sum(1 for p in all_probs if p.get("domain") == "physical")
    sup_e = sum(1 for r in all_exps if r.get("verdict") in ("supported", "measured"))
    int_e = sum(1 for r in all_exps if r.get("intervention_triggered"))
    viol_e = sum(r.get("total_violations", 0) for r in all_exps)
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    pool_href = with_lang("/pool", lang, prop)
    items = (
        (t("kpi_problems"), e(len(all_probs)), e(t("sub_phys_split", phys=phys_p, non_phys=len(all_probs) - phys_p))),
        (t("kpi_experiments"), e(len(all_exps)), e(t("sub_sup_of", sup=sup_e))),
        (t("kpi_interlocks"), e(int_e), e(t("sub_violations", n=viol_e))),
        (t("kpi_pool"), f'<a href="{e(pool_href)}">{e(pool_lbl)}</a>', e(f"GPU {gpu_cnt}")),
    )
    return '<div class="metric-strip">' + "".join(
        f'<div class="metric-item"><span class="metric-lbl">{e(lbl)}</span>'
        f'<span class="metric-val">{val}</span><span class="metric-sub">{sub}</span></div>'
        for lbl, val, sub in items
    ) + "</div>"


def render_problems(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    all_probs, shown = data["all_problems"], data["problems"]
    has_db, home_str = data["ledger_initialized"], data["home"]
    q_raw, f_dom = data.get("q", ""), data.get("domain")
    pool_cfg = data.get("pool_cfg")
    all_exps = [ex for p in all_probs for ex in (p.get("experiments") or [])]
    strip = _metric_strip(all_probs, all_exps, pool_cfg, lang, prop)
    if not has_db and not all_probs:
        return t("title_home"), _empty_onboard(home_str, strip, lang, prop), (), "experiments"

    resume_by = data.get("resume_by_pid") or {r["problem_id"]: r for r in (data.get("resume_cards") or [])}
    att_by = data.get("attention_by_pid") or {
        r["problem_id"]: r for r in (data.get("attention_failures") or []) if r.get("problem_id")
    }
    att_strip = render_home_attention_strip(
        data.get("resume_cards") or [], data.get("attention_failures") or [], lang=lang, prop=prop,
    )
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    search = (
        f'<form class="searchbar" method="get" action="/">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_prob_ph"))}">'
        + select_html("domain", FILTER_ALLOWED["domain"], f_dom, t("opt_domains"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/", lang, prop))}">{e(t("btn_reset"))}</a>'
        + f'<a class="btn push-right" href="{e(with_lang("/experiments", lang, prop))}">'
        + f'{e(t("btn_flat_table"))}</a></form>'
    )
    cards = []
    for p in shown:
        pid, is_phys = p["problem_id"], p.get("domain") == "physical"
        rst, att = resume_by.get(pid) or {}, att_by.get(pid)
        exps = p.get("experiments") or []
        # Clean typographic eyebrow + at most 1 status tag (anti-AI-slop, zero pill bomb)
        eye_parts = [e(t("domain_physical" if is_phys else "domain_non_physical"))]
        if is_robodojo_problem(p):
            eye_parts.append(e(t("rd_2d_label")))
        if att and att.get("total_failures", 0) > 0:
            right_tag = f'<span class="b bad">{e(t("home_card_failures", n=att["total_failures"]))}</span>'
        elif rst.get("state"):
            right_tag = b(rst["state"])
        else:
            right_tag = ""
        eyebrow_h = f'<div class="eyebrow-row"><span class="eyebrow">{" · ".join(eye_parts)}</span>{right_tag}</div>'

        meta_parts = []
        if p.get("benchmark_pin"):
            meta_parts.append(f'{e(t("home_card_meta_bm"))} {short_pin(p["benchmark_pin"], 24)}')
        is_done = rst.get("state") == "done" or (not rst.get("state") and bool(exps))
        bgt = fmt_budget(rst.get("budget"), lang, completed=is_done)
        ext_n = int(p.get("external_run_count") or 0)
        cnt_lbl = (
            t("home_ext_count", n=ext_n) if (p["experiment_count"] == 0 and ext_n > 0)
            else t("home_exp_count", n=p["experiment_count"])
        )
        meta_parts.append(e(cnt_lbl) + (f" · {bgt}" if bgt else ""))
        meta_line = f'<div class="prob-meta-line">{" · ".join(meta_parts)}</div>' if meta_parts else ""

        dec_href = with_lang(f"/problem/{pid}?tab=decisions", lang, prop)
        ab = p.get("approved_baseline")
        best_dev = p.get("best_dev_candidate") or ((p.get("champion") or {}).get("executor"))
        base_v = (
            f'<a href="{e(dec_href)}">{short_pin(ab, 20)}</a>'
            if ab else f'<a class="muted" href="{e(dec_href)}">{e(t("unassigned"))}</a>'
        )
        champ = p.get("champion")
        if champ and is_finite_num(champ.get("score")):
            cs = num(champ["score"], 3, sign=bool(champ.get("score_is_delta")))
            pin_tail = f" · {short_pin(best_dev, 18)}" if best_dev else ""
            best_v = f'<span class="best-score-num">{cs}</span>{pin_tail}'
        elif best_dev:
            best_v = short_pin(best_dev, 20)
        else:
            best_v = DASH

        mini = (
            '<div class="prob-kpis prob-kpis-2 prob-pointers">'
            f'<div class="prob-kpi ptr-approved{" assigned" if ab else ""}">'
            f'<div class="lbl-sm"><span class="sdot {"ok" if ab else "warn"}"></span>'
            f'{e(t("ptr_approved_baseline"))}</div>'
            f'<div class="val-sm">{base_v}</div></div>'
            f'<div class="prob-kpi ptr-dev">'
            f'<div class="lbl-sm"><span class="sdot info"></span>{e(t("home_card_best"))}</div>'
            f'<div class="val-sm">{best_v}</div></div></div>'
        )
        rows_h = []
        if len(exps) > 3:
            more_l = link("problem", pid, e(t("prob_more_exps", n=len(exps) - 3)), lang, prop)
            rows_h.append(f'<div class="sub">{more_l}</div>')
        for ex in exps[-3:]:
            s_val = num(ex["score"], 3, sign=bool(ex.get("score_is_delta"))) if ex.get("score") is not None else DASH
            disp, eid = ex.get("display_title") or ex["exp_id"], ex["exp_id"]
            ec = " champ" if ex.get("is_champion") else ""
            dot = '<span class="sdot ok"></span>' if ex.get("is_champion") else ""
            row_b = (
                b("applied") if (is_phys and ex.get("intervention_triggered"))
                else b(ex.get("verdict"))
            )
            exp_lnk = link("exp", eid, e(disp), lang, prop)
            rows_h.append(
                f'<div class="exp-node{ec}"><span class="exp-idx">#{ex["index"]}</span>'
                f'{dot}<span class="exp-node-title" title="{e(eid)}">{exp_lnk}</span>'
                f'{row_b}<span class="exp-score">{s_val}</span></div>'
            )
        tree_h = (
            f'<div class="exp-tree">{"".join(rows_h)}</div>'
            if rows_h else f'<p class="muted">{e(t("prob_no_exps"))}</p>'
        )
        open_href = with_lang(f"/problem/{pid}", lang, prop)
        left_acts = []
        if can_compare(exps):
            c_u = with_lang(f"/problem/{pid}/compare", lang, prop)
            left_acts.append(f'<a class="btn" href="{e(c_u)}">{e(t("home_card_compare"))}</a>')
        if att and att.get("total_failures", 0) > 0:
            fh = with_lang(f"/exp/{att['exp_id']}", lang, prop) + "#failures"
            left_acts.append(f'<a class="btn" href="{e(fh)}">{e(t("home_card_failures", n=att["total_failures"]))}</a>')
        open_btn = f'<a class="btn primary" href="{e(open_href)}">{e(t("btn_open_problem"))} →</a>'
        cards.append(
            f'<section class="card prob-card">{eyebrow_h}'
            f'<div class="prob-title">{link("problem", pid, e(p["title"]), lang, prop)}</div>'
            f'<p class="prob-goal">{e(p.get("goal") or "")}</p>{meta_line}{mini}{tree_h}'
            f'<div class="prob-foot"><div class="prob-foot-left">{"".join(left_acts)}</div>{open_btn}</div></section>'
        )
    grid = (
        f'<div class="prob-grid">{"".join(cards)}</div>'
        if cards else card("", f'<p class="muted">{e(t("empty_problems"))}</p>')
    )
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · {e(t("footer_home"))} <code>{e(home_str)}</code> · '
        'JSON: <a href="/api/problems">/api/problems</a> · <a href="/api/experiments">/api/experiments</a> · '
        '<a href="/api/pool">/api/pool</a> · <a href="/api/specs">/api/specs</a> · '
        '<a href="/api/templates">/api/templates</a></footer>'
    )
    warn_h = corrupt_warnings_html(data.get("corrupt_warnings") or [], lang)
    body = warn_h + strip + att_strip + search + grid + cli_design_guide_card(lang, compact=True) + foot
    return t("title_home"), body, (), "experiments"


def _render_problem_overview_tab(data, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    prob = data["problem"]
    problem_id, is_phys = prob["problem_id"], prob.get("domain") == "physical"
    all_exps = prob.get("experiments") or []
    imports_l = data.get("imports") or []
    proj_r = data.get("project_runs") or []
    rd_e = data.get("robodojo_evals") or []

    if not all_exps and (imports_l or proj_r or rd_e):
        return render_external_runs_cards(imports_l, proj_r, rd_e, lang=lang)

    metric_lbl = human_metric(prob.get("metric") or "score", lang)
    trend_card = card(t("prob_trend_title", metric=metric_lbl), problem_trend_chart(prob, lang))

    def exp_cell(r):
        eid = r["exp_id"]
        disp = (r.get("display_title") or "").strip()
        ov_s = (r.get("overview_summary") or r.get("hypothesis") or "").strip().replace("**", "").replace("`", "")
        raw_title = disp or (ov_s.splitlines()[0] if ov_s else eid)
        primary_t = (raw_title[:84].rsplit(" ", 1)[0] + "…") if len(raw_title) > 84 else raw_title
        lead = (ov_s[:130].rsplit(" ", 1)[0] + "…") if len(ov_s) > 130 else ov_s
        star = f' <span class="b ok">{e(t("prob_champ_badge"))}</span>' if r.get("is_champion") else ""
        ho_v = r.get("held_out_score")
        ho_c = (" " + ho_chip(ho_v, r.get("generalization_gap"), lang)) if is_finite_num(ho_v) else ""
        id_badge = f'<span class="exp-id-badge" title="{e(eid)}">#{e(r["index"])} · {e(eid[-8:])}</span>'
        el = link("exp", eid, f'<b class="exp-primary-title">{e(primary_t)}</b>', lang=lang, prop=prop)
        sub_txt = lead if (lead and lead != raw_title and not lead.startswith(primary_t[:24])) else ""
        sub = f'<div class="sub">{e(sub_txt)}</div>' if sub_txt else ""
        return f'<div class="exp-cell-head">{el}{star}</div><div class="exp-cell-meta">{id_badge}{ho_c}</div>{sub}'

    def score_cell(r):
        p_dir = "max" if prob.get("higher_is_better", True) else "min"
        if r.get("delta_mean") is not None:
            return delta_bar(r["delta_mean"], signed=True, direction=p_dir)
        return delta_bar(r["single_mean"], signed=False, direction=p_dir) if r.get("single_mean") is not None else DASH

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
    paged_exps = (
        data.get("paged_experiments") if data.get("paged_experiments") is not None else list(reversed(all_exps))
    )
    pg = data.get("pagination") or {"sort": "newest", "page": 1, "total_pages": 1, "total_count": len(all_exps)}
    p_lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    cmp_bar = ""
    if can_compare(all_exps):
        def _eopts(sel_id):
            return "".join(
                f'<option value="{e(r["exp_id"])}"{" selected" if r["exp_id"] == sel_id else ""}>'
                f'#{e(r["index"])} · {e((r.get("display_title") or r["exp_id"])[:26])}</option>'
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
    toolbar_h = (
        f'<div class="exp-toolbar">{cmp_bar}{sort_bar}</div>'
        if (cmp_bar or sort_bar) else ""
    )
    pager = pager_html(
        f"/problem/{problem_id}", {"sort": pg.get("sort")},
        pg.get("page", 1), pg.get("total_pages", 1), pg.get("total_count", len(all_exps)), lang, prop,
    )
    child_card = card(
        t("prob_child_list", n=prob["experiment_count"]),
        f'<p class="guide-line">{e(t("prob_child_guide"))}</p>'
        + toolbar_h + table(paged_exps, cols, t("prob_no_exps")) + pager,
    )
    return trend_card + child_card


def render_problem(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    prob = data["problem"]
    problem_id = prob["problem_id"]
    active_tab = data.get("active_tab") or "overview"
    dec_total = int(data.get("all_decisions_count", len(data.get("decisions") or [])))
    header = render_problem_header(
        prob, data.get("resume_state"), data.get("robodojo_scope"),
        data.get("robodojo_evals") or [], lang=lang, prop=prop,
    )
    subtabs = render_problem_subtabs(
        problem_id, active_tab, prob["experiment_count"], dec_total,
        lang=lang, prop=prop, can_cmp=can_compare(prob.get("experiments")),
    )
    if active_tab == "decisions":
        tab_body = render_problem_decisions_tab(
            prob, data.get("decisions") or [], data.get("imports") or [], data.get("project_runs") or [],
            robodojo_evals=data.get("robodojo_evals") or [],
            certifications=data.get("certifications") or [],
            manage_enabled=bool(data.get("manage_enabled")),
            dec_q=data.get("dec_q") or "", lang=lang, prop=prop,
            csrf_token=data.get("csrf_token") or "", message_trace=data.get("message_trace"),
        )
    elif active_tab == "agent":
        tab_body = render_problem_agent_tab(data, lang, prop)
    else:
        tab_body = _render_problem_overview_tab(data, lang, prop)
    warn_h = corrupt_warnings_html(data.get("corrupt_warnings") or [], lang)
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'JSON: <a href="/api/problems/{e(problem_id)}">/api/problems/{e(problem_id)}</a> · '
        '<a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    return (
        t("title_problem", title=prob["title"]),
        warn_h + header + subtabs + tab_body + foot,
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
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    split_sub = e(t("sub_phys_split", phys=phys_cnt, non_phys=len(all_rows) - phys_cnt))
    strip = (
        '<div class="metric-strip">'
        f'<div class="metric-item"><span class="metric-lbl">{e(t("kpi_experiments"))}</span>'
        f'<span class="metric-val">{e(len(all_rows))}</span>'
        f'<span class="metric-sub">{split_sub}</span></div>'
        f'<div class="metric-item"><span class="metric-lbl">{e(t("kpi_running"))}</span>'
        f'<span class="metric-val">{e(run_cnt)}</span>'
        f'<span class="metric-sub">{e(t("sub_done", n=done_cnt))}</span></div>'
        f'<div class="metric-item"><span class="metric-lbl">{e(t("kpi_sup_meas"))}</span>'
        f'<span class="metric-val">{e(sup_cnt)}</span></div>'
        f'<div class="metric-item"><span class="metric-lbl">{e(t("kpi_interlocks"))}</span>'
        f'<span class="metric-val">{e(int_cnt)}</span>'
        f'<span class="metric-sub">{e(t("sub_violations", n=viol_cnt))}</span></div>'
        f'<div class="metric-item"><span class="metric-lbl">{e(t("kpi_pool"))}</span>'
        f'<span class="metric-val">{e(pool_lbl)}</span></div></div>'
    )
    if not has_db:
        return t("title_home"), _empty_onboard(home_str, strip, lang, prop), (), "experiments"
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
        + f'<a class="btn push-right" href="{e(with_lang("/", lang, prop))}">← {e(t("btn_back_problems"))}</a></form>'
    )

    def _d_cell(r):
        if is_finite_num(r.get("delta_mean")):
            return delta_bar(r["delta_mean"], True)
        return delta_bar(r["single_mean"], False) if is_finite_num(r.get("single_mean")) else DASH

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
    warn_h = corrupt_warnings_html(data.get("corrupt_warnings") or [], lang)
    title = t("title_experiments_flat")
    return title, warn_h + strip + sbar + tbl + foot, (("", "", title),), "all_experiments"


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
        + kpi(t("kpi_pool"), e(ps.get("pool")), f'{e(t("lbl_approval"))} {appr} · {lg_pill}')
        + kpi(t("kpi_nodes"), e(len(nodes)), e(t("sub_reachable", n=sum(not n.get("error") for n in nodes))))
        + kpi(t("kpi_accelerators"), e(len(devs)), e(t("sub_gpu_cpu", gpu=gpu_n, cpu=cpu_n)))
        + "</div>"
    )
    for n in nodes:
        host, allow = n.get("host") or {}, n.get("allow_gpus")
        bridges = sorted(((cfg_nodes.get(n.get("node")) or {}).get("allow_bridges") or {}).keys())
        mem = f'{host["memory_mib"] / 1024:.1f} GiB' if is_finite_num(host.get("memory_mib")) else "-"
        meta = [
            (t("lbl_transport"), e(n.get("transport"))), (t("lbl_arch"), e(host.get("machine") or "-")),
            ("RAM", e(mem)), (t("lbl_venvs"), e(len(n.get("venvs") or []))),
        ]
        if bridges:
            meta.append((t("lbl_allow_bridges"), " ".join(badge(br, key="phys") for br in bridges)))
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
        alert = f'<div class="alert"><b>{e(t("lbl_unreachable"))}</b> {e(n["error"])}</div>' if n.get("error") else ""
        n_tbl = table(n.get("devices") or [], dcols, t("empty_devs"))
        body += card(t("card_node", node=n.get("node")), f'{alert}<div class="row">{chips(meta)}</div>' + n_tbl)
    foot = f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · JSON: <a href="/api/pool">/api/pool</a></footer>'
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
                items.append(("주 지표" if ko else "Primary", e(human_metric(prim["name"], lang))))
            if (s.get("metrics") or {}).get("secondary"):
                sec_l = ", ".join(human_metric(x, lang) for x in s["metrics"]["secondary"][:4])
                items.append(("보조 지표" if ko else "Secondary", e(sec_l)))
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
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · JSON: <a href="/api/specs">/api/specs</a> · '
        '<a href="/api/environments">/api/environments</a></footer>'
    )
    reg_card = card(t("card_registry", n=len(shown)), table(shown, cols, t("empty_specs")))
    return t("title_specs"), fbar + reg_card + ver_fold + foot, (), "specs"


def render_templates(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    catalog, f_cat, inst_only = data["catalog"], data.get("category"), bool(data.get("installed_only"))
    items = catalog.get("templates") or []
    inst_cnt = catalog.get("installed_count", 0)
    pills = (
        (t("pill_all_n", n=10), "/templates", not f_cat and not inst_only),
        (t("pill_starters_n", n=5), "/templates?category=starters", f_cat == "starters" and not inst_only),
        (t("pill_benchmarks_n", n=5), "/templates?category=benchmarks", f_cat == "benchmarks" and not inst_only),
        (t("pill_installed_only", n=inst_cnt), "/templates?installed=1", inst_only),
    )
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>' for lbl, u, on in pills
    ) + "</div>"

    manage_enabled = bool(data.get("manage_enabled") or data.get("agent_enabled"))
    csrf_tok = data.get("csrf_token") or ""
    setup_url = with_lang("/templates/setup", lang, prop)
    lang_in = csrf_input(csrf_tok) + f'<input type="hidden" name="lang" value="{e(lang)}">'

    def render_cards(group):
        cards = []
        for tpl in group:
            tid = tpl.get("id") or ""
            is_inst = bool(tpl.get("installed"))
            st_b = b("installed") if is_inst else b("available", key="na")
            dom_k = tpl.get("domain") or "non_physical"
            eye_parts = [e(t("domain_physical" if dom_k == "physical" else "domain_non_physical"))]
            is_2d = tpl.get("example_scope") == "self_contained_2d_smoke"
            fam_lbl = t("rd_2d_label") if is_2d else (tpl.get("benchmark_family") or "")
            if fam_lbl and tpl.get("category") == "benchmarks":
                eye_parts.append(e(fam_lbl))
            est_s = tpl.get("est_seconds")
            unit = "초" if lang == "ko" else "s"
            if is_finite_num(est_s):
                eye_parts.append(e(f"~{est_s}{unit}"))
            rec_key = _TPL_RECOMMEND.get(tid)
            rec_h = f'<span class="tpl-rec">{e(t(rec_key))}</span>' if rec_key else ""
            anti_h = ""
            if tpl.get("anti_maxing"):
                anti_h = f'<div class="anti-max"><b>{e(t("tpl_anti_lbl"))}:</b> {e(tpl.get("anti_maxing"))}</div>'
            if manage_enabled and is_inst:
                action_h = (
                    f'<div class="tpl-actions">'
                    f'<form class="inline-form" method="post" action="{e(setup_url)}">{lang_in}'
                    f'<input type="hidden" name="template_id" value="{e(tid)}">'
                    f'<button class="btn primary" type="submit">{e(t("btn_start_now"))}</button></form>'
                    f'<code class="tpl-cmd-inline">autolab-p setup {e(tid)} --run-baseline</code></div>'
                )
            else:
                ai_say = t("tpl_ai_say_prompt", tid=tid)
                action_h = (
                    f'<div class="tpl-ai-say"><b>{e(t("tpl_ai_say_lbl"))}</b> {e(ai_say)}</div>'
                    f'<div class="tpl-cmd">autolab-p setup {e(tid)} --run-baseline</div>'
                )
            cards.append(
                f'<section class="card tpl-card">'
                f'<div class="eyebrow-row"><span class="eyebrow">{" · ".join(eye_parts)}</span>'
                f'<span class="tpl-tags">{rec_h}{st_b}</span></div>'
                f'<div class="tpl-title">{e(tpl.get("name"))}</div>'
                f'<div class="sub"><code>{e(tid)}</code></div>'
                f'{anti_h}{action_h}</section>'
            )
        if cards:
            return f'<div class="tpl-grid">{"".join(cards)}</div>'
        return f'<p class="muted">{e(t("empty_tpls"))}</p>'

    starters = [x for x in items if x.get("category") == "starters"]
    benches = [x for x in items if x.get("category") == "benchmarks"]
    guides = (
        '<div class="guide-row">'
        + cli_design_guide_card(lang, compact=True, summary_key="tpl_fold_ai")
        + render_robodojo_scope_fold(data.get("robodojo_scope"), lang=lang)
        + "</div>"
    )
    secs = ""
    if benches or f_cat == "benchmarks":
        secs += f'<h2>{e(t("sec_bench_tpl", n=len(benches)))}</h2>' + render_cards(benches)
    if starters or f_cat == "starters":
        secs += f'<h2>{e(t("sec_starter_tpl", n=len(starters)))}</h2>' + render_cards(starters)
    if not secs:
        secs = card("", f'<p class="muted">{e(t("empty_tpls"))}</p>')
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        'JSON: <a href="/api/templates">/api/templates</a></footer>'
    )
    return t("title_templates"), fbar + guides + secs + foot, (), "templates"


def _research_loop_svg(lang="en"):
    t = lambda k, **kw: tr(lang, k, **kw)
    steps = (
        ("01", t("loop_s1_title"), t("loop_s1_sub"), False),
        ("02", t("loop_s2_title"), t("loop_s2_sub"), False),
        ("03", t("loop_s3_title"), t("loop_s3_sub"), False),
        ("04", t("loop_s4_title"), t("loop_s4_sub"), False),
        ("05", t("loop_s5_title"), t("loop_s5_sub"), True),
    )
    box_w, box_h, gap, x0, y0 = 156, 62, 26, 12, 12
    parts = [
        '<svg class="loop-svg" viewBox="0 0 912 114" role="img" '
        f'aria-label="{e(t("guide_loop_title"))}">'
    ]
    for i, (num_s, title_s, sub_s, is_gate) in enumerate(steps):
        x = x0 + i * (box_w + gap)
        cls = "loop-box loop-box-gate" if is_gate else "loop-box"
        parts.append(f'<rect class="{cls}" x="{x}" y="{y0}" width="{box_w}" height="{box_h}" rx="8"/>')
        parts.append(f'<text class="loop-num" x="{x + 12}" y="{y0 + 20}">{e(num_s)}</text>')
        parts.append(f'<text class="loop-title" x="{x + 12}" y="{y0 + 38}">{e(title_s)}</text>')
        parts.append(f'<text class="loop-sub" x="{x + 12}" y="{y0 + 53}">{e(sub_s)}</text>')
        if i < len(steps) - 1:
            ax1, ax2, ay = x + box_w + 4, x + box_w + gap - 4, y0 + box_h // 2
            parts.append(f'<line class="loop-arr" x1="{ax1}" y1="{ay}" x2="{ax2 - 4}" y2="{ay}"/>')
            parts.append(
                f'<polygon class="loop-arr-head" points="{ax2},{ay} {ax2 - 6},{ay - 4} {ax2 - 6},{ay + 4}"/>'
            )
    fb_x1 = x0 + 3 * (box_w + gap) + box_w // 2
    fb_x2 = x0 + 1 * (box_w + gap) + box_w // 2
    fb_y = y0 + box_h
    parts.append(
        f'<path class="loop-fb" d="M {fb_x1} {fb_y + 2} L {fb_x1} {fb_y + 24} '
        f'L {fb_x2} {fb_y + 24} L {fb_x2} {fb_y + 6}"/>'
    )
    parts.append(
        f'<polygon class="loop-fb-head" points="{fb_x2},{fb_y + 2} {fb_x2 - 4},{fb_y + 8} {fb_x2 + 4},{fb_y + 8}"/>'
    )
    fb_mid = (fb_x1 + fb_x2) // 2
    parts.append(
        f'<text class="loop-fb-lbl" x="{fb_mid}" y="{fb_y + 38}" text-anchor="middle">'
        f'{e(t("loop_fb_label"))}</text></svg>'
    )
    return "".join(parts)


def render_guide(data, lang="en", prop=False):
    """Pure Zero-JS Studio v4.2 /guide view: live env strip, 5-step SVG loop, MCP/CLI cheatsheet & nav links."""
    t = lambda k, **kw: tr(lang, k, **kw)
    home_str = str(data.get("home") or "")
    nodes_n = int(data.get("pool_nodes") or 0)
    gpus_n = int(data.get("pool_gpus") or 0)
    mcp = data.get("mcp_tools") or {"full": 43, "core": 18, "chimera": 12}
    ledger_lbl = t("guide_ledger_ready") if data.get("ledger_initialized") else t("guide_ledger_empty")
    pool_lbl = (
        t("guide_pool_unconfigured") if not data.get("pool_configured")
        else (t("node_one") if nodes_n == 1 else t("node_many", n=nodes_n))
    )
    backend = data.get("backend_info") or {}
    if data.get("agent_enabled") and backend.get("connected"):
        mode_val = t("mode_ai_connected", label=backend.get("label") or "AI")
    elif data.get("agent_enabled"):
        mode_val = t("mode_ai_disconnected")
    elif data.get("manage_enabled"):
        mode_val = t("mode_manage")
    else:
        mode_val = t("mode_readonly")
    strip_items = (
        (t("guide_env_home"), short(home_str, 24, tail=True), e(ledger_lbl)),
        (
            t("guide_env_pool"),
            f'<a href="{e(with_lang("/pool", lang, prop))}">{e(pool_lbl)}</a>',
            e(f"GPU {gpus_n}"),
        ),
        (
            t("guide_env_mcp"),
            e(f'{mcp.get("full", 43)} / {mcp.get("core", 18)} / {mcp.get("chimera", 12)}'),
            e(t("guide_env_mcp_sub")),
        ),
        (t("guide_env_mode"), e(mode_val), e(f'Studio v{data.get("studio_version") or STUDIO_VERSION}')),
    )
    strip = '<div class="metric-strip">' + "".join(
        f'<div class="metric-item"><span class="metric-lbl">{e(lbl)}</span>'
        f'<span class="metric-val">{val}</span><span class="metric-sub">{sub}</span></div>'
        for lbl, val, sub in strip_items
    ) + "</div>"

    loop_card = card(
        t("guide_loop_title"),
        f'<p class="guide-line">{e(t("guide_loop_sub"))}</p>'
        f'<div class="loop-wrap">{_research_loop_svg(lang)}</div>',
    )

    mcp_cmds = (
        "# Codex CLI (full 43 tools + Chimera 12 tools):\n"
        "codex mcp add autolab-p -- autolab-p-mcp --caller owner\n"
        "codex mcp add autolab-chimera -- autolab-chimera-mcp --caller owner\n\n"
        "# Gemini CLI (or lightweight 18-tool core profile):\n"
        "gemini mcp add autolab-p -- autolab-p-mcp --profile core --caller owner\n"
        "gemini mcp add autolab-chimera -- autolab-chimera-mcp --caller owner"
    )
    cli_cmds = (
        "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\n"
        "autolab-p observe <problem_id>\n"
        "autolab-p stage <problem_id> --hypothesis \"...\" --params-json '{...}'\n"
        "autolab-p run-candidate <problem_id> --stage-id <stage_id>\n"
        "autolab-p certify <problem_id> --exp-id <exp_id>\n"
        "autolab-p decide <problem_id> --action adopt --exp-id <exp_id> --reason \"...\"\n"
        "autolab-chimera demo   # offline 2x2 recombination demo"
    )
    cheats = (
        '<div class="guide-grid">'
        + card(
            t("guide_mcp_card_title"),
            f'<p class="guide-line">{e(t("guide_mcp_card_desc"))}</p>'
            f'<pre>{e(mcp_cmds)}</pre>'
            f'<p class="muted">{e(t("guide_license_note"))}</p>',
        )
        + card(
            t("guide_cli_card_title"),
            f'<p class="guide-line">{e(t("guide_cli_card_desc"))}</p>'
            f'<pre>{e(cli_cmds)}</pre>',
        )
        + "</div>"
    )

    nav_cards = (
        ("/templates", t("tab_templates"), t("guide_link_templates", n=data.get("templates_installed", 0),
                                             total=data.get("templates_total", 10))),
        ("/pool", t("tab_pool"), t("guide_link_pool")),
        ("/specs", t("tab_specs"), t("guide_link_specs")),
        ("/chimera", t("nav_chimera"), t("guide_link_chimera")),
        ("/", t("tab_experiments"), t("guide_link_problems")),
    )
    links_h = '<div class="guide-links-grid">' + "".join(
        f'<a class="guide-link-card" href="{e(with_lang(href, lang, prop))}">'
        f'<div class="guide-link-title">{e(title_l)} →</div>'
        f'<div class="guide-link-desc">{e(desc_l)}</div></a>'
        for href, title_l, desc_l in nav_cards
    ) + "</div>"
    quick_card = card(t("guide_quick_title"), links_h)
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        'JSON: <a href="/api/guide">/api/guide</a></footer>'
    )
    return t("title_guide"), strip + loop_card + cheats + quick_card + foot, (), "guide"
