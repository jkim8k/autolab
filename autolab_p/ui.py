"""AutoLab Studio v5.0 HTTP server & linear router (Zero-JS, Zero-CDN, media-src 'self', manage mode).

INPUT : HTTPRequest (GET / HEAD / POST)
OUTPUT: HTTPResponse (strict CSP HTML, media, report MD/CSV/JSON, or JSON)
FLOW  : HTTPRequest -> ui_loader.load_* -> ui_views.render_* -> ui_common.page -> HTTPResponse
MODULE_VERSION 5.0
"""

import argparse
import hmac
import json
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

from autolab_chimera import ui_view as chimera_ui
from . import agent, pipeline, ui_loader, ui_views
from .ui_common import (
    CSP, FILTER_ALLOWED, HEADERS, I18N, ID, LANG_MODES, LANGS, LOOPBACK, LOOPBACK_HOST,
    MAX_POST_BYTES, STYLE_BYTES, SVG_CSP, Refused, detect_lang, page, resolve_lang, tr, with_lang,
)
from .ui_http import (
    check_id as _check_id, check_post_origin, int_param as _int_param,
    serve_import_media as _serve_import_media, serve_report as _serve_report,
    serve_verified_media as _serve_verified_media, validate_agent_auto_payload,
    validate_agent_chat_payload, validate_decide_payload, validate_template_setup_payload,
)

MODULE_VERSION = "5.0"
__all__ = [
    "CSP", "HEADERS", "I18N", "MODULE_VERSION", "STYLE_BYTES", "SVG_CSP", "Handler", "Refused",
    "StudioHTTPServer", "detect_lang", "main", "resolve_lang", "route", "server",
    "view_agent", "view_compare", "view_exp", "view_experiments", "view_guide", "view_pool",
    "view_problem", "view_problems", "view_run", "view_specs", "view_templates",
]


def _bridge(loaded, render_fn, lang, prop):
    data, api_doc = loaded
    title, body, crumbs, tab = render_fn(data, lang, prop)
    return title, api_doc, body, crumbs, tab


def view_problems(lab, query=None, lang="en", prop=False, *, agent_enabled=False):
    loaded = ui_loader.load_problems(lab, query, agent_enabled=agent_enabled)
    return _bridge(loaded, ui_views.render_problems, lang, prop)


def view_problem(
    lab, problem_id, lang="en", prop=False, *, agent_enabled=False, manage_enabled=False,
    backend_info=None, query=None, csrf_token="",
):
    loaded = ui_loader.load_problem(
        lab, problem_id, query=query, agent_enabled=agent_enabled,
        manage_enabled=manage_enabled, backend_info=backend_info, csrf_token=csrf_token,
    )
    return _bridge(loaded, ui_views.render_problem, lang, prop)


def view_compare(lab, problem_id, query=None, lang="en", prop=False):
    return _bridge(ui_loader.load_compare(lab, problem_id, query=query, lang=lang), ui_views.render_compare, lang, prop)


def view_experiments(lab, query=None, lang="en", prop=False):
    return _bridge(ui_loader.load_experiments(lab, query), ui_views.render_experiments, lang, prop)


def view_exp(lab, exp_id, lang="en", prop=False, *, agent_enabled=False, query=None, csrf_token=""):
    loaded = ui_loader.load_exp(
        lab, exp_id, lang, agent_enabled=agent_enabled, query=query, csrf_token=csrf_token,
    )
    return _bridge(loaded, ui_views.render_exp, lang, prop)


def view_run(lab, run_id, lang="en", prop=False):
    return _bridge(ui_loader.load_run(lab, run_id), ui_views.render_run, lang, prop)


def view_pool(lab, lang="en", prop=False):
    return _bridge(ui_loader.load_pool(lab), ui_views.render_pool, lang, prop)


def view_specs(lab, query=None, lang="en", prop=False):
    return _bridge(ui_loader.load_specs(lab, query), ui_views.render_specs, lang, prop)


