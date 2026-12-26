"""autolab ui: read-only web view of one AutoLab home (stdlib only, I14; GET/HEAD, mode=ro, strict hashed CSP).

MODULE_VERSION 1.3 (1.1: KPI cards, badges, SVG chart/progress; 1.2: single design; 1.3: 3 tabs, filters, logs/artifacts)
"""

import argparse, base64, hashlib, html, json, re, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit
from . import pipeline

MODULE_VERSION = "1.3"
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
LOOPBACK, LOOPBACK_HOST = ("127.0.0.1", "localhost", "::1"), re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?$")
STYLE = (
    "*{box-sizing:border-box}body{margin:0;background:#f8f9fb;color:#1f2430;font:14px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;font-variant-numeric:tabular-nums}"
    "a{color:#1d4ed8;text-decoration:none}a:hover{text-decoration:underline}code,pre{font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}code{overflow-wrap:anywhere}"
    "header{background:#fff;border-bottom:1px solid #e2e6ee;padding:10px 20px;display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}.brand{font-weight:700;color:#1f2430;font-size:15px}"
    ".tabs{display:flex;gap:4px;align-items:center}.tabs a{padding:4px 10px;border-radius:7px;font-size:13px;font-weight:600;color:#5b6475}.tabs a:hover{background:#f2f4f8;text-decoration:none;color:#1f2430}.tabs a.on{background:#e6eefc;color:#1d4ed8}"
    ".crumbs{flex:1 1 180px;min-width:0;overflow-wrap:anywhere;color:#5b6475;font-size:13px}.tools{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12px;color:#5b6475}"
    ".tools a,.filters a{padding:2px 9px;border:1px solid #e2e6ee;border-radius:999px;background:#fff;color:#3f4654}.tools a.on,.filters a.on{background:#1d4ed8;border-color:#1d4ed8;color:#fff}"
    ".filters{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 12px;font-size:12px}main{max-width:1360px;margin:0 auto;padding:16px 20px 40px}h1{font-size:20px;margin:4px 0 14px;overflow-wrap:anywhere}h2{font-size:15px;margin:0 0 10px}h3{font-size:12px;margin:0 0 6px;color:#5b6475;text-transform:uppercase;letter-spacing:.04em}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin-bottom:14px}.card{background:#fff;border:1px solid #e2e6ee;border-radius:10px;padding:14px 16px;margin-bottom:14px;min-width:0}.grid .card{margin:0}.big{font-size:24px;font-weight:650;line-height:1.25;overflow-wrap:anywhere}.sub,.muted{color:#5b6475}.sub{font-size:12px}"
    ".row{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:4px 0}.hyp{margin:0 0 8px}.table-wrap{overflow-x:auto;max-width:100%}table{border-collapse:collapse;width:100%}th,td{padding:7px 6px;border-bottom:1px solid #edf0f5;text-align:left;vertical-align:top;white-space:nowrap}th{font-size:12px;color:#5b6475;font-weight:600;background:#fafbfc}"
    "td.wrap{white-space:normal;min-width:200px}td.num,th.num{text-align:right}.b{display:inline-block;padding:1px 7px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}.ok{background:#e3f4ea;color:#0f6b35}.bad{background:#fde8e6;color:#a3231b}.warn{background:#fdf1d8;color:#7a4b00}.info{background:#e6eefc;color:#1d4ed8}.na{background:#eef0f4;color:#3f4654}"
    ".chip{display:inline-block;padding:1px 8px;border-radius:6px;background:#f2f4f8;border:1px solid #e2e6ee;font-size:12px;margin:2px 4px 2px 0;overflow-wrap:anywhere}.alert{background:#fde8e6;border:1px solid #f6c4bf;color:#a3231b;border-radius:10px;padding:10px 14px;margin-bottom:14px;overflow-wrap:anywhere}"
    "details{background:#fff;border:1px solid #e2e6ee;border-radius:10px;padding:10px 14px;margin-bottom:10px}.card details{margin:8px 0 0;background:#fafbfc}summary{cursor:pointer;font-weight:600}pre{background:#f6f7f9;padding:10px;overflow:auto;max-height:420px;max-width:100%;white-space:pre-wrap;overflow-wrap:anywhere;border-radius:6px;margin:8px 0 0}"
    "svg.chart{width:100%;height:auto;display:block;max-width:760px}svg.prog{width:100%;height:10px;display:block;margin:8px 0 4px}.track{fill:#e7eaf0}.fill{fill:#2f6fde}.fill.done{fill:#1f9d55}.bar{fill:#9db8ee}.bar.top{fill:#2f6fde}.dot{fill:#1f2430}.grid-line{stroke:#e2e6ee;stroke-width:1}.zero{stroke:#8a93a3;stroke-width:1}"
    ".lbl{fill:#1f2430;font-size:13px}.val{fill:#1f2430;font-size:13px;font-weight:600}.tick{fill:#5b6475;font-size:11px}footer{color:#5b6475;font-size:12px;margin-top:18px;overflow-wrap:anywhere}.big .b{font-size:17px;padding:2px 12px}table.kv{width:auto;min-width:60%}@media (max-width:600px){header{padding:8px 12px}main{padding:12px}.big{font-size:20px}.lbl,.val{font-size:19px}.tick{font-size:16px}}")
