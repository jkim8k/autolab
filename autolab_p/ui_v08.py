"""Pure Studio v4.0 UX fragment renderers (Home attention, Problem slim header/subtabs/decisions, Compare kernel).

INPUT : Loaded dicts from ui_loader (research_state, decisions, review, regression_cases, media_pairs)
OUTPUT: Pure Zero-JS, human-friendly HTML fragments (ZERO raw snake_case, native <video controls>, semantic tables)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 2.0 (2.0: Studio v4.0 clean-room friendly UX — 1-line attention, slim header, subtabs, unified compare)
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from .ui_common import (
    DASH, badge, can_compare, card, chips, csrf_input, delta_bar, e, human_metric, is_finite_num,
    link, num, render_message_trace_fold, short, table, tr, when, with_lang,
)

MODULE_VERSION = "2.0"


def fmt_budget(budget: dict | None, lang: str) -> str:
    if not isinstance(budget, dict) or not is_finite_num(budget.get("total_seconds")):
        return ""
    rem, tot = budget.get("remaining_seconds"), budget["total_seconds"]
    unit = "초" if lang == "ko" else "s"
    txt = f"{rem:.0f}/{tot:.0f}{unit}" if is_finite_num(rem) else f"{tot:.0f}{unit}"
    return f'<span class="b bad">{e(txt)}</span>' if budget.get("exhausted") else e(txt)


def human_next_action(code: str | None, lang: str) -> str:
    raw = str(code or "").strip()
    if not raw:
        return tr(lang, "na_ready_for_candidate")
    key = f"na_{raw}"
    val = tr(lang, key)
    return val if val != key else raw.replace("_", " ").capitalize()


def _human_issue(issue: str, lang: str) -> str:
    raw = str(issue or "").strip()
    head, _, rest = raw.partition(":")
    key = f"issue_{head.strip()}"
    val = tr(lang, key)
    if val != key:
        return f"{val} ({rest.strip()})" if rest.strip() else val
    return raw.replace("_", " ")


def _human_rd_check(code: str, lang: str) -> str:
    key = f"rd_chk_{code}"
    val = tr(lang, key)
    return val if val != key else str(code).replace("_", " ")


def render_home_attention_strip(
    resume_cards: list[dict], attention_failures: list[dict], lang: str = "en", prop: bool = False,
) -> str:
    """Thin conditional 1-line strip on Home (rendered ONLY when failures or interrupted jobs actually exist)."""
    t = lambda k, **kw: tr(lang, k, **kw)
    pills: list[str] = []
    seen_pids: set[str] = set()
    for r in attention_failures or ():
        pid = r.get("problem_id") or ""
        title = (r.get("problem_title") or pid or r.get("exp_id") or "")[:36]
        href = with_lang(f"/exp/{r['exp_id']}", lang, prop) + "#failures"
        if r.get("incomplete_aggregation"):
            lbl = t("att_strip_incomplete", title=title)
        else:
            lbl = t("att_strip_fail", title=title, n=r.get("total_failures", 0))
        pills.append(f'<a class="att-pill" href="{e(href)}">{e(lbl)} →</a>')
        if pid:
            seen_pids.add(pid)
    for r in resume_cards or ():
        if r.get("state") == "interrupted" and r.get("problem_id") not in seen_pids:
            pid = r["problem_id"]
            title = (r.get("title") or pid)[:36]
            href = with_lang(f"/problem/{pid}", lang, prop)
            lbl = t("att_strip_interrupted", title=title, n=r.get("eligible_to_resume", 0))
            pills.append(f'<a class="att-pill" href="{e(href)}">{e(lbl)} →</a>')
    if not pills:
        return ""
    return f'<div class="attention-strip"><b>{e(t("att_strip_prefix"))}</b>{"".join(pills[:6])}</div>'


def render_robodojo_scope_inner(scope: dict | None, lang: str = "en") -> str:
    """Human-friendly RoboDojo scope checklist (keeps honest 2D smoke + experimental + verified_on_official_env)."""
    if not isinstance(scope, dict):
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    ext = scope.get("external_adapter") or {}
    loc = scope.get("self_contained_2d_example") or {}
    lbl_2d = loc.get("label_ko" if lang == "ko" else "label_en") or t("rd_2d_label")
    lbl_ext = ext.get("label_ko" if lang == "ko" else "label_en") or t("rd_ext_label")
    ver_items = "".join(
        f'<li><span class="sdot ok"></span><span>{e(_human_rd_check(x, lang))}</span></li>'
        for x in (ext.get("verified_locally") or ())
    )
    unver_items = "".join(
        f'<li><span class="sdot na"></span><span>{e(_human_rd_check(x, lang))}</span></li>'
        for x in (ext.get("unverified_external") or ())
    )
    left = (
        f'<div class="traj-card"><div class="row">{b("smoke", key="info")} '
        f'<b>{e(lbl_2d)}</b></div><p class="muted">{e(t("rd_2d_note"))}</p></div>'
    )
    right = (
        f'<div class="traj-card"><div class="row">{b("experimental", key="warn")} <b>{e(lbl_ext)}</b></div>'
        f'<p class="muted">{e(t("rd_ext_note"))}</p>'
        f'<div class="sub"><b>{e(t("rd_official_status_lbl"))}</b> {e(t("rd_official_unverified"))}</div>'
        f'<div class="sub"><b>{e(t("rd_verified_local"))}</b></div><ul class="check-list">{ver_items}</ul>'
        f'<div class="sub"><b>{e(t("rd_unverified_ext"))}</b></div><ul class="check-list">{unver_items}</ul></div>'
    )
    return f'<div class="grid-2">{left}{right}</div>'


def render_robodojo_scope_fold(scope: dict | None, lang: str = "en") -> str:
    """Collapsible <details> RoboDojo verification scope (used on /templates)."""
    inner = render_robodojo_scope_inner(scope, lang=lang)
    return f'<details><summary>{e(tr(lang, "tpl_fold_rd"))}</summary>{inner}</details>' if inner else ""


def is_robodojo_problem(prob: dict, robodojo_evals: list[dict] | None = None) -> bool:
    return bool(
        robodojo_evals or "robodojo" in str(prob.get("template_id") or "").lower()
        or "robodojo" in str(prob.get("benchmark_pin") or "").lower()
    )


def render_problem_header(
    prob: dict, resume_state: dict | None, robodojo_scope: dict | None,
    robodojo_evals: list[dict] | None, lang: str = "en", prop: bool = False,
) -> str:
    """Slim 1-card Problem workspace header: badges, 1-line goal, 4-cell status strip & folded technical details."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    pid, is_phys = prob["problem_id"], prob.get("domain") == "physical"
    rst = resume_state or {}
    exps = prob.get("experiments") or []

    # Top eyebrow: quiet typographic metadata + at most 1 status tag (anti-AI-slop)
    eyebrow_parts = [e(t("domain_physical" if is_phys else "domain_non_physical"))]
    if is_robodojo_problem(prob, robodojo_evals) and not robodojo_evals:
        eyebrow_parts.append(e(t("rd_2d_label")))
    if prob.get("auto_synthesized"):
        eyebrow_parts.append(e(t("prob_cli_grouped")))
    eyebrow_badge = b("experimental", key="warn") if robodojo_evals else ""
    eyebrow_h = (
        f'<div class="eyebrow-row"><span class="eyebrow">{" · ".join(eyebrow_parts)}</span>'
        f'{eyebrow_badge}</div>'
    )

    ab = prob.get("approved_baseline")
    best_dev = prob.get("best_dev_candidate") or ((prob.get("champion") or {}).get("executor"))
    next_par = prob.get("next_parent") or ab or best_dev or prob.get("code_parent")
    dec_href = with_lang(f"/problem/{pid}?tab=decisions", lang, prop)
    p1_val = (
        f'<a href="{e(dec_href)}"><code>{e(ab)}</code></a>'
        if ab else f'<span class="muted">{e(t("unassigned"))}</span>'
    )
    p1_sub = (
        e(t("ptr_approved_desc")) if ab
        else f'<a href="{e(dec_href)}">{e(t("cta_set_baseline"))}</a>'
    )
    p2_val = f'<code>{e(best_dev)}</code>' if best_dev else DASH
    p3_val = f'<code>{e(next_par)}</code>' if next_par else DASH
    ptr_strip = (
        '<div class="pointer-strip">'
        f'<div class="ptr-cell ptr-approved{" assigned" if ab else ""}">'
        f'<div class="ptr-head"><span class="sdot {"ok" if ab else "warn"}"></span>'
        f'<span>{e(t("ptr_approved_baseline"))}</span></div>'
        f'<div class="ptr-val">{p1_val}</div>'
        f'<div class="ptr-desc">{p1_sub}</div></div>'
        f'<div class="ptr-cell ptr-dev">'
        f'<div class="ptr-head"><span class="sdot info"></span>'
        f'<span>{e(t("ptr_best_dev"))}</span></div>'
        f'<div class="ptr-val">{p2_val}</div>'
        f'<div class="ptr-desc">{e(t("ptr_best_dev_desc"))}</div></div>'
        f'<div class="ptr-cell ptr-parent">'
        f'<div class="ptr-head"><span class="sdot na"></span>'
        f'<span>{e(t("ptr_next_parent"))}</span></div>'
        f'<div class="ptr-val">{p3_val}</div>'
        f'<div class="ptr-desc">{e(t("ptr_next_parent_desc"))}</div></div>'
        "</div>"
    )

    champ = prob.get("champion")
    if champ:
        cs = num(champ["score"], 4, sign=bool(champ.get("score_is_delta")))
        c2_val = f'#{champ["index"]} · {cs} <span class="b ok">{e(t("prob_champ_badge"))}</span>'
        ho, gap = champ.get("held_out_score"), champ.get("generalization_gap")
        if is_finite_num(ho):
            g_s = f" · {t('chip_gap')} {gap:+.3f}" if is_finite_num(gap) else ""
            c2_sub = e(f"{t('chip_held_out')} {ho:.3f}{g_s}")
        else:
            c2_sub = link("exp", champ["exp_id"], e(t("inspect")), lang, prop)
    else:
        c2_val, c2_sub = DASH, e(t("prob_no_exps"))

    c1_val = e(t("home_exp_count", n=len(exps)))
    c1_sub = (
        f'<a href="{e(dec_href)}">{e(t("hdr_manage_decisions"))}</a>'
        if exps else e(t("prob_no_exps"))
    )

    # Cell 3: Run Status & Outcomes
    st_val = rst.get("state") or ("done" if exps else "idle")
    out = rst.get("outcomes") or {}
    ok_n, fail_n, inf_n = out.get("success", 0), out.get("task_failure", 0), out.get("infra_error", 0)
    pend_n = out.get("pending", 0)
    bgt = fmt_budget(rst.get("budget"), lang)
    c3_val = b(st_val) + (f" · {bgt}" if bgt else "")
    if st_val == "interrupted" and rst.get("eligible_to_resume"):
        c3_sub = e(t("hdr_interrupted_resume", n=rst["eligible_to_resume"]))
    elif inf_n > 0:
        c3_sub = e(t("hdr_outcomes_infra", ok=ok_n, fail=fail_n, infra=inf_n))
    elif ok_n or fail_n:
        c3_sub = e(t("hdr_outcomes_summary", ok=ok_n, fail=fail_n))
    elif pend_n:
        c3_sub = e(t("hdr_outcomes_pending", n=pend_n))
    else:
        c3_sub = e(t("prob_child_list", n=len(exps)))

    # Cell 4: Friendly Next Recommended Step + contextual CTA
    na_code = rst.get("next_action") or ("review_comparison" if exps else "ready_for_candidate")
    c4_val = e(human_next_action(na_code, lang))
    if can_compare(exps) and na_code == "review_comparison":
        cmp_u = with_lang(f"/problem/{pid}/compare", lang, prop)
        c4_sub = f'<a href="{e(cmp_u)}">{e(t("cta_compare_now"))}</a>'
    elif exps and not ab:
        c4_sub = f'<a href="{e(dec_href)}">{e(t("cta_set_baseline"))}</a>'
    else:
        ag_u = with_lang(f"/problem/{pid}?tab=agent", lang, prop)
        c4_sub = f'<a href="{e(ag_u)}">{e(t("cta_try_hypothesis"))}</a>'

    strip = (
        '<div class="status-strip-4">'
        f'<div class="status-cell"><div class="lbl-sm">{e(t("hdr_best"))}</div>'
        f'<div class="val-sm">{c2_val}</div><div class="sub-sm">{c2_sub}</div></div>'
        f'<div class="status-cell"><div class="lbl-sm">{e(t("hdr_status"))}</div>'
        f'<div class="val-sm">{c3_val}</div><div class="sub-sm">{c3_sub}</div></div>'
        f'<div class="status-cell"><div class="lbl-sm">{e(t("hdr_activity"))}</div>'
        f'<div class="val-sm">{c1_val}</div><div class="sub-sm">{c1_sub}</div></div>'
        f'<div class="status-cell"><div class="lbl-sm">{e(t("hdr_next"))}</div>'
        f'<div class="val-sm">{c4_val}</div><div class="sub-sm">{c4_sub}</div></div>'
        "</div>"
    )

    # Folded technical pins & RoboDojo verification scope
    pins = []
    if prob.get("benchmark_pin"):
        pins.append((t("prob_bm_fixed"), f'<code>{e(prob["benchmark_pin"])}</code>'))
    if prob.get("environment_pin"):
        pins.append((t("prob_env_pin"), f'<code>{e(prob["environment_pin"])}</code>'))
    if prob.get("workspace_dir"):
        ws_p = Path(prob["workspace_dir"])
        pins.append((t("prob_ws_linked"), f'<code title="{e(str(ws_p))}">{e(ws_p.parent.name)}/{e(ws_p.name)}</code>'))
    fold_body = f'<div class="row">{chips(pins)}</div>' if pins else ""
    if is_robodojo_problem(prob, robodojo_evals) and robodojo_scope:
        fold_body += render_robodojo_scope_inner(robodojo_scope, lang=lang)
    fold_h = (
        f'<details><summary>{e(t("hdr_pins_fold"))}</summary>{fold_body}</details>'
        if fold_body else ""
    )

    desc_p = f'<p class="muted">{e(prob["description"])}</p>' if prob.get("description") else ""
    inner = (
        f'{eyebrow_h}'
        f'<p class="ov-summary">{e(prob.get("goal") or "")}</p>{desc_p}{ptr_strip}{strip}{fold_h}'
    )
    return card("", inner, cls="hero")


