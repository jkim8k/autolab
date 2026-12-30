"""Pure Studio v0.8 dashboard fragment renderers (Home Resume, 5 Roles & Decisions, Review Compare & Media).

INPUT : Loaded dicts from ui_loader (research_state, decisions, review, regression_cases, media_pairs)
OUTPUT: Pure Zero-JS HTML fragments (native <video controls>, <img>, semantic tables, forms)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 1.1 (1.0: Home/Problem/Compare; 1.1: RoboDojo 2D smoke vs external experimental scope)
"""

from __future__ import annotations

from urllib.parse import quote

from .ui_common import DASH, badge, card, chips, e, link, num, table, tr, when, with_lang

MODULE_VERSION = "1.1"


def _fmt_budget(budget: dict | None, lang: str) -> str:
    if not isinstance(budget, dict) or budget.get("total_seconds") is None:
        return DASH
    rem = budget.get("remaining_seconds")
    tot = budget.get("total_seconds")
    unit = "초" if lang == "ko" else "s"
    txt = f"{rem:.0f}/{tot:.0f}{unit}" if isinstance(rem, (int, float)) else f"{tot:.0f}{unit}"
    return f'<span class="b bad">{e(txt)}</span>' if budget.get("exhausted") else f"<code>{e(txt)}</code>"