CSP = "default-src 'none'; style-src 'sha256-" + base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode() + "'; img-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Cache-Control": "no-store"}
AXES, REFRESH_CHOICES, DASH = ("launch", "collection", "task", "official", "intervention"), (0, 2, 5, 10), '<span class="muted">-</span>'
FILTER_ALLOWED = {"state": ("running", "done", "stopped"), "verdict": ("supported", "measured", "not_supported", "inconclusive"), "kind": ("runtime", "executor", "benchmark")}
TONE = {
    "ok": {"supported", "verified", "ended", "done", "success", "started", "collected", "final", "applied", "live", "ready", "allowed"},
    "bad": {"not_supported", "refused", "unverified", "failed", "failure", "error", "cancelled", "stopped", "timed_out", "missing", "lost", "crashed", "residual", "excluded"},
    "info": {"smoke", "real", "owner", "measured", "ledger", "runtime", "executor", "benchmark"},
    "warn": {"running", "inconclusive", "pending", "planned", "not final", "test_double", "partial", "skipped", "not_judged", "timeout", "live_unavailable", "uncertain"},
}

class Refused(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)

def e(val): return html.escape("" if val is None else str(val), quote=True)
def link(kind, val, label=None): return f'<a href="/{kind}/{e(val)}">{label or e(val)}</a>' if val else ""
def chips(items): return "".join(f'<span class="chip">{e(k)} <b>{v}</b></span>' for k, v in items)
def card(title, inner): return '<section class="card">' + (f"<h2>{e(title)}</h2>" if title else "") + inner + "</section>"
def kpi(title, big, sub=""): return f'<section class="card"><h3>{e(title)}</h3><div class="big">{big}</div><div class="sub">{sub}</div></section>'
def folded(title, val): return f"<details><summary>{e(title)}</summary><pre>{e(json.dumps(val, indent=1, sort_keys=True, default=str))}</pre></details>"
def filters(items): return '<div class="filters">' + "".join(f'<a class="{"on" if on else ""}" href="{href}">{e(lbl)}</a>' for lbl, href, on in items) + "</div>"
def footer_home(lab, *apis): return f'<footer>home <code>{e(lab.home)}</code> - JSON: ' + " ".join(f'<a href="{a}">{a}</a>' for a in apis) + "</footer>"
def pairs(items): return table(items, [("field", lambda r: e(r[0])), ("value", lambda r: r[1], "wrap")], kind="kv")
def when(epoch): return e(time.strftime("%Y-%m-%d %H:%M", time.gmtime(epoch))) if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and 0 <= epoch < 2**33 else DASH
def num(val, digits=4, sign=False): return (DASH if val is None else e(val)) if isinstance(val, bool) or not isinstance(val, (int, float)) else e(f"{val:+.{digits}f}" if sign else f"{val:.{digits}f}")
def short(val, n=12, tail=False):
    t = "" if val is None else str(val)
    return f"<code>{e(t)}</code>" if len(t) <= n else f'<code title="{e(t)}">{e(("…" + t[-n:]) if tail else (t[:n] + "…"))}</code>'

def badge(val, title=None, key=None):
    if val is None or val == "": return '<span class="b na">-</span>'
    text = str(val if key is None else key).lower()
    tone = "bad" if text.startswith("tampered") else next((t for t, w in TONE.items() if text in w), "na")
    return f'<span class="b {tone}"' + (f' title="{e(title)}"' if title else "") + f">{e(val)}</span>"

def size_fmt(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or n < 0: return DASH
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB": return e(f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}")
        n /= 1024
    return DASH

def duration(run):
    start, end = run.get("started_at"), run.get("ended_at")
    end = end if isinstance(end, (int, float)) else (time.time() if run.get("state") == "running" else None)
    return e(f"{max(0.0, end - start):,.1f} s") if isinstance(start, (int, float)) and end is not None else DASH

def primary(metrics, named=True):
    first = metrics.get("primary") if isinstance(metrics, dict) else None
    if not isinstance(first, dict): return DASH
    n, v = e(first.get("name")), num(first.get("value"))
    return f"{n} <b>{v}</b>" if named else f'<b title="{n}">{v}</b>'

def table(rows, columns, empty="none", kind=""):
    cols = [c if len(c) == 3 else (*c, "") for c in columns]
    head = "".join(f'<th class="{k}">{e(h)}</th>' if k else f"<th>{e(h)}</th>" for h, _, k in cols)
    body = "".join("<tr>" + "".join(f'<td class="{k}">{f(r)}</td>' if k else f"<td>{f(r)}</td>" for _, f, k in cols) + "</tr>" for r in rows)
    return f'<div class="table-wrap"><table{f" class={kind}" if kind else ""}><thead><tr>{head}</tr></thead><tbody>{body or f"<tr><td class=muted colspan={len(cols)}>{e(empty)}</td></tr>"}</tbody></table></div>'

def progress(done, total):
    w = round(100 * min(done, total) / total, 2) if total else 0
    return (f'<svg class="prog" viewBox="0 0 100 4" preserveAspectRatio="none" role="img" aria-label="{e(done)} of {e(total)}">'
            f'<rect class="track" x="0" y="0" width="100" height="4" rx="2"/><rect class="fill{" done" if total and done >= total else ""}" x="0" y="0" width="{w}" height="4" rx="2"/></svg>')