def view_templates(
    lab, query=None, lang="en", prop=False, *, agent_enabled=False, manage_enabled=False, csrf_token="",
):
    loaded = ui_loader.load_templates(
        lab, query, agent_enabled=agent_enabled, manage_enabled=manage_enabled, csrf_token=csrf_token,
    )
    return _bridge(loaded, ui_views.render_templates, lang, prop)


def view_agent(lab, query=None, lang="en", prop=False, *, agent_enabled=False, backend_info=None, csrf_token=""):
    loaded = ui_loader.load_agent(
        lab, query, agent_enabled=agent_enabled, backend_info=backend_info, csrf_token=csrf_token,
    )
    return _bridge(loaded, ui_views.render_agent, lang, prop)


def view_guide(lab, lang="en", prop=False, *, agent_enabled=False, manage_enabled=False, backend_info=None):
    loaded = ui_loader.load_guide(
        lab, agent_enabled=agent_enabled, manage_enabled=manage_enabled, backend_info=backend_info,
    )
    return _bridge(loaded, ui_views.render_guide, lang, prop)


def route(
    lab, path, query=None, lang="en", prop=False, *, agent_enabled=False, manage_enabled=False,
    backend_info=None, csrf_token="",
):
    query = query or {}
    api = path.startswith("/api/")
    parts = [unquote(part) for part in (path[4:] if api else path).split("/")[1:]]
    try:
        if parts == [""] or (api and parts == ["problems"]):
            return (*view_problems(lab, query, lang, prop, agent_enabled=agent_enabled), api)
        if parts == ["experiments"]:
            return (*view_experiments(lab, query, lang, prop), api)
        if parts == ["agent"]:
            return (*view_agent(
                lab, query, lang, prop, agent_enabled=agent_enabled, backend_info=backend_info, csrf_token=csrf_token,
            ), api)
        if api and parts == ["agent", "auto"]:
            warns = []
            doc = {
                "agent_enabled": bool(agent_enabled),
                "backend": (backend_info or {}).get("label", "none"),
                "connected": bool((backend_info or {}).get("connected")),
                "session": ui_loader.safe_auto_session(lab.home, warns),
                **({"corrupt_warnings": warns} if warns else {}),
            }
            return "auto", doc, None, (), "agent", True
        if parts == ["pool"]:
            return (*view_pool(lab, lang, prop), api)
        if parts == ["specs"]:
            return (*view_specs(lab, query, lang, prop), api)
        if parts == ["environments"] and api:
            return "environments", {"environments": pipeline.list_envs(lab)}, None, (), "specs", True
        if parts == ["templates"]:
            return (*view_templates(
                lab, query, lang, prop, agent_enabled=agent_enabled,
                manage_enabled=manage_enabled, csrf_token=csrf_token,
            ), api)
        if parts == ["guide"]:
            return (*view_guide(
                lab, lang, prop, agent_enabled=agent_enabled,
                manage_enabled=manage_enabled, backend_info=backend_info,
            ), api)
        if parts == ["chimera"]:
            loaded = chimera_ui.load_chimera_overview(lab.home)
            return (*_bridge(loaded, chimera_ui.render_chimera_overview, lang, prop), api)
        if len(parts) == 2 and parts[0] == "chimera":
            loaded = chimera_ui.load_chimera_tournament(lab.home, _check_id(parts[1]))
            return (*_bridge(loaded, chimera_ui.render_chimera_tournament, lang, prop), api)
        if len(parts) == 3 and parts[0] in ("problem", "problems") and parts[2] == "compare":
            return (*view_compare(lab, _check_id(parts[1]), query=query, lang=lang, prop=prop), api)
        if len(parts) == 2 and parts[0] in ("problem", "problems") and (api or parts[0] == "problem"):
            return (*view_problem(
                lab, _check_id(parts[1]), lang, prop, agent_enabled=agent_enabled,
                manage_enabled=manage_enabled, backend_info=backend_info, query=query, csrf_token=csrf_token,
            ), api)
        if len(parts) == 2 and parts[0] in ("exp", "run"):
            ident = _check_id(parts[1])
            v = (
                view_exp(lab, ident, lang, prop, agent_enabled=agent_enabled, query=query, csrf_token=csrf_token)
                if parts[0] == "exp" else view_run(lab, ident, lang, prop)
            )
            return (*v, api)
        if api and len(parts) == 3 and parts[0] == "run" and parts[2] in ("log", "artifact"):
            rid = _check_id(parts[1])
            ui_loader.assert_not_cert_target(lab, rid)
            if parts[2] == "log":
                doc = pipeline.run_log(lab, rid, tail_bytes=_int_param(query, "tail", 16384, 1, 65536))
            else:
                doc = pipeline.artifact_read(
                    lab, rid, path=(query.get("path") or [None])[0],
                    max_bytes=_int_param(query, "max_bytes", 32768, 1, 262144),
                )
            return parts[2], doc, None, (), "experiments", True
    except Refused:
        raise
    except Exception as err:
        reason = getattr(err, "reason", None)
        not_found = ("unknown_experiment", "unknown_run", "unknown_problem", "unknown_tournament", "artifact_not_found")
        if reason in not_found:
            raise Refused(404, str(err))
        if reason == "artifact_tampered":
            raise Refused(409, str(err))
        if reason:
            raise Refused(400, str(err))
        raise
    raise Refused(404, "not found")


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def version_string(self):
        return f"autolab-studio/{MODULE_VERSION}"

    def do_HEAD(self):
        self.do_GET(head=True)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.refuse_method
        raise AttributeError(name)

    def refuse_method(self):
        self.answer(
            405, "text/plain; charset=utf-8",
            b"405 method not allowed: AutoLab Studio is read-only\n", {"Allow": "GET, HEAD"},
        )

    def _read_post_body(self):
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        if not raw_len.isascii() or not raw_len.isdigit():
            raise Refused(400, "invalid Content-Length")
        n = int(raw_len)
        if n > MAX_POST_BYTES:
            raise Refused(413, "payload too large")
        return self.rfile.read(n)

    def _json_answer(self, status, doc):
        raw = json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        return self.answer(status, "application/json; charset=utf-8", raw)

    def _parse_json_body(self, raw):
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise Refused(400, "invalid JSON")
        if not isinstance(payload, dict):
            raise Refused(400, "body must be JSON object")
        return payload

    def _check_post_security(self, is_api, form=None):
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if self.server.loopback and not LOOPBACK_HOST.match(host_hdr):
            raise Refused(400, "Host must be a loopback name")
        check_post_origin(self.headers, loopback=self.server.loopback)
        if is_api:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                raise Refused(415, "Content-Type must be application/json")
        elif form is not None:
            got = (form.get("csrf_token") or [""])[0]
            if not got or not hmac.compare_digest(got, self.server.csrf_token):
                raise Refused(403, "missing or invalid csrf_token")

    def _assert_not_auto_locked(self, action):
        if action in ("implement_hypothesis", "approve_run"):
            sess = agent.load_auto_session(self.server.lab.home)
            if isinstance(sess, dict) and sess.get("status") == "running":
                raise Refused(409, "auto_mode_running: stop Auto Mode before submitting new runs")

    def _handle_decide_post(self, pid, is_api, raw, url):
        query = parse_qs(url.query)
        lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
        pid_ok = _check_id(pid)
        if is_api:
            kw = validate_decide_payload(self._parse_json_body(raw))
            writer = agent.writable_lab(self.server.lab)
            return self._json_answer(200, pipeline.record_decision(writer, pid_ok, **kw))
        form = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
        self._check_post_security(False, form)
        f_lang = (form.get("lang") or [None])[0]
        if f_lang in LANGS:
            lang, explicit = f_lang, True
        raw_conds = (form.get("conditions") or [""])[0]
        conds = [c.strip() for c in raw_conds.replace("\n", ",").split(",") if c.strip()]
        kw = {
            "action": (form.get("action") or [""])[0], "exp_id": (form.get("exp_id") or [""])[0],
            "reason": (form.get("reason") or [""])[0],
            "target_pin": ((form.get("target_pin") or [""])[0] or None), "conditions": conds,
            "supersedes": ((form.get("supersedes") or [""])[0] or None),
            "actor": ((form.get("actor") or ["owner"])[0] or "owner"),
        }
        if "expected_baseline" in form:
            kw["expected_baseline"] = (form.get("expected_baseline") or [""])[0]
        writer = agent.writable_lab(self.server.lab)
        pipeline.record_decision(writer, pid_ok, **kw)
        prop = (lang != "en") or (explicit and self.server.lang != "en")
        loc = with_lang(f"/problem/{pid_ok}?tab=decisions", lang, prop) + "#decisions"
        return self.answer(303, "text/plain; charset=utf-8", b"", {"Location": loc})

    def _handle_template_setup_post(self, raw, url):
        query = parse_qs(url.query)
        lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
        form = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
        self._check_post_security(False, form)
        f_lang = (form.get("lang") or [None])[0]
        if f_lang in LANGS:
            lang, explicit = f_lang, True
        tid = (form.get("template_id") or [""])[0].strip()
        validate_template_setup_payload(tid, self.server.lab.home)
        writer = agent.writable_lab(self.server.lab)
        res = pipeline.setup_problem(
            writer, template_id=tid, run_baseline=True, lang=lang,
            actor="studio:owner", surface=f"autolab-studio/{MODULE_VERSION}",
        )
        prop = (lang != "en") or (explicit and self.server.lang != "en")
        loc = with_lang(f"/problem/{res['problem_id']}", lang, prop)
        return self.answer(303, "text/plain; charset=utf-8", b"", {"Location": loc})

    def do_POST(self):
        url = urlsplit(self.path)
        path = url.path if url.path == "/" else url.path.rstrip("/")
        parts = [unquote(part) for part in path.split("/")[1:]]
        if path == "/templates/setup":
            if not self.server.manage_enabled:
                return self.refuse_method()
            try:
                self._check_post_security(False)
                return self._handle_template_setup_post(self._read_post_body(), url)
            except Refused as err:
                return self.answer(err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode())
            except Exception as err:
                reason = getattr(err, "reason", None)
                if reason or isinstance(err, ValueError):
                    code = 404 if reason == "unknown_template" else 400
                    msg = f"{code} {reason or 'error'}: {err}\n".encode()
                    return self.answer(code, "text/plain; charset=utf-8", msg)
                self.log_error("studio template setup error %s: %s", type(err).__name__, err)
                return self.answer(500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode())
        decide_pid = None
        if len(parts) == 3 and parts[0] == "problem" and parts[2] == "decide":
            decide_pid = parts[1]
        elif len(parts) == 4 and parts[0] == "api" and parts[1] == "problems" and parts[3] == "decide":
            decide_pid = parts[2]
        if decide_pid is not None:
            if not self.server.manage_enabled:
                return self.refuse_method()
            is_api = path.startswith("/api/")
            try:
                self._check_post_security(is_api)
                return self._handle_decide_post(decide_pid, is_api, self._read_post_body(), url)
            except Refused as err:
                if is_api:
                    return self._json_answer(err.status, {"error": "refused", "message": str(err)})
                return self.answer(err.status, "text/plain; charset=utf-8", f"{err.status} {err}\n".encode())
            except Exception as err:
                reason = getattr(err, "reason", None)
                if reason == "baseline_conflict":
                    code = 409
                elif reason in ("unknown_problem", "unknown_experiment"):
                    code = 404
                else:
                    code = 400
                if reason or isinstance(err, ValueError):
                    if is_api:
                        body = {"error": reason or "bad_request", "message": str(err)}
                        body.update(getattr(err, "detail", None) or {})
                        return self._json_answer(code, body)
                    msg = f"{code} {reason or 'error'}: {err}\n".encode()
                    return self.answer(code, "text/plain; charset=utf-8", msg)
                self.log_error("studio decide error %s: %s", type(err).__name__, err)
                return self.answer(500, "text/plain; charset=utf-8", f"500 {type(err).__name__}\n".encode())
        if not self.server.agent_enabled or path not in ("/agent", "/api/agent/chat", "/api/agent/auto"):
            return self.refuse_method()
        is_api = path.startswith("/api/")
        try:
            self._check_post_security(is_api)
            raw = self._read_post_body()
            query = parse_qs(url.query)
            lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
            if path == "/api/agent/auto":
                p = validate_agent_auto_payload(self._parse_json_body(raw), lang)
                if p["action"] == "stop":
                    return self._json_answer(200, agent.stop_auto(self.server.lab.home))
                sess = agent.start_auto(
                    self.server.lab, problem_id=p["problem_id"], template_id=p["template_id"],
                    goal=p["goal"], max_rounds=p["max_rounds"], lang=p["lang"],
                    mode=self.server.agent_mode, cmd=self.server.agent_cmd,
                )
                return self._json_answer(200, {"session": sess})
            if path == "/api/agent/chat":
                c = validate_agent_chat_payload(self._parse_json_body(raw), lang)
                self._assert_not_auto_locked(c["action"])
                res = agent.chat(
                    self.server.lab, c["message"], lang=c["lang"], mode=self.server.agent_mode,
                    cmd=self.server.agent_cmd, action=c["action"], action_args=c["action_args"],
                )
                return self._json_answer(200, res)
            form = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
            self._check_post_security(False, form)
            f_lang = (form.get("lang") or [None])[0]
            if f_lang in LANGS:
                lang, explicit = f_lang, True
            action, prompt = (form.get("action") or [None])[0], (form.get("prompt") or [""])[0]
            self._assert_not_auto_locked(action)
            pid_in, tid_in = (form.get("problem_id") or [""])[0], (form.get("template_id") or [""])[0]
            auto_tgt = (form.get("auto_target") or [""])[0]
            if auto_tgt.startswith("p:"):
                pid_in = auto_tgt[2:]
            elif auto_tgt.startswith("t:"):
                tid_in = auto_tgt[2:]
            act_args = {
                "exp_path": (form.get("exp_path") or [""])[0], "plan_digest": (form.get("plan_digest") or [""])[0],
                "exp_id": (form.get("exp_id") or [""])[0], "problem_id": pid_in, "template_id": tid_in,
                "goal": (form.get("goal") or [""])[0], "max_rounds": (form.get("max_rounds") or ["2"])[0],
                "run_now": (form.get("run_now") or [""])[0] in ("1", "true", "on"),
                "is_physical": (form.get("is_physical") or ["1"])[0], "code_diff": (form.get("code_diff") or [""])[0],
            }
            valid_acts = ("clear", "approve_run", "author_overview", "implement_hypothesis", "start_auto", "stop_auto")
            res = (
                agent.chat(
                    self.server.lab, prompt, lang=lang, mode=self.server.agent_mode,
                    cmd=self.server.agent_cmd, action=action, action_args=act_args,
                )
                if (action in valid_acts or prompt.strip()) else {}
            )
            prop = (lang != "en") or (explicit and self.server.lang != "en")
            ret = (form.get("return_to") or [""])[0]
            sess_pid = ((res.get("auto_session") or {}).get("problem_id")) or pid_in
            if ret == "exp" and act_args["exp_id"] and ID.match(act_args["exp_id"]):
                loc = with_lang(f"/exp/{act_args['exp_id']}", lang, prop) + "#overview"
            elif ret == "problem" and sess_pid and ID.match(sess_pid) and not res.get("pending_run"):
                loc = with_lang(f"/problem/{sess_pid}?tab=agent", lang, prop) + "#workspace-agent"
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
                return self.answer(
                    code, "text/plain; charset=utf-8", f"{code} {reason or 'error'}: {err}\n".encode(),
                )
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
        if len(self.path) > 2048 or not url.path.startswith("/") or "//" in url.path:
            raise Refused(400, "malformed path")
        if url.path == "/static/style.css":
            return "text/css; charset=utf-8", STYLE_BYTES, None
        if url.path == "/favicon.ico":
            return "image/svg+xml", b"", None
        raw_parts = [unquote(part) for part in url.path.split("/")[1:]]
        if len(raw_parts) >= 4 and raw_parts[0] == "run" and raw_parts[2] == "artifact":
            return _serve_verified_media(self.server.lab, _check_id(raw_parts[1]), "/".join(raw_parts[3:]))
        if len(raw_parts) == 5 and raw_parts[0] == "import" and raw_parts[2] == "media":
            return _serve_import_media(self.server.lab, raw_parts[1], raw_parts[3], raw_parts[4])
        query = parse_qs(url.query)
        lang, explicit = resolve_lang(query, self.headers.get("Accept-Language") or "", self.server.lang)
        if len(raw_parts) == 3 and raw_parts[0] == "exp" and raw_parts[2] == "report":
            return _serve_report(self.server.lab, _check_id(raw_parts[1]), query, lang)
        if len(raw_parts) == 3 and raw_parts[0] == "chimera" and raw_parts[2] == "report":
            try:
                return chimera_ui.serve_chimera_report(self.server.lab.home, _check_id(raw_parts[1]), query, lang)
            except Exception as err:
                reason = getattr(err, "reason", None)
                if reason:
                    raise Refused(404 if reason == "unknown_tournament" else 400, str(err))
                raise
        prop = (lang != "en") or (explicit and self.server.lang != "en")
        raw_r = query.get("refresh", [self.server.refresh])[0]
        refresh = int(raw_r) if str(raw_r).isascii() and str(raw_r).isdigit() else 0
        path = url.path if url.path == "/" else url.path.rstrip("/")
        title, doc, body, crumbs, tab, api = route(
            self.server.lab, path, query, lang, prop,
            agent_enabled=self.server.agent_enabled, manage_enabled=self.server.manage_enabled,
            backend_info=self.server.agent_backend, csrf_token=self.server.csrf_token,
        )
        if api or body is None:
            return "application/json", json.dumps(doc, indent=1, sort_keys=True, default=str).encode(), None
        if refresh == 0 and (path == "/agent" or path.startswith("/problem/")):
            sess = ui_loader.safe_auto_session(self.server.lab.home)
            if sess and sess.get("status") == "running":
                refresh = 3
        keep = [
            f"{k}={quote(v, safe='')}"
            for k, allowed in FILTER_ALLOWED.items()
            for v in (query.get(k) or ())[:1]
            if v in allowed
        ]
        if (query.get("installed") or [""])[0] == "1":
            keep.append("installed=1")
        for extra_k in ("page", "fail_page", "a", "b", "regressions"):
            ev = ((query.get(extra_k) or [""])[0] or "").strip()[:128]
            if ev and (extra_k not in ("page", "fail_page", "regressions") or (ev.isascii() and ev.isdigit())):
                keep.append(f"{extra_k}={quote(ev, safe='')}")
        q_val = ((query.get("q") or [""])[0] or "").strip()[:80]
        if q_val:
            keep.append(f"q={quote(q_val, safe='')}")
        full_path = f"{path}?{'&'.join(keep)}" if keep else path
        if path == "/":
            api_path = "/api/problems"
        elif path.startswith("/problem/") and path.endswith("/compare"):
            api_path = f"/api{full_path}"
        elif path.startswith("/problem/"):
            api_path = f"/api/problems/{path[len('/problem/'):]}"
        else:
            api_path = f"/api{path}"
        sub_map = {
            "/": "sub_title_home", "/experiments": "sub_title_experiments_flat",
            "/agent": "sub_title_agent", "/templates": "sub_title_templates",
            "/pool": "sub_title_pool", "/specs": "sub_title_specs",
            "/chimera": "sub_title_chimera", "/guide": "sub_title_guide",
        }
        sub_key = sub_map.get(path) or (
            "sub_title_compare" if (path.startswith("/problem/") and path.endswith("/compare"))
            else "sub_title_problem" if path.startswith("/problem/")
            else "sub_title_exp" if path.startswith("/exp/")
            else "sub_title_chimera_detail" if path.startswith("/chimera/")
            else "sub_title_run" if path.startswith("/run/") else ""
        )
        rendered = page(
            title, body, min(refresh, 3600), crumbs, full_path, api_path, tab, lang, prop,
            agent_enabled=self.server.agent_enabled, backend_info=self.server.agent_backend,
            subtitle=tr(lang, sub_key) if sub_key else "",
            manage_enabled=self.server.manage_enabled,
        ).encode()
        return "text/html; charset=utf-8", rendered, None

    def answer(self, status, kind, data, extra=None, head=False):
        self.send_response(status)
        for key, val in {**HEADERS, "Content-Type": kind, "Content-Length": str(len(data)), **(extra or {})}.items():
            self.send_header(key, val)
        self.end_headers()
        if not head and self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)


