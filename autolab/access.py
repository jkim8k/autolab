"""Local caller grants for the MCP servers: who may call which tool, for which study, run and robot.

A work directory is either *open* (no access.sqlite: local demo, every caller allowed, shown as
such in the console) or *enforced* (``autolab grant init`` was run). In an enforced work
directory every MCP server needs a caller token, passed in the environment variable
AUTOLAB_CALLER_TOKEN, never on the command line. The token is shown once when it is issued;
only its SHA-256 is stored.

A grant names its caller, the tools it may call, and its scope: studies, runs and robots.
``*`` must be written explicitly to allow everything in one dimension. A call is checked
before the tool runs, so a refused call changes no experiment record. Expiry and revocation
are checked on every call, not only at start.
"""

import hashlib
import json
import math
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

ACCESS = "access.sqlite"
# Tools are granted per server, so a tool name both servers serve (room_post, room_read) is
# granted on each separately.
SERVERS = ("autolab-operations", "autolab-eco-skill")
TOKEN_ENV = "AUTOLAB_CALLER_TOKEN"
SCHEMA = """
CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY CHECK (id = 1), mode TEXT NOT NULL, since REAL NOT NULL);
CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL UNIQUE, caller TEXT NOT NULL,
    tools TEXT NOT NULL, studies TEXT NOT NULL, runs TEXT NOT NULL, robots TEXT NOT NULL,
    issued_at REAL NOT NULL, expires_at REAL NOT NULL, revoked_at REAL
);
"""


class Denied(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _names(values, what, required=False):
    """An explicit list; empty means none, ``*`` means all and must be written out."""
    values = sorted(set(values or ()))
    if any(not isinstance(v, str) or not v for v in values):
        raise ValueError(f"grant {what} names must be nonempty strings")
    if required and not values:
        raise ValueError(f"grant needs at least one {what} (use * explicitly for all)")
    return values


def policy(work_dir):
    path = Path(work_dir) / ACCESS
    if not path.is_file():
        return "open"
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        row = db.execute("SELECT mode FROM policy WHERE id = 1").fetchone()
    return row[0] if row else "open"


def init(work_dir):
    Path(work_dir).mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(Path(work_dir) / ACCESS)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO policy VALUES (1, 'enforced', ?)", (time.time(),))
    return {"policy": policy(work_dir)}


def issue(work_dir, caller, tools, studies, runs, robots, ttl_seconds, now=None):
    if policy(work_dir) != "enforced":
        raise ValueError("run `autolab grant init` before issuing grants")
    if not caller:
        raise ValueError("grant needs a caller name")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)) \
            or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be a finite positive number of seconds")
    tools, studies, runs, robots = (_names(tools, "tool", required=True), _names(studies, "study"),
                                    _names(runs, "run"), _names(robots, "robot"))
    for tool in tools:
        server, _, name = tool.partition(":")
        if tool != "*" and (not name or server not in SERVERS):
            raise ValueError(f"tool {tool!r} must name its server: one of {', '.join(SERVERS)} as SERVER:TOOL, "
                             "SERVER:* or *")
    if not (studies or runs):
        raise ValueError("grant needs at least one study or run (use * explicitly for all)")
    now = time.time() if now is None else now
    token, grant_id = secrets.token_urlsafe(32), secrets.token_hex(8)
    with closing(sqlite3.connect(Path(work_dir) / ACCESS)) as db, db:
        db.execute("INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                   (grant_id, _digest(token), caller, json.dumps(tools), json.dumps(studies), json.dumps(runs),
                    json.dumps(robots), now, now + ttl_seconds))
    return {"grant_id": grant_id, "caller": caller, "token": token, "env": TOKEN_ENV, "tools": tools,
            "studies": studies, "runs": runs, "robots": robots, "expires_at": now + ttl_seconds,
            "note": "the token is shown only now; only its SHA-256 is stored"}


def revoke(work_dir, grant_id, now=None):
    with closing(sqlite3.connect(Path(work_dir) / ACCESS)) as db, db:
        changed = db.execute("UPDATE grants SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
                             (time.time() if now is None else now, grant_id)).rowcount
    if not changed and grant_id not in {g["grant_id"] for g in listing(work_dir)["grants"]}:
        raise ValueError("unknown grant")
    return {"grant_id": grant_id, "revoked": True}


