"""Pure Studio detail view renderers (Experiment Detail, Physical Panel, Run Detail).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML functions (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 2.0 (2.0: Studio v4.0 conclusion->failures->evidence order, human metric labels, footer JSON links)
"""

from urllib.parse import quote

from .ui_charts import arm_chart
from .ui_common import (
    AXES,
    DASH,
    STUDIO_VERSION,
    axes_dots,
    badge,
    card,
    chips,
    corrupt_warnings_html,
    csrf_input,
    diff_details,
    duration,
    e,
    fmt_inline,
    folded,
    human_metric,
    is_finite_num,
    kpi,
    link,
    num,
    render_message_trace_fold,
    short,
    size_fmt,
    table,
    tr,
    with_lang,
)

MODULE_VERSION = "2.0"
_CAP_KEYS = (
    "reach_precision", "obstacle_clearance", "grasp_stability", "recovery_resilience", "safety_compliance",
)
_MIN_SEC_TOKENS = ("gap", "latency", "violation", "ungrounded", "tool_calls", "error", "mae", "avg_turns")
_BASE_ARM_TOKENS = ("baseline", "base", "control", "before", "unsafe")


def _plain_num(val, digits=4):
    if is_finite_num(val):
        return f"{val:.{digits}f}"
    return "-" if val is None else str(val)


def _fmt_item_ci_entry(entry):
    iv = entry.get("interval") if isinstance(entry, dict) else None
    if not isinstance(iv, dict):
        return ""
    kind = str(iv.get("kind") or "ci")
    n_txt = f" · n={entry['n']}" if entry.get("n") is not None else ""
    return f"{kind} [{_plain_num(iv.get('low'))}, {_plain_num(iv.get('high'))}]{n_txt}"


def _fmt_item_ci_cell(entries):
    valid = [x for x in (entries or []) if isinstance(x, dict) and isinstance(x.get("interval"), dict)]
    if not valid:
        return DASH
    sigs = {
        (x["interval"].get("kind"), x["interval"].get("low"), x["interval"].get("high"), x.get("n"))
        for x in valid
    }
    if len(sigs) == 1:
        iv = valid[0]["interval"]
        kind = str(iv.get("kind") or "ci")
        n_txt = f" (n={e(valid[0]['n'])})" if valid[0].get("n") is not None else ""
        return chips([(kind, f"[{num(iv.get('low'))}, {num(iv.get('high'))}]{n_txt}")])
    return chips(
        (
            f"s{x.get('seed')}",
            f"{e(x['interval'].get('kind') or 'ci')} "
            f"[{num(x['interval'].get('low'))}, {num(x['interval'].get('high'))}]",
        )
        for x in valid
    )


def _resolve_arm_pair(arms, compare_expr=""):
    if len(arms) != 2:
        return None, None
    expr = str(compare_expr or "")
    if " - " in expr:
        cand_a, base_a = [x.strip() for x in expr.split(" - ", 1)]
        if cand_a in arms and base_a in arms:
            return base_a, cand_a
    a0, a1 = arms[0], arms[1]
    if any(tok in str(a1).lower() for tok in _BASE_ARM_TOKENS) and not any(
        tok in str(a0).lower() for tok in _BASE_ARM_TOKENS
    ):
        return a1, a0
    return a0, a1