def arm_chart(arms, label):
    rows = [(n, a.get("mean"), [v for v in (a.get("values") or {}).values() if isinstance(v, (int, float))]) for n, a in arms.items()]
    vals = [v for _, m, vs in rows for v in ([m] if isinstance(m, (int, float)) else []) + vs]
    if not vals: return '<p class="muted">no judged values yet</p>'
    lo, hi = min(0.0, min(vals)), max(vals)
    hi = 1.0 if lo >= 0 and hi <= 1 else (hi * 1.05 if hi > 0 else 0.0)
    hi = hi if hi > lo else lo + 1.0
    x0, h = 120, 28 + 40 * len(rows)
    x = lambda v: round(x0 + 330 * (v - lo) / (hi - lo), 2)
    parts = [f'<svg class="chart" viewBox="0 0 600 {h}" role="img" aria-label="{e(label)}">'] + [
        f'<line class="grid-line" x1="{x(t)}" y1="6" x2="{x(t)}" y2="{h - 18}"/><text class="tick" x="{x(t)}" y="{h - 4}" text-anchor="middle">{num(t, 2)}</text>'
        for t in (lo, (lo + hi) / 2, hi)]
    best, base = max((m for _, m, _ in rows if isinstance(m, (int, float))), default=None), x(max(lo, 0.0))
    for i, (name, mean, seeds) in enumerate(rows):
        top = 10 + i * 40
        parts.append(f'<text class="lbl" x="{x0 - 10}" y="{top + 17}" text-anchor="end">{e(name)}</text>')
        if isinstance(mean, (int, float)):
            l, r = sorted((base, x(mean)))
            parts.append(f'<rect class="bar{" top" if mean == best else ""}" x="{l}" y="{top + 4}" width="{max(round(r - l, 2), 1)}" height="18" rx="3"><title>{e(name)} mean {num(mean)}</title></rect><text class="val" x="596" y="{top + 18}" text-anchor="end">{num(mean)}</text>')
        parts += [f'<circle class="dot" cx="{x(s)}" cy="{top + 13}" r="3.5"><title>seed value {num(s)}</title></circle>' for s in seeds]
    return "".join(parts) + f'<line class="zero" x1="{base}" y1="6" x2="{base}" y2="{h - 18}"/></svg>'

def page(title, body, refresh=0, crumbs=(), path="/", api=None, tab="experiments"):
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    tabs = "".join(f'<a class="{"on" if k == tab else ""}" href="{href}">{lbl}</a>' for k, href, lbl in (("experiments", "/", "Experiments"), ("pool", "/pool", "Pool"), ("specs", "/specs", "Specs")))
    trail = " / ".join(['<a href="/">Experiments</a>'] + [link(k, v, e(lbl)) if k else e(lbl) for k, v, lbl in crumbs]) if crumbs else ""
    sep = "&amp;" if "?" in path else "?"
    choices = "".join(f'<a class="{"on" if s == refresh else "off"}" href="{e(path)}{sep}refresh={s}">{"Off" if not s else str(s) + "s"}</a>' for s in REFRESH_CHOICES)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{meta}<title>{e(title)} - AutoLab</title><style>{STYLE}</style></head>'
            f'<body><header><a class="brand" href="/">AutoLab</a><nav class="tabs" aria-label="Primary">{tabs}</nav><nav class="crumbs">{trail}</nav>'
            f'<div class="tools"><span class="b info">read-only (ui {MODULE_VERSION})</span><span>refresh</span>{choices}' + (f'<a href="{e(api)}">JSON</a>' if api else "") + f'</div></header><main><h1>{e(title)}</h1>{body}</main></body></html>')

def spec_summary(row):
    s = row.get("summary") if isinstance(row.get("summary"), dict) else {k: v for k, v in row.items() if k not in ("pin", "kind", "digest", "registered_at")}
    chip = lambda xs: "".join(f'<span class="chip">{e(x)}</span>' for x in xs)
    if row.get("kind") == "benchmark":
        m = s.get("metrics") if isinstance(s.get("metrics"), dict) else {}
        p = m.get("primary") if isinstance(m.get("primary"), dict) else {}
        return (f'evaluators {chip(s.get("evaluators") or [])} metric <b>{e(p.get("name"))}</b>' + (" (higher is better)" if p.get("higher_is_better") else "")
                + (f' + {e(", ".join(map(str, m.get("secondary"))))}' if m.get("secondary") else "") + f' tier {badge(s.get("evidence_tier"))}')
    if row.get("kind") == "executor" and isinstance(s.get("params"), dict):
        req = s.get("requires") if isinstance(s.get("requires"), dict) else {}
        reqs = ([f"{k}={v}" for k, v in sorted(req["compute"].items())] if isinstance(req.get("compute"), dict) else []) + [
            str(p) for p in (req.get("runtime_provides") if isinstance(req.get("runtime_provides"), list) else [])] + [
            f"{k}={v}" for k, v in sorted(req.items()) if k not in ("compute", "runtime_provides")]
        params = [f"{k}={v.get('default') if isinstance(v, dict) else v}" for k, v in sorted(s["params"].items())]
        return f"params {chip(params) or DASH} requires {chip(reqs) or DASH}"
    if row.get("kind") == "runtime" and isinstance(s.get("variants"), list):
        return f'variants <code>{e(", ".join("/".join(map(str, v.values())) if isinstance(v, dict) else str(v) for v in s["variants"]))}</code> provides {chip(s.get("provides") or [])}'
    return chip(f"{k}={json.dumps(v, sort_keys=True, default=str)}" for k, v in sorted(s.items(), key=lambda kv: str(kv[0])))

