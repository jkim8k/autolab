"""autolab ui: a read-only web view of one AutoLab home (docs/design.md, UI). Standard library only (I14).

MODULE_VERSION 1.2 (1.1: KPI cards, badges, SVG arm chart and progress, responsive tables; 1.2: single measurement view and measured badge)
  autolab ui [--home H] [--pool P] [--artifacts A] [--host 127.0.0.1] [--port 0] [--refresh S]
IN : GET/HEAD requests; every answer is one read-only autolab.pipeline call over a Lab opened read_only
     (the ledger connection is mode=ro, so a write fails in SQLite as well as here)
OUT: HTML pages and JSON under /api; any other method is 405, an unknown id 404, a malformed id or path 400
  /  /api/experiments  /api/specs        experiments (pipeline.experiments), registered specs, MODULE_VERSIONS
  /exp/ID  /api/exp/ID                   status slots and five axes, compare(record=False), conclusion, trace
  /run/ID  /api/run/ID                   binding, environment, audit and label, evidence digest, events
  /api/pool                              pipeline.pool_status (probes the pool's nodes) when --pool is given
Every dynamic value is HTML-escaped; answers carry a strict Content-Security-Policy (one hashed <style>, no
script, no style attribute: bars and charts are inline SVG geometry with CSS classes) and nosniff. Bound to the
loopback by default, and then only a loopback Host header is served (no DNS rebinding).
"""

import argparse
import base64
import hashlib
import html
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import pipeline

MODULE_VERSION = "1.2"
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOOPBACK_HOST = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?$")  # whole Host header, port digits only
STYLE = (
    "*{box-sizing:border-box}body{margin:0;background:#f8f9fb;color:#1f2430;font:14px/1.5 system-ui,-apple-system,'Seg"
    "oe UI',sans-serif;font-variant-numeric:tabular-nums}a{color:#1d4ed8;text-decoration:none}a:hover{text-decoration:"
    "underline}code,pre{font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}code{overflow-wrap:anywhere}header{"
    "background:#fff;border-bottom:1px solid #e2e6ee;padding:10px 20px;display:flex;flex-wrap:wrap;gap:8px 16px;align-"
    "items:center}.brand{font-weight:700;color:#1f2430}.crumbs{flex:1 1 240px;min-width:0;overflow-wrap:anywhere;color"
    ":#5b6475}.tools{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12px;color:#5b6475}.tools a{padd"
    "ing:2px 8px;border:1px solid #e2e6ee;border-radius:999px;background:#fff}.tools a.on{background:#1d4ed8;border-co"
    "lor:#1d4ed8;color:#fff}main{max-width:1360px;margin:0 auto;padding:16px 20px 40px}h1{font-size:20px;margin:4px 0 "
    "14px;overflow-wrap:anywhere}h2{font-size:15px;margin:0 0 10px}h3{font-size:12px;margin:0 0 6px;color:#5b6475;text"
    "-transform:uppercase;letter-spacing:.04em}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1"
    "fr));gap:12px;margin-bottom:14px}.card{background:#fff;border:1px solid #e2e6ee;border-radius:10px;padding:14px 1"
    "6px;margin-bottom:14px;min-width:0}.grid .card{margin:0}.big{font-size:24px;font-weight:650;line-height:1.25;over"
    "flow-wrap:anywhere}.sub,.muted{color:#5b6475}.sub{font-size:12px}.row{display:flex;flex-wrap:wrap;gap:6px;align-i"
    "tems:center;margin:4px 0}.table-wrap{overflow-x:auto;max-width:100%}table{border-collapse:collapse;width:100%}th,"
    "td{padding:6px 5px;border-bottom:1px solid #edf0f5;text-align:left;vertical-align:top;white-space:nowrap}th{font-"
    "size:12px;color:#5b6475;font-weight:600;background:#fafbfc}td.wrap{white-space:normal;min-width:220px}td.num,th.n"
    "um{text-align:right}.b{display:inline-block;padding:1px 7px;border-radius:999px;font-size:12px;font-weight:600;wh"
    "ite-space:nowrap}.ok{background:#e3f4ea;color:#0f6b35}.bad{background:#fde8e6;color:#a3231b}.warn{background:#fdf"
    "1d8;color:#7a4b00}.info{background:#e6eefc;color:#1d4ed8}.na{background:#eef0f4;color:#3f4654}.chip{display:inlin"
    "e-block;padding:1px 8px;border-radius:6px;background:#f2f4f8;border:1px solid #e2e6ee;font-size:12px;margin:2px 4"
    "px 2px 0;overflow-wrap:anywhere}.alert{background:#fde8e6;border:1px solid #f6c4bf;color:#a3231b;border-radius:10"
    "px;padding:10px 14px;margin-bottom:14px;overflow-wrap:anywhere}details{background:#fff;border:1px solid #e2e6ee;b"
    "order-radius:10px;padding:10px 14px;margin-bottom:10px}summary{cursor:pointer;font-weight:600}pre{background:#f6f"
    "7f9;padding:10px;overflow:auto;max-height:420px;max-width:100%;white-space:pre-wrap;overflow-wrap:anywhere}svg.ch"
    "art{width:100%;height:auto;display:block;max-width:760px}svg.prog{width:100%;height:10px;display:block;margin:8px"
    " 0 4px}.track{fill:#e7eaf0}.fill{fill:#2f6fde}.fill.done{fill:#1f9d55}.bar{fill:#9db8ee}.bar.top{fill:#2f6fde}.do"
    "t{fill:#1f2430}.grid-line{stroke:#e2e6ee;stroke-width:1}.zero{stroke:#8a93a3;stroke-width:1}.lbl{fill:#1f2430;fon"
    "t-size:13px}.val{fill:#1f2430;font-size:13px;font-weight:600}.tick{fill:#5b6475;font-size:11px}footer{color:#5b64"
    "75;font-size:12px;margin-top:18px;overflow-wrap:anywhere}.big .b{font-size:17px;padding:2px 12px}table.kv{width:a"
    "uto;min-width:60%}@media (max-width:600px){header{padding:8px 12px}main{padding:12px}.big{font-size:20px}.lbl,.va"
    "l{font-size:19px}.tick{font-size:16px}}")