def listing(work_dir, now=None):
    mode = policy(work_dir)
    if mode == "open":
        return {"policy": mode, "grants": []}
    now = time.time() if now is None else now
    path = Path(work_dir) / ACCESS
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM grants ORDER BY issued_at").fetchall()
    grants = []
    for row in rows:
        item = {key: row[key] for key in ("grant_id", "caller", "issued_at", "expires_at", "revoked_at")}
        item.update({key: json.loads(row[key]) for key in ("tools", "studies", "runs", "robots")})
        item["state"] = "revoked" if row["revoked_at"] else "expired" if row["expires_at"] <= now else "active"
        grants.append(item)
    return {"policy": mode, "grants": grants}


def _allowed(values, value):
    return "*" in values or value in values


def _tool_allowed(tools, server, tool):
    return "*" in tools or f"{server}:*" in tools or f"{server}:{tool}" in tools


class Gate:
    """Checks one server process's caller before each tool call.

    ``scope_of(tool, arguments)`` returns the scopes the call touches, each a tuple
    (kind, study, run_id, robot):

    - none: touches no study or run (catalog, plan, UI address)
    - create: makes a run in ``study``; the study must be granted
    - study: reads one study; the study must be granted
    - run: uses ``run_id``; the run or its study must be granted
    - list: reads across studies; the grant must hold ``*`` for runs or studies

    A robot, when given, must be granted too. In an open work directory nothing is checked.
    """

    def __init__(self, work_dir, server, token, scope_of, clock=time.time):
        self.work_dir, self.server, self.scope_of, self.clock = Path(work_dir), server, scope_of, clock
        self.digest = _digest(token) if token else None
        self.mode = "open"
        self.caller = None
        self._refresh()

    def _refresh(self):
        """Read the policy again. Enforcement applies to an open session at once; it never lapses."""
        try:
            current = policy(self.work_dir)
        except sqlite3.Error:
            current = "unreadable"
        if self.mode == "enforced" and current != "enforced":
            raise Denied("policy_changed", "access policy is no longer readable as enforced; restart with a grant")
        if current == "unreadable":
            raise Denied("policy_unreadable", "access policy cannot be read")
        if current == "enforced":
            self.mode = "enforced"
            self.caller = self._grant()["caller"]

    def _grant(self):
        if self.digest is None:
            raise Denied("no_token", f"this work directory requires a caller token in {TOKEN_ENV}")
        path = self.work_dir / ACCESS
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM grants WHERE token_sha256 = ?", (self.digest,)).fetchone()
        if row is None:
            raise Denied("unknown_token", "caller token is not granted")
        if row["revoked_at"] is not None:
            raise Denied("revoked", "caller grant was revoked")
        if row["expires_at"] <= self.clock():
            raise Denied("expired", "caller grant has expired")
        return {key: json.loads(row[key]) if key in ("tools", "studies", "runs", "robots") else row[key]
                for key in row.keys()}

    def check(self, tool, arguments):
        self._refresh()
        if self.mode != "enforced":
            return None
        grant = self._grant()
        who = grant["caller"]
        if not _tool_allowed(grant["tools"], self.server, tool):
            raise Denied("tool_out_of_scope", f"caller {who} may not call {self.server}:{tool}")
        for kind, study, run_id, robot in self.scope_of(tool, arguments):
            if kind in ("create", "study") and not _allowed(grant["studies"], study):
                raise Denied("study_out_of_scope", f"caller {who} may not use this study")
            if kind == "run" and not (_allowed(grant["runs"], run_id) or _allowed(grant["studies"], study)):
                raise Denied("run_out_of_scope", f"caller {who} may not use this run")
            if kind == "list" and not ("*" in grant["runs"] or "*" in grant["studies"]):
                raise Denied("run_out_of_scope", f"caller {who} may not read runs outside its scope")
            if robot is not None and not _allowed(grant["robots"], robot):
                raise Denied("robot_out_of_scope", f"caller {who} may not act as {robot}")
        return who
