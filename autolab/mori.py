"""Read-only AutoLab results view (loopback HTTP) for the local example."""

import json
import sqlite3
from html import escape
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from .local_runs import LocalRuns, RunError
from .management import snapshot
from .inventory import inventory
from .management_page import (INTERFACES_AVAILABLE, PUBLIC_INTERFACES, render, render_compare, render_inventory,
                              render_record)
from .records import compare


READ_ROUTES = ("/replay/autolab/runs", "/replay/autolab/status", "/replay/autolab/evidence",
               "/replay/autolab/audit", "/replay/autolab/compare")
INTERFACE_ROUTES = ("/manage/interfaces", "/manage/interfaces.json")
# The public interface table: /manage/contracts always, and /manage/interfaces when the review page is absent.
CONTRACT_ROUTES = tuple(dict.fromkeys(("/manage/contracts", "/manage/contracts.json",
                                       PUBLIC_INTERFACES, PUBLIC_INTERFACES + ".json")))
PAGE_ROUTES = ("/", "/record", "/compare", "/manage", "/manage/status", "/manage/inventory",
               "/manage/inventory.json") + CONTRACT_ROUTES + (INTERFACE_ROUTES if INTERFACES_AVAILABLE else ())


def read_route(path, query, database):
    """Return (status, JSON value) for an AutoLab route, or None for other MORI routes."""
    if path not in READ_ROUTES:
        return None
    if database is None or not database.is_file():
        return 503, {"error": "AutoLab run store unavailable"}
    runs = LocalRuns(database, read_only=True)
    try:
        if path.endswith("/runs"):
            if "study" in query:
                (study,) = query["study"]
                return 200, {"runs": runs.history(study), "study": study}
            return 200, {"runs": runs.list_views()}
        if path.endswith("/compare"):
            (first,), (second,) = query.get("a", ()), query.get("b", ())
            pair = str(UUID(first)), str(UUID(second))
        else:
            (supplied,) = query.get("run", ())
            run_id = str(UUID(supplied))
    except ValueError:
        return 400, {"error": "a single study, valid run UUID or valid a/b run UUIDs are required"}
    except sqlite3.Error:
        return 503, {"error": "AutoLab run store unavailable"}
    try:
        if path.endswith("/compare"):
            return 200, compare(runs, *pair)
        if path.endswith("/audit"):
            return 200, runs.audit(run_id)
        view = runs.view(run_id)
        if path.endswith("/status"):
            return 200, view
        if view["evidence_digest"] is None:
            return 409, {"error": "evidence is not sealed"}
        return 200, runs.replay(run_id)["manifest"]
    except RunError as error:
        return (404, {"error": "unknown run"}) if str(error) == "unknown run" else (503, {"error": str(error)})
    except sqlite3.Error:
        return 503, {"error": "AutoLab run store unavailable"}
    except (ValueError, KeyError, TypeError, AttributeError):
        return 503, {"error": "invalid stored record"}


def render_runs(result):
    rows = []
    for run in result.get("runs", []):
        fields = [run["study"], run["slot"], (run["runner"] or {}).get("reason", "—"),
                  run["collection"], (run["verdict"] or {}).get("official", "—"),
                  (run["verdict"] or {}).get("intervention", "—"), run["evidence_digest"] or "—"]
        cells = "".join(f"<td>{escape(value)}</td>" for value in fields)
        run_id = escape(run["run_id"])
        rows.append(f'<tr><td><a href="/record?run={run_id}">{run_id}</a></td>{cells}</tr>')
    error = f'<p>{escape(result["error"])}</p>' if "error" in result else ""
    study_filter = escape(result.get("study", ""))
    form = (f'<form method="get" action="/"><label>Study <input name="study" value="{study_filter}"></label>'
            ' <button>Filter</button> <a href="/">All runs</a></form>')
    return ("""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AutoLab · runs</title>
<style>
body{font:16px system-ui;margin:3rem auto;max-width:75rem;padding:0 1rem;color:#202a34}
a:focus,a:focus-visible,summary:focus,summary:focus-visible,button:focus,button:focus-visible,input:focus,input:focus-visible,[tabindex]:focus,.records:focus,.records:focus-visible{outline:3px solid #0b57d0;outline-offset:2px;border-radius:.25rem}
table{border-collapse:collapse;width:100%}th,td{padding:.7rem;text-align:left;border-bottom:1px solid #d8dfe5}
td:first-child,td:last-child{overflow-wrap:anywhere;font-family:monospace}.records{overflow-x:auto}
</style>
<main><nav><a href="/manage">시스템 관리</a></nav><h1>AutoLab runs</h1>""" + form + error + """
<div class="records"><table><thead><tr><th>Run validation</th><th>Study</th><th>Slot</th><th>Runner</th><th>Collection</th>
<th>Verdict</th><th>Intervention</th><th>Evidence digest</th></tr></thead><tbody>"""
            + "".join(rows) + "</tbody></table></div></main>")


def make_server(database, port=0):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            port = self.server.server_port
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.reply(403, '{"error":"Host not allowed"}', "application/json")
                return
            parts = urlsplit(self.path)
            if parts.path == "/compare":
                status, result = read_route("/replay/autolab/compare", parse_qs(parts.query), database)
                self.reply(status, render_compare(result), "text/html; charset=utf-8")
                return
            if parts.path == "/record":
                status, result = read_route("/replay/autolab/audit", parse_qs(parts.query), database)
                self.reply(status, render_record(result), "text/html; charset=utf-8")
                return
            if parts.path in INTERFACE_ROUTES and INTERFACES_AVAILABLE:
                from .interfaces import interfaces
                from .interfaces_page import render_interfaces
                result = interfaces(database.parent if database is not None else Path.cwd())
                if parts.path.endswith(".json"):
                    self.reply(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")
                else:
                    self.reply(200, render_interfaces(result), "text/html; charset=utf-8")
                return
            if parts.path in CONTRACT_ROUTES:
                from .contracts import interfaces as public_interfaces
                from .contracts_page import render_contracts
                result = public_interfaces(database.parent if database is not None else Path.cwd())
                if parts.path.endswith(".json"):
                    self.reply(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")
                else:
                    self.reply(200, render_contracts(result), "text/html; charset=utf-8")
                return
            if parts.path in ("/manage/inventory", "/manage/inventory.json"):
                result = inventory(database.parent if database is not None else Path.cwd())
                if parts.path.endswith(".json"):
                    self.reply(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")
                else:
                    self.reply(200, render_inventory(result), "text/html; charset=utf-8")
                return
            if parts.path in ("/manage", "/manage/status"):
                result = snapshot(database, serving=True)
                if parts.path == "/manage":
                    self.reply(200, render(result), "text/html; charset=utf-8")
                else:
                    self.reply(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")
                return
            if parts.path == "/":
                status, result = read_route("/replay/autolab/runs", parse_qs(parts.query), database)
                self.reply(status, render_runs(result), "text/html; charset=utf-8")
                return
            response = read_route(parts.path, parse_qs(parts.query), database)
            status, value = response or (404, {"error": "unknown route"})
            self.reply(status, json.dumps(value, ensure_ascii=False), "application/json; charset=utf-8")

        def log_message(self, format, *args):
            pass

        def reply(self, status, text, content_type):
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