def _secondary_and_capabilities_panel(data, lang="en"):
    t = lambda k, **kw: tr(lang, k, **kw)
    sec_by_arm = data.get("secondary_by_arm") or {}
    if not sec_by_arm:
        return ""
    arms = list(sec_by_arm.keys())
    all_keys = sorted({k for m in sec_by_arm.values() for k in m})
    if not all_keys:
        return ""
    rev = data.get("review") if isinstance(data.get("review"), dict) else {}
    rev_by_key = {
        m["key"]: m for m in (rev.get("metrics") or ()) if isinstance(m, dict) and m.get("key")
    }
    cmp_expr = ((data.get("compare") or {}).get("criteria") or {}).get("compare") or ""
    base_arm, cand_arm = _resolve_arm_pair(arms, cmp_expr)
    has_delta = base_arm is not None and cand_arm is not None

    rows = []
    for k in all_keys:
        row = {"key": k, "label": human_metric(k, lang), **{a: sec_by_arm[a].get(k) for a in arms}}
        if has_delta:
            rm = rev_by_key.get(k) or {}
            d_val = rm.get("delta")
            if not is_finite_num(d_val):
                bv, cv = sec_by_arm[base_arm].get(k), sec_by_arm[cand_arm].get(k)
                d_val = round(float(cv) - float(bv), 6) if (is_finite_num(bv) and is_finite_num(cv)) else None
            sdir = rm.get("direction")
            if sdir not in ("max", "min"):
                sdir = "min" if any(tok in k.lower() for tok in _MIN_SEC_TOKENS) else "max"
            row["_delta"] = d_val
            row["_dir"] = sdir
        rows.append(row)

    cols = [(t("col_metric"), lambda r: f'<b title="{e(r["key"])}">{e(r["label"])}</b>', "wrap")]
    for a in arms:
        cols.append((a, lambda r, arm=a: num(r.get(arm), 4, sign=(r["key"] == "generalization_gap")), "num"))
    if has_delta:
        def _sec_delta_cell(r):
            dv = r.get("_delta")
            if not is_finite_num(dv):
                return DASH
            if abs(float(dv)) < 1e-12:
                tone = "na"
            else:
                good = (float(dv) < 0) if r.get("_dir") == "min" else (float(dv) > 0)
                tone = "ok" if good else "bad"
            return f'<span class="num-delta {tone}">{num(dv, 4, sign=True)}</span>'

        cols.append((t("col_delta_col"), _sec_delta_cell, "num"))
    tbl_h = table(rows, cols, t("empty_arms"))

    cap_keys = [k for k in _CAP_KEYS if k in all_keys]
    cap_html = ""
    if cap_keys:
        boxes = []
        for ck in cap_keys:
            arm_bars = []
            for a in arms:
                v = sec_by_arm[a].get(ck)
                if not is_finite_num(v):
                    continue
                pct = max(2.0, min(100.0, round(float(v) * 100.0, 1)))
                cls = "fill done" if v >= 0.85 else ("fill" if v >= 0.6 else "fill warn")
                svg = (
                    '<svg class="cap-svg" viewBox="0 0 100 7" aria-hidden="true">'
                    '<rect class="track" x="0" y="0" width="100" height="7" rx="3"/>'
                    f'<rect class="{cls}" x="0" y="0" width="{pct}" height="7" rx="3"/></svg>'
                )
                arm_bars.append(
                    f'<div class="cap-arm"><div class="cap-arm-lbl"><span>{e(a)}</span>'
                    f'<b>{v:.3f}</b></div>{svg}</div>'
                )
            boxes.append(
                f'<div class="cap-box"><div class="cap-head" title="{e(ck)}">'
                f'{e(human_metric(ck, lang))}</div>{"".join(arm_bars)}</div>'
            )
        cap_html = f'<h3>{e(t("card_capabilities"))}</h3><div class="cap-grid">{"".join(boxes)}</div>'
    return card(t("card_secondary"), tbl_h + cap_html)


