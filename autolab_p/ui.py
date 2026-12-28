"""AutoLab Studio UI v2.1: read-only workbench for core and Physical AI experiments (P1/P3 compliant).

MODULE_VERSION 2.1 (2.0: 5 workspaces + EN/KO; 2.1: empty-home onboarding & live hot-transition)
"""

import argparse
import html
import json
import math
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import pipeline

MODULE_VERSION = "2.1"
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
ART_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,180}$")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOOPBACK_HOST = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?$")
STYLE_BYTES = (Path(__file__).parent / "ui_assets" / "style.css").read_bytes()
I18N = json.loads((Path(__file__).parent / "ui_assets" / "i18n.json").read_text(encoding="utf-8"))
LANGS, LANG_MODES = ("en", "ko"), ("en", "ko", "auto")
CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SVG_CSP = "default-src 'none'; sandbox"
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
AXES = ("launch", "collection", "task", "official", "intervention")
AXIS_LETTERS = ("L", "C", "T", "O", "I")
REFRESH_CHOICES = (0, 2, 5, 10)
DASH = '<span class="muted">-</span>'
FILTER_ALLOWED = {
    "state": ("running", "done", "stopped"),
    "verdict": ("supported", "measured", "not_supported", "inconclusive"),
    "tier": ("real", "smoke", "dryrun", "test_double"),
    "domain": ("physical", "non_physical"),
    "kind": ("runtime", "executor", "benchmark", "environment"),
    "category": ("non_physical", "physical"),
}
TONE = {
    "ok": set(
        "supported verified ended done success started collected final live ready "
        "allowed installed not_triggered".split()
    ),
    "bad": set(
        "not_supported refused unverified failed failure error cancelled stopped "
        "timed_out missing lost crashed residual excluded".split()
    ),
    "warn": {
        "not final",
        *"running inconclusive pending planned test_double partial skipped not_judged "
        "timeout live_unavailable uncertain applied real_robot hardware_in_loop".split(),
    },
    "phys": set("physical environment mujoco isaac_sim armed observed".split()),
    "info": set("non_physical smoke real owner measured ledger runtime executor benchmark sim default".split()),
}


