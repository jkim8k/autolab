"""HTTP POST security/payload guards and verified media/report responders for AutoLab Studio.

INPUT : HTTP headers/payloads, (PhysLab, run_id/import_id/exp_id)
OUTPUT: Validated payload dicts | (mime, bytes, extra_headers) or Refused(4xx)
MODULE_VERSION 1.0 (1.0: extracted POST origin/payload validators & sealed media/report handlers from ui/ui_common)
"""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from . import pipeline, ui_loader, ui_report
from .ui_common import ART_PATH_RE, ID, LANGS, LOOPBACK_HOST, SVG_CSP, Refused

MODULE_VERSION = "1.1"
_TPL_ID_RE = re.compile(r"^[a-z0-9_]+/[a-z0-9][a-z0-9._-]{0,63}$")
_MEDIA_MIME = {
    ".svg": "image/svg+xml; charset=utf-8", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
}
_MAX_MEDIA_BYTES = 32 * 1024 * 1024


def int_param(query, name, default, lo, hi):
    raw = (query.get(name) or [None])[0]
    if raw is None:
        return default
    if not str(raw).isascii() or not str(raw).isdigit() or not lo <= int(raw) <= hi:
        raise Refused(400, f"bad {name}")
    return int(raw)


def check_id(ident):
    if not ID.match(ident):
        raise Refused(400, "malformed id")
    return ident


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
        "target_pin": (payload.get("target_pin") or None), "conditions": payload.get("conditions") or (),
        "supersedes": (payload.get("supersedes") or None), "actor": (payload.get("actor") or "owner"),
        "decision_id": (payload.get("decision_id") or None),
        "manual_override": bool(payload.get("manual_override", False)),
        "evidence_refs": payload.get("evidence_refs") or (),
        "parent_msg_id": (payload.get("parent_msg_id") or None),
    }
    if "expected_baseline" in payload:
        kw["expected_baseline"] = payload["expected_baseline"]
    return kw


def validate_agent_auto_payload(payload, default_lang="en"):
    raw_act = payload.get("action")
    if raw_act is not None and not isinstance(raw_act, str):
        raise Refused(400, "field 'action' must be a string")
    act = (raw_act or "start").strip().lower()
    if act not in ("start", "stop"):
        raise Refused(400, "field 'action' must be 'start' or 'stop'")
    for k in ("problem_id", "template_id", "goal", "lang"):
        if payload.get(k) is not None and not isinstance(payload[k], str):
            raise Refused(400, f"field '{k}' must be a string or null")
    mr = payload.get("max_rounds", 3)
    if mr is None:
        mr = 3
    elif isinstance(mr, bool) or not (
        isinstance(mr, int) or (isinstance(mr, str) and mr.strip().isascii() and mr.strip().isdigit())
    ):
        raise Refused(400, "field 'max_rounds' must be an integer")
    else:
        mr = int(mr)
    req_lang = payload.get("lang") if payload.get("lang") in LANGS else default_lang
    return {
        "action": act, "problem_id": payload.get("problem_id") or None,
        "template_id": payload.get("template_id") or None, "goal": payload.get("goal") or "",
        "max_rounds": mr, "lang": req_lang,
    }


def validate_agent_chat_payload(payload, default_lang="en"):
    for k in ("message", "action", "lang", "problem_id", "template_id", "exp_id", "exp_path", "plan_digest"):
        if payload.get(k) is not None and not isinstance(payload[k], str):
            raise Refused(400, f"field '{k}' must be a string or null")
    raw_args = payload.get("action_args")
    if raw_args is not None and not isinstance(raw_args, dict):
        raise Refused(400, "field 'action_args' must be a JSON object")
    for fl in ("run_now", "auto_run"):
        if payload.get(fl) is not None and not isinstance(payload[fl], bool):
            raise Refused(400, f"field '{fl}' must be a boolean")
    act_args = dict(raw_args or {})
    for key in ("problem_id", "template_id", "exp_id", "exp_path", "plan_digest"):
        if payload.get(key) and key not in act_args:
            act_args[key] = payload[key]
    if "run_now" not in act_args and (payload.get("run_now") is not None or payload.get("auto_run") is not None):
        act_args["run_now"] = bool(payload.get("run_now") or payload.get("auto_run"))
    req_lang = payload.get("lang") if payload.get("lang") in LANGS else default_lang
    return {
        "message": payload.get("message") or "", "action": payload.get("action"),
        "action_args": act_args or None, "lang": req_lang,
    }


