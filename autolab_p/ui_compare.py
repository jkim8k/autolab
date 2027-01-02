"""Pure Studio Side-by-Side Experiment Comparison view renderer (/problem/<id>/compare).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 2.0 (2.0: Studio v4.0 conclusion-first banner + single unified review table, zero duplicate metrics)
"""

from .ui_common import (
    STUDIO_VERSION,
    badge,
    card,
    chips,
    diff_details,
    e,
    fmt_inline,
    human_metric,
    is_finite_num,
    link,
    num,
    tr,
    with_lang,
)
from .ui_v08 import render_compare_review_and_regressions

MODULE_VERSION = "2.0"
_BASELINE_ARM_TOKENS = ("baseline", "base", "control", "before", "unsafe")


def _best_arm_secondary(sec_by_arm, target_arm=None):
    if not sec_by_arm:
        return {}
    if target_arm and target_arm in sec_by_arm:
        return sec_by_arm[target_arm]
    if len(sec_by_arm) == 1:
        return next(iter(sec_by_arm.values()))
    for pref in ("candidate", "verified", "safe", "treatment", "after", "cand"):
        if pref in sec_by_arm:
            return sec_by_arm[pref]
    non_base = [
        k for k in sec_by_arm
        if not any(tok in str(k).lower() for tok in _BASELINE_ARM_TOKENS)
    ]
    if non_base:
        return sec_by_arm[non_base[0]]
    return next(iter(sec_by_arm.values()))


def _exp_summary_card(slot_lbl, item, lang, prop):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    eid = item["exp_id"]
    idx = item.get("index")
    score = item.get("score")
    signed = bool(item.get("score_is_delta"))
    viol = item.get("total_violations", 0)
    specs = item.get("specs") or {}
    ov = item.get("overview") or {}
    head = (
        f'<div class="eyebrow-row"><span class="eyebrow">{e(slot_lbl)} · #{e(idx)}</span>'
        f'{b(item.get("verdict"))}</div>'
        f'<div class="prob-meta-line">{link("exp", eid, f"<code>{e(eid)}</code>", lang, prop)}</div>'
    )
    meta = [
        (t("col_delta_score"), num(score, 4, sign=signed)),
        (t("col_violations"), e(viol)),
        (t("col_tier"), b(item.get("tier"))),
    ]
    if specs.get("executor"):
        meta.append((t("b_executor"), f'<code>{e(specs["executor"])}</code>'))
    hyp = item.get("hypothesis") or ov.get("summary") or ""
    return card(
        "",
        head
        + f'<div class="row">{chips(meta)}</div>'
        + (f'<p class="sub">{fmt_inline(hyp[:240])}</p>' if hyp else ""),
        cls="hero",
    )


def render_compare_conclusion_banner(review_doc, exp_a, exp_b, lang="en"):
    """Friendly 1-line top conclusion banner on /problem/<id>/compare."""
    if not isinstance(review_doc, dict):
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    verdict = str(review_doc.get("verdict") or "inconclusive")
    prim = review_doc.get("primary") or {}
    m_lbl = human_metric(prim.get("key") or "score", lang)
    a_v = f"{prim['baseline']:.4f}" if is_finite_num(prim.get("baseline")) else "-"
    b_v = f"{prim['candidate']:.4f}" if is_finite_num(prim.get("candidate")) else "-"
    d_v = f"{prim['delta']:+.4f}" if is_finite_num(prim.get("delta")) else "-"
    key_map = {
        "improved": ("ok", "cmp_banner_improved"),
        "regressed": ("bad", "cmp_banner_regressed"),
        "tied": ("info", "cmp_banner_tied"),
        "constraint_violated": ("bad", "cmp_banner_violated"),
    }
    tone, bkey = key_map.get(verdict, ("warn", "cmp_banner_inconclusive"))
    sentence = t(bkey, metric=m_lbl, a=a_v, b=b_v, delta=d_v)
    va, vb = int(exp_a.get("total_violations", 0)), int(exp_b.get("total_violations", 0))
    if va or vb:
        sentence += " " + t("cmp_banner_viol_ok", a=va, b=vb, diff=f"{vb - va:+d}")
    mode = review_doc.get("evaluation_mode") or "pre_registered"
    iso = review_doc.get("isolation") or "unverified_host"
    iso_k = "warn" if review_doc.get("isolation_unverified") else "ok"
    return (
        f'<div class="conclusion-banner {tone}">'
        f'<div class="conclusion-main">{b(verdict)} {e(sentence)}</div>'
        f'<div class="conclusion-meta">{b(mode)} {b(iso, key=iso_k)}</div></div>'
    )


