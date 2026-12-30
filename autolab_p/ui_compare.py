"""Pure Studio Side-by-Side Experiment Comparison view renderer (/problem/<id>/compare).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML rendering (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 1.2 (1.1: target_arm selection; 1.2: autolab.review.v1 table, regressions filter, side-by-side media)
"""

from .ui_common import (
    DASH,
    STUDIO_VERSION,
    badge,
    card,
    chips,
    delta_bar,
    diff_details,
    e,
    fmt_inline,
    link,
    num,
    table,
    tr,
    with_lang,
)
from .ui_v08 import render_compare_review_and_regressions

MODULE_VERSION = "1.2"
_BASELINE_ARM_TOKENS = ("baseline", "base", "control", "before", "unsafe")


def _sec_label(key, lang):
    lbl = tr(lang, f"sec_{key}")
    return key.replace("_", " ") if lbl == f"sec_{key}" else lbl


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
        f'<div class="row"><span class="b info">{e(slot_lbl)}</span> '
        f'<b>#{e(idx)}</b> {link("exp", eid, f"<code>{e(eid)}</code>", lang, prop)} '
        f'{b(item.get("verdict"))}</div>'
    )
    meta = [
        (t("col_delta_score"), num(score, 4, sign=signed)),
        (t("col_violations"), e(viol)),
        (t("col_tier"), b(item.get("tier"))),
    ]
    for k in ("executor", "benchmark"):
        if specs.get(k):
            meta.append((k, f'<code>{e(specs[k])}</code>'))
    hyp = item.get("hypothesis") or ov.get("summary") or ""
    return card(
        "",
        head
        + f'<div class="row">{chips(meta)}</div>'
        + (f'<p class="sub">{fmt_inline(hyp[:260])}</p>' if hyp else ""),
        cls="hero",
    )


def render_compare(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    prob = data["problem"]
    pid = prob["problem_id"]
    exps = prob.get("experiments") or []
    exp_a, exp_b = data.get("exp_a"), data.get("exp_b")
    crumbs = (("problem", pid, prob["title"]), ("", "", t("btn_compare")))
    if len(exps) < 2 or not exp_a or not exp_b:
        body = card(t("btn_compare"), f'<p class="muted">{e(t("cmp_empty"))}</p>')
        return t("title_compare", title=prob["title"]), body, crumbs, "experiments"

    aid, bid = exp_a["exp_id"], exp_b["exp_id"]
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""

    def _opts(sel):
        return "".join(
            f'<option value="{e(r["exp_id"])}"{" selected" if r["exp_id"] == sel else ""}>'
            f'#{e(r["index"])} · {e((r.get("display_title") or r["exp_id"])[:42])} '
            f'({e(r["exp_id"][-8:])})</option>'
            for r in reversed(exps)
        )

    selector = (
        f'<form class="searchbar" method="get" action="/problem/{e(pid)}/compare">{lang_in}'
        f'<label class="cmp-sel"><span>{e(t("cmp_select_a"))}</span>'
        f'<select name="a">{_opts(aid)}</select></label>'
        f'<label class="cmp-sel"><span>{e(t("cmp_select_b"))}</span>'
        f'<select name="b">{_opts(bid)}</select></label>'
        f'<button type="submit">{e(t("btn_compare"))}</button>'
        f'<a class="btn" href="{e(with_lang(f"/problem/{pid}", lang, prop))}">← {e(t("btn_open_problem"))}</a>'
        "</form>"
    )
    same_warn = f'<div class="alert">{e(t("cmp_same_hint"))}</div>' if aid == bid else ""
    top_grid = (
        '<div class="grid-2">'
        + _exp_summary_card(t("cmp_select_a"), exp_a, lang, prop)
        + _exp_summary_card(t("cmp_select_b"), exp_b, lang, prop)
        + "</div>"
    )

    sec_a = _best_arm_secondary(exp_a.get("secondary_by_arm") or {}, exp_a.get("target_arm"))
    sec_b = _best_arm_secondary(exp_b.get("secondary_by_arm") or {}, exp_b.get("target_arm"))
    rows = [
        {
            "label": f"{t('kpi_primary')} ({prob.get('metric') or 'score'})",
            "a": exp_a.get("score"), "b": exp_b.get("score"),
            "delta": (
                round(float(exp_b["score"]) - float(exp_a["score"]), 4)
                if isinstance(exp_a.get("score"), (int, float)) and isinstance(exp_b.get("score"), (int, float))
                else None
            ),
        },
        {
            "label": t("col_violations"),
            "a": exp_a.get("total_violations", 0), "b": exp_b.get("total_violations", 0),
            "delta": int(exp_b.get("total_violations", 0)) - int(exp_a.get("total_violations", 0)),
            "is_int": True,
        },
    ]
    all_keys = sorted(set(sec_a) | set(sec_b))
    for k in all_keys:
        va, vb = sec_a.get(k), sec_b.get(k)
        dval = (
            round(float(vb) - float(va), 4)
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)) else None
        )
        rows.append({"label": _sec_label(k, lang), "a": va, "b": vb, "delta": dval})

    def _fmt_v(r, side):
        v = r.get(side)
        if r.get("is_int"):
            return e(v)
        return num(v, 4)

    def _fmt_d(r):
        dv = r.get("delta")
        if dv is None:
            return DASH
        if r.get("is_int"):
            tone = "ok" if dv < 0 else ("bad" if dv > 0 else "na")
            return f'<span class="b {tone}">{e(f"{dv:+d}")}</span>'
        return delta_bar(dv, signed=True)

    cols = [
        (t("col_metric"), lambda r: f'<b>{e(r["label"])}</b>', "wrap"),
        (f'{t("cmp_select_a")} (#{exp_a.get("index")})', lambda r: _fmt_v(r, "a"), "num"),
        (f'{t("cmp_select_b")} (#{exp_b.get("index")})', lambda r: _fmt_v(r, "b"), "num"),
        (t("cmp_delta"), _fmt_d, "num"),
    ]
    metric_card = card(t("card_secondary"), table(rows, cols, t("empty_arms")))

    def _diff_col(slot_lbl, item):
        ov = item.get("overview") or {}
        saved = item.get("saved_overview") or {}
        summ = ov.get("summary") or ""
        return card(
            f'{slot_lbl}: #{item.get("index")} ({item["exp_id"][-8:]})',
            (f'<p>{fmt_inline(summ)}</p>' if summ else "")
            + (diff_details(saved.get("code_diff"), lang) or f'<p class="muted">{e(t("empty_outputs"))}</p>'),
        )

    diff_grid = (
        '<div class="grid-2">'
        + _diff_col(t("cmp_select_a"), exp_a)
        + _diff_col(t("cmp_select_b"), exp_b)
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
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'JSON: <a href="/api/problem/{e(pid)}/compare?a={e(aid)}&amp;b={e(bid)}">compare JSON</a></footer>'
    )
    return (
        t("title_compare", title=prob["title"]),
        selector + same_warn + top_grid + review_html + metric_card + diff_grid + foot,
        crumbs,
        "experiments",
    )