def _result_cell(row):
    comp = row.get("compare") or row.get("design") or ""
    tip = " ".join(x for x in (row.get("metric"), f"({comp})" if comp else "") if x)
    for key, sign in (("delta_mean", True), ("single_mean", False)):
        val = row.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool): return f'<b title="{e(tip)}">{num(val, sign=sign)}</b>'
    return DASH

def _spec_pair(row):
    bm, ex = row.get("benchmark"), row.get("executor")
    return DASH if not bm and not ex else (f"<code>{e(bm)}</code>" if bm else "") + (f' <span class="muted">· {e(ex)}</span>' if ex else (' <span class="muted">· base</span>' if bm else ""))

def view_home(lab, query=None):
    query = query or {}
    f_state = next((v for v in query.get("state", ()) if v in FILTER_ALLOWED["state"]), None)
    f_verdict = next((v for v in query.get("verdict", ()) if v in FILTER_ALLOWED["verdict"]), None)
    all_exps, specs = pipeline.experiments(lab), pipeline.specs(lab)
    exps = [r for r in all_exps if (not f_state or r.get("state") == f_state) and (not f_verdict or r.get("verdict") == f_verdict)]
    doc = {"home": str(lab.home), "experiments": exps, "specs": specs, "module_versions": {**pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}}
    states = [str(r.get("state")) for r in all_exps]
    sup, meas, nsup = (sum(r.get("verdict") == v for r in all_exps) for v in ("supported", "measured", "not_supported"))
    fbar = filters([("All", "/", not f_state and not f_verdict), ("Running", "/?state=running", f_state == "running" and not f_verdict),
                    *((v.replace("_", " ").capitalize(), f"/?verdict={v}", f_verdict == v) for v in FILTER_ALLOWED["verdict"])])
    cols = [("experiment", lambda r: link("exp", r["exp_id"])), ("benchmark / executor", _spec_pair), ("result", _result_cell, "num"),
            ("verdict", lambda r: badge(r.get("verdict"))), ("state", lambda r: badge(r.get("state"))), ("tier", lambda r: badge(r.get("tier"))),
            ("runs", lambda r: e(r.get("runs")), "num"), ("created (UTC)", lambda r: when(r.get("created_at")))]
    body = ('<div class="grid">' + kpi("Experiments", e(len(all_exps)), f'{e(states.count("done"))} done · {e(len(specs))} registered specs')
            + kpi("Running", e(states.count("running")), f'{e(sum(s not in ("done", "running") for s in states))} stopped / other')
            + kpi("Supported / Measured", e(sup + meas), f'{e(sup)} supported · {e(meas)} measured · {e(nsup)} not supported') + "</div>" + fbar
            + card(f"Experiments ({len(exps)})", table(exps, cols, "no matching experiments")) + footer_home(lab, "/api/experiments", "/api/pool", "/api/specs"))
    return "Experiments", doc, body, (), "experiments"

def view_pool(lab):
    if not lab.pool:
        doc = {"pool": None, "message": "no pool configured: create ~/.local/share/autolab/pool.yaml or pass --pool FILE"}
        return "Compute Pool", doc, card("Compute Pool", '<p>No compute pool is configured for this home yet.</p><p class="muted">Create <code>~/.local/share/autolab/pool.yaml</code> or ask Claude Code <em>"Set up AutoLab on this machine"</em> — AutoLab hot-loads it with no restart.</p>'), (), "pool"
    ps = pipeline.pool_status(lab)
    nodes = ps.get("nodes") or []
    devs = [d for n in nodes for d in (n.get("devices") or [])]
    body = ('<div class="grid">' + kpi("Pool", e(ps.get("pool")), f'approval {badge((ps.get("approval") or {}).get("default") or "-")}')
            + kpi("Nodes", e(len(nodes)), f'{e(sum(not n.get("error") for n in nodes))} reachable')
            + kpi("Devices", e(len(devs)), f'{e(sum(d.get("accelerator") == "nvidia" for d in devs))} GPU · {e(sum(d.get("accelerator") == "cpu" for d in devs))} CPU') + "</div>")
    for n in nodes:
        host, rq, allow = n.get("host") or {}, n.get("require_quiet") or {}, n.get("allow_gpus")
        mem = f'{host["memory_mib"] / 1024:.1f} GiB' if isinstance(host.get("memory_mib"), (int, float)) else "-"
        qtxt = ", ".join(f"{k}={v}" for k, v in sorted(rq.items())) if isinstance(rq, dict) and rq else "none"
        meta = [("transport", e(n.get("transport"))), ("arch", e(host.get("machine") or "-")), ("memory", e(mem)), ("quiet policy", e(qtxt)),
                ("venvs", e(len(n.get("venvs") or []))), ("caches", e(len(n.get("caches") or []))),
                *([("mode", badge("test_double"))] if n.get("test_double") else []),
                *([("active units", e(", ".join(map(str, n["active_units"])) or "none"))] if n.get("active_units") is not None else [])]
        dev_st = lambda d: badge("ready" if d.get("accelerator") == "cpu" or not allow else ("allowed" if d.get("uuid") in allow else "excluded"))
        inner = (f'<div class="alert"><b>unreachable</b> {e(n["error"])}</div>' if n.get("error") else "") + '<div class="row">' + chips(meta) + "</div>" + table(n.get("devices") or [], [
            ("device", lambda d: short(d.get("uuid"), 22)), ("accelerator", lambda d: badge(d.get("accelerator"))), ("model", lambda d: e(d.get("name") or "-")),
            ("memory", lambda d: e(f'{int(d["memory_mib"]) / 1024:.1f} GiB') if str(d.get("memory_mib") or "").isdigit() else DASH, "num"),
            ("status", dev_st), ("driver", lambda d: e(d.get("driver") or "-"))], "no devices reported") + (
            '<p class="sub">caches ' + chips((c.get("name"), short(c.get("digest"), 19)) for c in n["caches"]) + "</p>" if n.get("caches") else "")
        body += card(f'Node: {n.get("node")}', inner)
    return "Compute Pool", ps, body + folded("Pool status (JSON)", ps) + footer_home(lab, "/api/pool"), (), "pool"