def _drilldown_panel(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    dd = data.get("drilldown") or {}
    exp_id = data.get("exp_id") or ""
    total_eval = int(dd.get("total_evaluated", 0))
    total_fail = int(dd.get("total_failures", dd.get("failure_count", 0)))
    failures = dd.get("failures") or []
    inc = bool(dd.get("incomplete_aggregation"))
    inc_reasons = dd.get("incomplete_reasons") or []
    failure_arms = data.get("failure_arms") or {}
    case_diff = data.get("case_diff") or {}
    has_ab_cases = len(failure_arms) >= 2 and any(
        int(a.get("total_cases") or 0) > 0 for a in failure_arms.values() if isinstance(a, dict)
    )
    diff_strip = ""
    if has_ab_cases:
        cnts = case_diff.get("counts") or {}
        imp_n = int(cnts.get("improvements", 0))
        reg_n = int(cnts.get("regressions", 0))
        per_n = int(cnts.get("persistent_failures", 0))
        diff_strip = (
            '<div class="diff-strip">'
            f'<div class="diff-stat ok"><span class="diff-lbl">{e(t("diff_improvements"))}</span>'
            f'<span class="diff-val">+{e(imp_n)}</span></div>'
            f'<div class="diff-stat bad"><span class="diff-lbl">{e(t("diff_regressions"))}</span>'
            f'<span class="diff-val">-{e(reg_n)}</span></div>'
            f'<div class="diff-stat warn"><span class="diff-lbl">{e(t("diff_persistent"))}</span>'
            f'<span class="diff-val">{e(per_n)}</span></div>'
            "</div>"
        )
    if not total_eval and not total_fail and not failures and not inc and not diff_strip:
        return ""
    inc_alert = ""
    if inc:
        rsn = "; ".join(str(x) for x in inc_reasons[:5])
        inc_alert = f'<div class="alert"><b>{e(t("drill_incomplete"))}</b> {e(rsn)}</div>'
    if not total_fail and not failures:
        ok_b = f'<span class="b ok">{e(t("drill_all_passed", n=total_eval))}</span>'
        hdr = e(t("card_drilldown", n=0))
        return f'<section class="card" id="failures"><h2>{hdr}</h2>{inc_alert}{diff_strip}<p>{ok_b}</p></section>'
    start_n = int(dd.get("showing_start") or (1 if failures else 0))
    end_n = int(dd.get("showing_end") or len(failures))
    show_txt = t("drill_showing", start=start_n, end=end_n, total=total_fail, eval_n=total_eval)
    show_line = f'<p class="sub"><b>{e(show_txt)}</b></p>'
    cols = [
        (t("col_slot"), lambda r: e(r.get("slot"))),
        (t("col_task_ep"), lambda r: f'<code>{e(r.get("id"))}</code>'),
        (t("col_split"), lambda r: badge(r.get("split") or "-", lang=lang)),
        (t("col_detail"), lambda r: e(r.get("detail") or "-"), "wrap"),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 10, tail=True), lang, prop)),
    ]
    open_attr = " open" if (1 <= total_fail <= 5) else ""
    pager = ""
    tot_pg = int(dd.get("total_pages") or 1)
    cur_pg = int(dd.get("page") or 1)
    if tot_pg > 1 and exp_id:
        p_links = []
        base = f"/exp/{exp_id}"
        if cur_pg > 1:
            u_prev = with_lang(f"{base}?fail_page={cur_pg - 1}", lang, prop)
            p_links.append(f'<a class="btn" href="{e(u_prev)}#failures">{e(t("page_prev"))}</a>')
        if cur_pg < tot_pg:
            u_next = with_lang(f"{base}?fail_page={cur_pg + 1}", lang, prop)
            p_links.append(f'<a class="btn" href="{e(u_next)}#failures">{e(t("page_next"))}</a>')
        p_info = e(t("page_info", page=cur_pg, total_pages=tot_pg, total=total_fail))
        pager = f'<div class="pager"><span>{p_info}</span><div class="pager-links">{"".join(p_links)}</div></div>'
    inner = (
        inc_alert + diff_strip + show_line
        + f'<details{open_attr}><summary>{e(t("drill_toggle", n=total_fail))}</summary>'
        + table(failures, cols, t("empty_outputs")) + pager + "</details>"
    )
    return f'<section class="card" id="failures"><h2>{e(t("card_drilldown", n=total_fail))}</h2>{inner}</section>'


