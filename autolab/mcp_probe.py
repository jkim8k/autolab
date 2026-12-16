"""Connection probe: start each stdio server, list its tools, make one fixed call, record the result.

The probe writes only to the call log. Its fixed calls read (run_audit) or observe (skill_observe);
neither changes runs, worker, room or evidence.
"""

import json
import os
import subprocess
import sys
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .mcp_calls import LogUnreadable, connect, read_rows, run_identifier, utc_now

STALE = timedelta(seconds=120)
TIMEOUT = 10
PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def eco_applicability(work_dir, run_id):
    """None when ECO applies to the run; otherwise why it does not (not a connection error)."""
    from .integration import PHYSICAL_ROLE, physical_installed
    from .local_runs import RunError
    from .service import open_runs

    if not physical_installed():
        return "extension_missing"
    try:
        modules = open_runs(work_dir).spec(run_id)["modules"]
    except (RunError, ValueError, KeyError, OSError):
        return None  # an unknown run is a real failure: let the server report it
    return None if PHYSICAL_ROLE in modules else "basic_edition"


def checks(work_dir, run_id):
    from .integration import ECO_ROBOTS, ECO_SERVER, OPERATOR_SERVER

    yield (OPERATOR_SERVER, ["operator-mcp", "--work-dir", str(work_dir)],
           "run_audit", {"run_id": run_id},
           lambda value: value.get("run_id") == run_id and value.get("integrity") == "verified")
    for robot in ECO_ROBOTS:
        yield (f"{ECO_SERVER}:{robot}",
               ["eco-mcp", "--work-dir", str(work_dir), "--run-id", run_id, "--robot", robot],
               "skill_observe", {},
               lambda value, robot=robot: value.get("run_id") == run_id and value.get("robot") == robot)