def render_home_resume_panel(
    resume_cards: list[dict], attention_failures: list[dict], lang: str = "en", prop: bool = False,
) -> str:
    """Top-of-Home v0.8 panels: Continue Research (baseline/state/budget) & Attention-Required Failures."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    parts: list[str] = []
    if resume_cards:
        def _outcomes_cell(r: dict) -> str:
            o = r.get("outcomes") or {}
            items = [
                ("ok", f"✓ {o.get('success', 0)}"),
                ("warn", f"✗ {o.get('task_failure', 0)}"),
                ("bad" if o.get("infra_error") else "na", f"! {o.get('infra_error', 0)}"),
                ("info" if o.get("pending") else "na", f"… {o.get('pending', 0)}"),
            ]
            return " ".join(f'<span class="b {cls}">{e(lbl)}</span>' for cls, lbl in items)

        def _base_cell(r: dict) -> str:
            ab = r.get("approved_baseline")
            return f"<code>{e(ab)}</code>" if ab else f'<span class="b na">{e(t("unassigned"))}</span>'

        def _prob_link(r: dict) -> str:
            return link("problem", r["problem_id"], e(r.get("title") or r["problem_id"]), lang, prop)

        cols = [
            (t("col_problem"), _prob_link),
            (t("role_approved_baseline"), _base_cell),
            (t("col_state"), lambda r: b(r.get("state"))),
            (t("col_outcomes"), _outcomes_cell),
            (t("col_budget"), lambda r: _fmt_budget(r.get("budget"), lang)),
            (t("col_next_action"), lambda r: f'<code>{e(r.get("next_action") or "-")}</code>'),
        ]
        parts.append(card(t("home_continue_title"), table(resume_cards, cols, t("empty_problems")), cls="hero"))

    if attention_failures:
        def _att_prob(r: dict) -> str:
            if not r.get("problem_id"):
                return DASH
            return link("problem", r["problem_id"], e(r.get("problem_title") or r["problem_id"]), lang, prop)

        def _att_status(r: dict) -> str:
            if r.get("incomplete_aggregation"):
                return b("incomplete", key="warn")
            return b(r.get("verdict") or r.get("state"))

        def _att_link(r: dict) -> str:
            href = with_lang(f"/exp/{r['exp_id']}", lang, prop)
            return f'<a class="btn" href="{e(href)}#failures">{e(t("inspect"))}</a>'

        fcols = [
            (t("col_experiment"), lambda r: link("exp", r["exp_id"], f'<code>{e(r["exp_id"])}</code>', lang, prop)),
            (t("col_problem"), _att_prob),
            (t("col_failures"), lambda r: f'<span class="b bad">{e(r.get("total_failures", 0))}</span>', "num"),
            (t("col_status"), _att_status),
            (t("col_detail"), _att_link),
        ]
        parts.append(card(
            t("home_attention_title", n=len(attention_failures)), table(attention_failures, fcols, t("empty_exps")),
        ))
    return "".join(parts)


def render_robodojo_scope_card(scope: dict | None, lang: str = "en") -> str:
    """Explicitly separate built-in Self-contained 2D example (smoke) from External RoboDojo Adapter (experimental)."""
    if not isinstance(scope, dict):
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    ext = scope.get("external_adapter") or {}
    loc = scope.get("self_contained_2d_example") or {}
    ver_loc = ", ".join(str(x) for x in (ext.get("verified_locally") or ()))
    unver = ", ".join(str(x) for x in (ext.get("unverified_external") or ()))
    lbl_2d = loc.get("label_ko" if lang == "ko" else "label_en") or t("rd_2d_label")
    lbl_ext = ext.get("label_ko" if lang == "ko" else "label_en") or t("rd_ext_label")
    left = (
        f'<div class="traj-card"><div class="row">{b("smoke", key="info")} '
        f'<b>{e(lbl_2d)}</b></div>'
        f'<p class="muted">{e(t("rd_2d_note"))}</p></div>'
    )
    right = (
        f'<div class="traj-card"><div class="row">{b("experimental", key="warn")} '
        f'<b>{e(lbl_ext)}</b></div>'
        f'<p class="muted">{e(t("rd_ext_note"))}</p>'
        f'<div class="sub"><b>verified_on_official_env:</b> <code>false</code> · '
        f'<b>{e(t("rd_verified_local"))}:</b> <code>{e(ver_loc)}</code> · '
        f'<b>{e(t("rd_unverified_ext"))}:</b> <code>{e(unver)}</code></div></div>'
    )
    return card(t("rd_scope_title"), f'<div class="grid-2">{left}{right}</div>')


def render_problem_roles_and_decisions(
    prob: dict,
    decisions_list: list[dict],
    imports_list: list[dict],
    project_runs: list[dict],
    *,
    robodojo_evals: list[dict] | None = None,
    robodojo_scope: dict | None = None,
    manage_enabled: bool = False,
    dec_q: str = "",
    lang: str = "en",
    prop: bool = False,
) -> str:
    """Problem page v0.8 sections: 5 independent role badges, external runs, decision ledger & manage form."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    pid = prob["problem_id"]
    best_obs = prob.get("best_observed")
    best_txt = (
        f'<code>{e(best_obs.get("pin") or best_obs.get("exp_id"))}</code> ({num(best_obs.get("score"), 4)})'
        if isinstance(best_obs, dict) and (best_obs.get("pin") or best_obs.get("exp_id"))
        else f'<span class="muted">{e(t("unassigned"))}</span>'
    )
    lat = prob.get("latest_run")
    lat_txt = (
        link("exp", lat["exp_id"], f'<code>{e(lat["exp_id"][-12:])}</code>', lang, prop)
        if isinstance(lat, dict) and lat.get("exp_id")
        else f'<span class="muted">{e(t("unassigned"))}</span>'
    )
    ab_val = prob.get("approved_baseline")
    ab_html = f"<code>{e(ab_val)}</code>" if ab_val else f'<span class="b na">{e(t("unassigned"))}</span>'
    role_items = [
        (t("role_approved_baseline"), ab_html),
        (t("role_code_parent"), f'<code>{e(prob["code_parent"])}</code>' if prob.get("code_parent") else DASH),
        (t("role_candidate"), f'<code>{e(prob["candidate"])}</code>' if prob.get("candidate") else DASH),
        (t("role_best_observed"), best_txt),
        (t("role_latest_run"), lat_txt),
    ]
    roles_card = card(t("card_five_roles"), f'<div class="row role-bar">{chips(role_items)}</div>', cls="hero")

    ext_card = ""
    ext_rows = []
    for imp in reversed(imports_list or ()):
        rev = imp.get("review") or {}
        prim = rev.get("primary") or {}
        ext_rows.append({
            "id": imp["import_id"], "mode": "post_hoc",
            "label": f"{imp.get('baseline_label')} vs {imp.get('candidate_label')}",
            "metric": prim.get("key") or "-", "delta": prim.get("delta"),
            "verdict": rev.get("verdict") or "inconclusive", "ts": imp.get("ts"),
        })
    for pr in reversed(project_runs or ()):
        rev = pr.get("review") or {}
        prim = rev.get("primary") or {}
        first_m = next(iter((pr.get("metrics") or {}).items()), ("-", None))
        ext_rows.append({
            "id": pr["run_id"], "mode": "pre_registered",
            "label": pr.get("project") or pr["run_id"],
            "metric": prim.get("key") or first_m[0],
            "delta": prim.get("delta") if prim else first_m[1],
            "verdict": rev.get("verdict") if rev else "recorded", "ts": pr.get("ts"),
        })
    if ext_rows:
        ecols = [
            (t("col_run"), lambda r: f'<code>{e(r["id"])}</code>'),
            (t("col_eval_mode"), lambda r: b(r["mode"])),
            (t("col_detail"), lambda r: e(r["label"]), "wrap"),
            (t("col_metric"), lambda r: f'<code>{e(r["metric"])}</code>'),
            (t("col_delta_score"), lambda r: num(r.get("delta"), 4), "num"),
            (t("col_verdict"), lambda r: b(r.get("verdict"))),
            (t("col_created"), lambda r: when(r.get("ts"))),
        ]
        ext_card = card(t("card_external_runs", n=len(ext_rows)), table(ext_rows, ecols, t("empty_runs")))

    rd_card = ""
    is_rd_prob = (
        bool(robodojo_evals)
        or "robodojo" in str(prob.get("template_id") or "").lower()
        or "robodojo" in str(prob.get("benchmark_pin") or "").lower()
    )
    if robodojo_evals:
        def _rd_counts(r: dict) -> str:
            c = r.get("episode_counts") or {}
            comp, tot = c.get("completed", 0), c.get("total", 0)
            return f'{comp}/{tot} (fail {c.get("task_failure", 0)}, err {c.get("infra_error", 0)})'

        rd_cols = [
            ("eval_id", lambda r: f'<code>{e(r.get("eval_id"))}</code>'),
            (t("col_status"), lambda r: b(r.get("adapter_status") or "experimental", key="warn")),
            ("official_env", lambda r: f'<code>{e(str(bool(r.get("verified_on_official_env"))).lower())}</code>'),
            ("raw_episode_mean", lambda r: num(r.get("raw_episode_mean"), 4), "num"),
            ("benchmark_weighted_mean", lambda r: num(r.get("benchmark_weighted_mean"), 4), "num"),
            (t("col_runs"), _rd_counts),
            (t("col_created"), lambda r: when(r.get("ts"))),
        ]
        rd_card = card(
            t("rd_evals_title", n=len(robodojo_evals)),
            table(list(reversed(robodojo_evals)), rd_cols, t("empty_runs")),
        )
    if is_rd_prob and robodojo_scope:
        rd_card += render_robodojo_scope_card(robodojo_scope, lang=lang)

    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    reset_u = with_lang(f"/problem/{pid}", lang, prop)
    dec_search = (
        f'<form class="searchbar" method="get" action="/problem/{e(pid)}#decisions">{lang_in}'
        f'<input type="search" name="q" value="{e(dec_q)}" placeholder="{e(t("dec_search_ph"))}">'
        f'<button type="submit">{e(t("btn_filter"))}</button>'
        f'<a class="reset" href="{e(reset_u)}#decisions">{e(t("btn_reset"))}</a></form>'
    )

    def _dec_act(r: dict) -> str:
        act = r.get("action")
        key = "ok" if act == "adopt" else ("warn" if act == "hold" else "bad")
        return b(act, key=key)

    def _dec_base(r: dict) -> str:
        prev_b = e(r.get("previous_baseline") or "none")
        new_b = e(r.get("new_baseline") or "none")
        return f"<code>{prev_b}</code> → <code>{new_b}</code>"

    def _dec_exp(r: dict) -> str:
        if not r.get("exp_id"):
            return DASH
        return link("exp", r["exp_id"], f'<code>{e(r["exp_id"][-10:])}</code>', lang, prop)

    dcols = [
        (t("col_action"), _dec_act),
        (t("col_pin"), lambda r: f'<code>{e(r.get("target_pin") or "-")}</code>'),
        (t("col_baseline_change"), _dec_base),
        (t("col_reason"), lambda r: e(r.get("reason") or "-"), "wrap"),
        (t("col_conditions"), lambda r: e("; ".join(r.get("conditions") or ())) or DASH, "wrap"),
        (t("col_experiment"), _dec_exp),
        (t("col_created"), lambda r: when(r.get("ts"))),
    ]
    exps = prob.get("experiments") or []
    if manage_enabled:
        exp_opts = "".join(
            f'<option value="{e(r["exp_id"])}">#{e(r["index"])} · {e(r["exp_id"][-12:])}</option>'
            for r in reversed(exps)
        )
        cur_base = prob.get("approved_baseline") or "none"
        dec_form = (
            f'<form class="dec-form" method="post" action="{e(with_lang(f"/problem/{pid}/decide", lang, prop))}">'
            f'{lang_in}<input type="hidden" name="expected_baseline" value="{e(cur_base)}">'
            f'<h3>{e(t("dec_form_title"))}</h3><div class="row">'
            f'<select name="action" required><option value="adopt">{e(t("act_adopt"))}</option>'
            f'<option value="hold">{e(t("act_hold"))}</option>'
            f'<option value="reject">{e(t("act_reject"))}</option></select>'
            f'<select name="exp_id" required>{exp_opts}</select>'
            f'<input type="text" name="target_pin" placeholder="{e(t("dec_pin_ph"))}">'
            f'<input type="text" name="reason" placeholder="{e(t("dec_reason_ph"))}" required>'
            f'<input type="text" name="conditions" placeholder="{e(t("dec_cond_ph"))}">'
            f'<button class="btn primary" type="submit">{e(t("btn_record_decision"))}</button></div></form>'
        ) if exps else f'<p class="muted">{e(t("prob_no_exps"))}</p>'
    else:
        dec_form = f'<p class="muted">{e(t("dec_ro_hint"))}</p>'
    dec_card = (
        f'<section class="card" id="decisions"><h2>{e(t("dec_section_title", n=len(decisions_list)))}</h2>'
        + dec_search + table(list(reversed(decisions_list)), dcols, t("empty_decisions")) + dec_form + "</section>"
    )
    return roles_card + ext_card + rd_card + dec_card