def _physical_panels_split(data, lang="en", prop=False):
    """Return (safety_audit_card, trajectory_gallery_card) in user decision order (UX-3)."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    phys = data.get("physical") or {}
    runs = phys.get("runs") or []
    env_specs = data.get("env_specs") or {}
    envs = phys.get("environments") or {}
    bridges = data.get("bridges") or []
    if not (envs or bridges or any(r.get("safety") or r.get("episodes") or r.get("room_messages") for r in runs)):
        return "", ""
    env_cards = []
    for pin in sorted(envs):
        sp = env_specs.get(pin)
        if isinstance(sp, dict) and sp.get("safety"):
            saf = sp["safety"]
            meta = [
                (t("lbl_mode"), b(sp.get("mode"))),
                (t("lbl_simulator"), b((sp.get("simulator") or {}).get("engine"))),
                (t("lbl_embodiment"), e((sp.get("embodiment") or {}).get("kind"))),
                (t("lbl_on_violation"), b(saf.get("on_violation"))),
            ]
            if bridges:
                meta.append((t("lbl_bridges"), " ".join(badge(br, key="phys") for br in bridges)))
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {chips(meta)}</div>')
        elif isinstance(sp, dict) and sp.get("error"):
            env_cards.append(
                f'<div class="row"><span class="b phys">{e(pin)}</span> '
                f'<span class="b bad">{e(sp["error"])}</span></div>'
            )
        else:
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {short(envs[pin])}</div>')
    audit_rows = [r for r in runs if r.get("safety") or r.get("episodes") or r.get("room_messages") is not None]
    cols = [
        (t("col_slot"), lambda r: e(r.get("slot"))),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_intervention"), lambda r: b(r.get("intervention"))),
        (t("col_violations"), lambda r: e((r.get("safety") or {}).get("violation_count", 0)), "num"),
        (t("col_steps"), lambda r: e((r.get("safety") or {}).get("steps_checked", 0)), "num"),
        (t("col_episodes"), lambda r: e((r.get("episodes") or {}).get("count", 0)), "num"),
        (t("col_success"), lambda r: num((r.get("episodes") or {}).get("success_rate"), 3), "num"),
        (t("col_mean_reward"), lambda r: num((r.get("episodes") or {}).get("mean_reward"), 3), "num"),
    ]
    svgs = [r for r in runs if "trajectory.svg" in (r.get("artifacts") or [])][:6]
    gal_card = ""
    if svgs:
        gal_cards = []
        for r in svgs:
            rid = r["run_id"]
            gal_cards.append(
                f'<div class="traj-card"><div class="row"><b>{e(r.get("slot"))}</b> {b(r.get("intervention"))} '
                f'<span class="b ok">{e(t("sha_verified"))}</span> {link("run", rid, e(t("inspect")), lang, prop)}'
                f'</div><img class="traj-img" src="/run/{e(rid)}/artifact/trajectory.svg" alt="trajectory"></div>'
            )
        gal_card = card(t("card_trajectories", n=len(svgs)), '<div class="traj-grid">' + "".join(gal_cards) + "</div>")
    int_badges = " ".join(b(x) for x in (phys.get("interventions") or [])) or DASH
    summ = '<div class="row">' + chips([
        (t("col_intervention"), int_badges),
        (t("col_episodes"), e(phys.get("total_episodes", 0))),
        (t("col_violations"), e(phys.get("total_violations", 0))),
    ]) + "</div>"
    audit_card = card(
        t("card_phys_studio"),
        "".join(env_cards) + summ + table(audit_rows, cols, t("empty_phys")),
        cls="phys-panel",
    )
    return audit_card, gal_card


def _review_summary_panel(data, lang="en"):
    rev = data.get("review")
    if not isinstance(rev, dict):
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    iso = rev.get("isolation") or "unverified_host"
    iso_k = "warn" if rev.get("isolation_unverified") else "ok"
    cand = rev.get("candidate") or {}
    base = rev.get("baseline") or {}
    excl = int((cand.get("denominator") or {}).get("excluded_count") or 0) + int(
        (base.get("denominator") or {}).get("excluded_count") or 0
    )
    reused_v = cand.get("reused_from") or "-"
    indep = cand.get("independent_seeds")
    items = [
        (t("col_verdict"), b(rev.get("verdict") or "inconclusive")),
        (t("col_eval_mode"), b(rev.get("evaluation_mode") or "pre_registered")),
        (t("col_isolation"), b(iso, key=iso_k)),
        (t("rev_excluded"), e(excl)),
        (t("rev_reused"), f"<code>{e(reused_v)}</code> · {e(indep if indep is not None else '-')}"),
    ]
    alerts = ""
    if rev.get("comparability_issues"):
        alerts += f'<div class="alert">{e("; ".join(str(x) for x in rev["comparability_issues"][:5]))}</div>'
    holds = rev.get("prior_hold_conditions") or []
    hold_h = ""
    if holds:
        htxt = "; ".join(
            str(h.get("condition") or h.get("conditions") or h) if isinstance(h, dict) else str(h)
            for h in holds[:4]
        )
        hold_h = f'<p class="sub"><b>{e(t("rev_prior_holds"))}:</b> {e(htxt)}</p>'
    return card(t("card_exp_review"), alerts + f'<div class="row">{chips(items)}</div>' + hold_h)


def render_exp(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    exp_id = data["exp_id"]
    status, compared = data["status"], data["compare"]
    traced, phys = data["trace"], data["physical"]
    rows = data["rows"]
    saved, ov = data.get("saved_overview"), data.get("overview") or {}
    agent_enabled = bool(data.get("agent_enabled"))
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    item_ivs = compared.get("item_intervals") if isinstance(compared.get("item_intervals"), dict) else {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    sa = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    if saved:
        meta_b = f'<span class="b ok">{e(t("ov_author", author=saved.get("author") or "i-agent"))}</span>'
    else:
        meta_b = f'<span class="b info">{e(t("ov_auto"))}</span>'
    act_u = with_lang("/agent", lang, prop)
    csrf_in = csrf_input(data.get("csrf_token"))
    if agent_enabled:
        ov_btn = (
            f'<form method="post" action="{e(act_u)}">{csrf_in}<input type="hidden" name="lang" value="{e(lang)}">'
            f'<input type="hidden" name="action" value="author_overview">'
            f'<input type="hidden" name="exp_id" value="{e(exp_id)}">'
            f'<input type="hidden" name="return_to" value="exp">'
            f'<button class="btn primary" type="submit">{e(t("btn_author_ov"))}</button></form>'
        )
    else:
        ov_btn = f'<a class="btn" href="{e(with_lang("/agent", lang, prop))}">{e(t("btn_author_ov"))}</a>'
    ov_fields = (
        ("background", t("ov_bg")), ("comparison", t("ov_cmp")),
        ("findings", t("ov_find")), ("next_steps", t("ov_next")),
    )
    boxes = "".join(
        f'<div class="ov-box"><h3>{e(lbl)}</h3><p>{fmt_inline(ov.get(k) or "")}</p></div>'
        for k, lbl in ov_fields if ov.get(k)
    )
    ov_html = (
        f'<section class="card hero" id="overview"><div class="ov-head"><div><h2>{e(t("card_overview"))}</h2>'
        f'<div class="row">{meta_b}</div></div>{ov_btn}</div>'
        f'<p class="ov-summary">{fmt_inline(ov.get("summary") or "")}</p>'
        f'<div class="ov-grid">{boxes}</div>{diff_details((saved or {}).get("code_diff"), lang)}</section>'
    )
    metric_raw = str(crit.get("metric") or "")
    metric_lbl = human_metric(metric_raw, lang) if metric_raw else ""
    if crit.get("compare"):
        seed_kind = f" ({e(iv['kind'])})" if iv.get("kind") else ""
        ci_sub = (
            f'{e(t("ci_seed_lbl"))}{seed_kind} [{num(iv.get("low"))}, {num(iv.get("high"))}] · '
            f'n={e(delta.get("n"))} · {e(metric_lbl)}'
        )
        left_arm = str(crit.get("compare")).split(" - ")[0].strip() if " - " in str(crit.get("compare")) else ""
        left_ivs = item_ivs.get(left_arm) or []
        if left_ivs:
            ci_sub += f'<br>{e(t("ci_item_lbl"))} ({e(left_arm)}): {e(_fmt_item_ci_entry(left_ivs[0]))}'
        mkpi = kpi(t("compare_title", cmp=crit.get("compare")), num(delta.get("mean"), sign=True), ci_sub)
    else:
        single_sub = f'n={e(len(sa.get("values") or {}))}'
        s_ivs = item_ivs.get("run") or next(iter(item_ivs.values()), [])
        if s_ivs:
            single_sub += f' · {e(t("ci_item_lbl"))}: {e(_fmt_item_ci_entry(s_ivs[0]))}'
        mkpi = kpi(t("measure_title", metric=metric_lbl), num(sa.get("mean")), single_sub)
    pins = traced.get("specs") or {}
    eval_done = sum(1 for r in rows if r.get("stage") == "eval" and r.get("state") == "ended")
    probs_h = "".join(
        f'<div class="alert"><b>{e(t("lbl_problem"))}</b> {e(p)}</div>'
        for p in (compared.get("problems") or [])
    )
    v_sub = f'{e(t("col_state"))} {b(status["state"])} · {e(t("col_tier"))} {b(compared.get("tier"))}'
    slot_val = f'{e(eval_done)}<span class="sub"> {e(t("evals_of", n=len(status["slots"])))}</span>'
    plan_sub = f'{e(t("lbl_plan"))} {short(status["plan_digest"])}'
    hero = (
        probs_h + '<div class="grid">'
        + kpi(t("kpi_verdict"), b(compared.get("verdict")), v_sub)
        + mkpi
        + kpi(t("kpi_slots_runs"), slot_val, e(t("runs_recorded", n=len(rows))))
        + kpi(t("kpi_specs"), chips((k, e(v)) for k, v in pins.items() if v), plan_sub)
        + "</div>" + ov_html
    )
    arm_int = {
        str(rr.get("slot") or "").split("/", 1)[0]: rr.get("intervention")
        for rr in (phys.get("runs") or []) if rr.get("intervention")
    }
    arm_cols = [
        (t("col_arm"), lambda r: f'<b>{e(r["arm"])}</b>'),
        (t("col_mean"), lambda r: num(r.get("mean")), "num"),
        (t("col_per_seed"), lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
    ]
    if item_ivs:
        arm_cols.append((t("col_item_ci"), lambda r: _fmt_item_ci_cell(item_ivs.get(r["arm"])), "wrap"))
    arm_cols.extend([
        (
            t("col_arm_safety"),
            lambda r: (
                chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items()))
                if r.get("not_judged") else b(arm_int.get(r["arm"], "verified"))
            ),
        ),
        (t("col_tiers"), lambda r: " ".join(b(ti) for ti in r.get("tiers") or [])),
    ])
    arms_rows = [{"arm": n, **a} for n, a in arms.items()]
    completed_runs = sum(1 for r in rows if r.get("state") == "ended")
    if str(compared.get("verdict") or "") == "inconclusive" and completed_runs == 0:
        refusals = [str(r["refusal"]) for r in rows if r.get("refusal")]
        ref_line = (
            f'<p class="sub"><b>{e(t("lbl_refusal"))}:</b> {e("; ".join(refusals[:3]))}</p>'
            if refusals else ""
        )
        callout = (
            f'<div class="callout-info">'
            f'<div class="callout-title">{e(t("callout_unrunnable_title"))}</div>'
            f'<p>{e(t("callout_unrunnable_body"))}</p>{ref_line}'
            f'<pre>autolab-p sim probe &amp;&amp; autolab-p pool status</pre></div>'
        )
        arms_c = card(t("card_arms", metric=metric_lbl or "metric"), callout)
    else:
        arms_c = card(
            t("card_arms", metric=metric_lbl or "metric"),
            arm_chart(arms, metric_lbl or "metric", lang=lang) + table(arms_rows, arm_cols, t("empty_arms")),
        )
    run_cols = [
        (t("col_slot"), lambda r: e(r["slot"])),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_stage_eval"), lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else ""))),
        (t("col_state"), lambda r: b(r["state"], r.get("refusal"))),
        (t("col_label"), lambda r: b(r.get("label"))),
        (t("col_duration"), duration, "num"),
        (t("col_5axes"), axes_dots),
        (t("col_intervention"), lambda r: b(r.get("intervention"))),
        (
            t("col_node_dev"),
            lambda r: f'{e((r.get("binding") or {}).get("node"))} {short((r.get("binding") or {}).get("device"))}',
        ),
    ]
    parent = data.get("problem")
    ask_q = f"실험 {exp_id} 결과 분석해줘" if lang == "ko" else f"Analyze experiment {exp_id}"
    ask_href = with_lang(f"/agent?prompt={quote(ask_q, safe='')}", lang, prop)
    exp_links = (
        f'<span class="export-bar"><span class="muted">{e(t("export_report_lbl"))}</span>'
        f'<a class="btn" href="{e(with_lang(f"/exp/{exp_id}/report?format=md", lang, prop))}">MD</a>'
        f'<a class="btn" href="{e(with_lang(f"/exp/{exp_id}/report?format=csv", lang, prop))}">CSV</a>'
        f'<a class="btn" href="{e(with_lang(f"/exp/{exp_id}/report?format=json", lang, prop))}">JSON</a></span>'
    )
    if parent:
        p_href = with_lang(f"/problem/{parent['problem_id']}", lang, prop)
        p_lbl = t("exp_parent_bar", title=parent["title"], idx=parent["exp_index"], total=parent["experiment_count"])
        cmp_btn = ""
        is_ba = (traced.get("design") or {}).get("kind") == "before_after"
        if int(parent.get("experiment_count") or 0) >= 2 or is_ba:
            c_href = with_lang(f"/problem/{parent['problem_id']}/compare", lang, prop)
            cmp_btn = f'<a class="btn" href="{e(c_href)}">{e(t("home_card_compare"))}</a>'
        pbar = (
            f'<div class="parent-bar"><span>{e(p_lbl)}</span><div class="row">{exp_links}{cmp_btn}'
            f'<a class="btn" href="{e(p_href)}">← {e(t("btn_open_problem"))}</a>'
            f'<a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div></div>'
        )
        crumbs = (("problem", parent["problem_id"], parent["title"]), ("", "", f"#{parent['exp_index']} · {exp_id}"))
    else:
        pbar = (
            f'<div class="row">{exp_links}'
            f'<a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div>'
        )
        crumbs = (("", "", exp_id),)
    run_tbl = f'<div class="legend">{e(t("axes_legend"))}</div>' + table(rows, run_cols, t("empty_runs"))
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'exp <code>{e(exp_id)}</code> · plan_digest <code>{e(status["plan_digest"])}</code> · '
        f'JSON: <a href="/api/exp/{e(exp_id)}">/api/exp/{e(exp_id)}</a></footer>'
    )
    warn_h = corrupt_warnings_html(data.get("corrupt_warnings") or [], lang)
    phys_audit_c, traj_c = _physical_panels_split(data, lang, prop)
    raw_hyp = (traced.get("hypothesis") if isinstance(traced, dict) else "") or ""
    raw_sum = (raw_hyp.strip() or (ov.get("summary") or "").strip())
    clean_sum = raw_sum.replace("**", "").replace("`", "").splitlines()[0].strip() if raw_sum else ""
    short_title = (clean_sum[:58].rsplit(" ", 1)[0] + "…") if len(clean_sum) > 58 else clean_sum
    id_tag = f"#{parent['exp_index']} · {exp_id[-8:]}" if parent else exp_id[-12:]
    page_title = f"{short_title} ({id_tag})" if short_title else t("title_exp", id=exp_id)
    # UX-3 order: 1. Overview -> 2. Arms & Secondary -> 3. Failures & Safety -> 4. Trajectories -> 5. Runs
    body = (
        warn_h + pbar + hero
        + _review_summary_panel(data, lang)
        + arms_c
        + _secondary_and_capabilities_panel(data, lang)
        + _drilldown_panel(data, lang, prop)
        + phys_audit_c
        + traj_c
        + card(t("card_run_matrix", n=len(rows)), run_tbl)
        + render_message_trace_fold(data.get("message_trace"), lang)
        + folded(t("fold_conclusion"), {"conclusion": traced["conclusion"], "reused": traced["reused"]})
        + foot
    )
    return page_title, body, crumbs, "experiments"


def render_run(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    run_id, run, phys_run = data["run_id"], data["run"], data.get("physical") or {}
    bn, env = run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
    axis_cards = '<div class="grid-5">' + "".join(
        f'<div class="axis-card"><div class="label">{e(t(f"axis_{a}"))}</div>{b(run.get(a))}</div>' for a in AXES
    ) + "</div>"
    if data.get("log_error"):
        log_h = f'<p class="muted">{e(t("log_unavailable"))}: {e(data["log_error"])}</p>'
    else:
        lg = data.get("log") or {}
        log_pre = (
            f'<pre>{e(lg["log_tail"])}</pre>'
            if lg.get("log_tail") else f'<p class="muted">{e(t("empty_log"))}</p>'
        )
        log_h = (
            f'<div class="row">{b(lg.get("source"))} <span class="sub">{size_fmt(lg.get("size"))} · '
            f'<a href="/api/run/{e(run_id)}/log">JSON</a></span></div>{log_pre}'
        )
    if data.get("artifacts_error"):
        art_card = card(t("card_artifacts_err"), f'<p class="muted">{e(data["artifacts_error"])}</p>')
    else:
        files = data.get("artifact_files") or []
        previews = data.get("artifact_previews") or []
        art_cols = [
            (t("col_path"), lambda f: f'<code>{e(f["path"])}</code>'),
            (t("col_size"), lambda f: size_fmt(f.get("size")), "num"),
            (t("col_sha256"), lambda f: short(f.get("sha256"), 16)),
            (t("col_status"), lambda f: f'<span class="b ok">{e(t("verified_short"))}</span>'),
            (
                t("col_api"),
                lambda f: f'<a href="/api/run/{e(run_id)}/artifact?path={e(quote(f["path"], safe=""))}">JSON</a>',
            ),
        ]
        art_h = table(files, art_cols, t("empty_outputs"))
        for item in previews:
            p = item["path"]
            if item.get("is_video"):
                art_h += (
                    f'<div class="traj-card"><div class="row"><code>{e(p)}</code> '
                    f'<span class="b ok">{e(t("sha_verified"))}</span></div>'
                    f'<video controls preload="metadata" class="media-vid" '
                    f'src="/run/{e(run_id)}/artifact/{e(p)}"></video></div>'
                )
            elif item.get("is_svg") or item.get("is_image"):
                art_h += (
                    f'<div class="traj-card"><div class="row"><code>{e(p)}</code> '
                    f'<span class="b ok">{e(t("sha_verified"))}</span></div>'
                    f'<img class="traj-img" src="/run/{e(run_id)}/artifact/{e(p)}" alt="{e(p)}"></div>'
                )
            elif item.get("error"):
                art_h += f'<div class="alert">{e(p)}: {e(item["error"])}</div>'
            else:
                inner = (
                    f'<p class="muted">{e(t("binary_art"))}</p>'
                    if item.get("is_binary") else f'<pre>{e(item.get("text") or "")}</pre>'
                )
                art_sum = e(t("preview_art", path=p, size=size_fmt(item.get("size"))))
                art_h += f"<details><summary>{art_sum}</summary>{inner}</details>"
        art_card = card(t("card_artifacts", n=len(files)), art_h)
    traj = phys_run.get("trajectory") or {}
    meta = [
        (t("col_experiment"), link("exp", run.get("exp_id"), lang=lang, prop=prop)),
        (t("col_slot"), e(f"{run.get('slot')} · {run.get('stage')}")),
        (t("prov_env"), badge(traj.get("env_pin"), key="phys") if traj.get("env_pin") else DASH),
        (t("col_node_dev"), e(f"{bn.get('node', '-')} / {bn.get('device', '-')}")),
        (t("prov_bridges"), " ".join(badge(br, key="phys") for br in (env.get("bridges") or [])) or DASH),
        (t("prov_evidence_digest"), short(run.get("evidence_digest"), 20)),
        (t("prov_job_digest"), short(run.get("job_digest"), 20)),
    ]
    alert = (
        f'<div class="alert"><b>{e(t("lbl_refusal"))}</b> {e(run.get("refusal"))}</div>'
        if run.get("refusal") else ""
    )
    v_cnt = (phys_run.get("safety") or {}).get("violation_count", 0)
    kv_cols = [(t("col_field"), lambda r: e(r[0])), (t("col_value"), lambda r: r[1], "wrap")]
    st_sub = f'{e(t("run_label_pfx"))} {b(run.get("label"))} · {e(t("run_tier_pfx"))} {b(run.get("tier"))}'
    body = (
        alert + '<div class="grid">'
        + kpi(t("kpi_state"), b(run.get("state")), st_sub)
        + kpi(t("kpi_duration"), duration(run), f'{e(t("run_exit_pfx"))} {e(run.get("exit_code"))}')
        + kpi(
            t("kpi_primary"), num(first.get("value")),
            f'{e(human_metric(first.get("name"), lang))} · n={e(metrics.get("n"))}',
        )
        + kpi(t("kpi_intervention"), b(run.get("intervention")), f"{e(t('col_violations'))} {e(v_cnt)}")
        + "</div>" + card(t("card_five_axes"), axis_cards)
        + card(t("card_provenance"), table(meta, kv_cols, kind="kv"))
        + card(t("card_logs"), log_h) + art_card
        + folded(t("fold_trace"), run)
        + f'<footer>run_id <code>{e(run_id)}</code> · '
        f'JSON: <a href="/api/run/{e(run_id)}">/api/run/{e(run_id)}</a></footer>'
    )
    crumbs = (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:]))
    return t("title_run", slot=run.get("slot")), body, crumbs, "experiments"