def view_specs(lab, query=None):
    f_kind = next((v for v in (query or {}).get("kind", ()) if v in FILTER_ALLOWED["kind"]), None)
    shown, versions = [s for s in pipeline.specs(lab) if not f_kind or s.get("kind") == f_kind], {**pipeline.MODULE_VERSIONS, "ui": MODULE_VERSION}
    fbar = filters([("All", "/specs", f_kind is None), *((k, f"/specs?kind={k}", f_kind == k) for k in FILTER_ALLOWED["kind"])])
    cols = [("pin", lambda r: f"<code>{e(r.get('pin'))}</code>"), ("kind", lambda r: badge(r.get("kind"))),
            ("summary", spec_summary, "wrap"), ("digest", lambda r: short(r.get("digest"))), ("registered (UTC)", lambda r: when(r.get("registered_at")))]
    body = (fbar + card(f"Registered specs ({len(shown)})", table(shown, cols, "no specs registered"))
            + f'<details><summary>Module versions ({len(versions)})</summary><div class="row">' + chips((k, e(v)) for k, v in sorted(versions.items())) + "</div></details>"
            + footer_home(lab, "/api/specs"))
    return "Registered Specs", shown, body, (), "specs"

def slot_progress(status, rows, evaluators):
    ended = [{r.get("evaluator") for r in s["runs"] if r.get("stage") == "eval" and r.get("state") == "ended"} for s in status["slots"]]
    return sum(bool(x) and set(evaluators) <= x for x in ended), len(ended), sum(r.get("state") == "ended" for r in rows), sum(r.get("state") == "running" for r in rows)

def axes_summary(row):
    ok = {"launch": ("started",), "collection": ("collected",), "task": ("success", "unknown"),
          "official": ("success",) if row.get("stage") == "eval" else ("success", "not_judged"), "intervention": ("not_triggered",)}
    tip = " · ".join(f"{a}={row.get(a)}" for a in AXES)
    issues = [(a, row.get(a)) for a in AXES if row.get(a) not in ok[a]]
    return f'<span class="b ok" title="{e(tip)}">5/5 ok</span>' if not issues else " ".join(badge(f"{a}: {v}", tip, v) for a, v in issues)

def _design_chips(design):
    if not isinstance(design, dict): return ""
    items = [("design", e(design.get("kind")))] + ([(k, e(v)) for k, v in sorted(design["params"].items())] if isinstance(design.get("params"), dict) else [])
    for arm, cfg in sorted((design.get("arms") or {}).items()) if isinstance(design.get("arms"), dict) else ():
        if isinstance(cfg, dict):
            parts = ([str(cfg["executor"])] if cfg.get("executor") else []) + [f"{k}={v}" for k, v in sorted((cfg.get("params") or {}).items()) if isinstance(cfg.get("params"), dict)]
            if parts: items.append((arm, e(", ".join(parts))))
    return chips(items)

