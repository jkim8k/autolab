"""Read-only inventory and observed connections for the AutoLab console."""

import importlib.metadata
import importlib.util
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .local_runs import LocalRuns, RunError


RECENT_LIMIT = 10


def installed_version():
    # Python 3.8 does not provide tomllib. Read the source checkout's release field first.
    project = Path(__file__).resolve().parent.parent / "pyproject.toml"
    if project.is_file():
        in_project = False
        for line in project.read_text(encoding="utf-8").splitlines():
            if line.startswith("["):
                in_project = line.strip() == "[project]"
            if in_project and line.startswith("version = "):
                return line.split("=", 1)[1].strip().strip('"')
    try:
        return importlib.metadata.version("autolab")
    except importlib.metadata.PackageNotFoundError:
        return None


def probe(database, query, parameters=()):
    if not database.is_file():
        return "missing", None
    try:
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as db:
            return "readable", db.execute(query, parameters).fetchone()
    except sqlite3.Error:
        return "unavailable", None


def probe_evidence(probe_status, run_id, server):
    """The latest probe's result for one MCP server and the given run, or None when it says nothing.

    Only a complete, fresh cycle of the same run counts; a stale or interrupted cycle leaves the
    connection unchecked. Registration and calls are reported separately by the caller.
    """
    if not probe_status or run_id is None or probe_status["run_id"] != run_id:
        return None
    checks = [c for c in probe_status["checks"] if c["name"] == server or c["name"].startswith(server + ":")]
    states = {c["state"] for c in checks}
    if not checks or "unchecked" in states:
        return None
    if states == {"not_applicable"}:
        state = "not_applicable"
    elif states <= {"verified", "not_applicable"}:
        state = "probe_verified"
    else:
        state = "probe_failed"
    return {"state": state, "probe_id": probe_status["probe_id"], "checked_at": probe_status["checked_at"],
            "run_id": run_id, "checks": [c["name"] for c in checks], "anchor": "#mcp-probe"}


def mcp_usage(work_dir, calls, recording="ok"):
    """Per server: registered tools (served table) and recorded calls by origin, kept apart.

    When the call log cannot be read, calls is None: no calls observed and calls not readable differ.
    """
    from .inventory import mcp_servers

    result = {}
    for server in mcp_servers(work_dir)[0]:
        entry = result.setdefault(server["server"], {"registered": 0, "recording": recording,
                                                     "calls": None if recording == "unreadable"
                                                     else {"operation": 0, "probe": 0}})
        entry["registered"] += len(server["tools"])
        if entry["calls"] is None:
            continue
        for (name, robot, _), seen in calls.items():
            if name == server["server"] and robot == server.get("robot"):
                for origin, count in seen["by_origin"].items():
                    entry["calls"][origin] = entry["calls"].get(origin, 0) + count
    return result