CSP = ("default-src 'none'; style-src 'sha256-" + base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
       + "'; img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "X-Frame-Options": "DENY", "Cache-Control": "no-store"}
AXES = ("launch", "collection", "task", "official", "intervention")
REFRESH_CHOICES = (0, 2, 5, 10)
DASH = '<span class="muted">-</span>'
TONE = {"ok": {"supported", "verified", "ended", "done", "success", "started", "collected", "final", "applied"},
        "bad": {"not_supported", "refused", "unverified", "failed", "failure", "error", "cancelled", "stopped",
                "timed_out", "missing", "lost"}, "info": {"smoke", "real", "owner", "measured"},
        "warn": {"running", "inconclusive", "pending", "planned", "not final", "test_double", "partial", "skipped"}}


class Refused(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


# --- small renderers: every function escapes what it shows -------------------------------------------------
def e(value):
    return html.escape("" if value is None else str(value), quote=True)


def short(value, n=12, tail=False):
    """A monospace digest cut to n characters (its end when tail); the whole value in the title."""
    text = "" if value is None else str(value)
    cut = "…" + text[-n:] if tail else text[:n] + "…"
    return f"<code>{e(text)}</code>" if len(text) <= n else f'<code title="{e(text)}">{e(cut)}</code>'


def link(kind, value, label=None):
    return f'<a href="/{kind}/{e(value)}">{label or e(value)}</a>' if value else ""


def badge(value, title=None):
    """A colored pill; its class comes from the fixed TONE table, never from the value. tampered: always bad."""
    if value is None or value == "":
        return '<span class="b na">-</span>'
    text = str(value).lower()
    tone = "bad" if text.startswith("tampered") else next((t for t, words in TONE.items() if text in words), "na")
    return f'<span class="b {tone}"' + (f' title="{e(title)}"' if title else "") + f">{e(value)}</span>"


def num(value, digits=4, sign=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DASH if value is None else e(value)
    return e(f"{value:+.{digits}f}" if sign else f"{value:.{digits}f}")


def when(epoch):
    ok = isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and 0 <= epoch < 2**33
    return e(time.strftime("%Y-%m-%d %H:%M", time.gmtime(epoch))) if ok else DASH


def duration(run):
    """ended_at - started_at in seconds; a running run counts up to now."""
    start, end = run.get("started_at"), run.get("ended_at")
    end = end if isinstance(end, (int, float)) else time.time() if run.get("state") == "running" else None
    ok = isinstance(start, (int, float)) and end is not None
    return e(f"{max(0.0, end - start):,.1f} s") if ok else DASH


def primary(metrics, named=True):
    first = metrics.get("primary") if isinstance(metrics, dict) else None
    n, v = (e(first.get("name")), num(first.get("value"))) if isinstance(first, dict) else ("", "")
    return (f"{n} <b>{v}</b>" if named else f'<b title="{n}">{v}</b>') if isinstance(first, dict) else DASH


def chips(items):
    return "".join(f'<span class="chip">{e(k)} <b>{v}</b></span>' for k, v in items)


def table(rows, columns, empty="none", kind=""):
    """columns: [(heading, function of a row -> safe HTML[, css class of the column])]."""
    columns = [c if len(c) == 3 else (*c, "") for c in columns]
    head = "".join(f'<th class="{k}">{e(h)}</th>' if k else f"<th>{e(h)}</th>" for h, _, k in columns)
    body = "".join("<tr>" + "".join(f'<td class="{k}">{f(r)}</td>' if k else f"<td>{f(r)}</td>"
                                    for _, f, k in columns) + "</tr>" for r in rows)
    body = body or f'<tr><td class="muted" colspan="{len(columns)}">{e(empty)}</td></tr>'
    return (f'<div class="table-wrap"><table{f" class={kind}" if kind else ""}><thead><tr>{head}</tr></thead><tbody>'
            f'{body}</tbody></table></div>')


def pairs(items):
    """A field/value table; the values are safe HTML."""
    return table(items, [("field", lambda r: e(r[0])), ("value", lambda r: r[1], "wrap")], kind="kv")


def card(title, inner):
    return '<section class="card">' + (f"<h2>{e(title)}</h2>" if title else "") + inner + "</section>"


def kpi(title, big, sub=""):
    return f'<section class="card"><h3>{e(title)}</h3><div class="big">{big}</div><div class="sub">{sub}</div></section>'


def folded(title, value):
    return (f"<details><summary>{e(title)}</summary><pre>"
            f"{e(json.dumps(value, indent=1, sort_keys=True, default=str))}</pre></details>")


def progress(done, total):
    width = round(100 * min(done, total) / total, 2) if total else 0
    final = " done" if total and done >= total else ""
    return (f'<svg class="prog" viewBox="0 0 100 4" preserveAspectRatio="none" role="img" aria-label="{e(done)} of'
            f' {e(total)}"><rect class="track" x="0" y="0" width="100" height="4" rx="2"/><rect class="fill{final}"'
            f' x="0" y="0" width="{width}" height="4" rx="2"/></svg>')


def arm_chart(arms, label):
    """Inline SVG: one bar per arm at its mean, a dot per seed value, the mean printed after the bar."""
    rows = [(name, arm.get("mean"), [v for v in (arm.get("values") or {}).values() if isinstance(v, (int, float))])
            for name, arm in arms.items()]
    values = [v for _, m, vs in rows for v in ([m] if isinstance(m, (int, float)) else []) + vs]
    if not values:
        return '<p class="muted">no judged values yet</p>'
    low, high = min(0.0, min(values)), max(values)
    high = 1.0 if low >= 0 and high <= 1 else high * 1.05 if high > 0 else 0.0
    high = high if high > low else low + 1.0
    x0, span, step, height = 120, 330, 40, 28 + 40 * len(rows)
    x = lambda v: round(x0 + span * (v - low) / (high - low), 2)                  # noqa: E731
    parts = [f'<svg class="chart" viewBox="0 0 600 {height}" role="img" aria-label="{e(label)}">']
    for tick in (low, (low + high) / 2, high):
        parts.append(f'<line class="grid-line" x1="{x(tick)}" y1="6" x2="{x(tick)}" y2="{height - 18}"/>'
                     f'<text class="tick" x="{x(tick)}" y="{height - 4}" text-anchor="middle">{num(tick, 2)}</text>')
    best, base = max((m for _, m, _ in rows if isinstance(m, (int, float))), default=None), x(max(low, 0.0))
    for i, (name, mean, seeds) in enumerate(rows):
        top = 10 + i * step
        parts.append(f'<text class="lbl" x="{x0 - 10}" y="{top + 17}" text-anchor="end">{e(name)}</text>')
        if isinstance(mean, (int, float)):
            left, right = sorted((base, x(mean)))
            parts.append(f'<rect class="bar{" top" if mean == best else ""}" x="{left}" y="{top + 4}"'
                         f' width="{max(round(right - left, 2), 1)}" height="18" rx="3"><title>{e(name)} mean'
                         f' {num(mean)}</title></rect><text class="val" x="596" y="{top + 18}" text-anchor="end">'
                         f'{num(mean)}</text>')
        for seed in seeds:
            parts.append(f'<circle class="dot" cx="{x(seed)}" cy="{top + 13}" r="3.5"><title>seed value {num(seed)}'
                         f'</title></circle>')
    parts.append(f'<line class="zero" x1="{base}" y1="6" x2="{base}" y2="{height - 18}"/>')
    return "".join(parts) + "</svg>"


def page(title, body, refresh=0, crumbs=(), path="/", api=None):
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    trail = " / ".join(['<a href="/">Experiments</a>'] + [link(k, v, e(label)) if k else e(label)
                                                           for k, v, label in crumbs])
    choices = "".join(f'<a class="{"on" if s == refresh else "off"}" href="{e(path)}?refresh={s}">'
                      f'{"Off" if not s else str(s) + "s"}</a>' for s in REFRESH_CHOICES)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width, initial-scale=1">{meta}<title>{e(title)} - AutoLab</title>'
            f'<style>{STYLE}</style></head><body><header><a class="brand" href="/">AutoLab</a><nav class="crumbs">'
            f'{trail}</nav><div class="tools"><span class="b info">read-only (ui {MODULE_VERSION})</span>'
            f'<span>refresh</span>{choices}' + (f'<a href="{e(api)}">JSON</a>' if api else "")
            + f'</div></header><main><h1>{e(title)}</h1>{body}</main></body></html>')


# --- views: each returns (title, JSON document, HTML body, breadcrumbs) --------------------------------------
def spec_summary(row):
    """A kind-aware summary of a registered spec (the raw summary stays in /api/specs)."""
    s = row.get("summary") if isinstance(row.get("summary"), dict) else {
        k: v for k, v in row.items() if k not in ("pin", "kind", "digest", "registered_at")}
    chip = lambda xs: "".join(f'<span class="chip">{e(x)}</span>' for x in xs)          # noqa: E731
    if row.get("kind") == "benchmark":
        metrics = s.get("metrics") if isinstance(s.get("metrics"), dict) else {}
        first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
        return (f'evaluators {chip(s.get("evaluators") or [])} metric <b>{e(first.get("name"))}</b>'
                + (" (higher is better)" if first.get("higher_is_better") else "")
                + (f' + {e(", ".join(map(str, metrics.get("secondary"))))}' if metrics.get("secondary") else "")
                + f' tier {badge(s.get("evidence_tier"))}')
    if row.get("kind") == "executor" and isinstance(s.get("params"), dict):
        req = s.get("requires") if isinstance(s.get("requires"), dict) else {}
        comp, prov = req.get("compute"), req.get("runtime_provides")
        reqs = ([f"{k}={v}" for k, v in sorted(comp.items())] if isinstance(comp, dict) else [])
        reqs += [str(p) for p in (prov if isinstance(prov, list) else [])]
        reqs += [f"{k}={v}" for k, v in sorted(req.items()) if k not in ("compute", "runtime_provides")]
        params = [f'{k}={v.get("default") if isinstance(v, dict) else v}' for k, v in sorted(s["params"].items())]
        return f'params {chip(params) or DASH} requires {chip(reqs) or DASH}'
    if row.get("kind") == "runtime" and isinstance(s.get("variants"), list):
        variants = ", ".join("/".join(map(str, v.values())) if isinstance(v, dict) else str(v) for v in s["variants"])
        return f'variants <code>{e(variants)}</code> provides {chip(s.get("provides") or [])}'
    return chip(f"{k}={json.dumps(v, sort_keys=True, default=str)}"
                for k, v in sorted(s.items(), key=lambda kv: str(kv[0])))


def view_home(lab):
    exps, specs = pipeline.experiments(lab), pipeline.specs(lab)
    doc = {"home": str(lab.home), "experiments": exps, "specs": specs,
           "module_versions": {**pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}}
    states, kinds = [str(r.get("state")) for r in exps], sorted({str(s.get("kind")) for s in specs})
    body = ('<div class="grid">'
            + kpi("Experiments", e(len(exps)), f'{e(states.count("done"))} done')
            + kpi("Running", e(states.count("running")), f'{e(sum(r.get("verdict") == "supported" for r in exps))} '
                  f'supported, {e(sum(s not in ("done", "running") for s in states))} in other states')
            + kpi("Registered specs", e(len(specs)), e(", ".join(f"{sum(str(s.get('kind')) == k for s in specs)} {k}"
                                                                for k in kinds))) + "</div>"
            + card("Experiments", table(exps, [
                ("experiment", lambda r: link("exp", r["exp_id"])), ("state", lambda r: badge(r["state"])),
                ("verdict", lambda r: badge(r["verdict"])), ("tier", lambda r: badge(r["tier"])),
                ("runs", lambda r: e(r["runs"]), "num"), ("created (UTC)", lambda r: when(r.get("created_at"))),
                ("plan_digest", lambda r: short(r["plan_digest"]))], "no experiments yet"))
            + card("Registered specs", table(specs, [
                ("pin", lambda r: f"<code>{e(r.get('pin'))}</code>"), ("kind", lambda r: badge(r.get("kind"))),
                ("summary", spec_summary, "wrap"), ("digest", lambda r: short(r.get("digest"))),
                ("registered (UTC)", lambda r: when(r.get("registered_at")))], "no specs registered"))
            + card("Module versions", '<div class="row">' + chips((k, e(v)) for k, v in
                                                                  sorted(doc["module_versions"].items())) + "</div>")
            + f'<footer>home <code>{e(lab.home)}</code> - JSON: <a href="/api/experiments">/api/experiments</a>'
              f' <a href="/api/specs">/api/specs</a> <a href="/api/pool">/api/pool</a></footer>')
    return "Experiments", doc, body, ()


def slot_progress(status, rows, evaluators):
    """(slots done, slots, runs ended, runs running): a slot is done when every evaluator's eval run ended."""
    ended = [{r.get("evaluator") for r in s["runs"] if r.get("stage") == "eval" and r.get("state") == "ended"}
             for s in status["slots"]]
    return (sum(bool(x) and set(evaluators) <= x for x in ended), len(ended),
            sum(r.get("state") == "ended" for r in rows), sum(r.get("state") == "running" for r in rows))


def view_exp(lab, exp_id):
    status = pipeline.status(lab, exp_id)
    compared, traced = pipeline.compare(lab, exp_id, record=False), pipeline.trace(lab, exp_id)
    by_id, doc = {r["run_id"]: r for r in traced["runs"]}, {"status": status, "compare": compared, "trace": traced}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    pins = traced.get("specs") or {}
    bench = next((s for s in pipeline.specs(lab, "benchmark") if s.get("pin") == pins.get("benchmark")), {})
    evaluators = [str(v) for v in (bench.get("summary") or {}).get("evaluators") or []]
    done, slots, ended, running = slot_progress(status, rows, evaluators)
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    interval = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    problems = ([f"recorded conclusion: {status['conclusion']}"] if str(status.get("conclusion")).startswith(
        "tampered") else []) + [str(p) for p in compared.get("problems") or []]
    body = "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in problems)
    single_arm = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    measure_kpi = (
        kpi(f'Compare {crit.get("compare")}', num(delta.get("mean"), sign=True),
            f'95% [{num(interval.get("low"))}, {num(interval.get("high"))}] n={e(delta.get("n"))},'
            f' {e(crit.get("metric"))} on {e(crit.get("evaluator"))}<br>supported if '
            f'{e(crit.get("supported_if"))}: {badge(compared.get("criteria_on_values"))} '
            f'{badge("final" if compared.get("final") else "not final")}')
        if crit.get("compare") else
        kpi(f'Measure {crit.get("metric") or ""}', num(single_arm.get("mean")),
            f'n={e(len(single_arm.get("values") or {}))}, {e(crit.get("metric"))} on {e(crit.get("evaluator"))}<br>'
            + (f'supported if {e(crit.get("supported_if"))}: ' if crit.get("supported_if") else "single measurement ")
            + f'{badge(compared.get("criteria_on_values"))} '
            + f'{badge("final" if compared.get("final") else "not final")}')
    )
    body += ('<div class="grid">'
             + kpi("Verdict", badge(compared.get("verdict")),
                   f'state {badge(status["state"])} tier {badge(compared.get("tier"))} recorded '
                   f'{badge(status.get("conclusion") or "none")}')
             + measure_kpi
             + kpi("Progress", f'{e(done)}<span class="sub"> / {e(slots)} slots done</span>',
                   progress(done, slots) + f'{e(ended)} runs ended' + (f', {e(running)} running' if running else ""))
             + kpi("Specs", chips((k, e(v)) for k, v in pins.items()),
                   f'granted_by {badge(traced.get("granted_by"))} plan {short(status["plan_digest"])}')
             + "</div>")
    chart_label = f'{crit.get("compare")} = {delta.get("mean")}' if crit.get("compare") else \
        f'{crit.get("metric")} = {single_arm.get("mean")}'
    body += card(f'Arms: {crit.get("metric") or "metric"} on {crit.get("evaluator") or "-"} (bar: mean, dot: seed)',
                 arm_chart(arms, chart_label) + table(
                     [{"arm": name, **arm} for name, arm in arms.items()], [
                         ("arm", lambda r: f'<b>{e(r["arm"])}</b>'), ("mean", lambda r: num(r.get("mean")), "num"),
                         ("per seed", lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
                         ("not judged", lambda r: chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items())) or DASH),
                         ("tiers", lambda r: " ".join(badge(t) for t in r.get("tiers") or []))], "no arms judged")
                 + ('<p class="sub">delta per seed ' + chips((k, num(v, sign=True)) for k, v in
                                                             sorted((delta.get("per_seed") or {}).items()))
                    + f' changed: {e(", ".join(map(str, compared.get("changed") or [])) or "-")}</p>' if delta else ""))
    columns = [("slot", lambda r: e(r["slot"])),
               ("run", lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True))),
               ("stage / evaluator", lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else ""))),
               *([("phase", lambda r: e(r.get("phase") or "-"))] if any(r.get("phase") for r in rows) else []),
               *([("try", lambda r: e(r["attempt"]), "num")] if any(r.get("attempt") != 1 for r in rows) else []),
               ("state", lambda r: badge(r["state"], r.get("refusal"))), ("label", lambda r: badge(r.get("label"))),
               ("tier", lambda r: badge(r["tier"])), ("duration", duration, "num"),
               ("metric", lambda r: primary(r.get("metrics"), False), "num"),
               *((a, (lambda a: lambda r: badge(r.get(a)))(a)) for a in AXES),
               ("node / device", lambda r: f'{e((r.get("binding") or {}).get("node"))} {short((r.get("binding") or {}).get("device"))}')]
    body += card(f"Slots and runs ({len(rows)})", table(rows, columns, "no runs yet"))
    body += (folded("Recorded conclusion (JSON)", traced["conclusion"] or {})
             + folded("Specs / module versions / reused (JSON)", {"specs": pins, "reused": traced["reused"],
                                                                   "module_versions": traced["module_versions"]})
             + f'<footer>plan_digest <code>{e(status["plan_digest"])}</code></footer>')
    return f"Experiment {exp_id}", doc, body, (("", "", exp_id),)