def view_exp(lab, exp_id):
    status, compared, traced = pipeline.status(lab, exp_id), pipeline.compare(lab, exp_id, record=False), pipeline.trace(lab, exp_id)
    by_id, doc = {r["run_id"]: r for r in traced["runs"]}, {"status": status, "compare": compared, "trace": traced}
    rows = [{**by_id.get(r["run_id"], {}), **r, "slot": s["slot"]} for s in status["slots"] for r in s["runs"]]
    pins = traced.get("specs") or {}
    bench = next((s for s in pipeline.specs(lab, "benchmark") if s.get("pin") == pins.get("benchmark")), {})
    done, slots, ended, running = slot_progress(status, rows, [str(v) for v in (bench.get("summary") or {}).get("evaluators") or []])
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    problems = ([f"recorded conclusion: {status['conclusion']}"] if str(status.get("conclusion")).startswith("tampered") else []) + [str(p) for p in compared.get("problems") or []]
    sa = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    fin = f'{badge(compared.get("criteria_on_values"))} {badge("final" if compared.get("final") else "not final")}'
    mkpi = (kpi(f'Compare {crit.get("compare")}', num(delta.get("mean"), sign=True), f'95% [{num(iv.get("low"))}, {num(iv.get("high"))}] n={e(delta.get("n"))}, {e(crit.get("metric"))} on {e(crit.get("evaluator"))}<br>supported if {e(crit.get("supported_if"))}: {fin}')
            if crit.get("compare") else kpi(f'Measure {crit.get("metric") or ""}', num(sa.get("mean")), f'n={e(len(sa.get("values") or {}))}, {e(crit.get("metric"))} on {e(crit.get("evaluator"))}<br>' + (f'supported if {e(crit.get("supported_if"))}: ' if crit.get("supported_if") else "single measurement ") + fin))
    body = "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in problems) + '<div class="grid">' + (
        kpi("Verdict", badge(compared.get("verdict")), f'state {badge(status["state"])} tier {badge(compared.get("tier"))} recorded {badge(status.get("conclusion") or "none")}')
        + mkpi + kpi("Progress", f'{e(done)}<span class="sub"> / {e(slots)} slots done</span>', progress(done, slots) + f'{e(ended)} runs ended' + (f', {e(running)} running' if running else ""))
        + kpi("Specs", chips((k, e(v)) for k, v in pins.items() if v), f'granted_by {badge(traced.get("granted_by"))} plan {short(status["plan_digest"])}') + "</div>")
    hyp, dchips = traced.get("hypothesis"), _design_chips(traced.get("design"))
    if hyp or dchips:
        body += card("Hypothesis and parameters", (f'<p class="hyp">{e(hyp)}</p>' if hyp else "") + (f'<div class="row">{dchips}</div>' if dchips else ""))
    body += card(f'Arms: {crit.get("metric") or "metric"} on {crit.get("evaluator") or "-"} (bar: mean, dot: seed)',
                 arm_chart(arms, f'{crit.get("compare")} = {delta.get("mean")}' if crit.get("compare") else f'{crit.get("metric")} = {sa.get("mean")}')
                 + table([{"arm": n, **a} for n, a in arms.items()], [
                     ("arm", lambda r: f'<b>{e(r["arm"])}</b>'), ("mean", lambda r: num(r.get("mean")), "num"),
                     ("per seed", lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
                     ("not judged", lambda r: chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items())) or DASH),
                     ("tiers", lambda r: " ".join(badge(t) for t in r.get("tiers") or []))], "no arms judged")
                 + ('<p class="sub">delta per seed ' + chips((k, num(v, sign=True)) for k, v in sorted((delta.get("per_seed") or {}).items())) + f' changed: {e(", ".join(map(str, compared.get("changed") or [])) or "-")}</p>' if delta else ""))
    cols = [("slot", lambda r: e(r["slot"])), ("run", lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True))),
            ("stage / evaluator", lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else ""))),
            *([("phase", lambda r: e(r.get("phase") or "-"))] if any(r.get("phase") for r in rows) else []),
            *([("try", lambda r: e(r["attempt"]), "num")] if any(r.get("attempt") != 1 for r in rows) else []),
            ("state", lambda r: badge(r["state"], r.get("refusal"))), ("label", lambda r: badge(r.get("label"))), ("tier", lambda r: badge(r.get("tier"))),
            ("duration", duration, "num"), ("metric", lambda r: primary(r.get("metrics"), False), "num"), ("axes", axes_summary),
            ("node / device", lambda r: f'{e((r.get("binding") or {}).get("node"))} {short((r.get("binding") or {}).get("device"))}')]
    body += card(f"Slots and runs ({len(rows)})", table(rows, cols, "no runs yet")) + folded("Recorded conclusion (JSON)", traced["conclusion"] or {}) + folded(
        "Specs / module versions / reused (JSON)", {"specs": pins, "reused": traced["reused"], "module_versions": traced["module_versions"]}) + f'<footer>plan_digest <code>{e(status["plan_digest"])}</code></footer>'
    return f"Experiment {exp_id}", doc, body, (("", "", exp_id),), "experiments"

def _run_extras(lab, run_id):
    try:
        lg = pipeline.run_log(lab, run_id, tail_bytes=16384)
        log_html = (f'<div class="row">{badge(lg.get("source"))} <span class="sub">{size_fmt(lg.get("size"))}{" (truncated)" if lg.get("truncated") else ""} · <a href="/api/run/{e(run_id)}/log">JSON</a></span></div>'
                    + (f'<p class="sub">{e(lg["note"])}</p>' if lg.get("note") else "") + (f'<pre>{e(lg["log_tail"])}</pre>' if lg.get("log_tail") else '<p class="muted">no log output</p>'))
    except Exception as err: log_html = f'<p class="muted">log unavailable: {e(err)}</p>'
    try:
        files = (pipeline.artifact_read(lab, run_id) or {}).get("files") or []
        art_html = table(files, [("path", lambda f: f'<code>{e(f["path"])}</code>'), ("size", lambda f: size_fmt(f.get("size")), "num"),
                                 ("sha256", lambda f: short(f.get("sha256"), 16)), ("api", lambda f: f'<a href="/api/run/{e(run_id)}/artifact?path={e(quote(f["path"], safe=""))}">JSON</a>')], "no sealed outputs")
        for item in files[:4]:
            p = item["path"]
            try:
                art = pipeline.artifact_read(lab, run_id, path=p, max_bytes=8192)
                inner = '<p class="muted">Binary artifact (SHA-256 verified)</p>' if art["is_binary"] else f'<pre>{e(art["text"])}</pre>'
                art_html += f'<details><summary>Preview: {e(p)} ({size_fmt(art["size"])}{", truncated" if art["truncated"] else ""})</summary>{inner}</details>'
            except Exception as err: art_html += f'<div class="alert"><b>{e(getattr(err, "reason", "error"))}</b> {e(p)}: {e(err)}</div>'
        art_card = card(f"Sealed Artifacts ({len(files)})", art_html)
    except Exception as err: art_card = card("Sealed Artifacts", f'<p class="muted">artifacts unavailable: {e(err)}</p>')
    return card("Logs", log_html) + art_card