def validate_template_setup_payload(template_id, home):
    """Fail-closed validation for POST /templates/setup (must be locally installed catalog template)."""
    tid = str(template_id or "").strip()
    if not tid or ".." in tid.split("/") or not _TPL_ID_RE.fullmatch(tid):
        raise Refused(400, f"invalid template_id: {tid!r}")
    catalog = pipeline.list_templates(home=home)
    entry = next((t for t in (catalog.get("templates") or ()) if t.get("id") == tid), None)
    if entry is None:
        raise Refused(404, f"unknown template_id: {tid!r}")
    if not entry.get("installed"):
        raise Refused(400, f"template_not_installed: {tid!r}")
    return entry


def serve_verified_media(lab, run_id, rel_path):
    ui_loader.assert_not_cert_target(lab, run_id)
    suf = Path(rel_path).suffix.lower()
    if not ART_PATH_RE.fullmatch(rel_path) or ".." in rel_path.split("/") or suf not in _MEDIA_MIME:
        raise Refused(400, "only allowlisted sealed media artifacts (.svg/.mp4/.webm/.mov/.png/.jpg/.gif) allowed")
    try:
        raw = pipeline.read_artifact_bytes(lab, run_id, rel_path, max_bytes=_MAX_MEDIA_BYTES)
    except Exception as err:
        code = {
            "artifact_not_found": 404, "unknown_run": 404,
            "artifact_tampered": 409, "artifact_too_large": 413,
        }.get(getattr(err, "reason", None), 400)
        raise Refused(code, str(err))
    if suf == ".svg":
        if len(raw) > 262144 or b"\x00" in raw:
            raise Refused(400, "invalid svg artifact")
        return _MEDIA_MIME[suf], raw, {"Content-Security-Policy": SVG_CSP}
    return _MEDIA_MIME[suf], raw, {"Accept-Ranges": "none"}


def serve_import_media(lab, import_id, side, fname):
    if side not in ("baseline", "candidate") or "/" in fname or "\\" in fname or ".." in fname:
        raise Refused(400, "invalid import media path")
    suf = Path(fname).suffix.lower()
    if suf not in _MEDIA_MIME:
        raise Refused(400, "unsupported media type")
    rec_p = Path(lab.home) / "imports" / f"{check_id(import_id)}.json"
    if rec_p.is_symlink():
        raise Refused(400, "symlink import record refused")
    if not rec_p.is_file():
        raise Refused(404, "import not found")
    try:
        doc = json.loads(rec_p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as err:
        raise Refused(400, f"corrupt import record: {err}")
    if not isinstance(doc, dict):
        raise Refused(400, "corrupt import record")
    media_map = doc.get("media") if isinstance(doc.get("media"), dict) else {}
    entry = next(
        (m for m in (media_map.get(side) or ()) if isinstance(m, dict) and m.get("name") == fname),
        None,
    )
    if not entry:
        raise Refused(404, "media not found")
    media_dir = Path(lab.home) / "imports" / import_id / "media" / side
    raw_fp = media_dir / fname
    if raw_fp.is_symlink():
        raise Refused(400, "symlink media refused")
    try:
        fp = raw_fp.resolve()
        fp.relative_to(media_dir.resolve())
    except (OSError, ValueError):
        raise Refused(400, "media path escapes import directory")
    if not fp.is_file() or fp.stat().st_size > _MAX_MEDIA_BYTES:
        raise Refused(404, "media file missing or too large")
    raw = fp.read_bytes()
    exp_sha = entry.get("sha256")
    if not isinstance(exp_sha, str) or not exp_sha or hashlib.sha256(raw).hexdigest() != exp_sha:
        raise Refused(409, "media digest missing or mismatch")
    if suf == ".svg":
        if len(raw) > 262144 or b"\x00" in raw:
            raise Refused(400, "invalid svg artifact")
        return _MEDIA_MIME[suf], raw, {"Content-Security-Policy": SVG_CSP}
    return _MEDIA_MIME[suf], raw, {"Accept-Ranges": "none"}


def serve_report(lab, exp_id, query, lang):
    fmt = ((query.get("format") or ["md"])[0] or "md").strip().lower()
    if fmt not in ("md", "csv", "json"):
        raise Refused(400, "report format must be md, csv, or json")
    try:
        data, _ = ui_loader.load_exp(lab, exp_id, lang=lang)
    except Refused:
        raise
    except Exception as err:
        code = 404 if getattr(err, "reason", None) == "unknown_experiment" else 400
        raise Refused(code, str(err))
    rep = ui_report.build_exp_report(data)
    disp = {"Content-Disposition": f'attachment; filename="autolab-report-{exp_id}.{fmt}"'}
    if fmt == "json":
        return "application/json; charset=utf-8", ui_report.render_report_json(rep).encode("utf-8"), disp
    if fmt == "csv":
        return "text/csv; charset=utf-8", ui_report.render_report_csv(rep).encode("utf-8"), disp
    return "text/markdown; charset=utf-8", ui_report.render_report_md(rep, lang=lang).encode("utf-8"), disp