def render_problem_subtabs(
    pid: str, active_tab: str, exp_count: int, dec_count: int,
    lang: str = "en", prop: bool = False, *, can_cmp: bool | None = None,
) -> str:
    """Zero-JS URL underline sub-tab bar for /problem/<id>: Overview | Compare | Decisions | Hypotheses."""
    t = lambda k, **kw: tr(lang, k, **kw)
    ov_href = with_lang(f"/problem/{pid}", lang, prop)
    dec_href = with_lang(f"/problem/{pid}?tab=decisions", lang, prop)
    ag_href = with_lang(f"/problem/{pid}?tab=agent", lang, prop)
    allow_cmp = (exp_count >= 2) if can_cmp is None else bool(can_cmp)
    if allow_cmp:
        cmp_h = f'<a href="{e(with_lang(f"/problem/{pid}/compare", lang, prop))}">{e(t("subtab_compare"))}</a>'
    else:
        cmp_h = f'<span class="disabled" title="{e(t("cmp_empty"))}">{e(t("subtab_compare"))}</span>'
    return (
        '<nav class="subtabs" aria-label="Problem sections">'
        f'<a class="{"on" if active_tab == "overview" else ""}" href="{e(ov_href)}">'
        f'{e(t("subtab_overview_lbl"))}<span class="tab-cnt">{e(exp_count)}</span></a>'
        f"{cmp_h}"
        f'<a class="{"on" if active_tab == "decisions" else ""}" href="{e(dec_href)}">'
        f'{e(t("subtab_decisions_lbl"))}<span class="tab-cnt">{e(dec_count)}</span></a>'
        f'<a class="{"on" if active_tab == "agent" else ""}" href="{e(ag_href)}">'
        f'{e(t("subtab_agent"))}</a>'
        "</nav>"
    )