class Refused(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def e(val):
    return html.escape("" if val is None else str(val), quote=True)


def tr(lang, key, **kw):
    val = I18N.get(lang, I18N["en"]).get(key, I18N["en"].get(key, key))
    return val.format(**kw) if kw else val


def detect_lang(hdr):
    scored = []
    for idx, part in enumerate((hdr or "").split(",")):
        segs = [s.strip().lower() for s in part.split(";") if s.strip()]
        if not segs:
            continue
        q = 1.0
        for s in segs[1:]:
            if s.startswith("q="):
                try:
                    q = float(s[2:])
                except ValueError:
                    q = 0.0
        tag = segs[0].split("-", 1)[0]
        if tag in LANGS:
            scored.append((-q, idx, tag))
    return sorted(scored)[0][2] if scored else "en"


def resolve_lang(query, hdr="", default="en"):
    q_lang = ((query or {}).get("lang") or [None])[0]
    if q_lang in LANGS:
        return q_lang, True
    if default in LANGS:
        return default, False
    return detect_lang(hdr), False


def with_lang(href, lang="en", prop=False):
    return f"{href}{'&' if '?' in href else '?'}lang={lang}" if prop else href


def link(kind, val, label=None, lang="en", prop=False):
    return f'<a href="{e(with_lang(f"/{kind}/{val}", lang, prop))}">{label or e(val)}</a>' if val else ""


def chips(items):
    return "".join(f'<span class="chip">{e(k)} <b>{v}</b></span>' for k, v in items)


def card(title, inner, cls=""):
    heading = f"<h2>{e(title)}</h2>" if title else ""
    extra = f" {cls}" if cls else ""
    return f'<section class="card{extra}">{heading}{inner}</section>'


def kpi(title, big, sub=""):
    return (
        f'<section class="card"><h3>{e(title)}</h3>'
        f'<div class="kpi-num">{big}</div><div class="sub">{sub}</div></section>'
    )


def folded(title, val):
    body = e(json.dumps(val, indent=1, sort_keys=True, default=str))
    return f"<details><summary>{e(title)}</summary><pre>{body}</pre></details>"


def badge(val, title=None, key=None, lang="en"):
    if val is None or val == "":
        return '<span class="b na">-</span>'
    text = str(val if key is None else key).lower()
    tone = "bad" if text.startswith("tampered") else next((t for t, w in TONE.items() if text in w), "na")
    shown = I18N.get(lang, I18N["en"]).get(f"b_{str(val).lower()}", val) if lang != "en" else val
    tip = f' title="{e(title)}"' if title else ""
    return f'<span class="b {tone}"{tip}>{e(shown)}</span>'


def when(epoch):
    ok = isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and 0 <= epoch < 2**33
    return e(time.strftime("%Y-%m-%d %H:%M", time.gmtime(epoch))) if ok else DASH


def num(val, digits=4, sign=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return DASH if val is None else e(val)
    return e(f"{val:+.{digits}f}" if sign else f"{val:.{digits}f}")


def short(val, n=12, tail=False):
    text = "" if val is None else str(val)
    if len(text) <= n:
        return f"<code>{e(text)}</code>"
    shown = ("…" + text[-n:]) if tail else (text[:n] + "…")
    return f'<code title="{e(text)}">{e(shown)}</code>'


def size_fmt(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or n < 0:
        return DASH
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return e(f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}")
        n /= 1024
    return DASH


def duration(run):
    start, end = run.get("started_at"), run.get("ended_at")
    if not isinstance(end, (int, float)):
        end = time.time() if run.get("state") == "running" else None
    return e(f"{max(0.0, end - start):,.1f} s") if isinstance(start, (int, float)) and end is not None else DASH


def table(rows, columns, empty="none", kind=""):
    cols = [col if len(col) == 3 else (*col, "") for col in columns]
    head = "".join(f'<th class="{k}">{e(h)}</th>' if k else f"<th>{e(h)}</th>" for h, _, k in cols)
    body = "".join(
        "<tr>" + "".join(f'<td class="{k}">{fn(r)}</td>' if k else f"<td>{fn(r)}</td>" for _, fn, k in cols) + "</tr>"
        for r in rows
    )
    empty_row = f'<tr><td class="muted" colspan="{len(cols)}">{e(empty)}</td></tr>'
    cls = f' class="{kind}"' if kind else ""
    return (
        f'<div class="table-wrap"><table{cls}><thead><tr>{head}</tr></thead>'
        f"<tbody>{body or empty_row}</tbody></table></div>"
    )


def _axis_tone(axis, val, stage="eval"):
    if val in (None, ""):
        return "na"
    if axis == "launch":
        return "ok" if val == "started" else ("warn" if val == "timeout" else "bad")
    if axis == "collection":
        return "ok" if val == "collected" else ("warn" if val == "partial" else "na")
    if axis == "task":
        return "ok" if val == "success" else ("bad" if val == "failure" else "na")
    if axis == "official":
        if val == "success":
            return "ok"
        return "na" if (val == "not_judged" and stage != "eval") else ("bad" if val == "failure" else "warn")
    return "warn" if val == "applied" else ("ok" if val == "not_triggered" else "phys")


def axes_dots(row):
    stage = row.get("stage", "eval")
    tip = " · ".join(f"{a}={row.get(a) or '-'}" for a in AXES)
    dots = "".join(
        f'<span class="adot {_axis_tone(a, row.get(a), stage)}">{ltr}</span>'
        for a, ltr in zip(AXES, AXIS_LETTERS)
    )
    return f'<span class="axes-dots" title="{e(tip)}">{dots}</span>'


def delta_bar(val, signed=True):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return DASH
    mag = min(1.0, abs(val))
    cls = ("fill done" if val >= 0 else "fill bad") if signed else "fill"
    if signed:
        w = max(2.0, round(mag * 20, 1))
        x = 22 if val >= 0 else round(22 - w, 1)
        bar = (
            '<rect class="track" x="0" y="3" width="44" height="6" rx="3"/>'
            '<line class="zero" x1="22" y1="1" x2="22" y2="11"/>'
            f'<rect class="{cls}" x="{x}" y="3" width="{w}" height="6" rx="2"/>'
        )
    else:
        w = max(2.0, round(mag * 44, 1))
        bar = (
            '<rect class="track" x="0" y="3" width="44" height="6" rx="3"/>'
            f'<rect class="{cls}" x="0" y="3" width="{w}" height="6" rx="3"/>'
        )
    return (
        f'<span class="dbar-cell"><b>{num(val, sign=signed)}</b>'
        f'<svg class="dbar" viewBox="0 0 44 12" aria-hidden="true">{bar}</svg></span>'
    )


def vram_bar(mib):
    if not str(mib or "").isdigit():
        return DASH
    gb = int(mib) / 1024.0
    pct = min(100.0, round(gb / 48.0 * 100.0, 1))
    svg = (
        '<svg class="vram" viewBox="0 0 100 8" aria-hidden="true">'
        '<rect class="track" x="0" y="0" width="100" height="8" rx="4"/>'
        f'<rect class="fill" x="0" y="0" width="{max(8.0, pct)}" height="8" rx="4"/></svg>'
    )
    return f"{svg}{e(f'{gb:.1f} GiB')}"


def _arm_ci(seeds):
    n = len(seeds)
    if n < 2:
        return None
    mean = sum(seeds) / n
    half = 1.96 * math.sqrt(max(0.0, sum((v - mean) ** 2 for v in seeds) / (n - 1))) / math.sqrt(n)
    return mean - half, mean + half


def arm_chart(arms, label):
    rows = [
        (name, arm.get("mean"), [v for v in (arm.get("values") or {}).values() if isinstance(v, (int, float))])
        for name, arm in arms.items()
    ]
    cis = {name: _arm_ci(seeds) for name, _, seeds in rows}
    vals = [v for _, m, seeds in rows for v in ([m] if isinstance(m, (int, float)) else []) + seeds]
    for bounds in cis.values():
        if bounds:
            vals.extend(bounds)
    if not vals:
        return '<p class="muted">no judged values yet</p>'
    lo, hi = min(0.0, min(vals)), max(vals)
    hi = 1.0 if lo >= 0 and hi <= 1 else (hi * 1.05 if hi > 0 else 0.0)
    hi = hi if hi > lo else lo + 1.0
    x0, height = 128, 30 + 44 * len(rows)

    def x_pos(val):
        return round(x0 + 340 * (val - lo) / (hi - lo), 2)

    parts = [f'<svg class="chart" viewBox="0 0 620 {height}" role="img" aria-label="{e(label)}">']
    for tick in (lo, (lo + hi) / 2, hi):
        tx = x_pos(tick)
        parts.append(
            f'<line class="grid-line" x1="{tx}" y1="6" x2="{tx}" y2="{height - 18}"/>'
            f'<text class="tick" x="{tx}" y="{height - 4}" text-anchor="middle">{num(tick, 2)}</text>'
        )
    best = max((m for _, m, _ in rows if isinstance(m, (int, float))), default=None)
    base = x_pos(max(lo, 0.0))
    for idx, (name, mean, seeds) in enumerate(rows):
        top = 10 + idx * 44
        parts.append(f'<text class="lbl" x="{x0 - 12}" y="{top + 18}" text-anchor="end">{e(name)}</text>')
        if isinstance(mean, (int, float)):
            lx, rx = sorted((base, x_pos(mean)))
            top_cls = " top" if mean == best else ""
            w = max(round(rx - lx, 2), 1)
            parts.append(
                f'<rect class="bar{top_cls}" x="{lx}" y="{top + 4}" width="{w}" height="18" rx="4">'
                f"<title>{e(name)} mean {num(mean)}</title></rect>"
                f'<text class="val" x="614" y="{top + 18}" text-anchor="end">{num(mean)}</text>'
            )
        if cis[name]:
            c_lo, c_hi = x_pos(cis[name][0]), x_pos(cis[name][1])
            parts.append(
                f'<line class="ci" x1="{c_lo}" y1="{top + 13}" x2="{c_hi}" y2="{top + 13}"/>'
                f'<line class="ci" x1="{c_lo}" y1="{top + 8}" x2="{c_lo}" y2="{top + 18}"/>'
                f'<line class="ci" x1="{c_hi}" y1="{top + 8}" x2="{c_hi}" y2="{top + 18}"/>'
            )
        for sv in seeds:
            parts.append(
                f'<circle class="dot" cx="{x_pos(sv)}" cy="{top + 13}" r="3.5">'
                f"<title>seed value {num(sv)}</title></circle>"
            )
    return "".join(parts) + f'<line class="zero" x1="{base}" y1="6" x2="{base}" y2="{height - 18}"/></svg>'


def page(title, body, refresh=0, crumbs=(), path="/", api=None, tab="experiments", lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    nav_items = (
        ("experiments", "/", t("tab_experiments")), ("pool", "/pool", t("tab_pool")),
        ("specs", "/specs", t("tab_specs")), ("templates", "/templates", t("tab_templates")),
    )
    tabs = "".join(
        f'<a class="{"on" if k == tab else ""}" href="{e(with_lang(href, lang, prop))}">{e(lbl)}</a>'
        for k, href, lbl in nav_items
    )
    home_a = f'<a href="{e(with_lang("/", lang, prop))}">{e(t("tab_experiments"))}</a>'
    trail = " / ".join(
        [home_a] + [link(k, v, e(lbl), lang, prop) if k else e(lbl) for k, v, lbl in crumbs]
    ) if crumbs else ""
    r_base = with_lang(path, lang, prop)
    sep = "&amp;" if "?" in r_base else "?"
    choices = "".join(
        f'<a class="{"on" if s == refresh else "off"}" href="{e(r_base)}{sep}refresh={s}">'
        f'{e(t("off")) if not s else f"{s}s"}</a>'
        for s in REFRESH_CHOICES
    )
    l_base = f"{path}{'&' if '?' in path else '?'}refresh={refresh}" if refresh else path
    l_sep = "&" if "?" in l_base else "?"
    l_sw = '<span class="lang-switch" aria-label="Language">' + "".join(
        f'<a class="{"on" if lg == lang else ""}" href="{e(f"{l_base}{l_sep}lang={lg}")}">{lg.upper()}</a>'
        for lg in LANGS
    ) + "</span>"
    api_link = f'<a href="{e(api)}">JSON</a>' if api else ""
    fav = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
        "%3Crect width='32' height='32' rx='8' fill='%232563eb'/%3E"
        "%3Ctext x='16' y='22' text-anchor='middle' fill='white' font-family='sans-serif' "
        "font-weight='bold' font-size='18'%3EA%3C/text%3E%3C/svg%3E"
    )
    brand_txt = e(t("brand"))
    ro_txt = e(t("readonly_pill", ver=MODULE_VERSION))
    return (
        f'<!DOCTYPE html><html lang="{e(lang)}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
        f'<title>{e(title)} - {brand_txt}</title>'
        f'<link rel="icon" href="{fav}"><link rel="stylesheet" href="/static/style.css"></head>'
        f'<body><header><a class="brand" href="{e(with_lang("/", lang, prop))}">'
        f'<span class="brand-mark">A</span>{brand_txt}</a>'
        f'<nav class="tabs" aria-label="Primary">{tabs}</nav><nav class="crumbs">{trail}</nav>'
        f'<div class="tools"><span class="b info">{ro_txt}</span>{l_sw}'
        f'<span>{e(t("refresh"))}</span>{choices}{api_link}</div></header>'
        f'<main><div class="page-head"><h1>{e(title)}</h1></div>{body}</main></body></html>'
    )


def _enrich_exp(lab, row):
    try:
        phys = pipeline.inspect_physical(lab, row["exp_id"])
    except Exception:
        phys = {"environments": {}, "interventions": [], "total_violations": 0, "runs": []}
    envs = sorted((phys.get("environments") or {}).keys())
    runs = phys.get("runs") or []
    is_phys = bool(envs or any(r.get("safety") or r.get("episodes") for r in runs))
    interventions = [x for x in (phys.get("interventions") or []) if x and x != "not_triggered"]
    eval_runs = [r for r in runs if r.get("stage") == "eval"] or runs
    axes_row = eval_runs[-1] if eval_runs else {}
    return {
        **row, "domain": "physical" if is_phys else "non_physical", "environments": envs,
        "interventions": phys.get("interventions") or [], "intervention_triggered": bool(interventions),
        "total_violations": phys.get("total_violations", 0), "axes_sample": axes_row,
    }


def _select_html(name, options, current, label, lang="en"):
    opts = [f'<option value="">{e(label)}</option>']
    for val in options:
        sel = " selected" if current == val else ""
        fb = val.replace("_", " ")
        disp = I18N.get(lang, I18N["en"]).get(f"b_{val}", fb) if lang != "en" else fb
        opts.append(f'<option value="{e(val)}"{sel}>{e(disp)}</option>')
    return f'<select name="{e(name)}" aria-label="{e(label)}">{"".join(opts)}</select>'


def view_home(lab, query=None, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    query = query or {}
    q_raw = ((query.get("q") or [""])[0] or "").strip()[:80]
    q_low = q_raw.lower()
    f_state = next((v for v in query.get("state", ()) if v in FILTER_ALLOWED["state"]), None)
    f_verdict = next((v for v in query.get("verdict", ()) if v in FILTER_ALLOWED["verdict"]), None)
    f_tier = next((v for v in query.get("tier", ()) if v in FILTER_ALLOWED["tier"]), None)
    f_domain = next((v for v in query.get("domain", ()) if v in FILTER_ALLOWED["domain"]), None)
    has_db = pipeline.has_ledger(lab)
    all_rows = [_enrich_exp(lab, r) for r in pipeline.experiments(lab)]

    def matches(r):
        if f_state and r.get("state") != f_state:
            return False
        if f_verdict and r.get("verdict") != f_verdict:
            return False
        if f_tier and r.get("tier") != f_tier:
            return False
        if f_domain and r.get("domain") != f_domain:
            return False
        if q_low:
            keys = ("exp_id", "hypothesis", "benchmark", "executor", "environments")
            if q_low not in " ".join(str(r.get(k) or "") for k in keys).lower():
                return False
        return True

    shown = [r for r in all_rows if matches(r)]
    pool_cfg = pipeline.pool_config(lab)
    nodes = (pool_cfg or {}).get("nodes") or []
    gpu_cnt = sum(len(n.get("allow_gpus") or []) for n in nodes)
    sup_cnt = sum(r.get("verdict") in ("supported", "measured") for r in all_rows)
    int_cnt = sum(1 for r in all_rows if r.get("intervention_triggered"))
    phys_cnt = sum(1 for r in all_rows if r.get("domain") == "physical")
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    pool_name = (pool_cfg or {}).get("name") or t("unconfigured")
    pct = round(100 * sup_cnt / len(all_rows)) if all_rows else 0
    exp_sub = e(t("sub_phys_split", phys=phys_cnt, non_phys=len(all_rows) - phys_cnt))
    viol_sub = e(t("sub_violations", n=sum(r.get("total_violations", 0) for r in all_rows)))
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_experiments"), e(len(all_rows)), exp_sub)
        + kpi(t("kpi_running"), e(sum(r.get("state") == "running" for r in all_rows)),
              e(t("sub_done", n=sum(r.get("state") == "done" for r in all_rows))))
        + kpi(t("kpi_sup_meas"), e(sup_cnt), e(t("sub_pct_total", pct=pct)))
        + kpi(t("kpi_interlocks"), e(int_cnt), viol_sub)
        + kpi(t("kpi_pool"), e(pool_lbl),
              t("sub_pool_inspect", name=e(pool_name), gpu=e(gpu_cnt), href=e(with_lang("/pool", lang, prop))))
        + "</div>"
    )
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    search_form = (
        f'<form class="searchbar" method="get" action="/">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_ph"))}">'
        + _select_html("domain", FILTER_ALLOWED["domain"], f_domain, t("opt_domains"), lang)
        + _select_html("verdict", FILTER_ALLOWED["verdict"], f_verdict, t("opt_verdicts"), lang)
        + _select_html("state", FILTER_ALLOWED["state"], f_state, t("opt_states"), lang)
        + _select_html("tier", FILTER_ALLOWED["tier"], f_tier, t("opt_tiers"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/", lang, prop))}">{e(t("btn_reset"))}</a></form>'
    )
    pills = (
        (t("pill_all"), "/", not any((q_raw, f_state, f_verdict, f_tier, f_domain))),
        (t("pill_physical"), "/?domain=physical", f_domain == "physical" and not f_verdict),
        (t("pill_non_physical"), "/?domain=non_physical", f_domain == "non_physical" and not f_verdict),
        (t("pill_supported"), "/?verdict=supported", f_verdict == "supported"),
        (t("pill_measured"), "/?verdict=measured", f_verdict == "measured"),
        (t("pill_running"), "/?state=running", f_state == "running"),
    )
    quick_pills = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>' for lbl, u, on in pills
    ) + "</div>"

    def exp_cell(r):
        raw_h = (r.get("hypothesis") or "").strip()
        hyp = (raw_h[:72].rsplit(" ", 1)[0] + "…") if len(raw_h) > 72 else raw_h
        return link("exp", r["exp_id"], lang=lang, prop=prop) + (f'<div class="sub">{e(hyp)}</div>' if hyp else "")

    def result_cell(r):
        if isinstance(r.get("delta_mean"), (int, float)) and not isinstance(r.get("delta_mean"), bool):
            return delta_bar(r["delta_mean"], signed=True)
        if isinstance(r.get("single_mean"), (int, float)) and not isinstance(r.get("single_mean"), bool):
            return delta_bar(r["single_mean"], signed=False)
        return DASH

    def env_cell(r):
        return "".join(f'<span class="chip">{e(pin)}</span>' for pin in r["environments"]) or DASH

    def dom_cell(r):
        lbl = t("domain_physical") if r["domain"] == "physical" else t("domain_non_physical")
        return badge(lbl, key=r["domain"])

    cols = [
        (t("col_experiment"), exp_cell, "wrap"), (t("col_domain"), dom_cell),
        (t("col_environment"), env_cell), (t("col_delta_score"), result_cell, "num"),
        (t("col_verdict"), lambda r: b(r.get("verdict"))),
        (t("col_5axes"), lambda r: axes_dots(r.get("axes_sample") or {})),
        (t("col_tier"), lambda r: b(r.get("tier"))), (t("col_runs"), lambda r: e(r.get("runs")), "num"),
        (t("col_created"), lambda r: when(r.get("created_at"))),
    ]
    doc = {
        "home": str(lab.home), "ledger_initialized": has_db, "experiments": shown,
        "module_versions": {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION},
    }
    footer = (
        f'<footer>{e(t("footer_home"))} <code>{e(lab.home)}</code> · JSON: '
        '<a href="/api/experiments">/api/experiments</a> <a href="/api/pool">/api/pool</a> '
        '<a href="/api/specs">/api/specs</a> <a href="/api/environments">/api/environments</a> '
        '<a href="/api/templates">/api/templates</a></footer>'
    )
    if not has_db:
        cta = '<div class="filters">' + "".join(
            f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
            for lbl, u, on in (
                (t("cta_templates"), "/templates", True),
                (t("cta_pool"), "/pool", False),
                (t("cta_specs"), "/specs", False),
            )
        ) + "</div>"
        qs = (
            "autolab-p pool init\n"
            "autolab-p template copy physical/01-reach-safety-sim ./my-reach\n"
            "autolab-p env register ./my-reach/environment/env.yaml\n"
            "autolab-p plan ./my-reach/exp-safety-ab.yaml"
        )
        onboard = card(
            t("empty_home_title"),
            f'<p>{e(t("empty_home_p1"))}</p><p class="muted">{e(t("empty_home_p2"))}</p>{cta}<pre>{e(qs)}</pre>',
            cls="hero",
        )
        return t("title_home"), doc, kpis + onboard + footer, (), "experiments"
    tbl_card = card(t("card_experiments", n=len(shown)), table(shown, cols, t("empty_exps")))
    return t("title_home"), doc, kpis + search_form + quick_pills + tbl_card + footer, (), "experiments"


def _physical_panel(lab, phys, traced, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    runs = phys.get("runs") or []
    envs = phys.get("environments") or {}
    bridges = sorted(
        {br for r in (traced.get("runs") or []) for br in ((r.get("environment") or {}).get("bridges") or [])}
    )
    has_evidence = any(r.get("safety") or r.get("episodes") or r.get("room_messages") for r in runs)
    if not (envs or bridges or has_evidence):
        return ""
    env_cards = []
    for pin in sorted(envs):
        try:
            rec = pipeline.resolve_env(lab, pin)
            sp, saf = rec["spec"], rec["spec"]["safety"]
            wb = saf.get("workspace_bounds")
            wb_txt = f"{wb['low']} .. {wb['high']}" if isinstance(wb, dict) else "-"
            meta = [
                ("mode", b(sp["mode"])), ("simulator", b(sp["simulator"]["engine"])),
                ("embodiment", e(sp["embodiment"]["kind"])), ("on_violation", b(saf["on_violation"])),
                ("bounds", e(wb_txt)),
            ]
            if bridges:
                meta.append(("bridges", " ".join(badge(br, key="phys") for br in bridges)))
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {chips(meta)}</div>')
        except Exception:
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {short(envs[pin])}</div>')
    slot_int = {}
    for r in runs:
        slot_k, val = r.get("slot"), r.get("intervention")
        if val and (slot_k not in slot_int or (slot_int[slot_k] == "not_triggered" and val != "not_triggered")):
            slot_int[slot_k] = val
    audit_rows = [
        {**r, "slot_intervention": slot_int.get(r.get("slot"), r.get("intervention"))}
        for r in runs
        if r.get("safety") or r.get("episodes") or r.get("room_messages") is not None
    ]
    audit_cols = [
        (t("col_slot"), lambda r: e(r.get("slot"))),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_intervention"), lambda r: b(r.get("slot_intervention"))),
        (t("col_violations"), lambda r: e((r.get("safety") or {}).get("violation_count", 0)), "num"),
        (t("col_steps"), lambda r: e((r.get("safety") or {}).get("steps_checked", 0)), "num"),
        (t("col_episodes"), lambda r: e((r.get("episodes") or {}).get("count", 0)), "num"),
        (t("col_success"), lambda r: num((r.get("episodes") or {}).get("success_rate"), 3), "num"),
        (t("col_mean_reward"), lambda r: num((r.get("episodes") or {}).get("mean_reward"), 3), "num"),
        (t("col_room_msgs"), lambda r: e(r["room_messages"]) if r.get("room_messages") is not None else DASH, "num"),
    ]
    svg_by_arm = {}
    for r in runs:
        if "trajectory.svg" in (r.get("artifacts") or []):
            arm = str(r.get("slot") or "").split("/", 1)[0]
            svg_by_arm.setdefault(arm, []).append(r)
    ordered_svgs = []
    arm_lists = list(svg_by_arm.values())
    for idx in range(max((len(v) for v in arm_lists), default=0)):
        for bucket in arm_lists:
            if idx < len(bucket):
                ordered_svgs.append(bucket[idx])
    svg_cards = []
    for r in ordered_svgs[:6]:
        rid = r["run_id"]
        svg_cards.append(
            f'<div class="traj-card"><div class="row"><b>{e(r.get("slot"))}</b> '
            f'{b(r.get("intervention"))} <span class="b ok">{e(t("sha_verified"))}</span> '
            f'{link("run", rid, e(t("inspect")), lang, prop)}</div>'
            f'<img class="traj-img" src="/run/{e(rid)}/artifact/trajectory.svg" '
            f'alt="Sealed rollout trajectory for {e(r.get("slot"))}"></div>'
        )
    gallery = f'<div class="traj-grid">{"".join(svg_cards)}</div>' if svg_cards else ""
    summary = '<div class="row">' + chips([
        (t("col_intervention"), " ".join(b(x) for x in (phys.get("interventions") or [])) or DASH),
        (t("col_episodes"), e(phys.get("total_episodes", 0))),
        (t("col_violations"), e(phys.get("total_violations", 0))),
    ]) + "</div>"
    inner = "".join(env_cards) + summary + table(audit_rows, audit_cols, t("empty_phys")) + gallery
    return card(t("card_phys_studio"), inner, cls="phys-panel")


def view_exp(lab, exp_id, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    status = pipeline.status(lab, exp_id)
    compared = pipeline.compare(lab, exp_id, record=False)
    traced = pipeline.trace(lab, exp_id)
    phys = pipeline.inspect_physical(lab, exp_id)
    by_id = {r["run_id"]: r for r in traced["runs"]}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    sa = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    tampered = str(status.get("conclusion")).startswith("tampered")
    problems = ([f"recorded conclusion: {status['conclusion']}"] if tampered else []) + [
        str(p) for p in compared.get("problems") or []
    ]
    if crit.get("compare"):
        mkpi = kpi(
            t("compare_title", cmp=crit.get("compare")), num(delta.get("mean"), sign=True),
            f'95% CI [{num(iv.get("low"))}, {num(iv.get("high"))}] · n={e(delta.get("n"))} · {e(crit.get("metric"))}',
        )
    else:
        mkpi = kpi(
            t("measure_title", metric=crit.get("metric") or ""), num(sa.get("mean")),
            f'n={e(len(sa.get("values") or {}))} · {e(crit.get("evaluator"))}',
        )
    pins = traced.get("specs") or {}
    eval_done = sum(1 for r in rows if r.get("stage") == "eval" and r.get("state") == "ended")
    eval_sub = f'{e(eval_done)}<span class="sub"> {e(t("evals_of", n=len(status["slots"])))}</span>'
    hero = (
        "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in problems)
        + '<div class="grid">'
        + kpi(t("kpi_verdict"), b(compared.get("verdict")),
              f'state {b(status["state"])} · tier {b(compared.get("tier"))}')
        + mkpi
        + kpi(t("kpi_slots_runs"), eval_sub, e(t("runs_recorded", n=len(rows))))
        + kpi(t("kpi_specs"), chips((k, e(v)) for k, v in pins.items() if v),
              f'granted_by {b(traced.get("granted_by"))} · plan {short(status["plan_digest"])}')
        + "</div>"
    )
    if traced.get("hypothesis"):
        hero += card(t("card_hyp"), f'<p class="hyp">{e(traced["hypothesis"])}</p>', cls="hero")
    chart_lbl = (
        f'{crit.get("compare")} = {delta.get("mean")}' if crit.get("compare")
        else f'{crit.get("metric")} = {sa.get("mean")}'
    )
    def _nj_cell(r):
        return chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items())) or DASH

    arm_cols = [
        (t("col_arm"), lambda r: f'<b>{e(r["arm"])}</b>'), (t("col_mean"), lambda r: num(r.get("mean")), "num"),
        (t("col_per_seed"), lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
        (t("col_not_judged"), _nj_cell),
        (t("col_tiers"), lambda r: " ".join(b(ti) for ti in r.get("tiers") or [])),
    ]
    arms_card = card(
        t("card_arms", metric=crit.get("metric") or "metric"),
        arm_chart(arms, chart_lbl) + table([{"arm": n, **a} for n, a in arms.items()], arm_cols, t("empty_arms")),
    )

    def node_dev(r):
        bn = r.get("binding") or {}
        return f'{e(bn.get("node"))} {short(bn.get("device"))}'

    run_cols = [
        (t("col_slot"), lambda r: e(r["slot"])),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_stage_eval"), lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else ""))),
        (t("col_state"), lambda r: b(r["state"], r.get("refusal"))), (t("col_label"), lambda r: b(r.get("label"))),
        (t("col_duration"), duration, "num"), (t("col_5axes"), axes_dots),
        (t("col_intervention"), lambda r: b(r.get("intervention"))), (t("col_node_dev"), node_dev),
    ]
    prov = {"conclusion": traced["conclusion"], "reused": traced["reused"]}
    body = (
        hero + arms_card + _physical_panel(lab, phys, traced, lang, prop)
        + card(t("card_run_matrix", n=len(rows)), table(rows, run_cols, t("empty_runs")))
        + folded(t("fold_conclusion"), prov)
        + f'<footer>plan_digest <code>{e(status["plan_digest"])}</code></footer>'
    )
    doc = {"status": status, "compare": compared, "trace": traced, "physical": phys}
    return t("title_exp", id=exp_id), doc, body, (("", "", exp_id),), "experiments"


def view_run(lab, run_id, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    traced = pipeline.trace(lab, run_id)
    if "run" not in traced:
        raise Refused(404, f"no run {run_id}")
    run = traced["run"]
    phys = pipeline.inspect_physical(lab, run_id)
    phys_run = (phys.get("runs") or [{}])[0]
    bn, env = run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
    axis_cards = '<div class="grid-5">' + "".join(
        f'<div class="axis-card"><div class="label">{e(a)}</div>{b(run.get(a))}</div>' for a in AXES
    ) + "</div>"
    try:
        lg = pipeline.run_log(lab, run_id, tail_bytes=16384)
        log_html = (
            f'<div class="row">{b(lg.get("source"))} <span class="sub">{size_fmt(lg.get("size"))} · '
            f'<a href="/api/run/{e(run_id)}/log">JSON</a></span></div>'
            + (f'<pre>{e(lg["log_tail"])}</pre>' if lg.get("log_tail")
               else f'<p class="muted">{e(t("empty_log"))}</p>')
        )
    except Exception as err:
        log_html = f'<p class="muted">log unavailable: {e(err)}</p>'
    try:
        files = (pipeline.artifact_read(lab, run_id) or {}).get("files") or []
        art_url = lambda p: f'/api/run/{e(run_id)}/artifact?path={e(quote(p, safe=""))}'
        art_cols = [
            (t("col_path"), lambda f: f'<code>{e(f["path"])}</code>'),
            (t("col_size"), lambda f: size_fmt(f.get("size")), "num"),
            (t("col_sha256"), lambda f: short(f.get("sha256"), 16)),
            (t("col_status"), lambda f: f'<span class="b ok">{e(t("verified_short"))}</span>'),
            (t("col_api"), lambda f: f'<a href="{art_url(f["path"])}">JSON</a>'),
        ]
        art_html = table(files, art_cols, t("empty_outputs"))
        for item in files[:6]:
            p = item["path"]
            if p.endswith(".svg"):
                art_html += (
                    f'<div class="traj-card"><div class="row"><code>{e(p)}</code> '
                    f'<span class="b ok">{e(t("sha_verified"))}</span></div>'
                    f'<img class="traj-img" src="/run/{e(run_id)}/artifact/{e(p)}" alt="{e(p)}"></div>'
                )
            else:
                try:
                    art = pipeline.artifact_read(lab, run_id, path=p, max_bytes=8192)
                    inner = (
                        f'<p class="muted">{e(t("binary_art"))}</p>' if art["is_binary"]
                        else f'<pre>{e(art["text"])}</pre>'
                    )
                    lbl = t("preview_art", path=p, size=size_fmt(art["size"]))
                    art_html += f"<details><summary>{e(lbl)}</summary>{inner}</details>"
                except Exception as err:
                    art_html += f'<div class="alert"><b>{e(getattr(err, "reason", "error"))}</b> {e(p)}: {e(err)}</div>'
        art_card = card(t("card_artifacts", n=len(files)), art_html)
    except Exception as err:
        art_card = card(t("card_artifacts_err"), f'<p class="muted">artifacts unavailable: {e(err)}</p>')

    bridges = env.get("bridges") or []
    traj = phys_run.get("trajectory") or {}
    meta_rows = [
        (t("col_experiment"), link("exp", run.get("exp_id"), lang=lang, prop=prop)),
        (t("col_slot"), e(f"{run.get('slot')} · {run.get('stage')}")),
        ("environment@v", badge(traj.get("env_pin"), key="phys") if traj.get("env_pin") else DASH),
        (t("col_node_dev"), e(f"{bn.get('node', '-')} / {bn.get('device', '-')}")),
        ("bridges", " ".join(badge(br, key="phys") for br in bridges) if bridges else DASH),
        ("evidence_digest", short(run.get("evidence_digest"), 20)), ("job_digest", short(run.get("job_digest"), 20)),
    ]
    alert = f'<div class="alert"><b>refusal</b> {e(run.get("refusal"))}</div>' if run.get("refusal") else ""
    viol_n = (phys_run.get("safety") or {}).get("violation_count", 0)
    m_sub = f'{e(first.get("name") or "no metrics")} · n={e(metrics.get("n"))}'
    prov_cols = [(t("col_field"), lambda r: e(r[0])), (t("col_value"), lambda r: r[1], "wrap")]
    prov_tbl = table(meta_rows, prov_cols, kind="kv")
    dur_sub = f'started {when(run.get("started_at"))} UTC · exit {e(run.get("exit_code"))}'
    body = (
        alert + '<div class="grid">'
        + kpi(t("kpi_state"), b(run.get("state")), f'label {b(run.get("label"))} · tier {b(run.get("tier"))}')
        + kpi(t("kpi_duration"), duration(run), dur_sub)
        + kpi(t("kpi_primary"), num(first.get("value")), m_sub)
        + kpi(t("kpi_intervention"), b(run.get("intervention")), f"{e(t('col_violations'))} {e(viol_n)}")
        + "</div>" + card(t("card_five_axes"), axis_cards) + card(t("card_provenance"), prov_tbl)
        + card(t("card_logs"), log_html) + art_card + folded(t("fold_trace"), run)
        + f'<footer>run_id <code>{e(run_id)}</code></footer>'
    )
    crumbs = (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:]))
    return t("title_run", slot=run.get("slot")), {"run": run, "physical": phys_run}, body, crumbs, "experiments"


def view_pool(lab, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    cfg = pipeline.pool_config(lab)
    if not cfg:
        doc = {"pool": None, "message": "no pool configured: run 'autolab-p pool init'"}
        inner = (
            f'<p>{e(t("pool_setup_p1"))}</p><p class="muted">{e(t("pool_setup_p2"))}</p>'
            "<pre>autolab-p pool init</pre>"
        )
        return t("title_pool"), doc, card(t("card_pool_setup"), inner), (), "pool"
    ps = pipeline.pool_status(lab)
    cfg_nodes = {n["name"]: n for n in cfg.get("nodes") or []}
    nodes = ps.get("nodes") or []
    devs = [d for n in nodes for d in (n.get("devices") or [])]
    gpu_n = sum(d.get("accelerator") == "nvidia" for d in devs)
    cpu_n = sum(d.get("accelerator") == "cpu" for d in devs)
    body = (
        '<div class="grid">'
        + kpi(t("kpi_pool"), e(ps.get("pool")), f'approval {b((ps.get("approval") or {}).get("default") or "-")}')
        + kpi(t("kpi_nodes"), e(len(nodes)), e(t("sub_reachable", n=sum(not n.get("error") for n in nodes))))
        + kpi(t("kpi_accelerators"), e(len(devs)), e(t("sub_gpu_cpu", gpu=gpu_n, cpu=cpu_n)))
        + "</div>"
    )
    for n in nodes:
        host, rq, allow = n.get("host") or {}, n.get("require_quiet") or {}, n.get("allow_gpus")
        ncfg = cfg_nodes.get(n.get("node")) or {}
        bridges = sorted((ncfg.get("allow_bridges") or {}).keys())
        mem = f'{host["memory_mib"] / 1024:.1f} GiB' if isinstance(host.get("memory_mib"), (int, float)) else "-"
        qtxt = ", ".join(f"{k}={v}" for k, v in sorted(rq.items())) if isinstance(rq, dict) and rq else "none"
        meta = [
            ("transport", e(n.get("transport"))), ("arch", e(host.get("machine") or "-")),
            ("RAM", e(mem)), ("quiet policy", badge(qtxt, key="info")),
            ("venvs", e(len(n.get("venvs") or []))), ("caches", e(len(n.get("caches") or []))),
        ]
        if bridges:
            meta.append(("allow_bridges", " ".join(badge(br, key="phys") for br in bridges)))

        def dev_st(d, allowed=allow):
            if d.get("accelerator") == "cpu" or not allowed:
                return b("ready")
            return b("allowed" if d.get("uuid") in allowed else "excluded")

        dcols = [
            (t("col_device"), lambda d: short(d.get("uuid"), 22)),
            (t("col_accelerator"), lambda d: b(d.get("accelerator"))),
            (t("col_model"), lambda d: e(d.get("name") or "-")),
            (t("col_vram"), lambda d: vram_bar(d.get("memory_mib"))),
            (t("col_status"), dev_st), (t("col_driver"), lambda d: e(d.get("driver") or "-")),
        ]
        alert = f'<div class="alert"><b>unreachable</b> {e(n["error"])}</div>' if n.get("error") else ""
        dtbl = table(n.get("devices") or [], dcols, t("empty_devs"))
        body += card(t("card_node", node=n.get("node")), f'{alert}<div class="row">{chips(meta)}</div>{dtbl}')
    footer = '<footer>JSON: <a href="/api/pool">/api/pool</a></footer>'
    return t("title_pool"), ps, body + folded(t("fold_pool"), ps) + footer, (), "pool"


def view_specs(lab, query=None, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    f_kind = next((v for v in (query or {}).get("kind", ()) if v in FILTER_ALLOWED["kind"]), None)
    env_keys = ("mode", "simulator", "embodiment", "on_violation", "evidence_tier")
    envs = [
        {
            "kind": "environment", "pin": row["pin"], "digest": row["digest"],
            "registered_at": row.get("registered_at"),
            "summary": {k: row.get(k) for k in env_keys},
        }
        for row in pipeline.list_envs(lab)
    ]
    shown = [s for s in (pipeline.specs(lab) + envs) if not f_kind or s.get("kind") == f_kind]
    kind_pills = [
        (t("pill_all"), "/specs", f_kind is None),
        *((t(f"b_{k}") if lang != "en" else k.capitalize(), f"/specs?kind={k}", f_kind == k)
          for k in FILTER_ALLOWED["kind"]),
    ]
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(href, lang, prop))}">{e(lbl)}</a>'
        for lbl, href, on in kind_pills
    ) + "</div>"

    def sum_cell(r):
        s = r.get("summary") if isinstance(r.get("summary"), dict) else {}
        return chips((k, e(v)) for k, v in sorted(s.items()) if v not in (None, {}, []))

    cols = [
        (t("col_pin"), lambda r: f"<code>{e(r.get('pin'))}</code>"), (t("col_kind"), lambda r: b(r.get("kind"))),
        (t("col_summary"), sum_cell, "wrap"), (t("col_digest"), lambda r: short(r.get("digest"))),
        (t("col_registered"), lambda r: when(r.get("registered_at"))),
    ]
    versions = {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}
    body = (
        fbar + card(t("card_registry", n=len(shown)), table(shown, cols, t("empty_specs")))
        + f'<details><summary>{e(t("fold_versions", n=len(versions)))}</summary><div class="row">'
        + chips((k, e(v)) for k, v in sorted(versions.items())) + "</div></details>"
        + '<footer>JSON: <a href="/api/specs">/api/specs</a> <a href="/api/environments">/api/environments</a></footer>'
    )
    return t("title_specs"), shown, body, (), "specs"


def view_templates(lab, query=None, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    query = query or {}
    f_cat = next((v for v in query.get("category", ()) if v in FILTER_ALLOWED["category"]), None)
    inst_only = (query.get("installed") or [""])[0] == "1"
    data = pipeline.list_templates(category=f_cat, installed_only=inst_only, home=lab.home)
    items = data.get("templates") or []
    tpl_pills = (
        (t("pill_all_n", n=11), "/templates", not f_cat and not inst_only),
        (t("pill_non_physical_n", n=4), "/templates?category=non_physical", f_cat == "non_physical" and not inst_only),
        (t("pill_physical_n", n=7), "/templates?category=physical", f_cat == "physical" and not inst_only),
        (t("pill_installed_only"), "/templates?installed=1", inst_only),
    )
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>' for lbl, u, on in tpl_pills
    ) + "</div>"

    def render_cards(group):
        cards = []
        for tpl in group:
            st_badge = b("installed") if tpl.get("installed") else b("available", key="na")
            def_badge = b("default", key="info") if tpl.get("default") else ""
            tier_b, hw_b = b(tpl.get("evidence_tier")), b(tpl.get("hardware"))
            swaps = tpl.get("swap_points") or []
            swap_items = []
            for sp in swaps[:3]:
                if isinstance(sp, dict):
                    p_txt, sym_txt = e(sp.get("path") or ""), e(sp.get("symbol") or "")
                    tip = e(sp.get("purpose") or "")
                    swap_items.append(
                        f'<div class="swap-row" title="{tip}"><code>{p_txt}</code>'
                        f' <span class="muted">{sym_txt}</span></div>'
                    )
                else:
                    swap_items.append(f'<div class="swap-row"><code>{e(sp)}</code></div>')
            swap_html = f'<div class="swap-list">{"".join(swap_items)}</div>' if swap_items else ""
            cmd = (
                f"autolab-p template copy {tpl['id']} ./my-project" if tpl.get("installed")
                else f"autolab-p template install {tpl['id']}"
            )
            cards.append(
                '<section class="card tpl-card">'
                f'<div class="row">{st_badge} {def_badge} {tier_b} {hw_b}</div>'
                f'<div class="tpl-title">{e(tpl.get("name"))}</div>'
                f'<div class="sub"><code>{e(tpl.get("id"))}</code> · entry <code>{e(tpl.get("entry_exp"))}</code></div>'
                f'{swap_html}<div class="tpl-cmd">{e(cmd)}</div></section>'
            )
        if not cards:
            return f'<p class="muted">{e(t("empty_tpls"))}</p>'
        return f'<div class="tpl-grid">{"".join(cards)}</div>'

    non_phys = [x for x in items if x.get("category") == "non_physical"]
    phys = [x for x in items if x.get("category") == "physical"]
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_catalog"), e(data.get("count", 0)), e(t("sub_installed_local", n=data.get("installed_count", 0))))
        + kpi(t("kpi_non_physical"), e(len(non_phys)), e(t("sub_non_phys_desc")))
        + kpi(t("kpi_physical"), e(len(phys)), e(t("sub_phys_desc")))
        + "</div>"
    )
    sections = ""
    if non_phys or f_cat == "non_physical":
        sections += f'<h2>{e(t("sec_non_phys_tpl", n=len(non_phys)))}</h2>' + render_cards(non_phys)
    if phys or f_cat == "physical":
        sections += f'<h2>{e(t("sec_phys_tpl", n=len(phys)))}</h2>' + render_cards(phys)
    body = kpis + fbar + sections + '<footer>JSON: <a href="/api/templates">/api/templates</a></footer>'
    return t("title_templates"), data, body, (), "templates"


def _int_param(query, name, default, lo, hi):
    raw = (query.get(name) or [None])[0]
    if raw is None:
        return default
    if not str(raw).isascii() or not str(raw).isdigit() or not lo <= int(raw) <= hi:
        raise Refused(400, f"bad {name}")
    return int(raw)


def _check_id(ident):
    if not ID.match(ident):
        raise Refused(400, "malformed id")
    return ident


def _serve_verified_svg(lab, run_id, rel_path):
    if not ART_PATH_RE.fullmatch(rel_path) or ".." in rel_path.split("/") or not rel_path.endswith(".svg"):
        raise Refused(400, "only sealed .svg artifacts can be served inline")
    try:
        art = pipeline.artifact_read(lab, run_id, path=rel_path, max_bytes=262144)
    except Exception as err:
        reason = getattr(err, "reason", None)
        code = {"artifact_not_found": 404, "artifact_tampered": 409, "unknown_run": 404}.get(reason, 400)
        raise Refused(code, str(err))
    if art.get("is_binary") or art.get("truncated") or not isinstance(art.get("text"), str):
        raise Refused(400, "invalid svg artifact")
    return "image/svg+xml; charset=utf-8", art["text"].encode("utf-8"), {"Content-Security-Policy": SVG_CSP}


def route(lab, path, query=None, lang="en", prop=False):
    query = query or {}
    api = path.startswith("/api/")
    parts = [unquote(part) for part in (path[4:] if api else path).split("/")[1:]]
    if parts in ([""], ["experiments"]) and (api or parts == [""]):
        return (*view_home(lab, query, lang, prop), api)
    if parts == ["pool"]:
        return (*view_pool(lab, lang, prop), api)
    if parts == ["specs"]:
        return (*view_specs(lab, query, lang, prop), api)
    if parts == ["environments"] and api:
        return "environments", {"environments": pipeline.list_envs(lab)}, None, (), "specs", True
    if parts == ["templates"]:
        return (*view_templates(lab, query, lang, prop), api)
    try:
        if len(parts) == 2 and parts[0] in ("exp", "run"):
            view = view_exp if parts[0] == "exp" else view_run
            return (*view(lab, _check_id(parts[1]), lang, prop), api)
        if api and len(parts) == 3 and parts[0] == "run" and parts[2] in ("log", "artifact"):
            rid = _check_id(parts[1])
            if parts[2] == "log":
                doc = pipeline.run_log(lab, rid, tail_bytes=_int_param(query, "tail", 16384, 1, 65536))
            else:
                doc = pipeline.artifact_read(
                    lab, rid, path=(query.get("path") or [None])[0],
                    max_bytes=_int_param(query, "max_bytes", 32768, 1, 262144),
                )
            return parts[2], doc, None, (), "experiments", True
    except Exception as err:
        reason = getattr(err, "reason", None)
        if reason in ("unknown_experiment", "unknown_run", "artifact_not_found"):
            raise Refused(404, str(err))
        if reason == "artifact_tampered":
            raise Refused(409, str(err))
        if reason:
            raise Refused(400, str(err))
        raise
    raise Refused(404, "not found")


class Handler(BaseHTTPRequestHandler):
    def version_string(self):
        return f"autolab-studio/{MODULE_VERSION}"

    def do_HEAD(self):
        self.do_GET(head=True)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.refuse_method
        raise AttributeError(name)

    def refuse_method(self):
        msg = b"405 method not allowed: AutoLab Studio is read-only\n"
        self.answer(405, "text/plain; charset=utf-8", msg, {"Allow": "GET, HEAD"})

    def do_GET(self, head=False):
        extra = None
        try:
            kind, data, extra = self.render()
            status = 200
        except Refused as err:
            status, kind, data = err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode()
        except Exception as err:
            self.log_error("studio ui error %s: %s", type(err).__name__, err)
            status, kind, data = 500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode()
        self.answer(status, kind, data, extra=extra, head=head)

    def render(self):
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if self.server.loopback and not LOOPBACK_HOST.match(host_hdr):
            raise Refused(400, "Host must be a loopback name")
        url = urlsplit(self.path)
        if len(self.path) > 512 or not url.path.startswith("/") or "//" in url.path:
            raise Refused(400, "malformed path")
        if url.path == "/static/style.css":
            return "text/css; charset=utf-8", STYLE_BYTES, None
        if url.path == "/favicon.ico":
            return "image/svg+xml", b"", None
        raw_parts = [unquote(part) for part in url.path.split("/")[1:]]
        if len(raw_parts) >= 4 and raw_parts[0] == "run" and raw_parts[2] == "artifact":
            return _serve_verified_svg(self.server.lab, _check_id(raw_parts[1]), "/".join(raw_parts[3:]))
        query = parse_qs(url.query)
        lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
        prop = (lang != "en") or (explicit and self.server.lang != "en")
        raw_r = query.get("refresh", [self.server.refresh])[0]
        refresh = int(raw_r) if str(raw_r).isascii() and str(raw_r).isdigit() else 0
        path = url.path if url.path == "/" else url.path.rstrip("/")
        title, doc, body, crumbs, tab, api = route(self.server.lab, path, query, lang, prop)
        if api or body is None:
            return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode(), None
        keep_pairs = [
            f"{k}={quote(v, safe='')}"
            for k, allowed in FILTER_ALLOWED.items()
            for v in (query.get(k) or ())[:1]
            if v in allowed
        ]
        if (query.get("installed") or [""])[0] == "1":
            keep_pairs.append("installed=1")
        q_val = ((query.get("q") or [""])[0] or "").strip()[:80]
        if q_val:
            keep_pairs.append(f"q={quote(q_val, safe='')}")
        full_path = f"{path}?{'&'.join(keep_pairs)}" if keep_pairs else path
        api_path = "/api/experiments" if path == "/" else "/api" + path
        rendered = page(title, body, min(refresh, 3600), crumbs, full_path, api_path, tab, lang, prop).encode()
        return "text/html; charset=utf-8", rendered, None

    def answer(self, status, kind, data, extra=None, head=False):
        self.send_response(status)
        hdrs = {**HEADERS, "Content-Type": kind, "Content-Length": str(len(data)), **(extra or {})}
        for key, val in hdrs.items():
            self.send_header(key, val)
        self.end_headers()
        if not head and self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)


def server(lab, host="127.0.0.1", port=0, refresh=0, verbose=False, lang="en"):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.lab, httpd.refresh, httpd.verbose = lab, refresh, verbose
    httpd.loopback, httpd.daemon_threads, httpd.lang = host in LOOPBACK, True, lang if lang in LANG_MODES else "en"
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-p ui", description="AutoLab Studio read-only web workbench")
    for flag, kw in (("--home", {"default": str(pipeline.DEFAULT_HOME)}), ("--pool", {}), ("--artifacts", {}),
                     ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 0}),
                     ("--refresh", {"type": int, "default": 0}),
                     ("--lang", {"choices": LANG_MODES, "default": "en"}), ("--quiet", {"action": "store_true"})):
        parser.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        lab = pipeline.PhysLab(args.home, args.pool, args.artifacts, read_only=True, allow_missing=True)
        httpd = server(lab, args.host, args.port, args.refresh, not args.quiet, args.lang)
    except Exception as err:
        err_doc = {"error": getattr(err, "reason", None) or type(err).__name__, "message": str(err)}
        print(json.dumps(err_doc), file=sys.stderr)
        return 1
    if not httpd.loopback:
        print(f"warning: serving {args.host} beyond the loopback (no authentication)", file=sys.stderr)
    host, port = httpd.server_address[:2]
    addr = f"[{host}]" if ":" in host else host
    ready = {
        "ui": f"http://{addr}:{port}/", "home": str(lab.home),
        "read_only": True, "studio": MODULE_VERSION, "lang": args.lang,
    }
    print(json.dumps(ready), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
