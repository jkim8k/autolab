"""AutoLab Studio UI v2.3: Hypothesis-driven AI/ML & Physical AI workbench with Zero-JS i-agent & Auto Mode.

MODULE_VERSION 2.3 (2.2: Problem->Experiment & --agent; 2.3: 50/50 starters/benchmarks + anti-maxing chips)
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

from . import agent, pipeline

MODULE_VERSION = "2.3"
MAX_POST_BYTES = 65536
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
    "category": ("starters", "benchmarks"),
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
    "phys": set("physical environment mujoco isaac_sim armed observed benchmarks".split()),
    "info": set(
        "non_physical smoke real owner measured ledger runtime executor benchmark sim default starters".split()
    ),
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
    raw_k = str(val if key is None else key).lower()
    tone = "bad" if raw_k.startswith("tampered") else next((t for t, w in TONE.items() if raw_k in w), "na")
    shown = I18N.get(lang, I18N["en"]).get(f"b_{str(val).lower()}", val)
    eff_tip = title if title else (str(val) if str(shown) != str(val) else None)
    tip = f' title="{e(eff_tip)}"' if eff_tip else ""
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


def _diff_details(code_diff, lang="en"):
    if not (code_diff or "").strip():
        return ""
    lbl = tr(lang, "auto_diff_summary")
    return f'<details><summary>{e(lbl)}</summary><pre class="diff-pre">{e(code_diff.strip())}</pre></details>'


def _nice_axis_bounds(vals, metric_name, has_delta):
    m_low = str(metric_name or "").lower()
    lo_v, hi_v = min(vals), max(vals)
    unit_names = ("success_rate", "violation_rate", "accuracy", "pass_rate", "precision", "recall", "f1")
    is_unit = (
        not has_delta
        and (m_low in unit_names or m_low.endswith("_rate") or (0.0 <= lo_v and hi_v <= 1.0))
    )
    if is_unit:
        return 0.0, 1.0, (0.0, 0.5, 1.0)
    span = hi_v - lo_v
    if span < 1e-6:
        step = 0.25 if abs(hi_v) <= 1.0 else max(1.0, round(abs(hi_v) * 0.25, 1))
        lo, hi = math.floor(lo_v / step - 1) * step, math.ceil(hi_v / step + 1) * step
    else:
        mag = 10.0 ** math.floor(math.log10(span))
        raw = span / mag
        step = mag * (0.2 if raw <= 1.5 else 0.5 if raw <= 3.5 else 1.0)
        lo = math.floor(min(0.0 if lo_v > 0 else lo_v, lo_v) / step) * step
        hi = math.ceil(hi_v / step) * step
        if hi - lo < step:
            hi = lo + step
    return lo, hi, (lo, (lo + hi) / 2.0, hi)


def problem_trend_chart(prob, lang="en"):
    pts = [x for x in (prob.get("experiments") or []) if isinstance(x.get("score"), (int, float))]
    if not pts:
        return f'<p class="muted">{e(tr(lang, "prob_trend_empty"))}</p>'
    vals = [p["score"] for p in pts]
    lo, hi, ticks = _nice_axis_bounds(vals, prob.get("metric"), any(p.get("score_is_delta") for p in pts))
    w, h, pad_l, pad_r, pad_t, pad_b = 760, 225, 62, 34, 42, 36
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b

    def x_at(i):
        if len(pts) == 1:
            return round(pad_l + plot_w / 2.0, 1)
        return round(pad_l + 28 + (plot_w - 56) * i / (len(pts) - 1), 1)

    def y_at(v):
        return round(pad_t + plot_h * (hi - v) / (hi - lo), 1)

    title_lbl = tr(lang, "prob_trend_title", metric=prob.get("metric") or "score")
    out = [f'<svg class="trend-svg" viewBox="0 0 {w} {h}" role="img" aria-label="{e(title_lbl)}">']
    for gv in ticks:
        gy = y_at(gv)
        out.append(
            f'<line class="grid-line" x1="{pad_l}" y1="{gy}" x2="{w - pad_r}" y2="{gy}"/>'
            f'<text class="tick" x="{pad_l - 8}" y="{gy + 4}" text-anchor="end">{num(gv, 2)}</text>'
        )
    if lo < 0.0 < hi:
        zy = y_at(0.0)
        out.append(f'<line class="zero" x1="{pad_l}" y1="{zy}" x2="{w - pad_r}" y2="{zy}"/>')
    coords = [(x_at(i), y_at(p["score"]), p) for i, p in enumerate(pts)]
    if len(coords) >= 2:
        poly = " ".join(f"{x},{y}" for x, y, _ in coords)
        out.append(f'<polyline class="trend-line" points="{poly}"/>')
    for x, y, p in coords:
        v = p.get("verdict")
        cls = "ok" if v in ("supported", "measured") else ("bad" if v == "not_supported" else "warn")
        if p.get("intervention_triggered"):
            cls = "warn"
        if p.get("is_champion"):
            out.append(f'<circle class="trend-halo" cx="{x}" cy="{y}" r="10"/>')
        sign = bool(p.get("score_is_delta"))
        val_txt = num(p["score"], 3, sign=sign)
        star = "★ " if p.get("is_champion") else ""
        lbl_y = max(16.0, y - 16.0)
        out.append(
            f'<circle class="trend-pt {cls}" cx="{x}" cy="{y}" r="5.5">'
            f'<title>#{p["index"]} {e(p["exp_id"])}: {val_txt}</title></circle>'
            f'<text class="val" x="{x}" y="{lbl_y}" text-anchor="middle">{star}{val_txt}</text>'
            f'<text class="tick" x="{x}" y="{h - 10}" text-anchor="middle">#{p["index"]}</text>'
        )
    return "".join(out) + "</svg>"


def page(
    title, body, refresh=0, crumbs=(), path="/", api=None, tab="experiments",
    lang="en", prop=False, agent_enabled=False, head_actions="", subtitle="",
):
    t = lambda k, **kw: tr(lang, k, **kw)
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    nav_items = (
        ("experiments", "/", t("tab_experiments")),
        ("agent", "/agent", t("tab_agent")),
        ("templates", "/templates", t("tab_templates")),
        ("pool", "/pool", t("tab_pool")),
        ("specs", "/specs", t("tab_specs")),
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
    mode_pill = (
        f'<span class="b ok">{e(t("mode_agent"))}</span>' if agent_enabled
        else f'<span class="b info">{e(t("mode_readonly"))}</span>'
    )
    act_html = f'<div class="page-actions">{head_actions}</div>' if head_actions else ""
    sub_html = f'<p class="page-sub">{e(subtitle)}</p>' if subtitle else ""
    return (
        f'<!DOCTYPE html><html lang="{e(lang)}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
        f'<title>{e(title)} - {brand_txt}</title>'
        f'<link rel="icon" href="{fav}"><link rel="stylesheet" href="/static/style.css"></head>'
        f'<body><header><a class="brand" href="{e(with_lang("/", lang, prop))}">'
        f'<span class="brand-mark">A</span>{brand_txt}</a>'
        f'<nav class="tabs" aria-label="Primary">{tabs}</nav><nav class="crumbs">{trail}</nav>'
        f'<div class="tools">{mode_pill}{l_sw}'
        f'<span>{e(t("refresh"))}</span>{choices}{api_link}</div></header>'
        f'<main><div class="page-head"><div><h1>{e(title)}</h1>{sub_html}</div>'
        f'{act_html}</div>{body}</main></body></html>'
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
    table_i18n = I18N.get(lang, I18N["en"])
    for val in options:
        sel = " selected" if current == val else ""
        fb = val.replace("_", " ")
        disp = table_i18n.get(f"b_{val}", fb)
        opts.append(f'<option value="{e(val)}"{sel}>{e(disp)}</option>')
    return f'<select name="{e(name)}" aria-label="{e(label)}">{"".join(opts)}</select>'


def _cli_design_guide_card(lang="en", *, compact=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    cmds = (
        '# 1) AI에게 처음부터 맡기기 (Codex CLI / Gemini CLI 프롬프트):\n'
        '"AutoLab을 세팅하고 SWE-bench 하네스 벤치마크 문제를 만들어 기준선 실험을 돌린 뒤 스튜디오 UI를 켜줘"\n\n'
        '# 2) 또는 원샷 CLI 명령 1줄:\n'
        "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline --lang ko"
        if lang == "ko"
        else '# 1) Ask Codex CLI or Gemini CLI (one sentence):\n'
        '"Set up AutoLab, bootstrap the SWE-bench harness problem, run the baseline, and launch Studio UI"\n\n'
        '# 2) Or run one-shot CLI bootstrap:\n'
        "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline"
    )
    if compact:
        return (
            f'<details class="new-prob"><summary>{e(t("cli_design_summary"))}</summary>'
            f'<p>{e(t("cli_design_body"))}</p><pre>{e(cmds)}</pre>'
            f'<p class="muted">{e(t("cli_design_note"))}</p></details>'
        )
    return card(
        t("cli_design_title"),
        f'<p>{e(t("cli_design_body"))}</p><pre>{e(cmds)}</pre>'
        f'<p class="muted">{e(t("cli_design_note"))}</p>',
        cls="hero",
    )


def view_problems(lab, query=None, lang="en", prop=False, *, agent_enabled=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    query = query or {}
    q_raw = ((query.get("q") or [""])[0] or "").strip()[:80]
    f_domain = next((v for v in query.get("domain", ()) if v in FILTER_ALLOWED["domain"]), None)
    has_db = pipeline.has_ledger(lab)
    all_probs = pipeline.list_problems(lab)
    shown = pipeline.list_problems(lab, domain=f_domain, query=q_raw)
    all_exps = [ex for p in all_probs for ex in (p.get("experiments") or [])]
    pool_cfg = pipeline.pool_config(lab)
    nodes = (pool_cfg or {}).get("nodes") or []
    gpu_cnt = sum(len(n.get("allow_gpus") or []) for n in nodes)
    phys_p = sum(1 for p in all_probs if p.get("domain") == "physical")
    sup_e = sum(1 for r in all_exps if r.get("verdict") in ("supported", "measured"))
    int_e = sum(1 for r in all_exps if r.get("intervention_triggered"))
    viol_e = sum(r.get("total_violations", 0) for r in all_exps)
    pool_lbl = t("node_one") if len(nodes) == 1 else t("node_many", n=len(nodes))
    pool_name = (pool_cfg or {}).get("name") or t("unconfigured")
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_problems"), e(len(all_probs)),
              e(t("sub_phys_split", phys=phys_p, non_phys=len(all_probs) - phys_p)))
        + kpi(t("kpi_experiments"), e(len(all_exps)), e(t("sub_sup_of", sup=sup_e)))
        + kpi(t("kpi_interlocks"), e(int_e), e(t("sub_violations", n=viol_e)))
        + kpi(t("kpi_pool"), e(pool_lbl),
              t("sub_pool_inspect", name=e(pool_name), gpu=e(gpu_cnt), href=e(with_lang("/pool", lang, prop))))
        + "</div>"
    )
    doc = {
        "home": str(lab.home), "ledger_initialized": has_db, "problems": shown,
        "module_versions": {**pipeline.CORE_MODULE_VERSIONS, **pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION},
    }
    footer = (
        f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · MITNC-1.0 (No Claude) · '
        f'{e(t("footer_home"))} <code>{e(lab.home)}</code> · JSON: '
        '<a href="/api/problems">/api/problems</a> · <a href="/api/experiments">/api/experiments</a> · '
        '<a href="/api/pool">/api/pool</a> · <a href="/api/specs">/api/specs</a> · '
        '<a href="/api/templates">/api/templates</a></footer>'
    )
    if not has_db and not all_probs:
        cta = '<div class="filters">' + "".join(
            f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
            for lbl, u, on in (
                (t("cta_agent"), "/agent", True), (t("cta_templates"), "/templates", False),
                (t("cta_pool"), "/pool", False), (t("cta_specs"), "/specs", False),
            )
        ) + "</div>"
        qs = (
            "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\n"
            "autolab-p ui --agent"
        )
        onboard = card(
            t("empty_home_title"),
            f'<p>{e(t("empty_home_p1"))}</p><p class="muted">{e(t("empty_home_p2"))}</p>{cta}<pre>{e(qs)}</pre>',
            cls="hero",
        )
        return t("title_home"), doc, kpis + onboard + footer, (), "experiments"

    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">' if prop else ""
    flat_href = with_lang("/experiments", lang, prop)
    search_form = (
        f'<form class="searchbar" method="get" action="/">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_prob_ph"))}">'
        + _select_html("domain", FILTER_ALLOWED["domain"], f_domain, t("opt_domains"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/", lang, prop))}">{e(t("btn_reset"))}</a>'
        + f'<a class="btn" href="{e(flat_href)}">{e(t("btn_flat_table"))}</a></form>'
    )
    guide_box = _cli_design_guide_card(lang, compact=True)

    cards = []
    for p in shown:
        pid = p["problem_id"]
        is_phys = p.get("domain") == "physical"
        dom_b = badge(t("domain_physical" if is_phys else "domain_non_physical"), key=p.get("domain"))
        src_b = (
            f'<span class="b info">{e(t("prob_cli_grouped"))}</span>' if p.get("auto_synthesized")
            else f'<span class="b ok">{e(t("prob_ws_linked"))}</span>'
        )
        pins = []
        if p.get("benchmark_pin"):
            pins.append((t("prob_bm_fixed"), f'<code>{e(p["benchmark_pin"])}</code>'))
        if p.get("environment_pin"):
            pins.append((t("prob_env_pin"), f'<code>{e(p["environment_pin"])}</code>'))
        champ = p.get("champion")
        latest = p.get("latest")
        if champ:
            c_sign = bool(champ.get("score_is_delta"))
            champ_val = f'#{champ["index"]} · {num(champ["score"], 3, sign=c_sign)} ' + (
                f'<span class="b ok">{e(t("prob_champ_badge"))}</span>'
            )
        else:
            champ_val = DASH
        if latest:
            l_sign = bool(latest.get("score_is_delta"))
            lat_val = f'#{latest["index"]} · {b(latest.get("verdict"))} {num(latest["score"], 3, sign=l_sign)}'
        else:
            lat_val = DASH
        mini_kpis = (
            '<div class="prob-kpis">'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_exps"))}</div>'
            f'<div class="val-sm">{e(p["experiment_count"])}</div></div>'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_champ"))}</div>'
            f'<div class="val-sm">{champ_val}</div></div>'
            f'<div class="prob-kpi"><div class="lbl-sm">{e(t("prob_kpi_latest"))}</div>'
            f'<div class="val-sm">{lat_val}</div></div></div>'
        )
        exps = p.get("experiments") or []
        tail_exps = exps[-5:]
        tree_rows = []
        if len(exps) > 5:
            tree_rows.append(
                f'<div class="sub">{link("problem", pid, e(t("prob_more_exps", n=len(exps) - 5)), lang, prop)}</div>'
            )
        for ex in tail_exps:
            c_cls = " champ" if ex.get("is_champion") else ""
            s_val = num(ex["score"], 3, sign=bool(ex.get("score_is_delta"))) if ex.get("score") is not None else DASH
            saf_b = ""
            if is_phys:
                saf_b = b("applied" if ex.get("intervention_triggered") else "not_triggered")
            star_b = f'<span class="b ok">{e(t("prob_champ_badge"))}</span>' if ex.get("is_champion") else ""
            disp = ex.get("display_title") or ex["exp_id"]
            short_h = ex["exp_id"][-8:]
            eid_l = link("exp", ex["exp_id"], e(disp), lang, prop)
            title_a = f'<span class="exp-node-title" title="{e(ex["exp_id"])}">{eid_l}</span>'
            hash_c = f'<code class="exp-hash" title="{e(ex["exp_id"])}">{e(short_h)}</code>'
            tree_rows.append(
                f'<div class="exp-node{c_cls}"><span class="exp-idx">#{ex["index"]}</span>'
                f'{title_a}{hash_c}{b(ex.get("verdict"))} <b>{s_val}</b> {saf_b} {star_b}</div>'
            )
        tree_html = (
            f'<div class="exp-tree">{"".join(tree_rows)}</div>' if tree_rows
            else f'<p class="muted">{e(t("prob_no_exps"))}</p>'
        )
        open_href = with_lang(f"/problem/{pid}", lang, prop)
        ws_btn = (
            f'<a class="btn" href="{e(open_href)}#auto-mode">{e(t("prob_auto_btn"))}</a>'
            if agent_enabled else ""
        )
        cards.append(
            f'<section class="card prob-card{" phys-prob" if is_phys else ""}">'
            f'<div class="row">{dom_b} {src_b} {chips(pins)}</div>'
            f'<div class="prob-title">{link("problem", pid, e(p["title"]), lang, prop)}</div>'
            f'<p class="prob-goal">{e(p.get("goal") or "")}</p>'
            f'{mini_kpis}{tree_html}'
            f'<div class="prob-foot">{ws_btn}'
            f'<a class="btn primary" href="{e(open_href)}">{e(t("btn_open_problem"))} →</a></div></section>'
        )
    empty_p = card("", f'<p class="muted">{e(t("empty_problems"))}</p>')
    grid = f'<div class="prob-grid">{"".join(cards)}</div>' if cards else empty_p
    return t("title_home"), doc, kpis + search_form + guide_box + grid + footer, (), "experiments"


def _auto_rounds_html(sess, lang="en", prop=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    rounds = (sess or {}).get("rounds") or []
    if not rounds:
        return ""
    items = []
    for r in rounds:
        st = r.get("status") or "done"
        eid = r.get("exp_id")
        exp_link = link("exp", eid, f"<code>{e(eid)}</code>", lang, prop) if eid else ""
        v_b = b(r.get("verdict")) if r.get("verdict") else ""
        d_s = f'<b>{num(r.get("delta"), 4, sign=True)}</b>' if isinstance(r.get("delta"), (int, float)) else ""
        rew_s = f"{r['mean_reward']:.3f}" if isinstance(r.get("mean_reward"), (int, float)) else ""
        rew_chip = f'<span class="chip">{e(t("prob_mean_reward", val=rew_s))}</span>' if rew_s else ""
        ho_v, gap_v = r.get("held_out_score"), r.get("generalization_gap")
        ho_chip = ""
        if isinstance(ho_v, (int, float)):
            gap_s = f" · gap {gap_v:+.3f}" if isinstance(gap_v, (int, float)) else ""
            ho_chip = f'<span class="chip">held-out <b>{ho_v:.3f}</b>{e(gap_s)}</span>'
        pers_row = (
            f'<div class="pers-note">{e(r["persuasiveness"])}</div>'
            if r.get("persuasiveness") else ""
        )
        pin_chip = (
            f'<span class="chip">{e(r.get("prev_pin"))} → <b>{e(r.get("new_pin"))}</b></span>'
            if r.get("new_pin") else ""
        )
        items.append(
            f'<div class="round-card {e(st)}">'
            f'<div class="row"><b>{e(t("auto_round_lbl", n=r.get("round")))}</b> '
            f'{b(st)} {v_b} {d_s} {ho_chip} {rew_chip} {pin_chip} {exp_link}</div>'
            f'<div class="round-kv"><b>{e(t("auto_analysis_lbl"))}:</b> {e(r.get("analysis") or "")}</div>'
            f'<div class="round-kv"><b>{e(t("auto_hyp_lbl"))}:</b> {e(r.get("hypothesis") or "")}</div>'
            + (f'<div class="round-kv"><b>{e(t("auto_patch_lbl"))}:</b> <code>{e(r.get("edit_summary"))}</code></div>'
               if r.get("edit_summary") else "")
            + pers_row + _diff_details(r.get("code_diff"), lang)
            + "</div>"
        )
    return (
        f'<h3>{e(t("auto_timeline_title", n=len(rounds)))}</h3>'
        f'<div class="round-list">{"".join(items)}</div>'
    )


def _auto_control_html(lab, lang, prop, *, problem=None, return_to="agent", agent_enabled=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    sess = agent.load_auto_session(lab.home)
    is_running = bool(sess and sess.get("status") == "running")
    action_url = with_lang("/agent", lang, prop)
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">'
    banner = ""
    if is_running:
        b_msg = t("auto_running_banner", cur=sess.get("current_round", 0), max=sess.get("max_rounds", 0))
        banner = (
            f'<div class="auto-banner"><span>{e(b_msg)}</span>'
            f'<form class="inline-form" method="post" action="{e(action_url)}">{lang_in}'
            '<input type="hidden" name="action" value="stop_auto">'
            f'<input type="hidden" name="return_to" value="{e(return_to)}">'
            + (f'<input type="hidden" name="problem_id" value="{e(problem["problem_id"])}">' if problem else "")
            + f'<button class="btn bad" type="submit">{e(t("prob_auto_stop"))}</button></form></div>'
        )
    err_html = f'<div class="alert"><b>error</b> {e(sess["error"])}</div>' if (sess and sess.get("error")) else ""
    form_html = ""
    if agent_enabled and not is_running:
        round_opts = "".join(
            f'<option value="{n}"{" selected" if n == 2 else ""}>{n}</option>' for n in range(1, 6)
        )
        if problem:
            target_in = (
                f'<input type="hidden" name="problem_id" value="{e(problem["problem_id"])}">'
                + (f'<input type="hidden" name="template_id" value="{e(problem["template_id"])}">'
                   if problem.get("template_id") else "")
            )
            def_goal = problem.get("goal") or problem.get("title") or ""
            can_start = bool(problem.get("workspace_dir"))
        else:
            probs = [p for p in pipeline.list_problems(lab) if p.get("workspace_dir")]
            pref = t("auto_target_prefix")
            opts = [
                f'<option value="p:{e(p["problem_id"])}">[{e(pref)}] {e(p["title"])}</option>' for p in probs
            ]
            target_in = (
                f'<label class="field">{e(t("auto_select_target"))}'
                f'<select name="auto_target">{"".join(opts)}</select></label>'
            )
            def_goal = ""
            can_start = bool(opts)
        if can_start:
            form_html = (
                f'<form method="post" action="{e(action_url)}">{lang_in}'
                '<input type="hidden" name="action" value="start_auto">'
                f'<input type="hidden" name="return_to" value="{e(return_to)}">'
                f'<div class="form-grid">{target_in if not problem else ""}'
                f'<label class="field">{e(t("prob_goal_lbl"))}'
                f'<input type="text" name="goal" value="{e(def_goal)}" '
                f'placeholder="{e(t("prob_auto_goal_ph"))}"></label>'
                f'<label class="field">{e(t("prob_auto_rounds"))}'
                f'<select name="max_rounds">{round_opts}</select></label></div>'
                + (target_in if problem else "")
                + f'<div class="row"><button class="btn primary" type="submit">{e(t("prob_auto_start"))}</button>'
                f'<span class="sub">{e(t("prob_auto_safety_note"))}</span></div></form>'
            )
        else:
            form_html = f'<p class="muted">{e(t("prob_auto_no_ws"))}</p>'
    elif not agent_enabled:
        form_html = f'<p class="muted">{e(t("prob_ro_hint"))}</p>'
    show_sess = sess and (problem is None or sess.get("problem_id") == problem["problem_id"])
    sess_meta = ""
    if show_sess:
        p_lbl = e(sess.get("problem_title") or sess.get("problem_id"))
        p_lnk = link("problem", sess.get("problem_id"), p_lbl, lang, prop)
        c_pin = (
            f'<span class="chip">Champion <b>{e(sess["champion_pin"])}</b></span>'
            if sess.get("champion_pin") else ""
        )
        sess_meta = (
            f'<div class="row">{b(sess.get("status"))} '
            f'<span class="chip">Round <b>{e(sess.get("current_round"))}/{e(sess.get("max_rounds"))}</b></span> '
            f'{c_pin} {p_lnk}</div>' + _auto_rounds_html(sess, lang, prop)
        )
    inner = banner + err_html + form_html + sess_meta
    return (
        f'<section class="card auto-panel" id="auto-mode"><h2>{e(t("prob_auto_card"))}</h2>{inner}</section>'
    ), is_running


def view_problem(lab, problem_id, lang="en", prop=False, *, agent_enabled=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    prob = pipeline.get_problem(lab, problem_id)
    is_phys = prob.get("domain") == "physical"
    dom_b = badge(t("domain_physical" if is_phys else "domain_non_physical"), key=prob.get("domain"))
    pins = []
    if prob.get("benchmark_pin"):
        pins.append((t("prob_bm_fixed"), f'<code>{e(prob["benchmark_pin"])}</code>'))
    if prob.get("environment_pin"):
        pins.append((t("prob_env_pin"), f'<code>{e(prob["environment_pin"])}</code>'))
    if prob.get("workspace_dir"):
        ws_p = Path(prob["workspace_dir"])
        rel_ws = f"{ws_p.parent.name}/{ws_p.name}"
        pins.append((t("prob_ws_linked"), f'<code title="{e(str(ws_p))}">{e(rel_ws)}</code>'))
    champ = prob.get("champion")
    if champ:
        c_sign = bool(champ.get("score_is_delta"))
        saf_b = b("not_triggered" if champ.get("safe") else "applied") if is_phys else ""
        rew_val = f"{champ['mean_reward']:.3f}" if isinstance(champ.get("mean_reward"), (int, float)) else ""
        rew_b = f'<span class="chip">{e(t("prob_mean_reward", val=rew_val))}</span>' if rew_val else ""
        ho_c, gap_c = champ.get("held_out_score"), champ.get("generalization_gap")
        ho_b = ""
        if isinstance(ho_c, (int, float)):
            gs = f" · gap {gap_c:+.3f}" if isinstance(gap_c, (int, float)) else ""
            ho_b = f'<span class="chip">held-out <b>{ho_c:.3f}</b>{e(gs)}</span>'
        champ_code = f"<code>{e(champ['exp_id'])}</code>"
        exec_lbl = t("b_executor")
        champ_html = (
            f'<div class="champ-box"><h3>{e(t("prob_champ_title"))}</h3>'
            f'<div class="row"><span class="b ok">{e(t("prob_champ_badge"))}</span> '
            f'<b>#{champ["index"]}</b> {link("exp", champ["exp_id"], champ_code, lang, prop)} '
            f'<b>{num(champ["score"], 4, sign=c_sign)}</b> {ho_b} {rew_b} {b(champ.get("verdict"))} {saf_b} '
            + (f'<span class="chip">{e(exec_lbl)} <b>{e(champ["executor"])}</b></span>'
               if champ.get("executor") else "")
            + "</div></div>"
        )
    else:
        champ_html = f'<p class="muted">{e(t("prob_champ_empty"))}</p>'
    desc_p = f'<p class="muted">{e(prob["description"])}</p>' if prob.get("description") else ""
    hero = card(
        "",
        f'<div class="row">{dom_b} {chips(pins)}</div>'
        f'<p class="ov-summary">{e(prob.get("goal") or "")}</p>{desc_p}{champ_html}',
        cls="hero",
    )
    trend_card = card(
        t("prob_trend_title", metric=prob.get("metric") or "score"),
        problem_trend_chart(prob, lang),
    )

    action_url = with_lang("/agent", lang, prop)
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">'
    if agent_enabled:
        cinfo = agent.champion_params(prob.get("workspace_dir"))
        param_box = ""
        if cinfo:
            p_chips = chips((k, e(v)) for k, v in sorted((cinfo.get("params") or {}).items()))
            hints = agent.sample_hypotheses(prob.get("workspace_dir"), is_phys, lang)
            li_html = "".join(f"<li>{e(h)}</li>" for h in hints)
            param_box = (
                f'<div class="param-box"><h3>{e(t("prob_param_title", pin=cinfo["pin"]))}</h3>'
                f'<div class="row">{p_chips or DASH}</div>'
                f'<h3>{e(t("prob_hyp_hints_title"))}</h3><ul>{li_html}</ul></div>'
            )
        hyp_inner = (
            f'<form method="post" action="{e(action_url)}">{lang_in}'
            '<input type="hidden" name="action" value="implement_hypothesis">'
            f'<input type="hidden" name="problem_id" value="{e(problem_id)}">'
            + (f'<input type="hidden" name="template_id" value="{e(prob["template_id"])}">'
               if prob.get("template_id") else "")
            + '<input type="hidden" name="return_to" value="problem">'
            f'<label class="field">{e(t("card_hyp"))}'
            f'<textarea name="prompt" placeholder="{e(t("prob_hyp_ph"))}" required></textarea></label>'
            f'<div class="row"><label class="chk-inline"><input type="checkbox" name="run_now" value="1"> '
            f'{e(t("prob_hyp_run_now"))}</label>'
            f'<button class="btn primary" type="submit">{e(t("prob_hyp_submit"))}</button></div></form>{param_box}'
        )
    else:
        hyp_inner = f'<p class="muted">{e(t("prob_ro_hint"))}</p>'
    hyp_card = card(t("prob_hyp_card"), hyp_inner)
    auto_card, _ = _auto_control_html(lab, lang, prop, problem=prob, return_to="problem", agent_enabled=agent_enabled)
    ws_grid = f'<div class="grid-2" id="workspace-agent">{hyp_card}{auto_card}</div>'

    def exp_title_cell(r):
        ov_s = (r.get("overview_summary") or r.get("hypothesis") or "").strip().replace("**", "").replace("`", "")
        lead = (ov_s[:150].rsplit(" ", 1)[0] + "…") if len(ov_s) > 150 else ov_s
        star = f' <span class="b ok">{e(t("prob_champ_badge"))}</span>' if r.get("is_champion") else ""
        rew_v = f"{r['mean_reward']:.3f}" if isinstance(r.get("mean_reward"), (int, float)) else ""
        rew = f' <span class="chip">{e(t("prob_mean_reward", val=rew_v))}</span>' if rew_v else ""
        ho_r, gap_r = r.get("held_out_score"), r.get("generalization_gap")
        ho_c = ""
        if isinstance(ho_r, (int, float)):
            gs = f" · gap {gap_r:+.3f}" if isinstance(gap_r, (int, float)) else ""
            ho_c = f' <span class="chip">held-out <b>{ho_r:.3f}</b>{e(gs)}</span>'
        return (
            f'<span class="exp-idx">#{r["index"]}</span> '
            + link("exp", r["exp_id"], lang=lang, prop=prop) + star + ho_c + rew
            + (f'<div class="sub">{e(lead)}</div>' if lead else "")
        )

    def score_cell(r):
        if r.get("delta_mean") is not None:
            return delta_bar(r["delta_mean"], signed=True)
        if r.get("single_mean") is not None:
            return delta_bar(r["single_mean"], signed=False)
        return DASH

    child_cols = [
        (t("col_experiment"), exp_title_cell, "wrap"),
        (t("col_delta_score"), score_cell, "num"),
        (t("col_verdict"), lambda r: b(r.get("verdict"))),
        (t("col_intervention"),
         lambda r: b("applied" if r.get("intervention_triggered") else "not_triggered") if is_phys else DASH),
        (t("col_tier"), lambda r: b(r.get("tier"))),
        (t("col_runs"), lambda r: e(r.get("runs")), "num"),
        (t("col_created"), lambda r: when(r.get("created_at"))),
    ]
    child_card = card(
        t("prob_child_list", n=prob["experiment_count"]),
        table(list(reversed(prob.get("experiments") or [])), child_cols, t("prob_no_exps")),
    )
    footer = (
        f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · MITNC-1.0 (No Claude) · '
        f'problem <code>{e(problem_id)}</code> · '
        f'JSON: <a href="/api/problems/{e(problem_id)}">/api/problems/{e(problem_id)}</a> · '
        '<a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    doc = {"problem": prob, "auto_session": agent.load_auto_session(lab.home)}
    return t("title_problem", title=prob["title"]), doc, hero + trend_card + ws_grid + child_card + footer, (
        ("", "", prob["title"]),
    ), "experiments"


def view_experiments(lab, query=None, lang="en", prop=False):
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
    back_href = with_lang("/", lang, prop)
    search_form = (
        f'<form class="searchbar" method="get" action="/experiments">{lang_in}'
        f'<input type="search" name="q" value="{e(q_raw)}" placeholder="{e(t("search_ph"))}">'
        + _select_html("domain", FILTER_ALLOWED["domain"], f_domain, t("opt_domains"), lang)
        + _select_html("verdict", FILTER_ALLOWED["verdict"], f_verdict, t("opt_verdicts"), lang)
        + _select_html("state", FILTER_ALLOWED["state"], f_state, t("opt_states"), lang)
        + _select_html("tier", FILTER_ALLOWED["tier"], f_tier, t("opt_tiers"), lang)
        + f'<button type="submit">{e(t("btn_filter"))}</button>'
        + f'<a class="reset" href="{e(with_lang("/experiments", lang, prop))}">{e(t("btn_reset"))}</a>'
        + f'<a class="btn" href="{e(back_href)}">← {e(t("btn_back_problems"))}</a></form>'
    )

    def exp_cell(r):
        ov = pipeline.get_experiment_overview(lab, r["exp_id"])
        raw_txt = ((ov or {}).get("summary") or r.get("description") or r.get("hypothesis") or "").strip()
        raw_txt = raw_txt.replace("**", "").replace("`", "")
        lead = (raw_txt[:175].rsplit(" ", 1)[0] + "…") if len(raw_txt) > 175 else raw_txt
        meta_bits = [b for b in (r.get("compare") or r.get("design"), r.get("benchmark"), r.get("executor")) if b]
        meta_html = f'<div class="exp-meta">{" · ".join(e(x) for x in meta_bits)}</div>' if meta_bits else ""
        lead_html = f'<div class="sub">{e(lead)}</div>' if lead else ""
        return link("exp", r["exp_id"], lang=lang, prop=prop) + lead_html + meta_html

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
        f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · {e(t("footer_home"))} <code>{e(lab.home)}</code> · JSON: '
        '<a href="/api/experiments">/api/experiments</a> <a href="/api/pool">/api/pool</a> '
        '<a href="/api/specs">/api/specs</a> <a href="/api/environments">/api/environments</a> '
        '<a href="/api/templates">/api/templates</a></footer>'
    )
    if not has_db:
        cta = '<div class="filters">' + "".join(
            f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
            for lbl, u, on in (
                (t("cta_agent"), "/agent", True),
                (t("cta_templates"), "/templates", False),
                (t("cta_pool"), "/pool", False),
                (t("cta_specs"), "/specs", False),
            )
        ) + "</div>"
        qs = (
            "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\n"
            "autolab-p ui --agent"
        )
        onboard = card(
            t("empty_home_title"),
            f'<p>{e(t("empty_home_p1"))}</p><p class="muted">{e(t("empty_home_p2"))}</p>{cta}<pre>{e(qs)}</pre>',
            cls="hero",
        )
        return t("title_home"), doc, kpis + onboard + footer, (), "experiments"
    legend = f'<div class="legend">{e(t("axes_legend"))}</div>'
    tbl_card = card(t("card_experiments", n=len(shown)), legend + table(shown, cols, t("empty_exps")))
    return t("title_experiments_flat"), doc, kpis + search_form + tbl_card + footer, (
        ("", "", t("title_experiments_flat")),
    ), "experiments"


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


def _overview_card(lab, exp_id, lang, prop, agent_enabled):
    t = lambda k, **kw: tr(lang, k, **kw)
    saved = pipeline.get_experiment_overview(lab, exp_id)
    if saved:
        ov, is_saved = saved, True
        meta_b = f'<span class="b ok">{e(t("ov_author", author=saved.get("author") or "i-agent"))}</span>'
        if saved.get("updated_at"):
            meta_b += f' <span class="muted">{when(saved["updated_at"])}</span>'
    else:
        ov, is_saved = agent.compose_detailed_overview(lab, exp_id, lang), False
        meta_b = f'<span class="b info">{e(t("ov_auto"))}</span>'
    action_url = with_lang("/agent", lang, prop)
    if agent_enabled:
        btn = (
            f'<form method="post" action="{e(action_url)}">'
            f'<input type="hidden" name="lang" value="{e(lang)}">'
            '<input type="hidden" name="action" value="author_overview">'
            f'<input type="hidden" name="exp_id" value="{e(exp_id)}">'
            '<input type="hidden" name="return_to" value="exp">'
            f'<button class="btn primary" type="submit">{e(t("btn_author_ov"))}</button></form>'
        )
    else:
        q = f"실험 {exp_id} 개요 자세히 써줘" if lang == "ko" else f"Write detailed overview for {exp_id}"
        href = with_lang(f"/agent?prompt={quote(q, safe='')}", lang, prop)
        btn = f'<a class="btn primary" href="{e(href)}">{e(t("btn_author_ov"))}</a>'
    boxes = "".join(
        f'<div class="ov-box"><h3>{e(lbl)}</h3><p>{_fmt_inline(ov.get(k) or "")}</p></div>'
        for k, lbl in (
            ("background", t("ov_bg")), ("comparison", t("ov_cmp")),
            ("findings", t("ov_find")), ("next_steps", t("ov_next")),
        )
        if ov.get(k)
    )
    head = f'<div class="ov-head"><div><h2>{e(t("card_overview"))}</h2><div class="row">{meta_b}</div></div>{btn}</div>'
    summary_p = f'<p class="ov-summary">{_fmt_inline(ov.get("summary") or "")}</p>'
    diff_html = _diff_details((saved or {}).get("code_diff"), lang)
    return (
        f'<section class="card hero" id="overview">{head}{summary_p}'
        f'<div class="ov-grid">{boxes}</div>{diff_html}</section>'
    ), (saved if is_saved else {**ov, "auto_generated": True})


def view_exp(lab, exp_id, lang="en", prop=False, *, agent_enabled=False):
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
    ov_html, ov_doc = _overview_card(lab, exp_id, lang, prop, agent_enabled)
    hero = (
        ov_html
        + "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in problems)
        + '<div class="grid">'
        + kpi(t("kpi_verdict"), b(compared.get("verdict")),
              f'{e(t("col_state"))} {b(status["state"])} · {e(t("col_tier"))} {b(compared.get("tier"))}')
        + mkpi
        + kpi(t("kpi_slots_runs"), eval_sub, e(t("runs_recorded", n=len(rows))))
        + kpi(t("kpi_specs"), chips((k, e(v)) for k, v in pins.items() if v),
              f'granted_by {b(traced.get("granted_by"))} · plan {short(status["plan_digest"])}')
        + "</div>"
    )
    chart_lbl = (
        f'{crit.get("compare")} = {delta.get("mean")}' if crit.get("compare")
        else f'{crit.get("metric")} = {sa.get("mean")}'
    )
    arm_int = {}
    for rr in (phys.get("runs") or []):
        aname = str(rr.get("slot") or "").split("/", 1)[0]
        iv_v = rr.get("intervention")
        if iv_v and (aname not in arm_int or (arm_int[aname] == "not_triggered" and iv_v != "not_triggered")):
            arm_int[aname] = iv_v

    def _arm_safety_cell(r):
        nj = r.get("not_judged") or {}
        if nj:
            return chips((k, e(v)) for k, v in sorted(nj.items()))
        if r["arm"] in arm_int:
            return b(arm_int[r["arm"]])
        return b("verified")

    arm_cols = [
        (t("col_arm"), lambda r: f'<b>{e(r["arm"])}</b>'), (t("col_mean"), lambda r: num(r.get("mean")), "num"),
        (t("col_per_seed"), lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
        (t("col_arm_safety"), _arm_safety_cell),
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
    ask_q = f"실험 {exp_id} 결과 분석해줘" if lang == "ko" else f"Analyze experiment {exp_id}"
    ask_href = with_lang(f"/agent?prompt={quote(ask_q, safe='')}", lang, prop)
    parent = pipeline.find_problem_for_experiment(lab, exp_id)
    if parent:
        p_lbl = t(
            "exp_parent_bar", title=parent["title"], idx=parent["exp_index"], total=parent["experiment_count"],
        )
        p_href = with_lang(f"/problem/{parent['problem_id']}", lang, prop)
        parent_bar = (
            f'<div class="parent-bar"><span>{e(p_lbl)}</span>'
            f'<div class="row"><a class="btn" href="{e(p_href)}">← {e(t("btn_open_problem"))}</a>'
            f'<a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div></div>'
        )
        crumbs = (
            ("problem", parent["problem_id"], parent["title"]),
            ("", "", f"#{parent['exp_index']} · {exp_id}"),
        )
    else:
        parent_bar = f'<div class="row"><a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div>'
        crumbs = (("", "", exp_id),)
    run_legend = f'<div class="legend">{e(t("axes_legend"))}</div>'
    body = (
        parent_bar + hero + arms_card + _physical_panel(lab, phys, traced, lang, prop)
        + card(t("card_run_matrix", n=len(rows)), run_legend + table(rows, run_cols, t("empty_runs")))
        + folded(t("fold_conclusion"), prov)
        + f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · MITNC-1.0 (No Claude) · '
        f'plan_digest <code>{e(status["plan_digest"])}</code></footer>'
    )
    doc = {
        "status": status, "compare": compared, "trace": traced,
        "physical": phys, "overview": ov_doc, "problem": parent,
    }
    return t("title_exp", id=exp_id), doc, body, crumbs, "experiments"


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
        *((I18N.get(lang, I18N["en"]).get(f"b_{k}", k.capitalize()), f"/specs?kind={k}", f_kind == k)
          for k in FILTER_ALLOWED["kind"]),
    ]
    fbar = '<div class="filters">' + "".join(
        f'<a class="{"on" if on else ""}" href="{e(with_lang(href, lang, prop))}">{e(lbl)}</a>'
        for lbl, href, on in kind_pills
    ) + "</div>"

    def sum_cell(r):
        s = r.get("summary") if isinstance(r.get("summary"), dict) else {}
        kind = r.get("kind")
        ko = lang == "ko"
        items = []
        if kind == "benchmark":
            m = s.get("metrics") if isinstance(s.get("metrics"), dict) else {}
            prim = m.get("primary") if isinstance(m.get("primary"), dict) else {}
            if prim.get("name"):
                arrow = ("높을수록 우수" if ko else "higher is better") if prim.get("higher_is_better", True) else (
                    "낮을수록 우수" if ko else "lower is better"
                )
                items.append(("주 지표" if ko else "Primary", f'{e(prim["name"])} ({e(arrow)})'))
            sec = m.get("secondary") or []
            if sec:
                items.append(("보조 지표" if ko else "Secondary", e(", ".join(str(x) for x in sec))))
            evs = s.get("evaluators") or []
            if evs:
                items.append(("평가기" if ko else "Evaluator", e(", ".join(str(x) for x in evs))))
        elif kind == "executor":
            params = s.get("params") if isinstance(s.get("params"), dict) else {}
            p_str = ", ".join(
                f"{k}={v.get('default')}" for k, v in sorted(params.items())
                if k != "autolab_p_env" and isinstance(v, dict) and "default" in v
            )
            if p_str:
                items.append(("파라미터" if ko else "Params", e(p_str)))
            req = s.get("requires") if isinstance(s.get("requires"), dict) else {}
            comp_k = ((req.get("compute") or {}).get("kind") or "cpu").upper()
            provs = ", ".join(req.get("runtime_provides") or [])
            items.append(("실행 자원" if ko else "Compute", e(f"{comp_k} ({provs})" if provs else comp_k)))
        elif kind == "runtime":
            provs = s.get("provides") or []
            if provs:
                items.append(("제공" if ko else "Provides", e(", ".join(str(x) for x in provs))))
            vts = s.get("variants") or []
            if vts:
                items.append(("실행 방식" if ko else "Variants", e(f"{len(vts)}")))
        elif kind == "environment":
            for k, lbl_ko, lbl_en in (
                ("mode", "모드", "Mode"), ("simulator", "시뮬레이터", "Simulator"),
                ("embodiment", "로봇", "Embodiment"), ("on_violation", "위반 시", "On Violation"),
            ):
                if s.get(k):
                    items.append((lbl_ko if ko else lbl_en, e(s[k])))
        if s.get("evidence_tier"):
            items.append(("평가 단계" if ko else "Level", b(s["evidence_tier"])))
        if not items:
            items = [
                (k, e(v)) for k, v in sorted(s.items())
                if v not in (None, {}, []) and not isinstance(v, (dict, list))
            ]
        raw_fold = (
            f'<details><summary>{e(t("spec_raw_fold"))}</summary>'
            f'<pre>{e(json.dumps(s, indent=1, sort_keys=True, ensure_ascii=False))}</pre></details>'
            if any(isinstance(v, (dict, list)) for v in s.values()) else ""
        )
        return chips(items) + raw_fold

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


def view_templates(lab, query=None, lang="en", prop=False, *, agent_enabled=False):
    t, b = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, key=None: badge(v, ti, key, lang))
    query = query or {}
    f_cat = next((v for v in query.get("category", ()) if v in FILTER_ALLOWED["category"]), None)
    inst_only = (query.get("installed") or [""])[0] == "1"
    data = pipeline.list_templates(category=f_cat, installed_only=inst_only, home=lab.home)
    items = data.get("templates") or []
    tpl_pills = (
        (t("pill_all_n", n=10), "/templates", not f_cat and not inst_only),
        (t("pill_starters_n", n=5), "/templates?category=starters", f_cat == "starters" and not inst_only),
        (t("pill_benchmarks_n", n=5), "/templates?category=benchmarks", f_cat == "benchmarks" and not inst_only),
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
            dom_k = tpl.get("domain") or "non_physical"
            dom_b = badge(t("domain_physical" if dom_k == "physical" else "domain_non_physical"), key=dom_k)
            fam = tpl.get("benchmark_family") or ""
            fam_b = f'<span class="b phys">{e(fam)}</span>' if (fam and tpl.get("category") == "benchmarks") else ""
            est_s = tpl.get("est_seconds")
            time_b = (
                f'<span class="chip">~{e(est_s)}{"초" if lang == "ko" else "s"}</span>'
                if isinstance(est_s, (int, float)) else ""
            )
            anti = tpl.get("anti_maxing") or ""
            anti_html = (
                f'<div class="anti-max"><b>{e(t("tpl_anti_lbl"))}:</b> {e(anti)}</div>'
                if anti else ""
            )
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
            cmd = f"autolab-p setup {tpl['id']} --run-baseline"
            cards.append(
                '<section class="card tpl-card">'
                f'<div class="row">{st_badge} {def_badge} {dom_b} {fam_b} {time_b}</div>'
                f'<div class="tpl-title">{e(tpl.get("name"))}</div>'
                f'<div class="sub"><code>{e(tpl.get("id"))}</code> · entry <code>{e(tpl.get("entry_exp"))}</code></div>'
                f'{anti_html}{swap_html}<div class="tpl-cmd">{e(cmd)}</div></section>'
            )
        if not cards:
            return f'<p class="muted">{e(t("empty_tpls"))}</p>'
        return f'<div class="tpl-grid">{"".join(cards)}</div>'

    starters = [x for x in items if x.get("category") == "starters"]
    benches = [x for x in items if x.get("category") == "benchmarks"]
    kpis = (
        '<div class="grid">'
        + kpi(t("kpi_catalog"), e(data.get("count", 0)), e(t("sub_installed_local", n=data.get("installed_count", 0))))
        + kpi(t("kpi_starters"), e(len(starters)), e(t("sub_starters_desc")))
        + kpi(t("kpi_benchmarks"), e(len(benches)), e(t("sub_benchmarks_desc")))
        + "</div>"
    )
    guide = _cli_design_guide_card(lang, compact=False)
    sections = ""
    if benches or f_cat == "benchmarks":
        sections += f'<h2>{e(t("sec_bench_tpl", n=len(benches)))}</h2>' + render_cards(benches)
    if starters or f_cat == "starters":
        sections += f'<h2>{e(t("sec_starter_tpl", n=len(starters)))}</h2>' + render_cards(starters)
    foot = (
        f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · MITNC-1.0 (No Claude) · '
        'JSON: <a href="/api/templates">/api/templates</a></footer>'
    )
    body = kpis + guide + fbar + sections + foot
    return t("title_templates"), data, body, (), "templates"


def _fmt_inline(text):
    escaped = e(text or "")
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)


def _fmt_chat_text(text):
    return "".join(f"<p>{_fmt_inline(raw) or '&nbsp;'}</p>" for raw in (text or "").splitlines()) or "<p></p>"


def view_agent(lab, query=None, lang="en", prop=False, *, agent_enabled=False, backend_info=None):
    t = lambda k, **kw: tr(lang, k, **kw)
    query = query or {}
    backend = backend_info or agent.resolve_backend("builtin")
    history = agent.load_history(lab.home)
    auto_sess = agent.load_auto_session(lab.home)
    doc = {
        "agent_enabled": bool(agent_enabled),
        "backend": backend["label"],
        "history": history,
        "auto_session": auto_sess,
    }
    if not agent_enabled:
        cmd = "autolab-p ui --agent" + (" --lang ko" if lang == "ko" else "")
        body = (
            card(
                t("agent_ro_title"),
                f'<p>{e(t("agent_ro_p1"))}</p><p class="muted">{e(t("agent_ro_p2"))}</p><pre>{e(cmd)}</pre>',
                cls="hero",
            )
            + f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · JSON: <a href="/api/agent">/api/agent</a> '
            '<a href="/api/agent/auto">/api/agent/auto</a></footer>'
        )
        return t("title_agent"), doc, body, (), "agent"
    action_url = with_lang("/agent", lang, prop)
    lang_in = f'<input type="hidden" name="lang" value="{e(lang)}">'
    bar = (
        '<div class="chat-bar">'
        f'<div class="row"><span class="b ok">{e(t("mode_agent"))}</span> '
        f'<span class="chip">{e(t("agent_backend"))} <b>{e(backend["label"])}</b></span></div>'
        f'<form method="post" action="{e(action_url)}">{lang_in}'
        '<input type="hidden" name="action" value="clear">'
        f'<button class="btn" type="submit">{e(t("agent_clear"))}</button></form></div>'
    )
    auto_panel, _ = _auto_control_html(lab, lang, prop, problem=None, return_to="agent", agent_enabled=True)
    qps = [t(f"qp_{i}") for i in range(1, 6)]
    qp_html = '<div class="quick-prompts">' + "".join(
        f'<form method="post" action="{e(action_url)}">{lang_in}'
        f'<input type="hidden" name="prompt" value="{e(q)}">'
        f'<button type="submit">{e(q)}</button></form>'
        for q in qps
    ) + "</div>"
    msgs = []
    for idx, item in enumerate(history):
        role = item.get("role", "assistant")
        anchor = ' id="latest"' if idx == len(history) - 1 else ""
        r_lbl = t("agent_role_user") if role == "user" else t("agent_role_assistant")
        ts_txt = when(item.get("ts"))
        b_tag = f' <span class="b info">{e(item["backend"])}</span>' if item.get("backend") else ""
        extras = _diff_details(item.get("code_diff"), lang)
        tcalls = item.get("tool_calls") or []
        if tcalls:
            rows_tc = "".join(
                f'<div><span class="b {"ok" if c.get("ok") else "bad"}">{e(c.get("tool"))}</span> '
                f'<code>{e(json.dumps(c.get("args") or {}, ensure_ascii=False))}</code>'
                + (f' <span class="muted">{e(c["error"])}</span>' if c.get("error") else "")
                + "</div>"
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
                cd_in = (pend.get("code_diff") or "")[:12000]
                is_p = "1" if pend.get("is_physical", True) else "0"
                extras += (
                    f'<form class="msg-links" method="post" action="{e(action_url)}">{lang_in}'
                    '<input type="hidden" name="action" value="approve_run">'
                    f'<input type="hidden" name="exp_path" value="{e(pend.get("exp_path"))}">'
                    f'<input type="hidden" name="plan_digest" value="{e(pend.get("plan_digest"))}">'
                    f'<input type="hidden" name="problem_id" value="{e(pend.get("problem_id") or "")}">'
                    f'<input type="hidden" name="is_physical" value="{is_p}">'
                    f'<input type="hidden" name="code_diff" value="{e(cd_in)}">'
                    f'<button class="btn ok" type="submit">{e(t("agent_approve_run"))}</button></form>'
                )
        msgs.append(
            f'<article class="msg {e(role)}"{anchor}>'
            f'<div class="msg-meta"><b>{e(r_lbl)}</b>{b_tag}<span>{ts_txt}</span></div>'
            f'<div class="msg-body">{_fmt_chat_text(item.get("text"))}</div>{extras}</article>'
        )
    thread = (
        f'<div class="chat-thread">{"".join(msgs)}</div>' if msgs
        else card("", f'<p class="muted">{e(t("agent_empty"))}</p>', cls="hero")
    )
    prefill = ((query.get("prompt") or [""])[0] or "").strip()[:400]
    composer = (
        f'<form class="chat-form" method="post" action="{e(action_url)}">{lang_in}'
        f'<input type="text" name="prompt" value="{e(prefill)}" placeholder="{e(t("agent_ph"))}" required>'
        f'<label class="chk-inline"><input type="checkbox" name="run_now" value="1"> '
        f'{e(t("prob_hyp_run_now"))}</label>'
        f'<button class="btn primary" type="submit">{e(t("agent_send"))}</button></form>'
    )
    cp_full = str(agent.chat_path(lab.home))
    footer = (
        f'<footer>AutoLab Studio v{e(MODULE_VERSION)} · MITNC-1.0 (No Claude) · '
        f'chat log <code title="{e(cp_full)}">{e(agent.CHAT_FILE)}</code> · '
        'JSON: <a href="/api/agent">/api/agent</a> · <a href="/api/agent/auto">/api/agent/auto</a></footer>'
    )
    return t("title_agent"), doc, bar + auto_panel + qp_html + thread + composer + footer, (), "agent"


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


def route(lab, path, query=None, lang="en", prop=False, *, agent_enabled=False, backend_info=None):
    query = query or {}
    api = path.startswith("/api/")
    parts = [unquote(part) for part in (path[4:] if api else path).split("/")[1:]]
    if parts == [""] or (api and parts == ["problems"]):
        return (*view_problems(lab, query, lang, prop, agent_enabled=agent_enabled), api)
    if parts == ["experiments"]:
        return (*view_experiments(lab, query, lang, prop), api)
    if parts == ["agent"]:
        return (*view_agent(lab, query, lang, prop, agent_enabled=agent_enabled, backend_info=backend_info), api)
    if api and parts == ["agent", "auto"]:
        doc = {"agent_enabled": bool(agent_enabled), "session": agent.load_auto_session(lab.home)}
        return "auto", doc, None, (), "agent", True
    if parts == ["pool"]:
        return (*view_pool(lab, lang, prop), api)
    if parts == ["specs"]:
        return (*view_specs(lab, query, lang, prop), api)
    if parts == ["environments"] and api:
        return "environments", {"environments": pipeline.list_envs(lab)}, None, (), "specs", True
    if parts == ["templates"]:
        return (*view_templates(lab, query, lang, prop, agent_enabled=agent_enabled), api)
    try:
        if len(parts) == 2 and parts[0] in ("problem", "problems") and (api or parts[0] == "problem"):
            pid = _check_id(parts[1])
            return (*view_problem(lab, pid, lang, prop, agent_enabled=agent_enabled), api)
        if len(parts) == 2 and parts[0] in ("exp", "run"):
            ident = _check_id(parts[1])
            if parts[0] == "exp":
                return (*view_exp(lab, ident, lang, prop, agent_enabled=agent_enabled), api)
            return (*view_run(lab, ident, lang, prop), api)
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
        if reason in ("unknown_experiment", "unknown_run", "unknown_problem", "artifact_not_found"):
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

    def _read_post_body(self):
        raw_len = self.headers.get("Content-Length") or "0"
        if not raw_len.isdigit() or int(raw_len) > MAX_POST_BYTES:
            raise Refused(413, "payload too large")
        return self.rfile.read(int(raw_len))

    def _json_answer(self, status, doc):
        body = json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        return self.answer(status, "application/json; charset=utf-8", body)

    def _parse_json_body(self, raw):
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise Refused(400, "invalid JSON")
        if not isinstance(payload, dict):
            raise Refused(400, "body must be JSON object")
        return payload

    def do_POST(self):
        url = urlsplit(self.path)
        path = url.path if url.path == "/" else url.path.rstrip("/")
        allowed = ("/agent", "/api/agent/chat", "/api/agent/auto")
        if not self.server.agent_enabled or path not in allowed:
            return self.refuse_method()
        is_api = path.startswith("/api/")
        try:
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if self.server.loopback and not LOOPBACK_HOST.match(host_hdr):
                raise Refused(400, "Host must be a loopback name")
            raw = self._read_post_body()
            query = parse_qs(url.query)
            lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
            if path == "/api/agent/auto":
                p = self._parse_json_body(raw)
                req_lang = p.get("lang") if p.get("lang") in LANGS else lang
                act = (p.get("action") or "start").strip().lower()
                if act == "stop":
                    return self._json_answer(200, agent.stop_auto(self.server.lab.home))
                sess = agent.start_auto(
                    self.server.lab,
                    problem_id=p.get("problem_id") or None,
                    template_id=p.get("template_id") or None,
                    goal=p.get("goal") or "",
                    max_rounds=p.get("max_rounds", 3),
                    lang=req_lang,
                    mode=self.server.agent_mode,
                    cmd=self.server.agent_cmd,
                )
                return self._json_answer(200, {"session": sess})
            if path == "/api/agent/chat":
                payload = self._parse_json_body(raw)
                req_lang = payload.get("lang") if payload.get("lang") in LANGS else lang
                act_args = dict(payload.get("action_args") or {})
                for key in ("problem_id", "template_id", "exp_id", "exp_path", "plan_digest"):
                    if payload.get(key) and key not in act_args:
                        act_args[key] = payload[key]
                if "run_now" not in act_args and (
                    payload.get("run_now") is not None or payload.get("auto_run") is not None
                ):
                    act_args["run_now"] = bool(payload.get("run_now") or payload.get("auto_run"))
                res = agent.chat(
                    self.server.lab,
                    payload.get("message") or "",
                    lang=req_lang,
                    mode=self.server.agent_mode,
                    cmd=self.server.agent_cmd,
                    action=payload.get("action"),
                    action_args=act_args or None,
                )
                return self._json_answer(200, res)
            form = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
            f_lang = (form.get("lang") or [None])[0]
            if f_lang in LANGS:
                lang, explicit = f_lang, True
            action = (form.get("action") or [None])[0]
            prompt = (form.get("prompt") or [""])[0]
            pid_in = (form.get("problem_id") or [""])[0]
            tid_in = (form.get("template_id") or [""])[0]
            auto_tgt = (form.get("auto_target") or [""])[0]
            if auto_tgt.startswith("p:"):
                pid_in = auto_tgt[2:]
            elif auto_tgt.startswith("t:"):
                tid_in = auto_tgt[2:]
            act_args = {
                "exp_path": (form.get("exp_path") or [""])[0],
                "plan_digest": (form.get("plan_digest") or [""])[0],
                "exp_id": (form.get("exp_id") or [""])[0],
                "problem_id": pid_in,
                "template_id": tid_in,
                "goal": (form.get("goal") or [""])[0],
                "max_rounds": (form.get("max_rounds") or ["2"])[0],
                "run_now": (form.get("run_now") or [""])[0] in ("1", "true", "on"),
                "is_physical": (form.get("is_physical") or ["1"])[0],
                "code_diff": (form.get("code_diff") or [""])[0],
            }
            valid_acts = ("clear", "approve_run", "author_overview", "implement_hypothesis", "start_auto", "stop_auto")
            res = {}
            if action in valid_acts or prompt.strip():
                res = agent.chat(
                    self.server.lab, prompt, lang=lang, mode=self.server.agent_mode,
                    cmd=self.server.agent_cmd, action=action, action_args=act_args,
                )
            prop = (lang != "en") or (explicit and self.server.lang != "en")
            ret = (form.get("return_to") or [""])[0]
            sess_pid = ((res.get("auto_session") or {}).get("problem_id")) or pid_in
            if ret == "exp" and act_args["exp_id"] and ID.match(act_args["exp_id"]):
                loc = with_lang(f"/exp/{act_args['exp_id']}", lang, prop) + "#overview"
            elif ret == "problem" and sess_pid and ID.match(sess_pid) and not res.get("pending_run"):
                loc = with_lang(f"/problem/{sess_pid}", lang, prop) + "#workspace-agent"
            else:
                loc = with_lang("/agent", lang, prop) + "#latest"
            return self.answer(303, "text/plain; charset=utf-8", b"", {"Location": loc})
        except Refused as err:
            if is_api:
                return self._json_answer(err.status, {"error": "refused", "message": str(err)})
            return self.answer(err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode())
        except Exception as err:
            reason = getattr(err, "reason", None)
            if reason or isinstance(err, ValueError):
                code = 404 if reason in ("unknown_problem", "unknown_experiment") else 400
                if is_api:
                    return self._json_answer(code, {"error": reason or "bad_request", "message": str(err)})
                return self.answer(code, "text/plain; charset=utf-8", f"{code} {reason or 'error'}: {err}\n".encode())
            self.log_error("studio agent error %s: %s", type(err).__name__, err)
            return self.answer(500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode())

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
        title, doc, body, crumbs, tab, api = route(
            self.server.lab, path, query, lang, prop,
            agent_enabled=self.server.agent_enabled, backend_info=self.server.agent_backend,
        )
        if api or body is None:
            return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode(), None
        if refresh == 0 and (path == "/agent" or path.startswith("/problem/")):
            sess = agent.load_auto_session(self.server.lab.home)
            if sess and sess.get("status") == "running":
                refresh = 3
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
        if path == "/":
            api_path = "/api/problems"
        elif path.startswith("/problem/"):
            api_path = "/api/problems/" + path[len("/problem/"):]
        else:
            api_path = "/api" + path
        sub_map = {
            "/": "sub_title_home", "/experiments": "sub_title_experiments_flat",
            "/agent": "sub_title_agent", "/templates": "sub_title_templates",
            "/pool": "sub_title_pool", "/specs": "sub_title_specs",
        }
        sub_key = sub_map.get(path) or (
            "sub_title_problem" if path.startswith("/problem/")
            else "sub_title_exp" if path.startswith("/exp/")
            else "sub_title_run" if path.startswith("/run/") else ""
        )
        rendered = page(
            title, body, min(refresh, 3600), crumbs, full_path, api_path, tab, lang, prop,
            agent_enabled=self.server.agent_enabled,
            subtitle=tr(lang, sub_key) if sub_key else "",
        ).encode()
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


class StudioHTTPServer(ThreadingHTTPServer):
    def server_close(self):
        try:
            if getattr(self, "lab", None) is not None:
                agent.shutdown_auto_workers(self.lab.home)
        finally:
            super().server_close()


def server(
    lab, host="127.0.0.1", port=0, refresh=0, verbose=False, lang="en",
    *, agent_enabled=False, agent_mode="auto", agent_cmd=None,
):
    httpd = StudioHTTPServer((host, port), Handler)
    httpd.lab, httpd.refresh, httpd.verbose = lab, refresh, verbose
    httpd.loopback, httpd.daemon_threads, httpd.lang = host in LOOPBACK, True, lang if lang in LANG_MODES else "en"
    httpd.agent_enabled = bool(agent_enabled)
    httpd.agent_mode, httpd.agent_cmd = agent_mode, agent_cmd
    httpd.agent_backend = agent.resolve_backend(agent_mode, agent_cmd)
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-p ui", description="AutoLab Studio web workbench")
    for flag, kw in (
        ("--home", {"default": str(pipeline.DEFAULT_HOME)}), ("--pool", {}), ("--artifacts", {}),
        ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 0}),
        ("--refresh", {"type": int, "default": 0}),
        ("--lang", {"choices": LANG_MODES, "default": "en"}),
        ("--agent", {"action": "store_true"}),
        ("--agent-mode", {"choices": agent.AGENT_MODES, "default": "auto"}),
        ("--agent-cmd", {}),
        ("--quiet", {"action": "store_true"}),
    ):
        parser.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        lab = pipeline.PhysLab(args.home, args.pool, args.artifacts, read_only=True, allow_missing=True)
        httpd = server(
            lab, args.host, args.port, args.refresh, not args.quiet, args.lang,
            agent_enabled=args.agent, agent_mode=args.agent_mode, agent_cmd=args.agent_cmd,
        )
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
        "read_only": not httpd.agent_enabled, "agent_enabled": httpd.agent_enabled,
        "agent_backend": httpd.agent_backend["label"] if httpd.agent_enabled else None,
        "studio": MODULE_VERSION, "lang": args.lang,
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