class StudioHTTPServer(ThreadingHTTPServer):
    _MAX_CONCURRENT = 64

    def __init__(self, *args, **kwargs):
        self._req_sem = threading.BoundedSemaphore(self._MAX_CONCURRENT)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._req_sem.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/plain; charset=utf-8\r\n"
                    b"Content-Length: 22\r\nConnection: close\r\n\r\n503 too many requests\n"
                )
            except OSError as err:
                sys.stderr.write(f"studio 503 send error: {err}\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._req_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._req_sem.release()

    def server_close(self):
        try:
            if getattr(self, "lab", None) is not None:
                agent.shutdown_auto_workers(self.lab.home)
        finally:
            super().server_close()


def server(
    lab, host="127.0.0.1", port=0, refresh=0, verbose=False, lang="en",
    *, agent_enabled=False, manage_enabled=False, agent_mode="auto", agent_cmd=None,
):
    httpd = StudioHTTPServer((host, port), Handler)
    httpd.lab, httpd.refresh, httpd.verbose = lab, refresh, verbose
    httpd.loopback, httpd.daemon_threads, httpd.lang = host in LOOPBACK, True, lang if lang in LANG_MODES else "en"
    httpd.agent_enabled = bool(agent_enabled)
    httpd.manage_enabled = bool(manage_enabled or agent_enabled)
    httpd.agent_mode, httpd.agent_cmd = agent_mode, agent_cmd
    httpd.agent_backend = agent.resolve_backend(agent_mode, agent_cmd)
    httpd.csrf_token = secrets.token_hex(16)
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-p ui", description="AutoLab Studio web workbench")
    for flag, kw in (
        ("--home", {"default": str(pipeline.DEFAULT_HOME)}), ("--pool", {}), ("--artifacts", {}),
        ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 0}),
        ("--refresh", {"type": int, "default": 0}), ("--lang", {"choices": LANG_MODES, "default": "en"}),
        ("--agent", {"action": "store_true"}), ("--manage", {"action": "store_true"}),
        ("--agent-mode", {"choices": agent.AGENT_MODES, "default": "auto"}),
        ("--agent-cmd", {}), ("--quiet", {"action": "store_true"}),
    ):
        parser.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        lab = pipeline.PhysLab(args.home, args.pool, args.artifacts, read_only=True, allow_missing=True)
        httpd = server(
            lab, args.host, args.port, args.refresh, not args.quiet, args.lang,
            agent_enabled=args.agent, manage_enabled=args.manage, agent_mode=args.agent_mode, agent_cmd=args.agent_cmd,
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
        "read_only": not httpd.manage_enabled,
        "manage_enabled": httpd.manage_enabled,
        "agent_enabled": httpd.agent_enabled,
        "agent_backend": httpd.agent_backend["label"] if httpd.agent_enabled else None,
        "ai_connected": httpd.agent_backend["connected"] if httpd.agent_enabled else False,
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