def view_run(lab, run_id):
    traced = pipeline.trace(lab, run_id)
    if "run" not in traced:                      # an exp_id given as a run id
        raise Refused(404, f"no run {run_id}")
    run = traced["run"]
    doc = {k: run.get(k) for k in ("run_id", "exp_id", "slot", "stage", "evaluator", "phase", "attempt", "state",
                                   "refusal", "mode", "tier", "binding", "environment", "job_digest",
                                   "evidence_digest", "stage_key", "composition_digest", "input_run", "exit_code",
                                   "timed_out", "metrics", "label", "started_at", "ended_at", *AXES)}
    doc.update(audit=run.get("audit"), events=run.get("events"))
    binding, environment = run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
    audit = {True: "verified", False: "failed"}.get(run.get("audit"), run.get("audit"))
    body = f'<div class="alert"><b>refusal</b> {e(run.get("refusal"))}</div>' if run.get("refusal") else ""
    body += ('<div class="grid">'
             + kpi("State", badge(run.get("state")), f'label {badge(run.get("label"))} audit {badge(audit)}'
                   f' tier {badge(run.get("tier"))} mode {badge(run.get("mode"))}')
             + kpi("Run", f'{e(run.get("stage"))}<span class="sub"> {e(run.get("evaluator") or "")}</span>',
                   f'experiment {link("exp", run.get("exp_id"))}<br>slot {e(run.get("slot"))} try '
                   f'{e(run.get("attempt"))}' + (f' phase {e(run.get("phase"))}' if run.get("phase") else ""))
             + kpi("Duration", duration(run), f'started {when(run.get("started_at"))} UTC<br>exit '
                   f'{e(run.get("exit_code"))} {badge("timed_out" if run.get("timed_out") else "in time")}')
             + kpi("Primary metric", num(first.get("value")), f'{e(first.get("name") or "no metrics")} '
                   f'n={e(metrics.get("n"))}') + "</div>")
    body += card("Five axes", '<div class="row">' + chips((a, badge(run.get(a))) for a in AXES) + "</div>")
    interval = metrics.get("interval") if isinstance(metrics.get("interval"), dict) else {}
    if metrics:
        body += card("Metrics", pairs([
            ("primary", primary(metrics)),
            (f'interval ({interval.get("kind", "-")})', f'[{num(interval.get("low"))}, {num(interval.get("high"))}]'),
            ("n", e(metrics.get("n"))), ("not judged", e(metrics.get("not_judged"))),
            *((f"secondary: {k}", num(v)) for k, v in sorted((metrics.get("secondary") or {}).items()))]))
    host, venv = environment.get("host") or {}, environment.get("venv") or {}
    body += '<div class="grid">' + card("Binding and evidence", pairs([
        ("node", e(binding.get("node"))), ("device", f'<code>{e(binding.get("device"))}</code>'),
        ("accelerator", e(binding.get("accelerator"))), ("runtime", e(binding.get("runtime"))),
        ("image", short(binding.get("image"), 40) if binding.get("image") else "-"),
        ("venv lock", short(binding.get("venv")) if binding.get("venv") else "-"),
        ("python", e(binding.get("python_version"))), ("mode", badge(binding.get("mode"))),
        ("evidence_digest", short(run.get("evidence_digest"), 16)), ("job_digest", short(run.get("job_digest"))),
        ("stage_key", short(run.get("stage_key"))), ("composition", short(run.get("composition_digest"))),
        ("input run", link("run", run.get("input_run"), short(run.get("input_run"), 12, tail=True))
         if run.get("input_run") else "-")])) + card("Environment", pairs([
             ("host", e(f'{host.get("machine", "-")}, python {host.get("python", "-")}, {host.get("memory_mib", "-")} MiB')),
             ("cuda / driver", e(f'{environment.get("cuda", "-")} / {environment.get("driver", "-")}')),
             ("image id", short(environment.get("image_id"), 24) if environment.get("image_id") else "-"),
             ("venv freeze", short(venv.get("freeze_digest")) if isinstance(venv, dict) and venv else "-"),
             ("caches", "".join(f'<span class="chip">{e(k)} {short(v, 19)}</span>'
                                for k, v in sorted((environment.get("caches") or {}).items())) or "-")])) + "</div>"
    body += (folded("Binding and environment (JSON)", {"binding": binding, "environment": environment})
             + folded(f'Metrics and {len(run.get("events") or [])} events (JSON)',
                      {"metrics": run.get("metrics"), "events": run.get("events")})
             + f'<footer>run_id <code>{e(run_id)}</code></footer>')
    crumbs = (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:]))
    return f"Run: {run.get('stage')} {run.get('evaluator') or ''} {run.get('slot')}", doc, body, crumbs