def check_server(argv, tool, arguments, accept, probe_id):
    """Return (state, tools, problem) for one server process."""
    frames = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "autolab-probe", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
    ]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(PACKAGE_ROOT), os.environ.get("PYTHONPATH")])),
           "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-B", "-m", "autolab", *argv, "--origin", "probe", "--probe-id", probe_id]
    try:
        result = subprocess.run(command, input="".join(json.dumps(f) + "\n" for f in frames),
                                capture_output=True, text=True, timeout=TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return "unavailable", None, "timeout"
    if result.returncode != 0:
        return "unavailable", None, "exited"
    try:
        replies = {reply["id"]: reply for reply in map(json.loads, result.stdout.splitlines())}
        tools = len(replies[1]["result"]["tools"])
        call = replies[2]["result"]
        if replies[0]["result"]["protocolVersion"] != "2024-11-05":
            return "unavailable", tools, "handshake"
        if call.get("isError"):
            return "unavailable", tools, "call_error"
        value = json.loads(call["content"][0]["text"])
    except (ValueError, KeyError, TypeError, IndexError):
        return "unavailable", None, "protocol"
    return ("verified", tools, None) if accept(value) else ("unavailable", tools, "binding_mismatch")


def _row(db, probe_id, phase, run_id, name=None, state=None, tools=None, checked_tool=None, problem=None):
    db.execute("""INSERT INTO probes (probe_id, phase, run_id, name, state, tools, checked_tool, problem, at)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (probe_id, phase, run_id, name, state, tools, checked_tool, problem, utc_now()))


def probe(work_dir, run_id, *, check=check_server):
    work_dir = Path(work_dir).resolve()
    run_id = run_identifier(run_id)
    if run_id is None:
        raise ValueError("probe needs a run UUID")
    probe_id = str(uuid.uuid4())
    with closing(connect(work_dir)) as db, db:
        _row(db, probe_id, "start", run_id)
    skip = eco_applicability(work_dir, run_id)
    for name, argv, tool, arguments, accept in checks(work_dir, run_id):
        if skip and argv[0] == "eco-mcp":
            # A disabled or absent interface is not applicable, not a failed connection: no process starts.
            state, tools, problem = "not_applicable", None, skip
        else:
            state, tools, problem = check(argv, tool, arguments, accept, probe_id)
        with closing(connect(work_dir)) as db, db:
            _row(db, probe_id, "server", run_id, name, state, tools, tool, problem)
    with closing(connect(work_dir)) as db, db:
        _row(db, probe_id, "end", run_id)
    # The caller gets its own cycle, even when another probe started later.
    return status(work_dir, probe_id=probe_id)


def expected_names():
    from .integration import ECO_ROBOTS, ECO_SERVER, OPERATOR_SERVER

    return [OPERATOR_SERVER] + [f"{ECO_SERVER}:{robot}" for robot in ECO_ROBOTS]


def _checks(names, problem, state):
    return [{"name": name, "state": state, "observed": None, "tools": None, "checked_tool": None,
             "problem": problem} for name in names]


def status(work_dir, now=None, probe_id=None):
    """One probe cycle: the given probe_id, or else the latest start (the UI's view).

    cycle_state is the verdict for the whole cycle: verified only when the end row exists,
    every server reported and every server verified. In an incomplete cycle no check is
    reported as verified; the server's own result stays visible as `observed`.
    """
    now = now or datetime.now(timezone.utc)
    try:
        names = expected_names()
    except ImportError:
        return None
    try:
        rows = read_rows(work_dir, "probes")
    except LogUnreadable:
        return {"run_id": None, "probe_id": probe_id, "checked_at": None, "complete": False,
                "cycle_state": "unavailable", "checks": _checks(names, "log_unreadable", "unavailable")}
    starts = [row for row in rows if row["phase"] == "start"
              and (probe_id is None or row["probe_id"] == probe_id)]
    if not starts:
        return {"run_id": None, "probe_id": probe_id, "checked_at": None, "complete": False,
                "cycle_state": "unchecked", "checks": _checks(names, "no_record", "unchecked")}
    latest = starts[-1]
    cycle = [row for row in rows if row["probe_id"] == latest["probe_id"]]
    ended = [row for row in cycle if row["phase"] == "end"]
    servers = {row["name"]: row for row in cycle if row["phase"] == "server"}
    complete = bool(ended) and set(servers) >= set(names)
    checked_at = (ended[-1] if ended else latest)["at"]
    stale = now - datetime.fromisoformat(checked_at) > STALE
    result = []
    for name in names:
        row = servers.get(name)
        observed = row["state"] if row else None
        if stale:
            entry = {"state": "unchecked", "problem": "stale"}
        elif not complete:
            entry = {"state": "unavailable", "problem": "incomplete_cycle" if row else "interrupted"}
        else:
            entry = {"state": row["state"], "problem": row["problem"]}
        result.append({"name": name, "observed": observed, "tools": row["tools"] if row else None,
                       "checked_tool": row["checked_tool"] if row else None, **entry})
    if stale:
        cycle_state = "unchecked"
    elif not complete:
        cycle_state = "incomplete"
    else:
        applied = [c for c in result if c["state"] != "not_applicable"]
        cycle_state = "verified" if applied and all(c["state"] == "verified" for c in applied) else "failed"
    return {"run_id": latest["run_id"], "probe_id": latest["probe_id"], "checked_at": checked_at,
            "complete": complete, "cycle_state": cycle_state, "checks": result}


def start_periodic(work_dir, interval):
    """Probe the latest run every interval seconds on a daemon thread (MORI --probe-interval)."""
    import threading

    from .local_runs import LocalRuns, RunError

    if interval < 10:
        raise ValueError("probe interval must be at least 10 seconds")
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            database = Path(work_dir) / "runs.sqlite"
            try:
                if database.is_file():
                    run_id, _ = LocalRuns(database, read_only=True).latest_composition()
                    if run_id:
                        probe(work_dir, run_id)
            except (OSError, ValueError, RunError, Exception):  # a failed cycle stays visible as its rows
                pass
            stop.wait(interval)

    threading.Thread(target=loop, name="autolab-mcp-probe", daemon=True).start()
    return stop