def _media_tag(run_id: str, rel_path: str, kind: str) -> str:
    url = f"/run/{quote(run_id, safe='')}/artifact/{quote(rel_path, safe='/')}"
    if kind == "video":
        return f'<video controls preload="metadata" class="media-vid" src="{e(url)}"></video>'
    return f'<img class="traj-img" src="{e(url)}" alt="{e(rel_path)}">'


def render_compare_review_and_regressions(
    review_doc: dict | None,
    regressions_only: bool,
    regression_cases: list[dict],
    all_cases: list[dict],
    media_pairs: list[dict],
    pid: str,
    aid: str,
    bid: str,
    lang: str = "en",
    prop: bool = False,
) -> str:
    """Render single-source autolab.review.v1 comparison table, regression filter & side-by-side media."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    out_parts: list[str] = []

    if review_doc:
        mode = review_doc.get("evaluation_mode") or "pre_registered"
        iso = review_doc.get("isolation") or "unverified_host"
        head_chips = [
            (t("col_verdict"), b(review_doc.get("verdict"))),
            (t("col_eval_mode"), b(mode)),
            (t("col_isolation"), b(iso, key="warn" if review_doc.get("isolation_unverified") else "ok")),
            ("review_id", f'<code>{e(review_doc.get("review_id") or "-")}</code>'),
        ]
        alerts = ""
        if not review_doc.get("comparable", True):
            issues = ", ".join(review_doc.get("comparability_issues") or ())
            alerts += f'<div class="alert"><b>{e(t("cmp_not_comparable"))}</b> {e(issues)}</div>'
        if review_doc.get("constraint_violations"):
            vtxt = "; ".join(
                f"{v.get('metric')} {v.get('kind')}={v.get('limit')} (got {v.get('observed')})"
                for v in review_doc["constraint_violations"]
            )
            alerts += f'<div class="alert"><b>{e(t("b_constraint_violated"))}</b> {e(vtxt)}</div>'
        if review_doc.get("exploratory_intersection"):
            ei = review_doc["exploratory_intersection"]
            exp_note = t("cmp_exploratory_note", common=ei.get("common_count", 0), exp=ei.get("expected_count", 0))
            alerts += f'<p class="muted">{e(exp_note)}</p>'

        def _rel_cell(r: dict) -> str:
            if r.get("relative_delta") is None:
                return f'<span class="b na">{e(r.get("relative_delta_note") or "-")}</span>'
            return e(f"{r['relative_delta']:+.2%}")

        def _dir_cell(r: dict) -> str:
            return e("↑ max" if r.get("direction") == "max" else "↓ min")

        def _out_cell(r: dict) -> str:
            lbl = r.get("outcome_label") or "inconclusive"
            sym = r.get("symbol") or "?"
            return f'{b(lbl)} <code>{e(sym)}</code>'

        def _m_cell(r: dict) -> str:
            unit_h = f' <span class="muted">({e(r["unit"])})</span>' if r.get("unit") else ""
            return f'<b>{e(r.get("key"))}</b>{unit_h}'

        rcols = [
            (t("col_metric"), _m_cell),
            (t("col_direction"), _dir_cell),
            (t("cmp_select_a"), lambda r: num(r.get("baseline"), 4), "num"),
            (t("cmp_select_b"), lambda r: num(r.get("candidate"), 4), "num"),
            (t("cmp_delta"), lambda r: num(r.get("delta"), 4, sign=True), "num"),
            (t("col_rel_change"), _rel_cell, "num"),
            (t("col_verdict"), _out_cell),
        ]
        out_parts.append(card(
            t("card_review_kernel"),
            f'<div class="row">{chips(head_chips)}</div>' + alerts
            + table(review_doc.get("metrics") or (), rcols, t("empty_arms")),
            cls="hero",
        ))

    # Regression filter bar & case comparison table
    base_u = f"/problem/{pid}/compare?a={quote(aid, safe='')}&b={quote(bid, safe='')}"
    all_href = with_lang(base_u, lang, prop)
    reg_href = with_lang(base_u + "&regressions=1", lang, prop)
    cls_all = "on" if not regressions_only else ""
    cls_reg = "on" if regressions_only else ""
    fbar = (
        '<div class="filters">'
        f'<a class="{cls_all}" href="{e(all_href)}">{e(t("cmp_all_cases", n=len(all_cases)))}</a>'
        f'<a class="{cls_reg}" href="{e(reg_href)}">{e(t("cmp_regressions_only", n=len(regression_cases)))}</a>'
        "</div>"
    )
    shown_cases = regression_cases if regressions_only else all_cases[:40]
    if all_cases or regression_cases:
        def _run_links(r: dict, side: str) -> str:
            rid = r.get(f"{side}_run_id")
            if not rid:
                return DASH
            out = link("run", rid, e(t("col_logs")), lang, prop)
            if r.get(f"{side}_has_trajectory"):
                out += f' · <a href="/run/{e(quote(rid, safe=""))}/artifact/trajectory.svg">SVG</a>'
            return out

        ccols = [
            (t("col_task_ep"), lambda r: f'<code>{e(r["case_id"])}</code>'),
            (t("cmp_select_a"), lambda r: b("success" if r.get("baseline_passed") else "failure")),
            (t("cmp_select_b"), lambda r: b("success" if r.get("candidate_passed") else "failure")),
            (t("col_detail"), lambda r: e(r.get("candidate_detail") or "-"), "wrap"),
            (f"{t('cmp_select_a')} {t('col_logs')}", lambda r: _run_links(r, "baseline")),
            (f"{t('cmp_select_b')} {t('col_logs')}", lambda r: _run_links(r, "candidate")),
        ]
        tot_cases = len(regression_cases if regressions_only else all_cases)
        out_parts.append(card(
            t("card_case_compare", shown=len(shown_cases), total=tot_cases),
            fbar + table(shown_cases, ccols, t("empty_regressions")),
        ))

    # Side-by-side media comparison for matching case IDs
    if media_pairs:
        blocks: list[str] = []
        for pair in media_pairs[:8]:
            cid = pair["case_id"]
            b_m, c_m = pair.get("baseline_media"), pair.get("candidate_media")
            b_h = (
                _media_tag(b_m["run_id"], b_m["path"], b_m["kind"])
                if b_m else f'<p class="muted">{e(t("cmp_no_media_side"))}</p>'
            )
            c_h = (
                _media_tag(c_m["run_id"], c_m["path"], c_m["kind"])
                if c_m else f'<p class="muted">{e(t("cmp_no_media_side"))}</p>'
            )
            blocks.append(
                f'<div class="media-pair"><h3><code>{e(cid)}</code></h3><div class="grid-2">'
                f'<div class="traj-card"><div class="row"><b>{e(t("cmp_select_a"))}</b></div>{b_h}</div>'
                f'<div class="traj-card"><div class="row"><b>{e(t("cmp_select_b"))}</b></div>{c_h}</div>'
                "</div></div>"
            )
        out_parts.append(card(t("card_media_compare", n=len(media_pairs)), "".join(blocks)))
    return "".join(out_parts)