def snapshot(database, *, serving=False):
    version = installed_version()
    physical = importlib.util.find_spec("autolab_physical") is not None
    current, pins, evidence, recent = None, [], "waiting", []
    core = "missing"
    if database.is_file():
        try:
            store = LocalRuns(database, read_only=True)
            run_id, spec = store.latest_composition()
            core = "readable"
            recent = [{"run_id": view["run_id"], "study": view["study"], "slot": view["slot"],
                       "collection": view["collection"],
                       "official": (view["verdict"] or {}).get("official"),
                       "sealed": view["evidence_digest"] is not None}
                      for view in store.history(None, RECENT_LIMIT)]
            if run_id is not None:
                current = store.view(run_id)
                pins = [{"role": role, "ref": pin["ref"], "interface": pin["interface_version"],
                         "sha256": pin["artifact"]["sha256"]}
                        for role, pin in sorted(spec["modules"].items())]
                if current["evidence_digest"]:
                    try:
                        store.replay(run_id)
                        evidence = "verified"
                    except (RunError, sqlite3.Error, ValueError):
                        evidence = "unavailable"
        except (RunError, sqlite3.Error, ValueError, KeyError):
            core = "unavailable"
    run_id = current["run_id"] if current else None
    mock_run = bool(current and (current.get("runner") or {}).get("mode") == "mock")
    if mock_run:
        # The run went through the mock GPU lane: its receipt is the mock worker's completed report.
        attempt = current["runner"].get("attempt")
        worker, receipt = probe(database.with_name("mock-worker.sqlite"),
                                "SELECT digest FROM reports WHERE run_id = ? AND attempt = ?", (run_id, attempt))
    else:
        worker, receipt = probe(database.with_name("worker.sqlite"),
                                "SELECT digest FROM invocations WHERE run_id = ?", (run_id,))
    room, messages = probe(database.with_name("room.sqlite"),
                           "SELECT count(*) FROM messages WHERE run_id = ?", (run_id,))
    worker_link = ("verified" if receipt[0] == current["composition_digest"] else "mismatch") if receipt and current else worker
    if worker_link == "readable":
        worker_link = "waiting"
    count = messages[0] if messages and current else None

    def module(key, name, state, description, module_version=version):
        return {"id": key, "name": name, "version": module_version, "state": state, "description": description}

    modules = [
        module("asci", "실험 운영 코어", core, "실험 조립 · 실행 원장 · 수거"),
        module("worker", "Mock GPU Worker (mock)" if mock_run else "CPU Worker", worker_link,
               "최근 실행의 기동 기록과 조립 해시" + (" · 모의 레인, 실제 GPU 아님" if mock_run else "")),
        module("evidence", "Evidence Store", evidence, "봉인 파일 해시와 판정의 입력"),
        module("mori", "결과 웹 뷰", "serving" if serving else "unchecked", "로컬 결과·관리 화면을 제공하는 읽기 서버"),
        module("eco", "로봇 관측", "installed" if physical else "missing", "로봇별 관측 · 스킬 도구", version if physical else None),
        module("rhub", "메시지 방", room, "최근 실행의 메시지 저장소", version if physical else None),
        module("operator-mcp", "운영 MCP", "unchecked", "로컬 stdio · 실험 운영 도구"),
        module("eco-mcp", "로봇 MCP", "unchecked" if physical else "missing",
               "로컬 stdio · 실행과 로봇에 결속", version if physical else None),
    ]
    connections = [
        {"from": "operator-mcp", "to": "asci", "contract": "계획 · 실행 · 수거", "state": "unchecked"},
        {"from": "asci", "to": "worker", "contract": "조립 해시 · 실행 영수증", "state": worker_link},
        {"from": "asci", "to": "evidence", "contract": "증거 봉인 · 평가", "state": evidence},
        {"from": "worker", "to": "evidence", "contract": "수거된 Worker 파일", "state": evidence},
        {"from": "evidence", "to": "mori", "contract": "검증된 결과 조회", "state": evidence},
        {"from": "eco-mcp", "to": "eco", "contract": "로봇별 스킬", "state": "unchecked" if physical else "missing"},
        {"from": "eco", "to": "rhub", "contract": "실행의 메시지 방", "state": "recorded" if count else room if room != "readable" else "waiting"},
    ]
    from .integration import ECO_SERVER, OPERATOR_SERVER
    from .mcp_calls import usage
    from .mcp_probe import status as probe_status

    probe_result = probe_status(database.parent)
    calls_seen, _, recording = usage(database.parent)
    usage_by_server = mcp_usage(database.parent, calls_seen, recording)
    by_id = {item["id"]: item for item in modules}
    for module_id, edge, server in (("operator-mcp", ("operator-mcp", "asci"), OPERATOR_SERVER),
                                    ("eco-mcp", ("eco-mcp", "eco"), ECO_SERVER)):
        if module_id == "eco-mcp" and not physical:
            continue
        evidence = probe_evidence(probe_result, run_id, server)
        link = next(c for c in connections if (c["from"], c["to"]) == edge)
        link["usage"] = usage_by_server.get(server, {"registered": 0, "recording": recording,
                                                     "calls": None if recording == "unreadable"
                                                     else {"operation": 0, "probe": 0}})
        link["evidence"] = evidence
        if evidence:
            link["state"] = evidence["state"]
            by_id[module_id]["state"] = evidence["state"]

    from .lane import read_snapshot
    try:
        lane = read_snapshot(database.with_name("lane.sqlite"))
    except sqlite3.Error:
        lane = {"mode": "mock", "unreadable": True}

    from .access import listing
    try:
        access = listing(database.parent)
    except sqlite3.Error:
        access = {"policy": "unreadable", "grants": []}

    return {"schema": "autolab.management.v1",
            "access": access,
            "mock_lane": lane,
            "mcp_probe": probe_result,
            "mcp_recording": recording,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "version": version,
            "modules": modules, "connections": connections, "latest_run": current, "recent_runs": recent,
            "latest_room_messages": count, "pins": pins}