def view_run(lab, run_id):
    traced = pipeline.trace(lab, run_id)
    if "run" not in traced: raise Refused(404, f"no run {run_id}")
    run = traced["run"]
    keys = ("run_id", "exp_id", "slot", "stage", "evaluator", "phase", "attempt", "state", "refusal", "mode", "tier", "binding", "environment",
            "job_digest", "evidence_digest", "stage_key", "composition_digest", "input_run", "exit_code", "timed_out", "metrics", "label", "started_at", "ended_at", *AXES, "audit", "events")
    doc, b, env = {k: run.get(k) for k in keys}, run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first, audit_val = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}, {True: "verified", False: "failed"}.get(run.get("audit"), run.get("audit"))
    body = (f'<div class="alert"><b>refusal</b> {e(run.get("refusal"))}</div>' if run.get("refusal") else "") + '<div class="grid">' + (
        kpi("State", badge(run.get("state")), f'label {badge(run.get("label"))} audit {badge(audit_val)} tier {badge(run.get("tier"))} mode {badge(run.get("mode"))}')
        + kpi("Run", f'{e(run.get("stage"))}<span class="sub"> {e(run.get("evaluator") or "")}</span>', f'experiment {link("exp", run.get("exp_id"))}<br>slot {e(run.get("slot"))} try {e(run.get("attempt"))}' + (f' phase {e(run.get("phase"))}' if run.get("phase") else ""))
        + kpi("Duration", duration(run), f'started {when(run.get("started_at"))} UTC<br>exit {e(run.get("exit_code"))} {badge("timed_out" if run.get("timed_out") else "in time")}')
        + kpi("Primary metric", num(first.get("value")), f'{e(first.get("name") or "no metrics")} n={e(metrics.get("n"))}')
        + "</div>" + card("Five axes", '<div class="row">' + chips((a, badge(run.get(a))) for a in AXES) + "</div>") + _run_extras(lab, run_id))
    iv = metrics.get("interval") if isinstance(metrics.get("interval"), dict) else {}
    if metrics:
        body += card("Metrics", pairs([("primary", primary(metrics)), (f'interval ({iv.get("kind", "-")})', f'[{num(iv.get("low"))}, {num(iv.get("high"))}]'),
                                       ("n", e(metrics.get("n"))), ("not judged", e(metrics.get("not_judged"))), *((f"secondary: {k}", num(v)) for k, v in sorted((metrics.get("secondary") or {}).items()))]))
    host, venv = env.get("host") or {}, env.get("venv") or {}
    body += '<div class="grid">' + card("Binding and evidence", pairs([
        ("node", e(b.get("node"))), ("device", f'<code>{e(b.get("device"))}</code>'), ("accelerator", e(b.get("accelerator"))), ("runtime", e(b.get("runtime"))),
        ("image", short(b.get("image"), 40) if b.get("image") else "-"), ("venv lock", short(b.get("venv")) if b.get("venv") else "-"),
        ("python", e(b.get("python_version"))), ("mode", badge(b.get("mode"))), ("evidence_digest", short(run.get("evidence_digest"), 16)),
        ("job_digest", short(run.get("job_digest"))), ("stage_key", short(run.get("stage_key"))), ("composition", short(run.get("composition_digest"))),
        ("input run", link("run", run.get("input_run"), short(run.get("input_run"), 12, tail=True)) if run.get("input_run") else "-")])) + card("Environment", pairs([
        ("host", e(f'{host.get("machine", "-")}, python {host.get("python", "-")}, {host.get("memory_mib", "-")} MiB')), ("cuda / driver", e(f'{env.get("cuda", "-")} / {env.get("driver", "-")}')),
        ("image id", short(env.get("image_id"), 24) if env.get("image_id") else "-"), ("venv freeze", short(venv.get("freeze_digest")) if isinstance(venv, dict) and venv else "-"),
        ("caches", "".join(f'<span class="chip">{e(k)} {short(v, 19)}</span>' for k, v in sorted((env.get("caches") or {}).items())) or "-")])) + "</div>"
    body += folded("Binding and environment (JSON)", {"binding": b, "environment": env}) + folded(
        f'Metrics and {len(run.get("events") or [])} events (JSON)', {"metrics": run.get("metrics"), "events": run.get("events")}) + f'<footer>run_id <code>{e(run_id)}</code></footer>'
    return f"Run: {run.get('stage')} {run.get('evaluator') or ''} {run.get('slot')}", doc, body, (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:])), "experiments"

def _int_param(query, name, default, lo, hi):
    raw = (query.get(name) or [None])[0]
    if raw is None: return default
    if not str(raw).isascii() or not str(raw).isdigit() or not lo <= int(raw) <= hi: raise Refused(400, f"bad {name}")
    return int(raw)

def _check_id(ident):
    if not ID.match(ident): raise Refused(400, "malformed id")
    return ident

