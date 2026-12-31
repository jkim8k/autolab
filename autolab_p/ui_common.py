"""Shared Studio UI primitives: strict CSP, bilingual EN/KO i18n, badges, tables, and page shell.

INPUT : (lang, key | raw value | page shell args)
OUTPUT: LocalizedText / HTML Fragment / Complete Zero-JS CSP Document
PURITY: 100% pure text/HTML transforms (zero pipeline, zero agent, zero HTTP, zero SQLite I/O)
MODULE_VERSION 2.0 (2.0: Studio v4.0 clean header, compact Zero-JS refresh popover, human_metric, manage pill)
"""

import html
import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

MODULE_VERSION = "2.1"
STUDIO_VERSION = "4.0"
MAX_POST_BYTES = 65536
PAGE_SIZE = 25
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
ART_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,180}$")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOOPBACK_HOST = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?$")
STYLE_BYTES = (Path(__file__).parent / "ui_assets" / "style.css").read_bytes()
I18N = json.loads((Path(__file__).parent / "ui_assets" / "i18n.json").read_text(encoding="utf-8"))
LANGS, LANG_MODES = ("en", "ko"), ("en", "ko", "auto")
CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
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
    "sort": ("newest", "best", "violations"),
    "tab": ("overview", "decisions", "agent"),
}
TONE = {
    "ok": set(
        "supported improved verified ended done success started collected final live ready "
        "allowed installed not_triggered adopt pre_registered container".split()
    ),
    "bad": set(
        "not_supported regressed constraint_violated refused unverified failed failure error "
        "cancelled stopped timed_out missing lost crashed residual excluded reject".split()
    ),
    "warn": {
        "not final",
        *"running interrupted inconclusive incomplete pending planned test_double partial skipped "
        "not_judged timeout live_unavailable uncertain applied real_robot hardware_in_loop "
        "hold post_hoc unverified_host experimental".split(),
    },
    "phys": set("physical environment mujoco isaac_sim armed observed benchmarks".split()),
    "info": set(
        "non_physical tied smoke real owner measured recorded ledger runtime executor "
        "benchmark sim default starters idle".split()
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


def human_metric(key, lang="en"):
    """Translate a metric identifier into a human-friendly localized label without raw snake_case."""
    raw = str(key or "").strip()
    if not raw:
        return "-"
    norm = raw.replace(".", "_")
    lmap = I18N.get(lang, I18N["en"])
    for cand in (f"sec_{raw}", f"sec_{norm}"):
        if cand in lmap:
            return lmap[cand]
    return raw.replace(".", " · ").replace("_", " ").title()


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
    raw = e(json.dumps(val, indent=1, sort_keys=True, default=str))
    return f"<details><summary>{e(title)}</summary><pre>{raw}</pre></details>"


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
        f'<tbody>{body or empty_row}</tbody></table></div>'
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


def csrf_input(token):
    return f'<input type="hidden" name="csrf_token" value="{e(token)}">' if token else ""


def check_post_origin(headers, *, loopback=True):
    """Fail-closed browser CSRF / cross-origin guard for Studio POST requests (403 on cross-site)."""
    sfs = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sfs and sfs not in ("same-origin", "none"):
        raise Refused(403, f"cross-site POST blocked (Sec-Fetch-Site: {sfs})")
    host_hdr = (headers.get("Host") or "").strip().lower()
    origin = (headers.get("Origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            raise Refused(403, "cross-origin POST blocked (Origin: null)")
        parsed = urlsplit(origin)
        netloc = (parsed.netloc or "").lower()
        if parsed.scheme not in ("http", "https") or not netloc:
            raise Refused(403, "malformed Origin header")
        if loopback and not LOOPBACK_HOST.match(netloc):
            raise Refused(403, f"cross-origin POST blocked (Origin: {netloc})")
        if host_hdr and netloc != host_hdr:
            raise Refused(403, f"cross-origin POST blocked ({netloc} != {host_hdr})")
        return
    referer = (headers.get("Referer") or "").strip()
    if referer and not sfs:
        parsed = urlsplit(referer)
        netloc = (parsed.netloc or "").lower()
        if loopback and not LOOPBACK_HOST.match(netloc):
            raise Refused(403, f"cross-origin POST blocked (Referer: {netloc})")
        if host_hdr and netloc and netloc != host_hdr:
            raise Refused(403, f"cross-origin POST blocked (Referer {netloc} != {host_hdr})")


def validate_decide_payload(payload):
    """Validate /api/problems/<id>/decide JSON payload field types (400 on malformed fields)."""
    for req_k in ("action", "exp_id", "reason"):
        if not isinstance(payload.get(req_k), str) or not payload[req_k].strip():
            raise Refused(400, f"field '{req_k}' must be a non-empty string")
    for opt_s in ("target_pin", "actor", "supersedes", "decision_id", "parent_msg_id", "expected_baseline"):
        val = payload.get(opt_s)
        if val is not None and not isinstance(val, str):
            raise Refused(400, f"field '{opt_s}' must be a string or null")
    for opt_l in ("conditions", "evidence_refs"):
        val = payload.get(opt_l)
        if val is not None and (not isinstance(val, list) or not all(isinstance(x, str) for x in val)):
            raise Refused(400, f"field '{opt_l}' must be a list of strings")
    if payload.get("manual_override") is not None and not isinstance(payload["manual_override"], bool):
        raise Refused(400, "field 'manual_override' must be a boolean")
    kw = {
        "action": payload["action"], "exp_id": payload["exp_id"], "reason": payload["reason"],
        "target_pin": (payload.get("target_pin") or None),
        "conditions": payload.get("conditions") or (),
        "supersedes": (payload.get("supersedes") or None),
        "actor": (payload.get("actor") or "owner"),
        "decision_id": (payload.get("decision_id") or None),
        "manual_override": bool(payload.get("manual_override", False)),
        "evidence_refs": payload.get("evidence_refs") or (),
        "parent_msg_id": (payload.get("parent_msg_id") or None),
    }
    if "expected_baseline" in payload:
        kw["expected_baseline"] = payload["expected_baseline"]
    return kw


def corrupt_warnings_html(warnings, lang="en"):
    if not warnings:
        return ""
    items = "; ".join(f"{Path(w['path']).name}: {w['error']}" for w in warnings[:4])
    extra = f" (+{len(warnings) - 4})" if len(warnings) > 4 else ""
    return f'<div class="alert"><b>{e(tr(lang, "corrupt_files_warn", n=len(warnings)))}</b> {e(items + extra)}</div>'


def render_message_trace_fold(trace_doc, lang="en"):
    if not isinstance(trace_doc, dict):
        return ""
    msgs = trace_doc.get("messages") or []
    if not msgs:
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)
    cols = [
        (t("col_msg_id"), lambda r: short(r.get("msg_id"), 14)),
        (t("col_parent_msg"), lambda r: short(r.get("parent_msg_id"), 14) if r.get("parent_msg_id") else DASH),
        (t("col_kind"), lambda r: badge(r.get("kind"), lang=lang)),
        (t("col_producer"), lambda r: f'<code>{e(r.get("producer") or "-")}</code>'),
        (t("col_subject"), lambda r: short(r.get("subject_id") or "-", 18, tail=True)),
        (t("col_created"), lambda r: when(r.get("ts"))),
    ]
    st_b = badge("verified" if trace_doc.get("ok") else "failed", lang=lang)
    errs = trace_doc.get("errors") or []
    err_h = f'<div class="alert">{e("; ".join(errs[:3]))}</div>' if errs else ""
    hdr = e(t("fold_msg_trace", n=len(msgs)))
    return f'<details><summary>{hdr} {st_b}</summary>{err_h}{table(msgs, cols, t("empty_runs"))}</details>'


def delta_bar(val, signed=True, direction="max"):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return DASH
    mag = min(1.0, abs(val))
    if signed and direction in ("max", "min"):
        good = (val <= 0) if direction == "min" else (val >= 0)
        cls = "fill done" if good else "fill bad"
    else:
        cls = "fill"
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


def live_gpu_cell(dev, live_map, lg_status, lang="en"):
    t = lambda k, **kw: tr(lang, k, **kw)
    if dev.get("accelerator") == "cpu":
        return f'<span class="muted">{e(t("gpu_static_only"))}</span>'
    g = (live_map or {}).get(dev.get("uuid") or "")
    if not g:
        lbl = t("gpu_query_failed") if lg_status == "query_failed" else t("gpu_static_only")
        return f'<span class="b {"bad" if lg_status == "query_failed" else "na"}">{e(lbl)}</span>'
    used, tot = g["mem_used_mib"], max(1, g["mem_total_mib"])
    pct = min(100.0, round(used / tot * 100.0, 1))
    bar_cls = "fill bad" if pct >= 85 else ("fill warn" if pct >= 40 else "fill done")
    svg = (
        '<svg class="vram" viewBox="0 0 100 8" aria-hidden="true">'
        '<rect class="track" x="0" y="0" width="100" height="8" rx="4"/>'
        f'<rect class="{bar_cls}" x="0" y="0" width="{max(4.0, pct)}" height="8" rx="4"/></svg>'
    )
    st = (
        f'<span class="b warn">{e(t("gpu_busy", n=g["procs"]))}</span>' if g["procs"] > 0
        else f'<span class="b ok">{e(t("gpu_idle"))}</span>'
    )
    return f'<span class="gpu-cell">{svg}<b>{used:,} / {tot:,} MiB</b> · {g["util_pct"]}% · {g["temp_c"]}°C {st}</span>'


def diff_details(code_diff, lang="en"):
    if not (code_diff or "").strip():
        return ""
    s_lbl = e(tr(lang, "auto_diff_summary"))
    return f'<details><summary>{s_lbl}</summary><pre class="diff-pre">{e(code_diff.strip())}</pre></details>'


def fmt_inline(text):
    escaped = e(text or "")
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", escaped)


def fmt_chat_text(text):
    return "".join(f"<p>{fmt_inline(raw) or '&nbsp;'}</p>" for raw in (text or "").splitlines()) or "<p></p>"


def select_html(name, options, current, label, lang="en"):
    lbl_map = I18N.get(lang, I18N["en"])
    opts = [f'<option value="">{e(label)}</option>'] + [
        f'<option value="{e(v)}"{" selected" if current == v else ""}>{e(lbl_map.get(f"b_{v}", v))}</option>'
        for v in options
    ]
    return f'<select name="{e(name)}" aria-label="{e(label)}">{"".join(opts)}</select>'


def ai_connect_card(lang="en", *, read_only=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    cmds = (
        "# Codex CLI / Gemini CLI:\n"
        "autolab-p ui --agent --agent-mode codex" + (" --lang ko\n" if lang == "ko" else "\n")
        + "autolab-p ui --agent --agent-mode gemini" + (" --lang ko\n" if lang == "ko" else "\n")
        + "# OpenAI-compatible HTTP endpoint:\n"
        "AUTOLAB_AGENT_API_URL=https://api.openai.com/v1 AUTOLAB_AGENT_API_KEY=<key> \\\n"
        "  AUTOLAB_LLM_MODEL=gpt-5-codex autolab-p ui --agent --agent-mode openai"
    )
    p1 = t("agent_single_connect_ro") if read_only else t("agent_single_connect_p1")
    return (
        f'<div class="connect-card"><h3>{e(t("agent_single_connect_title"))}</h3>'
        f'<p>{e(p1)}</p><pre>{e(cmds)}</pre>'
        f'<p class="muted">{e(t("ai_connect_mcp_note"))}</p></div>'
    )


def pager_html(base_path, params, page_num, total_pages, total_items, lang="en", prop=False):
    if total_pages <= 1:
        return ""
    t = lambda k, **kw: tr(lang, k, **kw)

    def _href(pg):
        items = [(k, v) for k, v in (params or {}).items() if v not in (None, "")]
        items.append(("page", str(pg)))
        if prop:
            items.append(("lang", lang))
        q = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in items)
        return f"{base_path}?{q}"

    links = []
    if page_num > 1:
        links.append(f'<a class="btn" href="{e(_href(page_num - 1))}">{e(t("page_prev"))}</a>')
    if page_num < total_pages:
        links.append(f'<a class="btn" href="{e(_href(page_num + 1))}">{e(t("page_next"))}</a>')
    info = e(t("page_info", page=page_num, total_pages=total_pages, total=total_items))
    return f'<div class="pager"><span>{info}</span><div class="pager-links">{"".join(links)}</div></div>'


def cli_design_guide_card(lang="en", *, compact=False, summary_key="cli_design_summary"):
    t = lambda k, **kw: tr(lang, k, **kw)
    cmd = (
        "# 1) Codex CLI / Gemini CLI에 한 문장:\n"
        '"AutoLab 설치·세팅하고 benchmarks/01-swe-agent-harness 기준선 실행 뒤 스튜디오 켜줘"\n'
        "# 2) 원샷 CLI 부트스트랩 + 스튜디오 실행:\n"
        "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\n"
        "autolab-p ui --agent --agent-mode codex --lang ko"
        if lang == "ko"
        else "# 1) Ask Codex CLI or Gemini CLI (one sentence):\n"
        '"Set up AutoLab, bootstrap benchmarks/01-swe-agent-harness, and launch Studio UI"\n'
        "# 2) Or one-shot CLI + Studio launch:\n"
        "autolab-p setup benchmarks/01-swe-agent-harness --run-baseline\n"
        "autolab-p ui --agent --agent-mode codex"
    )
    if compact:
        return (
            f'<details class="cli-guide"><summary>{e(t(summary_key))}</summary>'
            f'<div class="cli-guide-body"><p>{e(t("cli_design_body"))}</p><pre>{e(cmd)}</pre>'
            f'<p class="muted">{e(t("cli_design_note"))}</p></div></details>'
        )
    inner = f'<p>{e(t("cli_design_body"))}</p><pre>{e(cmd)}</pre><p class="muted">{e(t("cli_design_note"))}</p>'
    return card(t("cli_design_title"), inner, cls="hero")


_NAV_ICONS = {
    "experiments": (
        '<rect x="3" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="3" y="14" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="14" width="7" height="7" rx="1.5"/>'
    ),
    "all_experiments": (
        '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/>'
        '<line x1="8" y1="18" x2="21" y2="18"/><circle cx="4" cy="6" r="1"/>'
        '<circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>'
    ),
    "agent": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "templates": (
        '<path d="M12 2L2 7l10 5 10-5-10-5z"/>'
        '<path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/>'
    ),
    "pool": (
        '<rect x="4" y="4" width="16" height="16" rx="2"/>'
        '<rect x="9" y="9" width="6" height="6"/><line x1="9" y1="1" x2="9" y2="4"/>'
        '<line x1="15" y1="1" x2="15" y2="4"/><line x1="9" y1="20" x2="9" y2="23"/>'
        '<line x1="15" y1="20" x2="15" y2="23"/>'
    ),
    "specs": (
        '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/>'
        '<line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/>'
        '<line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>'
        '<line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/>'
        '<line x1="17" y1="16" x2="23" y2="16"/>'
    ),
}


def _nav_icon(key):
    inner = _NAV_ICONS.get(key, "")
    return (
        '<svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>'
    )


def page(
    title, body, refresh=0, crumbs=(), path="/", api=None, tab="experiments",
    lang="en", prop=False, agent_enabled=False, backend_info=None, head_actions="", subtitle="",
    manage_enabled=False,
):
    _ = api  # JSON API links live cleanly in page footers (Studio v4.0)
    t = lambda k, **kw: tr(lang, k, **kw)
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    nav_groups = (
        (
            t("nav_grp_workspace"),
            (
                ("experiments", "/", t("tab_experiments")),
                ("all_experiments", "/experiments", t("tab_all_experiments")),
                ("agent", "/agent", t("tab_agent")),
            ),
        ),
        (
            t("nav_grp_tools"),
            (
                ("templates", "/templates", t("tab_templates")),
                ("pool", "/pool", t("tab_pool")),
                ("specs", "/specs", t("tab_specs")),
            ),
        ),
    )
    groups_html = "".join(
        f'<div class="nav-group"><div class="nav-group-lbl">{e(g_lbl)}</div>'
        + "".join(
            f'<a class="nav-item{" on" if k == tab else ""}" href="{e(with_lang(href, lang, prop))}">'
            f'{_nav_icon(k)}<span>{e(lbl)}</span></a>'
            for k, href, lbl in items
        )
        + "</div>"
        for g_lbl, items in nav_groups
    )
    home_a = f'<a href="{e(with_lang("/", lang, prop))}">{e(t("tab_experiments"))}</a>'
    if crumbs:
        trail_items = [link(k, v, e(lbl), lang, prop) if k else f'<span class="crumb-cur">{e(lbl)}</span>'
                       for k, v, lbl in crumbs]
        trail = ' <span class="crumb-sep">/</span> '.join([home_a] + trail_items)
    else:
        trail = f'<span class="crumb-cur">{e(title)}</span>'
    r_base = with_lang(path, lang, prop)
    sep = "&amp;" if "?" in r_base else "?"
    unit = "초" if lang == "ko" else "s"
    r_cur = f"{refresh}{unit}" if refresh else t("off")
    r_opts = "".join(
        f'<a class="{"on" if s == refresh else ""}" href="{e(r_base)}{sep}refresh={s}">'
        f'{e(t("off")) if not s else f"{s}{unit}"}</a>'
        for s in REFRESH_CHOICES
    )
    r_cls = "refresh-menu active" if refresh else "refresh-menu"
    r_menu = (
        f'<details class="{r_cls}" title="{e(t("refresh"))}">'
        f'<summary>↻ {e(r_cur)}</summary><div class="refresh-pop">{r_opts}</div></details>'
    )
    l_base = f"{path}{'&' if '?' in path else '?'}refresh={refresh}" if refresh else path
    l_sep = "&" if "?" in l_base else "?"
    l_links = "".join(
        f'<a class="{"on" if lg == lang else ""}" href="{e(f"{l_base}{l_sep}lang={lg}")}">{lg.upper()}</a>'
        for lg in LANGS
    )
    l_sw = f'<span class="lang-switch" aria-label="Language">{l_links}</span>'
    fav = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E"
        "%3Crect width='24' height='24' rx='5' fill='%2309090b'/%3E"
        "%3Cpath d='M12 5L6 18h3l1.3-3h3.4L15 18h3L12 5zm0 4.5L13.1 12h-2.2L12 9.5z' fill='%23fafafa'/%3E"
        "%3C/svg%3E"
    )
    brand_svg = (
        '<svg class="brand-svg" viewBox="0 0 24 24" aria-hidden="true">'
        '<rect width="24" height="24" rx="5" fill="currentColor"/>'
        '<path d="M12 5.2L6.2 18h2.7l1.25-2.9h3.7L15.1 18h2.7L12 5.2zm0 4.4l1.15 2.7h-2.3L12 9.6z" '
        'class="brand-svg-cut"/></svg>'
    )
    if agent_enabled and (backend_info or {}).get("connected"):
        mode_dot, mode_lbl = "ok", t("mode_ai_connected", label=backend_info["label"])
    elif agent_enabled:
        mode_dot, mode_lbl = "warn", t("mode_ai_disconnected")
    elif manage_enabled:
        mode_dot, mode_lbl = "info", t("mode_manage")
    else:
        mode_dot, mode_lbl = "na", t("mode_readonly")
    brand_txt = e(t("brand"))
    act_html = f'<div class="page-actions">{head_actions}</div>' if head_actions else ""
    sub_html = f'<p class="page-sub">{e(subtitle)}</p>' if subtitle else ""
    return (
        f'<!DOCTYPE html><html lang="{e(lang)}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
        f'<title>{e(title)} - {brand_txt}</title>'
        f'<link rel="icon" href="{fav}"><link rel="stylesheet" href="/static/style.css"></head>'
        f'<body><div class="app-shell">'
        f'<aside class="sidebar" aria-label="Navigation">'
        f'<a class="brand" href="{e(with_lang("/", lang, prop))}">'
        f'{brand_svg}'
        f'<span class="brand-text"><b>{brand_txt}</b>'
        f'<span class="brand-ver">v{e(STUDIO_VERSION)}</span></span></a>'
        f'<nav class="nav-groups" aria-label="Primary">{groups_html}</nav>'
        f'<div class="sidebar-foot">'
        f'<div class="mode-row"><span class="sdot {mode_dot}"></span><span>{e(mode_lbl)}</span></div>'
        f'<div class="license-line">{e(t("sidebar_license"))}</div></div></aside>'
        f'<div class="main-col"><header class="topbar">'
        f'<nav class="crumbs" aria-label="Breadcrumb">{trail}</nav>'
        f'<div class="tools">{l_sw}{r_menu}</div></header>'
        f'<main><div class="page-head"><div><h1>{e(title)}</h1>{sub_html}</div>{act_html}</div>'
        f"{body}</main></div></div></body></html>"
    )
