"""autolab ui: read-only web view of one AutoLab home (stdlib only, I14; GET/HEAD, mode=ro, strict CSP).

MODULE_VERSION 2.1 (2.0: external CSS/i18n, CI whiskers; 2.1: empty-home onboarding & live hot-transition)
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
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOOPBACK_HOST = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?$")
STYLE_BYTES = (Path(__file__).parent / "ui_assets" / "style.css").read_bytes()
I18N = json.loads((Path(__file__).parent / "ui_assets" / "i18n.json").read_text(encoding="utf-8"))
LANGS, LANG_MODES = ("en", "ko"), ("en", "ko", "auto")
CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Cache-Control": "no-store",
}
AXES = ("launch", "collection", "task", "official", "intervention")
REFRESH_CHOICES = (0, 2, 5, 10)
DASH = '<span class="muted">-</span>'
FILTER_ALLOWED = {"state": ("running", "done", "stopped"),
                  "verdict": ("supported", "measured", "not_supported", "inconclusive"),
                  "kind": ("runtime", "executor", "benchmark")}
TONE = {
    "ok": set("supported verified ended done success started collected final applied live ready allowed".split()),
    "bad": set("not_supported refused unverified failed failure error cancelled stopped timed_out "
               "missing lost crashed residual excluded".split()),
    "info": set("smoke real owner measured ledger runtime executor benchmark".split()),
    "warn": {"not final", *"running inconclusive pending planned test_double partial skipped "
             "not_judged timeout live_unavailable uncertain".split()},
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
    pat = r"\b(en|ko)(?:-[a-z0-9]+)?(?:\s*;\s*q=([0-9]+(?:\.[0-9]+)?))?"
    hits = [(-float(q or 1), i, g) for i, (g, q) in enumerate(re.findall(pat, (hdr or "").lower()))]
    return min(hits)[2] if hits else "en"


def resolve_lang(query, hdr="", default="en"):
    q_lang = ((query or {}).get("lang") or [None])[0]
    if q_lang in LANGS:
        return q_lang, True
    return (default, False) if default in LANGS else (detect_lang(hdr), False)


def with_lang(href, lang="en", prop=False):
    return f"{href}{'&' if '?' in href else '?'}lang={lang}" if prop else href


def link(kind, val, label=None, lang="en", prop=False):
    return f'<a href="{e(with_lang(f"/{kind}/{val}", lang, prop))}">{label or e(val)}</a>' if val else ""


def chips(items):
    return "".join(f'<span class="chip">{e(k)} <b>{v}</b></span>' for k, v in items)


def card(title, inner):
    return f'<section class="card">{f"<h2>{e(title)}</h2>" if title else ""}{inner}</section>'


def kpi(title, big, sub=""):
    h, b, s = e(title), big, sub
    return f'<section class="card"><h3>{h}</h3><div class="big">{b}</div><div class="sub">{s}</div></section>'


def folded(title, val):
    dump = json.dumps(val, indent=1, sort_keys=True, default=str)
    return f"<details><summary>{e(title)}</summary><pre>{e(dump)}</pre></details>"


def ctx(lang):
    return (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, k=None: badge(v, ti, k, lang))


def filters(items, lang="en", prop=False):
    def item_a(lbl, u, on):
        return f'<a class="{"on" if on else ""}" href="{e(with_lang(u, lang, prop))}">{e(lbl)}</a>'
    return f'<div class="filters">{"".join(item_a(*x) for x in items)}</div>'


def footer_home(lab, *apis, lang="en"):
    links = " ".join(f'<a href="{a}">{a}</a>' for a in apis)
    return f"<footer>{e(tr(lang, 'footer_home'))} <code>{e(lab.home)}</code> - JSON: {links}</footer>"


def pairs(items):
    return table(items, [("field", lambda r: e(r[0])), ("value", lambda r: r[1], "wrap")], kind="kv")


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
    return f'<code title="{e(text)}">{e(("…" + text[-n:]) if tail else (text[:n] + "…"))}</code>'


def badge(val, title=None, key=None, lang="en"):
    if val is None or val == "":
        return '<span class="b na">-</span>'
    text = str(val if key is None else key).lower()
    tone = "bad" if text.startswith("tampered") else next((t for t, w in TONE.items() if text in w), "na")
    shown = I18N.get(lang, I18N["en"]).get(f"b_{str(val).lower()}", val) if lang != "en" else val
    tip = f' title="{e(title)}"' if title else ""
    return f'<span class="b {tone}"{tip}>{e(shown)}</span>'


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


def primary(metrics, named=True):
    first = metrics.get("primary") if isinstance(metrics, dict) else None
    if not isinstance(first, dict):
        return DASH
    name, val = e(first.get("name")), num(first.get("value"))
    return f"{name} <b>{val}</b>" if named else f'<b title="{name}">{val}</b>'


def table(rows, columns, empty="none", kind=""):
    cols = [c if len(c) == 3 else (*c, "") for c in columns]
    head = "".join(f'<th class="{k}">{e(h)}</th>' if k else f"<th>{e(h)}</th>" for h, _, k in cols)
    body = "".join("<tr>" + "".join(
        f'<td class="{k}">{fn(r)}</td>' if k else f"<td>{fn(r)}</td>" for _, fn, k in cols
    ) + "</tr>" for r in rows)
    cls = f' class="{kind}"' if kind else ""
    tb = body or f'<tr><td class="muted" colspan="{len(cols)}">{e(empty)}</td></tr>'
    return f'<div class="table-wrap"><table{cls}><thead><tr>{head}</tr></thead><tbody>{tb}</tbody></table></div>'


def progress(done, total):
    w, cls = (round(100 * min(done, total) / total, 2) if total else 0), (" done" if total and done >= total else "")
    lbl = f"{e(done)} of {e(total)}"
    return (
        f'<svg class="prog" viewBox="0 0 100 4" preserveAspectRatio="none" role="img" aria-label="{lbl}">'
        f'<rect class="track" x="0" y="0" width="100" height="4" rx="2"/>'
        f'<rect class="fill{cls}" x="0" y="0" width="{w}" height="4" rx="2"/></svg>'
    )


def _arm_ci(seeds):
    n = len(seeds)
    if n < 2:
        return None
    mean = sum(seeds) / n
    half = 1.96 * math.sqrt(max(0.0, sum((v - mean) ** 2 for v in seeds) / (n - 1))) / math.sqrt(n)
    return mean - half, mean + half


def arm_chart(arms, label):
    rows = [(n, a.get("mean"), [v for v in (a.get("values") or {}).values() if isinstance(v, (int, float))])
            for n, a in arms.items()]
    cis = {n: _arm_ci(seeds) for n, _, seeds in rows}
    vals = [v for _, m, seeds in rows for v in ([m] if isinstance(m, (int, float)) else []) + seeds]
    vals += [v for b in cis.values() if b for v in b]
    if not vals:
        return '<p class="muted">no judged values yet</p>'
    lo, hi = min(0.0, min(vals)), max(vals)
    hi = 1.0 if lo >= 0 and hi <= 1 else (hi * 1.05 if hi > 0 else 0.0)
    hi = hi if hi > lo else lo + 1.0
    x0, height = 120, 28 + 42 * len(rows)

    def x_pos(val):
        return round(x0 + 340 * (val - lo) / (hi - lo), 2)

    parts = [f'<svg class="chart" viewBox="0 0 600 {height}" role="img" aria-label="{e(label)}">']
    for tick in (lo, (lo + hi) / 2, hi):
        tx = x_pos(tick)
        parts.append(
            f'<line class="grid-line" x1="{tx}" y1="6" x2="{tx}" y2="{height - 18}"/>'
            f'<text class="tick" x="{tx}" y="{height - 4}" text-anchor="middle">{num(tick, 2)}</text>'
        )
    best, base = max((m for _, m, _ in rows if isinstance(m, (int, float))), default=None), x_pos(max(lo, 0.0))
    for idx, (name, mean, seeds) in enumerate(rows):
        top = 10 + idx * 42
        parts.append(f'<text class="lbl" x="{x0 - 10}" y="{top + 17}" text-anchor="end">{e(name)}</text>')
        if isinstance(mean, (int, float)):
            lx, rx = sorted((base, x_pos(mean)))
            w = max(round(rx - lx, 2), 1)
            bcls = "bar top" if mean == best else "bar"
            parts.append(
                f'<rect class="{bcls}" x="{lx}" y="{top + 4}" width="{w}" height="18" rx="4">'
                f"<title>{e(name)} mean {num(mean)}</title></rect>"
                f'<text class="val" x="596" y="{top + 18}" text-anchor="end">{num(mean)}</text>'
            )
        if cis[name]:
            c_lo, c_hi = x_pos(cis[name][0]), x_pos(cis[name][1])
            parts.append(f'<line class="ci" x1="{c_lo}" y1="{top + 13}" x2="{c_hi}" y2="{top + 13}"/>'
                         f'<line class="ci" x1="{c_lo}" y1="{top + 8}" x2="{c_lo}" y2="{top + 18}"/>'
                         f'<line class="ci" x1="{c_hi}" y1="{top + 8}" x2="{c_hi}" y2="{top + 18}"/>')
        for sv in seeds:
            parts.append(f'<circle class="dot" cx="{x_pos(sv)}" cy="{top + 13}" r="3.5">'
                         f"<title>seed value {num(sv)}</title></circle>")
    return "".join(parts) + f'<line class="zero" x1="{base}" y1="6" x2="{base}" y2="{height - 18}"/></svg>'


def page(title, body, refresh=0, crumbs=(), path="/", api=None, tab="experiments", lang="en", prop=False):
    t, _ = ctx(lang)
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    nav = (("experiments", "/", "tab_experiments"), ("pool", "/pool", "tab_pool"), ("specs", "/specs", "tab_specs"))
    tabs = "".join(f'<a class="{"on" if k == tab else ""}" href="{e(with_lang(u, lang, prop))}">{e(t(lk))}</a>'
                   for k, u, lk in nav)
    home_u = e(with_lang("/", lang, prop))
    c_parts = [f'<a href="{home_u}">{e(t("tab_experiments"))}</a>']
    c_parts += [link(k, v, e(lbl), lang, prop) if k else e(lbl) for k, v, lbl in crumbs]
    trail = " / ".join(c_parts) if crumbs else ""
    r_base = with_lang(path, lang, prop)
    sep = "&amp;" if "?" in r_base else "?"
    choices = "".join(
        f'<a class="{"on" if s == refresh else "off"}" href="{e(r_base)}{sep}refresh={s}">'
        f'{e(t("off")) if not s else f"{s}s"}</a>' for s in REFRESH_CHOICES
    )
    l_base = f"{path}{'&' if '?' in path else '?'}refresh={refresh}" if refresh else path
    l_sep = "&" if "?" in l_base else "?"
    l_sw = '<span class="lang-switch" aria-label="Language">' + "".join(
        f'<a class="{"on" if g == lang else ""}" href="{e(l_base + l_sep + "lang=" + g)}">{g.upper()}</a>'
        for g in LANGS
    ) + "</span>"
    api_link = f'<a href="{e(api)}">JSON</a>' if api else ""
    fav = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' "
           "height='32' rx='8' fill='%232563eb'/%3E%3Ctext x='16' y='22' text-anchor='middle' fill='white' "
           "font-size='18'%3EA%3C/text%3E%3C/svg%3E")
    return (
        f'<!DOCTYPE html><html lang="{e(lang)}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
        f'<title>{e(title)} - AutoLab</title><link rel="icon" href="{fav}">'
        f'<link rel="stylesheet" href="/static/style.css"></head>'
        f'<body><header><a class="brand" href="{home_u}">AutoLab</a>'
        f'<nav class="tabs" aria-label="Primary">{tabs}</nav><nav class="crumbs">{trail}</nav><div class="tools">'
        f'<span class="b info">{e(t("readonly_pill", ver=MODULE_VERSION))}</span>{l_sw}'
        f'<span>{e(t("refresh"))}</span>{choices}{api_link}</div></header>'
        f"<main><h1>{e(title)}</h1>{body}</main></body></html>"
    )


def spec_summary(row):
    s = (row["summary"] if isinstance(row.get("summary"), dict)
         else {k: v for k, v in row.items() if k not in ("pin", "kind", "digest", "registered_at")})

    def chip(xs):
        return "".join(f'<span class="chip">{e(x)}</span>' for x in xs)

    if row.get("kind") == "benchmark":
        m = s.get("metrics") if isinstance(s.get("metrics"), dict) else {}
        p = m.get("primary") if isinstance(m.get("primary"), dict) else {}
        hi = " (higher is better)" if p.get("higher_is_better") else ""
        sec = f' + {e(", ".join(map(str, m.get("secondary"))))}' if m.get("secondary") else ""
        return (
            f'evaluators {chip(s.get("evaluators") or [])} metric <b>{e(p.get("name"))}</b>'
            f'{hi}{sec} tier {badge(s.get("evidence_tier"))}'
        )
    if row.get("kind") == "executor" and isinstance(s.get("params"), dict):
        req = s.get("requires") if isinstance(s.get("requires"), dict) else {}
        reqs = [f"{k}={v}" for k, v in sorted(req["compute"].items())] if isinstance(req.get("compute"), dict) else []
        reqs += [str(p) for p in (req.get("runtime_provides") if isinstance(req.get("runtime_provides"), list) else [])]
        reqs += [f"{k}={v}" for k, v in sorted(req.items()) if k not in ("compute", "runtime_provides")]
        params = [f"{k}={v.get('default') if isinstance(v, dict) else v}" for k, v in sorted(s["params"].items())]
        return f"params {chip(params) or DASH} requires {chip(reqs) or DASH}"
    if row.get("kind") == "runtime" and isinstance(s.get("variants"), list):
        vt = ", ".join("/".join(map(str, v.values())) if isinstance(v, dict) else str(v) for v in s["variants"])
        return f'variants <code>{e(vt)}</code> provides {chip(s.get("provides") or [])}'
    return chip(
        f"{k}={json.dumps(v, sort_keys=True, default=str)}"
        for k, v in sorted(s.items(), key=lambda kv: str(kv[0]))
    )


def _result_cell(row):
    comp = row.get("compare") or row.get("design") or ""
    tip = " ".join(x for x in (row.get("metric"), f"({comp})" if comp else "") if x)
    for key, sign in (("delta_mean", True), ("single_mean", False)):
        val = row.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return f'<b title="{e(tip)}">{num(val, sign=sign)}</b>'
    return DASH


def _spec_pair(row):
    bm, ex = row.get("benchmark"), row.get("executor")
    if not bm and not ex:
        return DASH
    left = f"<code>{e(bm)}</code>" if bm else ""
    right = f' <span class="muted">· {e(ex)}</span>' if ex else (' <span class="muted">· base</span>' if bm else "")
    return left + right


def view_home(lab, query=None, lang="en", prop=False):
    t, b, query = (lambda k, **kw: tr(lang, k, **kw)), (lambda v, ti=None, k=None: badge(v, ti, k, lang)), query or {}
    f_state = next((v for v in query.get("state", ()) if v in FILTER_ALLOWED["state"]), None)
    f_verdict = next((v for v in query.get("verdict", ()) if v in FILTER_ALLOWED["verdict"]), None)
    has_db = pipeline.has_ledger(lab)
    all_exps, specs = pipeline.experiments(lab), pipeline.specs(lab)
    exps = [r for r in all_exps if (not f_state or r.get("state") == f_state)
            and (not f_verdict or r.get("verdict") == f_verdict)]
    doc = {"home": str(lab.home), "ledger_initialized": has_db, "experiments": exps, "specs": specs,
           "module_versions": {**pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}}
    states = [str(r.get("state")) for r in all_exps]
    sup, meas, nsup = (sum(r.get("verdict") == v for r in all_exps) for v in ("supported", "measured", "not_supported"))
    fbar = filters([(t("f_all"), "/", not f_state and not f_verdict),
                    (t("f_running"), "/?state=running", f_state == "running" and not f_verdict),
                    *((t(f"f_{v}"), f"/?verdict={v}", f_verdict == v) for v in FILTER_ALLOWED["verdict"])], lang, prop)
    cols = [(t("col_experiment"), lambda r: link("exp", r["exp_id"], lang=lang, prop=prop)),
            (t("col_bench_exec"), _spec_pair), (t("col_result"), _result_cell, "num"),
            (t("col_verdict"), lambda r: b(r.get("verdict"))), (t("col_state"), lambda r: b(r.get("state"))),
            (t("col_tier"), lambda r: b(r.get("tier"))), (t("col_runs"), lambda r: e(r.get("runs")), "num"),
            (t("col_created"), lambda r: when(r.get("created_at")))]
    other_n = sum(s not in ("done", "running") for s in states)
    done_s = e(t("sub_done_specs", done=states.count("done"), specs=len(specs)))
    if not has_db:
        cta = filters([(t("link_pool"), "/pool", True), (t("link_specs"), "/specs", False)], lang, prop)
        qs = "autolab pool init\nautolab register <specs...>\nautolab plan <exp.yaml>"
        main_blk = card(t("empty_home_title"), f'<p>{e(t("empty_home_p1"))}</p><p class="muted">'
                        f'{e(t("empty_home_p2"))}</p>{cta}<pre>{e(qs)}</pre>')
    else:
        main_blk = fbar + card(t("card_experiments", n=len(exps)), table(exps, cols, t("empty_exps")))
    body = (
        '<div class="grid">' + kpi(t("kpi_experiments"), e(len(all_exps)), done_s)
        + kpi(t("kpi_running"), e(states.count("running")), e(t("sub_stopped_other", n=other_n)))
        + kpi(t("kpi_sup_meas"), e(sup + meas), e(t("sub_sup_breakdown", sup=sup, meas=meas, nsup=nsup)))
        + "</div>" + main_blk + footer_home(lab, "/api/experiments", "/api/pool", "/api/specs", lang=lang)
    )
    return t("title_experiments"), doc, body, (), "experiments"


def view_pool(lab, lang="en", prop=False):
    t, b = ctx(lang)
    if not lab.pool:
        msg = f'<p>{e(t("pool_none_p1"))}</p><p class="muted">{e(t("pool_none_p2"))}</p>'
        m_txt = "no pool configured: create ~/.local/share/autolab/pool.yaml or pass --pool FILE"
        return t("title_pool"), {"pool": None, "message": m_txt}, card(t("title_pool"), msg), (), "pool"
    ps = pipeline.pool_status(lab)
    nodes = ps.get("nodes") or []
    devs = [d for n in nodes for d in (n.get("devices") or [])]
    gc, cc = sum(d.get("accelerator") == "nvidia" for d in devs), sum(d.get("accelerator") == "cpu" for d in devs)
    body = (
        '<div class="grid">'
        + kpi(t("kpi_pool"), e(ps.get("pool")), f'approval {b((ps.get("approval") or {}).get("default") or "-")}')
        + kpi(t("kpi_nodes"), e(len(nodes)), e(t("sub_reachable", n=sum(not n.get("error") for n in nodes))))
        + kpi(t("kpi_devices"), e(len(devs)), e(t("sub_gpu_cpu", gpu=gc, cpu=cc))) + "</div>"
    )
    for n in nodes:
        host, rq, allow = n.get("host") or {}, n.get("require_quiet") or {}, n.get("allow_gpus")
        mem = f'{host["memory_mib"] / 1024:.1f} GiB' if isinstance(host.get("memory_mib"), (int, float)) else "-"
        qtxt = ", ".join(f"{k}={v}" for k, v in sorted(rq.items())) if isinstance(rq, dict) and rq else "none"
        vc, cc_n = len(n.get("venvs") or []), len(n.get("caches") or [])
        meta = [("transport", e(n.get("transport"))), ("arch", e(host.get("machine") or "-")), ("memory", e(mem)),
                ("quiet policy", e(qtxt)), ("venvs", e(vc)), ("caches", e(cc_n))]
        if n.get("test_double"):
            meta.append(("mode", b("test_double")))
        if n.get("active_units") is not None:
            meta.append(("active units", e(", ".join(map(str, n["active_units"])) or "none")))

        def dev_status(dev, allowed=allow):
            st = "ready" if dev.get("accelerator") == "cpu" or not allowed else (
                "allowed" if dev.get("uuid") in allowed else "excluded")
            return b(st)

        def mem_cell(dev):
            mib = str(dev.get("memory_mib") or "")
            return e(f"{int(mib) / 1024:.1f} GiB") if mib.isdigit() else DASH

        alert = f'<div class="alert"><b>unreachable</b> {e(n["error"])}</div>' if n.get("error") else ""
        dev_cols = [(t("col_device"), lambda d: short(d.get("uuid"), 22)),
                    (t("col_accelerator"), lambda d: b(d.get("accelerator"))),
                    (t("col_model"), lambda d: e(d.get("name") or "-")), (t("col_memory"), mem_cell, "num"),
                    (t("col_status"), dev_status), (t("col_driver"), lambda d: e(d.get("driver") or "-"))]
        c_list = n.get("caches") or []
        c_ch = chips((c.get("name"), short(c.get("digest"), 19)) for c in c_list)
        c_html = f'<p class="sub">caches {c_ch}</p>' if c_list else ""
        dtbl = table(n.get("devices") or [], dev_cols, t("empty_devs"))
        body += card(t("card_node", node=n.get("node")), f'{alert}<div class="row">{chips(meta)}</div>{dtbl}{c_html}')
    return t("title_pool"), ps, body + folded(t("fold_pool"), ps) + footer_home(lab, "/api/pool", lang=lang), (), "pool"


def view_specs(lab, query=None, lang="en", prop=False):
    t, b = ctx(lang)
    f_kind = next((v for v in (query or {}).get("kind", ()) if v in FILTER_ALLOWED["kind"]), None)
    shown = [s for s in pipeline.specs(lab) if not f_kind or s.get("kind") == f_kind]
    versions = {**pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}
    f_items = [(t("f_all"), "/specs", f_kind is None)]
    f_items += [(k, f"/specs?kind={k}", f_kind == k) for k in FILTER_ALLOWED["kind"]]
    cols = [(t("col_pin"), lambda r: f"<code>{e(r.get('pin'))}</code>"), (t("col_kind"), lambda r: b(r.get("kind"))),
            (t("col_summary"), spec_summary, "wrap"), (t("col_digest"), lambda r: short(r.get("digest"))),
            (t("col_registered"), lambda r: when(r.get("registered_at")))]
    body = (filters(f_items, lang, prop) + card(t("card_specs", n=len(shown)), table(shown, cols, t("empty_specs")))
            + f'<details><summary>{e(t("fold_versions", n=len(versions)))}</summary><div class="row">'
            + chips((k, e(v)) for k, v in sorted(versions.items())) + "</div></details>"
            + footer_home(lab, "/api/specs", lang=lang))
    return t("title_specs"), shown, body, (), "specs"


def slot_progress(status, rows, evaluators):
    ended = [{r.get("evaluator") for r in s["runs"] if r.get("stage") == "eval" and r.get("state") == "ended"}
             for s in status["slots"]]
    return (sum(bool(x) and set(evaluators) <= x for x in ended), len(ended),
            sum(r.get("state") == "ended" for r in rows), sum(r.get("state") == "running" for r in rows))


def axes_summary(row, lang="en"):
    ok = {"launch": ("started",), "collection": ("collected",), "task": ("success", "unknown"),
          "official": ("success",) if row.get("stage") == "eval" else ("success", "not_judged"),
          "intervention": ("not_triggered",)}
    tip = " · ".join(f"{a}={row.get(a)}" for a in AXES)
    issues = [(a, row.get(a)) for a in AXES if row.get(a) not in ok[a]]
    if not issues:
        return f'<span class="b ok" title="{e(tip)}">{e(tr(lang, "axes_ok"))}</span>'
    return " ".join(badge(f"{a}: {v}", tip, v, lang=lang) for a, v in issues)


def _design_chips(design):
    if not isinstance(design, dict):
        return ""
    items = [("design", e(design.get("kind")))]
    if isinstance(design.get("params"), dict):
        items += [(k, e(v)) for k, v in sorted(design["params"].items())]
    for arm, cfg in sorted((design.get("arms") or {}).items()) if isinstance(design.get("arms"), dict) else ():
        if isinstance(cfg, dict):
            parts = ([str(cfg["executor"])] if cfg.get("executor") else [])
            if isinstance(cfg.get("params"), dict):
                parts += [f"{k}={v}" for k, v in sorted(cfg["params"].items())]
            if parts:
                items.append((arm, e(", ".join(parts))))
    return chips(items)


def view_exp(lab, exp_id, lang="en", prop=False):
    t, b = ctx(lang)
    status, traced = pipeline.status(lab, exp_id), pipeline.trace(lab, exp_id)
    compared = pipeline.compare(lab, exp_id, record=False)
    by_id, doc = {r["run_id"]: r for r in traced["runs"]}, {"status": status, "compare": compared, "trace": traced}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    pins = traced.get("specs") or {}
    bench = next((s for s in pipeline.specs(lab, "benchmark") if s.get("pin") == pins.get("benchmark")), {})
    evals = [str(v) for v in (bench.get("summary") or {}).get("evaluators") or []]
    done, slots, ended, running = slot_progress(status, rows, evals)
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    conc_s = str(status.get("conclusion"))
    problems = [f"recorded conclusion: {conc_s}"] if conc_s.startswith("tampered") else []
    problems += [str(p) for p in compared.get("problems") or []]
    sa = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    fin = f'{b(compared.get("criteria_on_values"))} {b("final" if compared.get("final") else "not final")}'
    metric_ev = f'{e(crit.get("metric"))} on {e(crit.get("evaluator"))}'
    if crit.get("compare"):
        mkpi = kpi(t("compare_title", cmp=crit.get("compare")), num(delta.get("mean"), sign=True),
                   f'95% [{num(iv.get("low"))}, {num(iv.get("high"))}] n={e(delta.get("n"))}, {metric_ev}<br>'
                   f'supported if {e(crit.get("supported_if"))}: {fin}')
    else:
        sup_if = crit.get("supported_if")
        rule_txt = f"supported if {e(sup_if)}: " if sup_if else "single measurement "
        mkpi = kpi(t("measure_title", metric=crit.get("metric") or ""), num(sa.get("mean")),
                   f'n={e(len(sa.get("values") or {}))}, {metric_ev}<br>{rule_txt}{fin}')
    run_s = e(t("runs_running", n=running)) if running else ""
    prog_sub = progress(done, slots) + e(t("runs_ended", n=ended)) + run_s
    ver_sub = (f'state {b(status["state"])} tier {b(compared.get("tier"))} '
               f'recorded {b(status.get("conclusion") or "none")}')
    body = "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in problems) + (
        '<div class="grid">' + kpi(t("kpi_verdict"), b(compared.get("verdict")), ver_sub)
        + mkpi + kpi(t("kpi_progress"), f'{e(done)}<span class="sub"> {e(t("slots_done", n=slots))}</span>', prog_sub)
        + kpi(t("kpi_specs"), chips((k, e(v)) for k, v in pins.items() if v),
              f'granted_by {b(traced.get("granted_by"))} plan {short(status["plan_digest"])}') + "</div>"
    )
    hyp, dchips = traced.get("hypothesis"), _design_chips(traced.get("design"))
    if hyp or dchips:
        hb = (f'<p class="hyp">{e(hyp)}</p>' if hyp else "") + (f'<div class="row">{dchips}</div>' if dchips else "")
        body += card(t("card_hyp"), hb)
    c_lbl = (f'{crit.get("compare")} = {delta.get("mean")}' if crit.get("compare")
             else f'{crit.get("metric")} = {sa.get("mean")}')

    def _nj(r):
        return chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items())) or DASH

    def _vals(r):
        return chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items()))

    arm_cols = [(t("col_arm"), lambda r: f'<b>{e(r["arm"])}</b>'), (t("col_mean"), lambda r: num(r.get("mean")), "num"),
                (t("col_per_seed"), _vals, "wrap"), (t("col_not_judged"), _nj),
                (t("col_tiers"), lambda r: " ".join(b(ti) for ti in r.get("tiers") or []))]
    ds = chips((k, num(v, sign=True)) for k, v in sorted((delta.get("per_seed") or {}).items()))
    chg = e(", ".join(map(str, compared.get("changed") or [])) or "-")
    delta_sub = f'<p class="sub">delta per seed {ds} changed: {chg}</p>' if delta else ""
    arms_tbl = table([{"arm": n, **a} for n, a in arms.items()], arm_cols, t("empty_arms"))
    body += card(t("card_arms", metric=crit.get("metric") or "metric", eval=crit.get("evaluator") or "-"),
                 arm_chart(arms, c_lbl) + arms_tbl + delta_sub)

    def node_dev(r):
        bn = r.get("binding") or {}
        return f'{e(bn.get("node"))} {short(bn.get("device"))}'

    cols = [(t("col_slot"), lambda r: e(r["slot"])),
            (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
            (t("col_stage_eval"), lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else "")))]
    if any(r.get("phase") for r in rows):
        cols.append((t("col_phase"), lambda r: e(r.get("phase") or "-")))
    if any(r.get("attempt") != 1 for r in rows):
        cols.append((t("col_try"), lambda r: e(r["attempt"]), "num"))
    cols += [(t("col_state"), lambda r: b(r["state"], r.get("refusal"))), (t("col_label"), lambda r: b(r.get("label"))),
             (t("col_tier"), lambda r: b(r.get("tier"))), (t("col_duration"), duration, "num"),
             (t("col_metric"), lambda r: primary(r.get("metrics"), False), "num"),
             (t("col_axes"), lambda r: axes_summary(r, lang)), (t("col_node_dev"), node_dev)]
    sm_doc = {"specs": pins, "reused": traced["reused"], "module_versions": traced["module_versions"]}
    body += (card(t("card_slots_runs", n=len(rows)), table(rows, cols, t("empty_runs")))
             + folded(t("fold_conclusion"), traced["conclusion"] or {}) + folded(t("fold_specs_mods"), sm_doc)
             + f'<footer>plan_digest <code>{e(status["plan_digest"])}</code></footer>')
    return t("title_exp", id=exp_id), doc, body, (("", "", exp_id),), "experiments"


def _run_extras(lab, run_id, lang="en"):
    t, b = ctx(lang)
    try:
        lg = pipeline.run_log(lab, run_id, tail_bytes=16384)
        trunc = t("truncated") if lg.get("truncated") else ""
        note = f'<p class="sub">{e(lg["note"])}</p>' if lg.get("note") else ""
        tail = f'<pre>{e(lg["log_tail"])}</pre>' if lg.get("log_tail") else f'<p class="muted">{e(t("empty_log"))}</p>'
        meta = f'{size_fmt(lg.get("size"))}{trunc} · <a href="/api/run/{e(run_id)}/log">JSON</a>'
        log_html = f'<div class="row">{b(lg.get("source"))} <span class="sub">{meta}</span></div>{note}{tail}'
    except Exception as err:
        log_html = f'<p class="muted">log unavailable: {e(err)}</p>'
    try:
        files = (pipeline.artifact_read(lab, run_id) or {}).get("files") or []
        art_url = lambda p: f'/api/run/{e(run_id)}/artifact?path={e(quote(p, safe=""))}'
        art_cols = [(t("col_path"), lambda f: f'<code>{e(f["path"])}</code>'),
                    (t("col_size"), lambda f: size_fmt(f.get("size")), "num"),
                    (t("col_sha256"), lambda f: short(f.get("sha256"), 16)),
                    (t("col_api"), lambda f: f'<a href="{art_url(f["path"])}">JSON</a>')]
        art_html = table(files, art_cols, t("empty_outputs"))
        for item in files[:4]:
            path = item["path"]
            try:
                art = pipeline.artifact_read(lab, run_id, path=path, max_bytes=8192)
                bm = f'<p class="muted">{e(t("binary_art"))}</p>'
                inner = bm if art["is_binary"] else f'<pre>{e(art["text"])}</pre>'
                tr_s = t("truncated") if art["truncated"] else ""
                lbl = t("preview_art", path=path, size=size_fmt(art["size"]), trunc=tr_s)
                art_html += f"<details><summary>{e(lbl)}</summary>{inner}</details>"
            except Exception as err:
                art_html += f'<div class="alert"><b>{e(getattr(err, "reason", "error"))}</b> {e(path)}: {e(err)}</div>'
        art_card = card(t("card_artifacts", n=len(files)), art_html)
    except Exception as err:
        art_card = card(t("card_artifacts_err"), f'<p class="muted">artifacts unavailable: {e(err)}</p>')
    return card(t("card_logs"), log_html) + art_card


def view_run(lab, run_id, lang="en", prop=False):
    t, b = ctx(lang)
    traced = pipeline.trace(lab, run_id)
    if "run" not in traced:
        raise Refused(404, f"no run {run_id}")
    run = traced["run"]
    keys = ("run_id", "exp_id", "slot", "stage", "evaluator", "phase", "attempt", "state", "refusal", "mode", "tier",
            "binding", "environment", "job_digest", "evidence_digest", "stage_key", "composition_digest", "input_run",
            "exit_code", "timed_out", "metrics", "label", "started_at", "ended_at", *AXES, "audit", "events")
    doc, bn, env = {k: run.get(k) for k in keys}, run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
    audit_val = {True: "verified", False: "failed"}.get(run.get("audit"), run.get("audit"))
    phase_txt = f' phase {e(run.get("phase"))}' if run.get("phase") else ""
    state_sub = f'label {b(run.get("label"))} audit {b(audit_val)} tier {b(run.get("tier"))} mode {b(run.get("mode"))}'
    exp_a = link("exp", run.get("exp_id"), lang=lang, prop=prop)
    run_sub = f'experiment {exp_a}<br>slot {e(run.get("slot"))} try {e(run.get("attempt"))}{phase_txt}'
    dur_sub = (f'started {when(run.get("started_at"))} UTC<br>exit {e(run.get("exit_code"))} '
               f'{b("timed_out" if run.get("timed_out") else "in time")}')
    pm_sub = f'{e(first.get("name") or "no metrics")} n={e(metrics.get("n"))}'
    body = (f'<div class="alert"><b>refusal</b> {e(run.get("refusal"))}</div>' if run.get("refusal") else "") + (
        '<div class="grid">' + kpi(t("kpi_state"), b(run.get("state")), state_sub)
        + kpi(t("kpi_run"), f'{e(run.get("stage"))}<span class="sub"> {e(run.get("evaluator") or "")}</span>', run_sub)
        + kpi(t("kpi_duration"), duration(run), dur_sub) + kpi(t("kpi_primary"), num(first.get("value")), pm_sub)
        + "</div>" + card(t("card_five_axes"), '<div class="row">' + chips((a, b(run.get(a))) for a in AXES) + "</div>")
        + _run_extras(lab, run_id, lang)
    )
    iv = metrics.get("interval") if isinstance(metrics.get("interval"), dict) else {}
    if metrics:
        iv_s = f'[{num(iv.get("low"))}, {num(iv.get("high"))}]'
        m_rows = [("primary", primary(metrics)), (f'interval ({iv.get("kind", "-")})', iv_s),
                  ("n", e(metrics.get("n"))), ("not judged", e(metrics.get("not_judged"))),
                  *((f"secondary: {k}", num(v)) for k, v in sorted((metrics.get("secondary") or {}).items()))]
        body += card(t("card_metrics"), pairs(m_rows))
    host, venv, caches_map = env.get("host") or {}, env.get("venv") or {}, env.get("caches") or {}
    caches = "".join(f'<span class="chip">{e(k)} {short(v, 19)}</span>' for k, v in sorted(caches_map.items()))
    ir = run.get("input_run")
    in_run = link("run", ir, short(ir, 12, tail=True), lang, prop) if ir else "-"
    host_str = f'{host.get("machine", "-")}, python {host.get("python", "-")}, {host.get("memory_mib", "-")} MiB'
    vfrz = short(venv.get("freeze_digest")) if isinstance(venv, dict) and venv else "-"
    bind_rows = [("node", e(bn.get("node"))), ("device", f'<code>{e(bn.get("device"))}</code>'),
                 ("accelerator", e(bn.get("accelerator"))), ("runtime", e(bn.get("runtime"))),
                 ("image", short(bn.get("image"), 40) if bn.get("image") else "-"),
                 ("venv lock", short(bn.get("venv")) if bn.get("venv") else "-"),
                 ("python", e(bn.get("python_version"))), ("mode", b(bn.get("mode"))),
                 ("evidence_digest", short(run.get("evidence_digest"), 16)),
                 ("job_digest", short(run.get("job_digest"))), ("stage_key", short(run.get("stage_key"))),
                 ("composition", short(run.get("composition_digest"))), ("input run", in_run)]
    env_rows = [("host", e(host_str)), ("cuda / driver", e(f'{env.get("cuda", "-")} / {env.get("driver", "-")}')),
                ("image id", short(env.get("image_id"), 24) if env.get("image_id") else "-"),
                ("venv freeze", vfrz), ("caches", caches or "-")]
    me_doc = {"metrics": run.get("metrics"), "events": run.get("events")}
    body += ('<div class="grid">' + card(t("card_binding"), pairs(bind_rows))
             + card(t("card_environment"), pairs(env_rows)) + "</div>"
             + folded(t("fold_bind_env"), {"binding": bn, "environment": env})
             + folded(t("fold_metrics_ev", n=len(run.get("events") or [])), me_doc)
             + f'<footer>run_id <code>{e(run_id)}</code></footer>')
    crumbs = (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:]))
    rt = t("title_run", stage=run.get("stage"), eval=run.get("evaluator") or "", slot=run.get("slot"))
    return rt, doc, body, crumbs, "experiments"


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


def route(lab, path, query=None, lang="en", prop=False):
    query, api = query or {}, path.startswith("/api/")
    parts = [unquote(part) for part in (path[4:] if api else path).split("/")[1:]]
    if parts in ([""], ["experiments"]) and (api or parts == [""]):
        return (*view_home(lab, query, lang, prop), api)
    if parts == ["pool"]:
        return (*view_pool(lab, lang, prop), api)
    if parts == ["specs"]:
        return (*view_specs(lab, query, lang, prop), api)
    try:
        if len(parts) == 2 and parts[0] in ("exp", "run"):
            view = view_exp if parts[0] == "exp" else view_run
            return (*view(lab, _check_id(parts[1]), lang, prop), api)
        if api and len(parts) == 3 and parts[0] == "run" and parts[2] in ("log", "artifact"):
            rid = _check_id(parts[1])
            doc = (
                pipeline.run_log(lab, rid, tail_bytes=_int_param(query, "tail", 16384, 1, 65536)) if parts[2] == "log"
                else pipeline.artifact_read(
                    lab, rid, path=(query.get("path") or [None])[0],
                    max_bytes=_int_param(query, "max_bytes", 32768, 1, 262144),
                )
            )
            return parts[2], doc, None, (), "experiments", True
    except pipeline.LedgerError as err:
        if err.reason in ("unknown_experiment", "unknown_run"):
            raise Refused(404, f"no {parts[0]} {parts[1]}")
        raise
    except pipeline.PipelineError as err:
        raise Refused({"artifact_not_found": 404, "artifact_tampered": 409}.get(err.reason, 400), str(err))
    raise Refused(404, "not found")


class Handler(BaseHTTPRequestHandler):
    def version_string(self):
        return f"autolab-ui/{MODULE_VERSION}"

    def do_HEAD(self):
        self.do_GET(head=True)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.refuse_method
        raise AttributeError(name)

    def refuse_method(self):
        msg = b"405 method not allowed: this view is read-only\n"
        self.answer(405, "text/plain; charset=utf-8", msg, {"Allow": "GET, HEAD"})

    def do_GET(self, head=False):
        try:
            status, kind, data = 200, *self.render()
        except Refused as err:
            status, kind, data = err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode()
        except Exception as err:
            self.log_error("ui error %s: %s", type(err).__name__, err)
            status, kind, data = 500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode()
        self.answer(status, kind, data, head=head)

    def render(self):
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if self.server.loopback and not LOOPBACK_HOST.match(host_hdr):
            raise Refused(400, "Host must be a loopback name")
        url = urlsplit(self.path)
        if len(self.path) > 512 or not url.path.startswith("/") or "//" in url.path:
            raise Refused(400, "malformed path")
        if url.path == "/static/style.css":
            return "text/css; charset=utf-8", STYLE_BYTES
        if url.path == "/favicon.ico":
            return "image/svg+xml", b""
        query = parse_qs(url.query)
        lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
        prop = (lang != "en") or (explicit and self.server.lang != "en")
        raw_r = query.get("refresh", [self.server.refresh])[0]
        refresh = int(raw_r) if str(raw_r).isascii() and str(raw_r).isdigit() else 0
        path = url.path if url.path == "/" else url.path.rstrip("/")
        title, doc, body, crumbs, tab, api = route(self.server.lab, path, query, lang, prop)
        if api or body is None:
            return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode()
        keep = "&".join(f"{k}={v}" for k, al in FILTER_ALLOWED.items() for v in (query.get(k) or ())[:1] if v in al)
        full_path = f"{path}?{keep}" if keep else path
        api_path = "/api/experiments" if path == "/" else "/api" + path
        html_doc = page(title, body, min(refresh, 3600), crumbs, full_path, api_path, tab, lang, prop)
        return "text/html; charset=utf-8", html_doc.encode()

    def answer(self, status, kind, data, extra=None, head=False):
        self.send_response(status)
        for k, v in {**HEADERS, "Content-Type": kind, "Content-Length": str(len(data)), **(extra or {})}.items():
            self.send_header(k, v)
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
    parser = argparse.ArgumentParser(prog="autolab ui", description="read-only web view of an AutoLab home")
    for fl, kw in (("--home", {"default": str(pipeline.DEFAULT_HOME)}), ("--pool", {}), ("--artifacts", {}),
                   ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 0}),
                   ("--refresh", {"type": int, "default": 0}), ("--lang", {"choices": LANG_MODES, "default": "en"}),
                   ("--quiet", {"action": "store_true"})):
        parser.add_argument(fl, **kw)
    args = parser.parse_args(argv)
    try:
        lab = pipeline.Lab(args.home, args.pool, args.artifacts, read_only=True, allow_missing=True)
        httpd = server(lab, args.host, args.port, args.refresh, not args.quiet, args.lang)
    except Exception as err:
        err_obj = {"error": getattr(err, "reason", None) or type(err).__name__, "message": str(err)}
        print(json.dumps(err_obj), file=sys.stderr)
        return 1
    if not httpd.loopback:
        print(f"warning: serving {args.host} beyond the loopback (no authentication)", file=sys.stderr)
    host, port = httpd.server_address[:2]
    addr = f"[{host}]" if ":" in host else host
    print(json.dumps({"ui": f"http://{addr}:{port}/", "home": str(lab.home),
                      "read_only": True, "lang": args.lang}), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
