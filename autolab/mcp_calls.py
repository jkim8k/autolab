"""Local record of MCP tool calls and transport errors, without arguments or responses."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

CALLS = "mcp-calls.sqlite"
UNWRITABLE = "mcp-calls.unwritable"
TOOL_CODES = frozenset({"invalid_arguments", "run_error", "store_error", "denied"})
TRANSPORT_CODES = frozenset({"parse_error", "invalid_request", "not_initialized", "method_not_found", "unknown_tool"})
ORIGINS = frozenset({"operation", "probe"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('tool', 'transport')),
    server_id TEXT NOT NULL, run_id TEXT, robot_id TEXT, tool_name TEXT,
    called_at TEXT NOT NULL, outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'error')),
    error_code TEXT, origin TEXT NOT NULL, probe_id TEXT
);
CREATE TABLE IF NOT EXISTS probes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    probe_id TEXT NOT NULL, phase TEXT NOT NULL CHECK (phase IN ('start', 'server', 'end')),
    run_id TEXT NOT NULL, name TEXT, state TEXT, tools INTEGER, checked_tool TEXT, problem TEXT,
    at TEXT NOT NULL
);
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_identifier(value):
    """Keep a run ID only if it is a UUID, so caller-supplied text never lands in the log."""
    try:
        return str(UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def connect(work_dir):
    db = sqlite3.connect(Path(work_dir) / CALLS, timeout=10)
    db.executescript(SCHEMA)
    return db


class CallLog:
    """Writes one row per tools/call or transport error. A failed write never changes a response."""

    def __init__(self, work_dir, server_id, *, origin="operation", run_id=None, robot_id=None, probe_id=None):
        if origin not in ORIGINS:
            raise ValueError("unknown call origin")
        self.work_dir = Path(work_dir)
        self.server_id, self.origin = server_id, origin
        self.run_id, self.robot_id = run_identifier(run_id), robot_id
        self.probe_id = run_identifier(probe_id)
        self.failed = False

    def _write(self, kind, tool_name, outcome, error_code, run_id):
        try:
            with closing(connect(self.work_dir)) as db, db:
                db.execute("""INSERT INTO calls (kind, server_id, run_id, robot_id, tool_name, called_at,
                                                 outcome, error_code, origin, probe_id)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (kind, self.server_id, run_id, self.robot_id, tool_name, utc_now(),
                            outcome, error_code, self.origin, self.probe_id))
        except (sqlite3.Error, OSError):
            self.failed = True
            try:
                (self.work_dir / UNWRITABLE).write_text(utc_now() + "\n", encoding="utf-8")
            except OSError:
                pass

    def tool(self, tool_name, error_code=None, run_id=None):
        if error_code is not None and error_code not in TOOL_CODES:
            raise ValueError("unknown tool error code")
        self._write("tool", tool_name, "error" if error_code else "ok", error_code,
                    run_identifier(run_id) or self.run_id)

    def transport(self, error_code):
        if error_code not in TRANSPORT_CODES:
            raise ValueError("unknown transport error code")
        self._write("transport", None, "error", error_code, self.run_id)


class LogUnreadable(Exception):
    """The call log exists but cannot be read; only MCP evidence is affected."""


def read_rows(work_dir, table):
    path = Path(work_dir) / CALLS
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if db.execute("SELECT name FROM sqlite_master WHERE name = ?", (table,)).fetchone() is None:
                return []
            return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY seq")]
    except sqlite3.Error as error:
        raise LogUnreadable(str(error)) from error


def usage(work_dir):
    """Per (server, robot, tool): last success, last error and state, judged by sequence, not time.

    Returns (tools, transport, recording) with recording ok, unwritable or unreadable.
    """
    tools, transport = {}, {}
    try:
        rows = read_rows(work_dir, "calls")
    except LogUnreadable:
        return {}, {}, "unreadable"
    for row in rows:
        server = (row["server_id"], row["robot_id"])
        if row["kind"] == "transport":
            entry = transport.setdefault(server, {"count": 0, "last": None})
            entry["count"] += 1
            entry["last"] = {"seq": row["seq"], "at": row["called_at"], "code": row["error_code"], "origin": row["origin"]}
            continue
        entry = tools.setdefault(server + (row["tool_name"],),
                                 {"calls": 0, "by_origin": {"operation": 0, "probe": 0},
                                  "last_ok": None, "last_error": None, "last_seq": 0})
        entry["calls"] += 1
        entry["by_origin"][row["origin"]] = entry["by_origin"].get(row["origin"], 0) + 1
        point = {"seq": row["seq"], "at": row["called_at"], "origin": row["origin"]}
        if row["outcome"] == "ok":
            entry["last_ok"] = point
        else:
            entry["last_error"] = {**point, "code": row["error_code"]}
        entry["last_seq"] = row["seq"]
    for entry in tools.values():
        last_error = entry["last_error"]
        entry["state"] = ("recent_error" if last_error and last_error["seq"] == entry["last_seq"]
                          else "recent_success")
    return tools, transport, "unwritable" if (Path(work_dir) / UNWRITABLE).is_file() else "ok"