def render_compare(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    prob = data["problem"]
    pid = prob["problem_id"]
    exps = prob.get("experiments") or []
    exp_a, exp_b = data.get("exp_a"), data.get("exp_b")
    crumbs = (("problem", pid, prob["title"]), ("", "", t("btn_compare")))
    if not exp_a or not exp_b:
        body = card(t("btn_compare"), f'<p class="muted">{e(t("cmp_empty"))}</p>')
        return t("title_compare", title=prob["title"]), body, crumbs, "experiments"

    aid, bid = exp_a["exp_id"], exp_b["exp_id"]
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""

    def _opts(sel):
        return "".join(
            f'<option value="{e(r["exp_id"])}"{" selected" if r["exp_id"] == sel else ""}>'
            f'#{e(r["index"])} · {e((r.get("display_title") or r["exp_id"])[:24])} '
            f'({e(r["exp_id"][-6:])})</option>'
            for r in reversed(exps)
        )

    selector = (
        f'<form class="searchbar cmp-top" method="get" action="/problem/{e(pid)}/compare">{lang_in}'
        f'<label class="cmp-sel"><span>{e(t("cmp_select_a"))}</span>'
        f'<select name="a">{_opts(aid)}</select></label>'
        f'<label class="cmp-sel"><span>{e(t("cmp_select_b"))}</span>'
        f'<select name="b">{_opts(bid)}</select></label>'
        f'<button type="submit">{e(t("btn_compare"))}</button>'
        f'<a class="btn push-right" href="{e(with_lang(f"/problem/{pid}", lang, prop))}">'
        f'← {e(t("btn_open_problem"))}</a></form>'
    )
    same_warn = (
        f'<div class="alert">{e(t("cmp_same_hint"))}</div>'
        if aid == bid and exp_b.get("design") != "before_after" else ""
    )
    banner = render_compare_conclusion_banner(data.get("review"), exp_a, exp_b, lang=lang)
    top_grid = (
        '<div class="grid-2">'
        + _exp_summary_card(t("cmp_select_a"), exp_a, lang, prop)
        + _exp_summary_card(t("cmp_select_b"), exp_b, lang, prop)
        + "</div>"
    )
    review_html = render_compare_review_and_regressions(
        data.get("review"),
        bool(data.get("regressions_only")),
        data.get("regression_cases") or [],
        data.get("all_cases") or [],
        data.get("media_pairs") or [],
        pid, aid, bid, lang=lang, prop=prop,
    )

    def _diff_col(slot_lbl, item):
        ov = item.get("overview") or {}
        saved = item.get("saved_overview") or {}
        summ = ov.get("summary") or ""
        return card(
            f'{slot_lbl}: #{item.get("index")} ({item["exp_id"][-8:]})',
            (f'<p>{fmt_inline(summ)}</p>' if summ else "")
            + (diff_details(saved.get("code_diff"), lang) or f'<p class="muted">{e(t("cmp_no_diff"))}</p>'),
        )

    diff_grid = (
        '<div class="grid-2">'
        + _diff_col(t("cmp_select_a"), exp_a)
        + _diff_col(t("cmp_select_b"), exp_b)
        + "</div>"
    )
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'JSON: <a href="/api/problem/{e(pid)}/compare?a={e(aid)}&amp;b={e(bid)}">compare JSON</a></footer>'
    )
    return (
        t("title_compare", title=prob["title"]),
        selector + same_warn + banner + top_grid + review_html + diff_grid + foot,
        crumbs,
        "experiments",
    )