def render_external_runs_cards(
    imports_list: list[dict], project_runs: list[dict], robodojo_evals: list[dict], lang: str = "en",
) -> str:
    """Render external project runs, post-hoc imports (with regressions/media), and RoboDojo adapter runs."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    parts: list[str] = []
    ext_rows, ext_regs, ext_media = [], [], []
    for imp in reversed(imports_list or ()):
        rev, prim = imp.get("review") or {}, (imp.get("review") or {}).get("primary") or {}
        ext_rows.append({
            "id": imp["import_id"], "mode": "post_hoc",
            "label": f"{imp.get('baseline_label')} vs {imp.get('candidate_label')}",
            "metric": prim.get("key") or "-", "delta": prim.get("delta"),
            "verdict": rev.get("verdict") or "inconclusive", "ts": imp.get("ts"),
        })
        ext_regs.extend({**r, "src": imp["import_id"]} for r in (imp.get("regressions") or ()))
        med = imp.get("media") if isinstance(imp.get("media"), dict) else {}
        for side in ("baseline", "candidate"):
            for item in med.get(side) or ():
                if isinstance(item, dict) and item.get("name"):
                    ext_media.append((imp["import_id"], side, item["name"]))
    for pr in reversed(project_runs or ()):
        rev, prim = pr.get("review") or {}, (pr.get("review") or {}).get("primary") or {}
        first_m = next(iter((pr.get("metrics") or {}).items()), ("-", None))
        ext_rows.append({
            "id": pr["run_id"], "mode": "pre_registered", "label": pr.get("project") or pr["run_id"],
            "metric": prim.get("key") or first_m[0], "delta": prim.get("delta") if prim else first_m[1],
            "verdict": rev.get("verdict") if rev else "recorded", "ts": pr.get("ts"),
        })
        ext_regs.extend({**r, "src": pr["run_id"]} for r in (pr.get("regressions") or ()))
    if ext_rows:
        ecols = [
            (t("col_run"), lambda r: f'<code>{e(r["id"])}</code>'),
            (t("col_eval_mode"), lambda r: b(r["mode"])),
            (t("col_detail"), lambda r: e(r["label"]), "wrap"),
            (t("col_metric"), lambda r: e(human_metric(r["metric"], lang))),
            (t("col_delta_score"), lambda r: num(r.get("delta"), 4), "num"),
            (t("col_verdict"), lambda r: b(r.get("verdict"))),
            (t("col_created"), lambda r: when(r.get("ts"))),
        ]
        extra = ""
        if ext_regs:
            rcols = [
                (t("col_run"), lambda r: f'<code>{e(r["src"])}</code>'),
                (t("col_task_ep"), lambda r: f'<code>{e(r.get("case_id"))}</code>'),
                (t("col_detail"), lambda r: e(r.get("candidate_detail") or "-"), "wrap"),
            ]
            r_hdr = f'<h3>{e(t("ext_regressions_lbl", n=len(ext_regs)))}</h3>'
            extra += r_hdr + table(ext_regs[:25], rcols, t("empty_regressions"))
        if ext_media:
            m_items = []
            for iid, side, name in ext_media[:6]:
                url = f"/import/{quote(iid, safe='')}/media/{quote(side, safe='')}/{quote(name, safe='')}"
                suf = Path(name).suffix.lower()
                tag = (
                    f'<video controls preload="metadata" class="media-vid" src="{e(url)}"></video>'
                    if suf in (".mp4", ".webm", ".mov") else f'<img class="traj-img" src="{e(url)}" alt="{e(name)}">'
                )
                m_items.append(
                    f'<div class="traj-card"><div class="row"><b>{e(side)}</b> '
                    f'<code>{e(name)}</code></div>{tag}</div>'
                )
            extra += f'<div class="traj-grid">{"".join(m_items)}</div>'
        parts.append(card(t("card_external_runs", n=len(ext_rows)), table(ext_rows, ecols, t("empty_runs")) + extra))

    if robodojo_evals:
        def _rd_counts(r: dict) -> str:
            c = r.get("episode_counts") if isinstance(r.get("episode_counts"), dict) else {}
            ok_c, tot_c, f_c = e(c.get("completed", 0)), e(c.get("total", 0)), e(c.get("task_failure", 0))
            return f'{ok_c}/{tot_c} ({e(t("rd_fail_lbl"))} {f_c})'

        def _rd_off(r: dict) -> str:
            return b("verified" if bool(r.get("verified_on_official_env")) else "unverified")

        rd_cols = [
            (t("rd_col_eval_id"), lambda r: f'<code>{e(r.get("eval_id"))}</code>'),
            (t("col_status"), lambda r: b(r.get("adapter_status") or "experimental", key="warn")),
            (t("rd_col_official_env"), _rd_off),
            (t("rd_col_raw_mean"), lambda r: num(r.get("raw_episode_mean"), 4), "num"),
            (t("rd_col_weighted_mean"), lambda r: num(r.get("benchmark_weighted_mean"), 4), "num"),
            (t("rd_col_episodes"), _rd_counts),
            (t("col_created"), lambda r: when(r.get("ts"))),
        ]
        parts.append(card(
            t("rd_evals_title", n=len(robodojo_evals)),
            table(list(reversed(robodojo_evals)), rd_cols, t("empty_runs")),
        ))
    return "".join(parts)


def render_certifications_card(certifications: list[dict] | None, lang: str = "en") -> str:
    """Render read-only external final_certification records (never fed back into agent prompts)."""
    if not certifications:
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    cols = [
        (t("cert_col_id"), lambda r: f'<code>{e(r.get("cert_id"))}</code>'),
        (t("col_status"), lambda r: b(r.get("status"))),
        (t("cert_col_candidate"), lambda r: f'<code>{e(r.get("candidate_pin") or "-")}</code>'),
        (t("col_verdict"), lambda r: b(r.get("verdict") or r.get("review_verdict"))),
        (t("cert_col_cand_score"), lambda r: num(r.get("candidate_score"), 4), "num"),
        (t("cert_col_base_score"), lambda r: num(r.get("baseline_score"), 4), "num"),
        (t("col_delta_score"), lambda r: num(r.get("delta"), 4, sign=True), "num"),
        (t("col_digest"), lambda r: short(r.get("cert_digest"), 14)),
    ]
    rows = list(reversed(certifications))
    return card(
        t("card_certifications", n=len(rows)),
        f'<p class="guide-line">{e(t("cert_guide"))}</p>{table(rows, cols, t("empty_runs"))}',
    )


def render_problem_decisions_tab(
    prob: dict, decisions_list: list[dict], imports_list: list[dict], project_runs: list[dict],
    *, robodojo_evals: list[dict] | None = None, certifications: list[dict] | None = None,
    manage_enabled: bool = False, dec_q: str = "", lang: str = "en", prop: bool = False,
    csrf_token: str = "", message_trace: dict | None = None,
) -> str:
    """Decisions tab (?tab=decisions): friendly guide, 5 explained role tiles, ledger, manage form, external runs."""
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
    role_defs = (
        ("approved_baseline", ab_html, True),
        ("code_parent", f'<code>{e(prob["code_parent"])}</code>' if prob.get("code_parent") else DASH, False),
        ("candidate", f'<code>{e(prob["candidate"])}</code>' if prob.get("candidate") else DASH, False),
        ("best_observed", best_txt, False),
        ("latest_run", lat_txt, False),
    )
    tiles = "".join(
        f'<div class="role-tile{" primary-role" if prim else ""}">'
        f'<div class="role-name">{e(t(f"role_{rk}"))}</div>'
        f'<div class="role-val">{val_h}</div>'
        f'<div class="role-desc">{e(t(f"role_desc_{rk}"))}</div></div>'
        for rk, val_h, prim in role_defs
    )
    roles_card = card(
        t("card_five_roles"),
        f'<p class="guide-line">{e(t("dec_guide"))}</p><div class="roles-grid">{tiles}</div>',
    )

    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    reset_u = with_lang(f"/problem/{pid}?tab=decisions", lang, prop)
    dec_search = (
        f'<form class="searchbar" method="get" action="/problem/{e(pid)}">{lang_in}'
        '<input type="hidden" name="tab" value="decisions">'
        f'<input type="search" name="q" value="{e(dec_q)}" placeholder="{e(t("dec_search_ph"))}">'
        f'<button type="submit">{e(t("btn_filter"))}</button>'
        f'<a class="reset" href="{e(reset_u)}">{e(t("btn_reset"))}</a></form>'
    ) if (decisions_list or dec_q) else ""

    def _dec_act(r: dict) -> str:
        return b(r.get("action"))

    def _dec_base(r: dict) -> str:
        prev_r, new_r = r.get("previous_baseline"), r.get("new_baseline")
        prev_h = short(prev_r, 16, tail=True) if prev_r else f'<span class="muted">{e(t("unassigned"))}</span>'
        new_h = short(new_r, 16, tail=True) if new_r else f'<span class="muted">{e(t("unassigned"))}</span>'
        return f"{prev_h} → {new_h}"

    ledger_eids = {r["exp_id"] for r in (prob.get("experiments") or []) if r.get("exp_id")}

    def _dec_exp(r: dict) -> str:
        eid = r.get("exp_id")
        if not eid:
            return DASH
        if eid in ledger_eids:
            return link("exp", eid, f'<code>{e(eid[-8:])}</code>', lang, prop)
        return short(eid, 16, tail=True)

    dcols = [
        (t("col_action"), _dec_act),
        (t("col_pin"), lambda r: short(r.get("target_pin") or "-", 16, tail=True)),
        (t("col_baseline_change"), _dec_base, "wrap"),
        (t("col_reason"), lambda r: e(r.get("reason") or "-"), "wrap"),
        (t("col_conditions"), lambda r: e("; ".join(r.get("conditions") or ())) or DASH, "wrap"),
        (t("col_experiment"), _dec_exp),
        (t("col_created"), lambda r: when(r.get("ts"))),
    ]
    tbl_h = (
        table(list(reversed(decisions_list)), dcols, t("empty_decisions"))
        if (decisions_list or dec_q)
        else f'<p class="muted">{e(t("empty_decisions"))}</p>'
    )
    exps = prob.get("experiments") or []
    ext_opts = (
        [(r["import_id"], f"import · {r['import_id']}") for r in reversed(imports_list or ())]
        + [(r["run_id"], f"project · {r['run_id']}") for r in reversed(project_runs or ())]
        + [(r["eval_id"], f"robodojo · {r['eval_id']}") for r in reversed(robodojo_evals or ())]
    )
    if manage_enabled:
        exp_opts = "".join(
            f'<option value="{e(r["exp_id"])}">#{e(r["index"])} · {e(r["exp_id"][-12:])}</option>'
            for r in reversed(exps)
        ) + "".join(f'<option value="{e(eid)}">{e(lbl)}</option>' for eid, lbl in ext_opts)
        cur_base = prob.get("approved_baseline") or "none"
        act_opts = (
            f'<option value="adopt">{e(t("act_adopt"))}</option>'
            f'<option value="hold">{e(t("act_hold"))}</option>'
            f'<option value="reject">{e(t("act_reject"))}</option>'
        )
        dec_form = (
            f'<form class="dec-form" method="post" action="{e(with_lang(f"/problem/{pid}/decide", lang, prop))}">'
            f'{csrf_input(csrf_token)}{lang_in}<input type="hidden" name="expected_baseline" value="{e(cur_base)}">'
            f'<h3>{e(t("dec_form_title"))}</h3><div class="dec-row">'
            f'<select name="action" required>{act_opts}</select>'
            f'<select name="exp_id" required>{exp_opts}</select>'
            f'<input type="text" name="target_pin" placeholder="{e(t("dec_pin_ph"))}"></div><div class="dec-row">'
            f'<input class="dec-grow" type="text" name="reason" placeholder="{e(t("dec_reason_ph"))}" required>'
            f'<input class="dec-grow" type="text" name="conditions" placeholder="{e(t("dec_cond_ph"))}">'
            f'<button class="btn primary" type="submit">{e(t("btn_record_decision"))}</button></div></form>'
        ) if (exps or ext_opts) else ""
    else:
        dec_form = f'<p class="sub">{e(t("dec_ro_hint"))}</p>'

    dec_card = (
        f'<section class="card" id="decisions"><h2>{e(t("dec_section_title", n=len(decisions_list)))}</h2>'
        + dec_search + tbl_h + dec_form + render_message_trace_fold(message_trace, lang) + "</section>"
    )
    cert_h = render_certifications_card(certifications, lang=lang)
    ext_h = render_external_runs_cards(imports_list, project_runs, robodojo_evals or [], lang=lang)
    return roles_card + cert_h + dec_card + ext_h


def _media_tag(run_id: str, rel_path: str, kind: str) -> str:
    url = f"/run/{quote(run_id, safe='')}/artifact/{quote(rel_path, safe='/')}"
    if kind == "video":
        return f'<video controls preload="metadata" class="media-vid" src="{e(url)}"></video>'
    return f'<img class="traj-img" src="{e(url)}" alt="{e(rel_path)}">'


def render_compare_review_and_regressions(
    review_doc: dict | None, regressions_only: bool, regression_cases: list[dict], all_cases: list[dict],
    media_pairs: list[dict], pid: str, aid: str, bid: str, lang: str = "en", prop: bool = False,
) -> str:
    """Render single unified autolab.review.v1 metric table, case filter & prominent side-by-side media."""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    out_parts: list[str] = []

    if review_doc:
        alerts = ""
        if not review_doc.get("comparable", True):
            issues = "; ".join(_human_issue(x, lang) for x in (review_doc.get("comparability_issues") or ()))
            alerts += f'<div class="alert"><b>{e(t("cmp_not_comparable"))}</b> {e(issues)}</div>'
        if review_doc.get("constraint_violations"):
            vtxt = "; ".join(
                f"{human_metric(v.get('metric'), lang)} ({v.get('kind')}={v.get('limit')}, got {v.get('observed')})"
                for v in review_doc["constraint_violations"]
            )
            alerts += f'<div class="alert"><b>{e(t("b_constraint_violated"))}</b> {e(vtxt)}</div>'
        if review_doc.get("exploratory_intersection"):
            ei = review_doc["exploratory_intersection"]
            exp_note = t("cmp_exploratory_note", common=ei.get("common_count", 0), exp=ei.get("expected_count", 0))
            alerts += f'<p class="muted">{e(exp_note)}</p>'

        def _rel_cell(r: dict) -> str:
            if not is_finite_num(r.get("relative_delta")):
                note = r.get("relative_delta_note")
                lbl = t("cmp_rel_baseline_zero") if note == "baseline_zero" else t("cmp_rel_na")
                return f'<span class="muted">{e(lbl)}</span>'
            return e(f"{r['relative_delta']:+.1%}")

        def _dir_cell(r: dict) -> str:
            d = r.get("direction")
            if d in ("max", "min"):
                return e(t("cmp_dir_max" if d == "max" else "cmp_dir_min"))
            return f'<span class="muted">{e(t("cmp_dir_none"))}</span>'

        def _out_cell(r: dict) -> str:
            return b(r.get("outcome_label") or "inconclusive")

        def _m_cell(r: dict) -> str:
            raw_k = str(r.get("key") or "")
            unit_h = f' <span class="muted">({e(r["unit"])})</span>' if r.get("unit") else ""
            prim_tag = (
                f' <span class="tag-primary">{e(t("cmp_primary_tag"))}</span>'
                if r.get("primary") else ""
            )
            return f'<b title="{e(raw_k)}">{e(human_metric(raw_k, lang))}</b>{unit_h}{prim_tag}'

        def _delta_c(r: dict) -> str:
            return delta_bar(r.get("delta"), signed=True, direction=r.get("direction"))

        rcols = [
            (t("col_metric"), _m_cell, "wrap"), (t("col_direction"), _dir_cell),
            (t("cmp_select_a"), lambda r: num(r.get("baseline"), 4), "num"),
            (t("cmp_select_b"), lambda r: num(r.get("candidate"), 4), "num"),
            (t("cmp_delta"), _delta_c, "num"), (t("col_rel_change"), _rel_cell, "num"),
            (t("col_verdict"), _out_cell),
        ]
        out_parts.append(card(
            t("card_unified_compare"),
            alerts + table(review_doc.get("metrics") or (), rcols, t("empty_arms")),
        ))

    if media_pairs:
        blocks: list[str] = []
        for pair in media_pairs[:6]:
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

    if all_cases or regression_cases:
        base_u = f"/problem/{pid}/compare?a={quote(aid, safe='')}&b={quote(bid, safe='')}"
        all_href = with_lang(base_u, lang, prop)
        reg_href = with_lang(base_u + "&regressions=1", lang, prop)
        fbar = (
            '<div class="seg-toggle">'
            f'<a class="{"on" if regressions_only else ""}" href="{e(reg_href)}">'
            f'{e(t("cmp_regressions_only", n=len(regression_cases)))}</a>'
            f'<a class="{"on" if not regressions_only else ""}" href="{e(all_href)}">'
            f'{e(t("cmp_all_cases", n=len(all_cases)))}</a>'
            "</div>"
        )
        full_list = regression_cases if regressions_only else all_cases
        visible, extra = full_list[:25], full_list[25:80]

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
        extra_h = (
            f'<details><summary>{e(t("cmp_show_more_cases", n=len(extra)))}</summary>'
            + table(extra, ccols, t("empty_regressions")) + "</details>"
        ) if extra else ""
        out_parts.append(card(
            t("card_case_compare", shown=len(visible), total=len(full_list)),
            f'<p class="guide-line">{e(t("cmp_cases_guide"))}</p>'
            + fbar + table(visible, ccols, t("empty_regressions")) + extra_h,
        ))
    return "".join(out_parts)