def route(lab, path):
    """(title, JSON document, HTML body or None for JSON only, breadcrumbs, is_api)."""
    api = path.startswith("/api/")
    parts = [unquote(p) for p in (path[4:] if api else path).split("/")[1:]]
    if parts in ([""], ["experiments"]) and (api or parts == [""]):
        return (*view_home(lab), api)
    if api and parts == ["specs"]:
        return "Specs", pipeline.specs(lab), None, (), True
    if api and parts == ["pool"]:
        none = {"pool": None, "message": "no pool: start the UI with --pool FILE to see pool_status"}
        return "Pool", pipeline.pool_status(lab) if lab.pool else none, None, (), True
    if len(parts) == 2 and parts[0] in ("exp", "run"):
        if not ID.match(parts[1]):
            raise Refused(400, "malformed id")
        try:
            return (*(view_exp if parts[0] == "exp" else view_run)(lab, parts[1]), api)
        except pipeline.LedgerError as error:
            if error.reason in ("unknown_experiment", "unknown_run"):
                raise Refused(404, f"no {parts[0]} {parts[1]}")
            raise
    raise Refused(404, "not found")


class Handler(BaseHTTPRequestHandler):
    def version_string(self):
        return f"autolab-ui/{MODULE_VERSION}"

    def __getattr__(self, name):                 # every method but GET and HEAD: 405
        if name.startswith("do_"):
            return self.refuse_method
        raise AttributeError(name)

    def refuse_method(self):
        self.answer(405, "text/plain; charset=utf-8", b"405 method not allowed: this view is read-only\n",
                    {"Allow": "GET, HEAD"})

    def do_HEAD(self):
        self.do_GET(head=True)

    def do_GET(self, head=False):
        try:
            status, kind, data = 200, *self.render()
        except Refused as error:
            status, kind, data = error.status, "text/plain; charset=utf-8", f"{error.status} {error}\n".encode()
        except Exception as error:               # no traceback to the client; the reason class only
            self.log_error("ui error %s: %s", type(error).__name__, error)
            status, kind, data = 500, "text/plain; charset=utf-8", f"500 {type(error).__name__}\n".encode()
        self.answer(status, kind, data, head=head)

    def render(self):
        if self.server.loopback and not LOOPBACK_HOST.match((self.headers.get("Host") or "").strip().lower()):
            raise Refused(400, "Host must be a loopback name")
        url = urlsplit(self.path)
        if len(self.path) > 512 or not url.path.startswith("/") or "//" in url.path:
            raise Refused(400, "malformed path")
        refresh = parse_qs(url.query).get("refresh", [self.server.refresh])[0]
        refresh = int(refresh) if str(refresh).isascii() and str(refresh).isdigit() else 0
        path = url.path if url.path == "/" else url.path.rstrip("/")
        title, doc, body, crumbs, api = route(self.server.lab, path)
        if api or body is None:
            return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode()
        api_path = "/api/experiments" if path == "/" else "/api" + path
        return "text/html; charset=utf-8", page(title, body, min(refresh, 3600), crumbs, path, api_path).encode()

    def answer(self, status, kind, data, extra=None, head=False):
        self.send_response(status)
        for key, value in {**HEADERS, "Content-Type": kind, "Content-Length": str(len(data)), **(extra or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if not head and self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)


def server(lab, host="127.0.0.1", port=0, refresh=0, verbose=False):
    """A ThreadingHTTPServer over a read-only Lab (not started); .server_address gives the bound port."""
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.lab, httpd.refresh, httpd.verbose, httpd.loopback, httpd.daemon_threads = (
        lab, refresh, verbose, host in LOOPBACK, True)
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab ui", description="read-only web view of an AutoLab home")
    parser.add_argument("--home", default=str(pipeline.DEFAULT_HOME))
    parser.add_argument("--pool")
    parser.add_argument("--artifacts")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default loopback only)")
    parser.add_argument("--port", type=int, default=0, help="0: any free port (printed)")
    parser.add_argument("--refresh", type=int, default=0, help="HTML pages reload every S seconds (0: off)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    try:
        lab = pipeline.Lab(args.home, args.pool, args.artifacts, read_only=True)
        httpd = server(lab, args.host, args.port, args.refresh, not args.quiet)
    except Exception as error:
        print(json.dumps({"error": getattr(error, "reason", None) or type(error).__name__, "message": str(error)}),
              file=sys.stderr)
        return 1
    if not httpd.loopback:
        print(f"warning: serving {args.host} beyond the loopback (no authentication)", file=sys.stderr)
    host, port = httpd.server_address[:2]
    print(json.dumps({"ui": f"http://{'[' + host + ']' if ':' in host else host}:{port}/", "home": str(lab.home),
                      "read_only": True}), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