def route(lab, path, query=None):
    query, api = query or {}, path.startswith("/api/")
    parts = [unquote(p) for p in (path[4:] if api else path).split("/")[1:]]
    if parts in ([""], ["experiments"]) and (api or parts == [""]): return (*view_home(lab, query), api)
    if parts == ["pool"]: return (*view_pool(lab), api)
    if parts == ["specs"]: return (*view_specs(lab, query), api)
    try:
        if len(parts) == 2 and parts[0] in ("exp", "run"):
            return (*(view_exp if parts[0] == "exp" else view_run)(lab, _check_id(parts[1])), api)
        if api and len(parts) == 3 and parts[0] == "run" and parts[2] in ("log", "artifact"):
            rid = _check_id(parts[1])
            doc = (pipeline.run_log(lab, rid, tail_bytes=_int_param(query, "tail", 16384, 1, 65536)) if parts[2] == "log"
                   else pipeline.artifact_read(lab, rid, path=(query.get("path") or [None])[0], max_bytes=_int_param(query, "max_bytes", 32768, 1, 262144)))
            return parts[2], doc, None, (), "experiments", True
    except pipeline.LedgerError as err:
        if err.reason in ("unknown_experiment", "unknown_run"): raise Refused(404, f"no {parts[0]} {parts[1]}")
        raise
    except pipeline.PipelineError as err:
        raise Refused({"artifact_not_found": 404, "artifact_tampered": 409}.get(err.reason, 400), str(err))
    raise Refused(404, "not found")

class Handler(BaseHTTPRequestHandler):
    def version_string(self): return f"autolab-ui/{MODULE_VERSION}"
    def do_HEAD(self): self.do_GET(head=True)
    def __getattr__(self, name):
        if name.startswith("do_"): return self.refuse_method
        raise AttributeError(name)
    def refuse_method(self): self.answer(405, "text/plain; charset=utf-8", b"405 method not allowed: this view is read-only\n", {"Allow": "GET, HEAD"})
    def do_GET(self, head=False):
        try: status, kind, data = 200, *self.render()
        except Refused as err: status, kind, data = err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode()
        except Exception as err:
            self.log_error("ui error %s: %s", type(err).__name__, err)
            status, kind, data = 500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode()
        self.answer(status, kind, data, head=head)
    def render(self):
        if self.server.loopback and not LOOPBACK_HOST.match((self.headers.get("Host") or "").strip().lower()): raise Refused(400, "Host must be a loopback name")
        url = urlsplit(self.path)
        if len(self.path) > 512 or not url.path.startswith("/") or "//" in url.path: raise Refused(400, "malformed path")
        query = parse_qs(url.query)
        raw_r = query.get("refresh", [self.server.refresh])[0]
        refresh = int(raw_r) if str(raw_r).isascii() and str(raw_r).isdigit() else 0
        path = url.path if url.path == "/" else url.path.rstrip("/")
        title, doc, body, crumbs, tab, api = route(self.server.lab, path, query)
        if api or body is None: return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode()
        keep = "&".join(f"{k}={v}" for k, allowed in FILTER_ALLOWED.items() for v in (query.get(k) or ())[:1] if v in allowed)
        return "text/html; charset=utf-8", page(title, body, min(refresh, 3600), crumbs, f"{path}?{keep}" if keep else path, "/api/experiments" if path == "/" else "/api" + path, tab).encode()
    def answer(self, status, kind, data, extra=None, head=False):
        self.send_response(status)
        for k, v in {**HEADERS, "Content-Type": kind, "Content-Length": str(len(data)), **(extra or {})}.items(): self.send_header(k, v)
        self.end_headers()
        if not head and self.command != "HEAD": self.wfile.write(data)
    def log_message(self, fmt, *args):
        if self.server.verbose: super().log_message(fmt, *args)

def server(lab, host="127.0.0.1", port=0, refresh=0, verbose=False):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.lab, httpd.refresh, httpd.verbose, httpd.loopback, httpd.daemon_threads = lab, refresh, verbose, host in LOOPBACK, True
    return httpd

def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab ui", description="read-only web view of an AutoLab home")
    for flag, kw in (("--home", {"default": str(pipeline.DEFAULT_HOME)}), ("--pool", {}), ("--artifacts", {}), ("--host", {"default": "127.0.0.1"}),
                     ("--port", {"type": int, "default": 0}), ("--refresh", {"type": int, "default": 0}), ("--quiet", {"action": "store_true"})):
        parser.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        lab = pipeline.Lab(args.home, args.pool, args.artifacts, read_only=True)
        httpd = server(lab, args.host, args.port, args.refresh, not args.quiet)
    except Exception as err:
        print(json.dumps({"error": getattr(err, "reason", None) or type(err).__name__, "message": str(err)}), file=sys.stderr)
        return 1
    if not httpd.loopback: print(f"warning: serving {args.host} beyond the loopback (no authentication)", file=sys.stderr)
    host, port = httpd.server_address[:2]
    print(json.dumps({"ui": f"http://{'[' + host + ']' if ':' in host else host}:{port}/", "home": str(lab.home), "read_only": True}), flush=True)
    try: httpd.serve_forever()
    except KeyboardInterrupt: pass
    finally: httpd.server_close()
    return 0

if __name__ == "__main__": sys.exit(main())
