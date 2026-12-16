"""Read-only inventory of the installed AutoLab code, MCP tools and support status.

Every table is generated from the installed modules. The tool tables are built by the
same functions that the stdio servers serve, so the page cannot list a tool that is
not served, and it cannot omit one that is.
"""

import ast
import hashlib
import importlib
import json
from datetime import datetime, timezone
from pathlib import Path

PACKAGES = (
    ("autolab", "AutoLab", "실험 조립·실행·수거·평가, 운영 MCP, 결과 웹 뷰"),
    ("autolab_physical", "AutoLab-P", "로봇별 관측·스킬 도구와 실행별 메시지 방(피지컬 확장)"),
)
# Only the composition root may join the experiment engine and the physical framework.
BOUNDARY_ALLOWED = {"autolab.integration"}
INVENTORY_RUN = "00000000-0000-0000-0000-000000000000"

TOOL_NOTES = {
    "recipe_catalog": ("recipe", "등록 프로필 2종(AutoLab·AutoLab-P)과 조립 해시 조회"),
    "run_plan": ("recipe", "등록 프로필의 조립과 조립 해시 계산(부작용 없음)"),
    "run_launch": ("run", "로컬 예제 경로: 기본 프로필로 CPU 실행. 검토 해시 계약 밖(검토 제출은 run_submit)"),
    "run_submit": ("run", "검토한 조립 해시가 등록 계획과 같을 때만 실행"),
    "run_status": ("run", "실행 상태 조회"),
    "run_collect": ("run", "Worker 결과 수거·봉인·평가 재시도"),
    "run_replay": ("run", "봉인된 증거 manifest 재생"),
    "run_history": ("run", "연구별 실행 이력"),
    "run_audit": ("run", "기록 무결성 검사"),
    "run_compare": ("run", "두 실행의 고정 모듈·과제 파일·식별자 비교(읽기 전용)"),
    "ui_plan": ("ui", "결과 웹 뷰 실행 명령과 URL 계획(프로세스를 시작하지 않음)"),
    "ui_status": ("ui", "관리 화면과 같은 상태 스냅숏"),
    "room_post": ("room", "실행 대화방에 메시지 기록(client_key 멱등)"),
    "room_read": ("room", "실행 대화방 읽기(수신자 필터)"),
    "skill_observe": ("skill", "자기 로봇의 관측 읽기 · CPU판은 합성 관측"),
}


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _imports(tree):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
    return names


def code_structure():
    packages, violations = [], []
    for package, product, role in PACKAGES:
        try:
            root = Path(importlib.import_module(package).__file__).resolve().parent
        except ImportError:
            continue  # AutoLab runs without the physical extension.
        modules = []
        for path in sorted(root.glob("*.py")):
            name = package if path.stem == "__init__" else f"{package}.{path.stem}"
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            doc = (ast.get_docstring(tree) or "").strip().splitlines()
            internal = sorted(item for item in _imports(tree)
                              if item.split(".")[0] in ("autolab", "autolab_physical"))
            crosses = [item for item in internal if item.split(".")[0] != package]
            if crosses and name not in BOUNDARY_ALLOWED:
                violations.append({"module": name, "imports": crosses})
            modules.append({"module": name, "summary": doc[0] if doc else None,
                            "lines": source.count("\n"), "sha256": _sha256(path),
                            "absolute_imports": internal, "crosses_boundary": crosses})
        data = sorted(str(item.relative_to(root)) for item in root.rglob("*")
                      if item.is_file() and item.suffix != ".py" and "__pycache__" not in item.parts)
        packages.append({"package": package, "product": product, "role": role,
                         "modules": modules, "data_files": data})
    return {"packages": packages,
            "boundary": {"rule": "autolab_physical은 autolab을 가져오지 않고, autolab에서는 "
                                  "autolab.integration만 autolab_physical을 가져온다.",
                         "allowed": sorted(BOUNDARY_ALLOWED), "violations": violations}}


def _tool_rows(tools):
    from .mcp_transport import tool_list

    rows = []
    for schema in tool_list(tools):
        kind, note = TOOL_NOTES.get(schema["name"], ("unknown", None))
        rows.append({"name": schema["name"], "kind": kind, "description": note,
                     "required": schema["inputSchema"]["required"],
                     "inputs": {key: value["type"] for key, value in schema["inputSchema"]["properties"].items()}})
    return rows


def mcp_servers(work_dir):
    """Build the served tool tables without starting a server or touching the work directory."""
    from .integration import (ECO_ROBOTS, ECO_SERVER, OPERATOR_SERVER, eco_server_tools, operator_server_tools,
                              physical_installed)

    from .mcp_calls import usage

    calls, transport, recording = usage(work_dir)
    servers = [{"server": OPERATOR_SERVER, "label": "운영 MCP", "command": "autolab operator-mcp --work-dir <dir>",
                "binding": "작업 디렉터리 하나 · 실행별 대화방은 run_id로 검사",
                "tools": _tool_rows(operator_server_tools(Path(work_dir)))}]
    # Without the AutoLab-P extension the operator server runs without room tools and ECO is absent.
    for robot in ECO_ROBOTS if physical_installed() else ():
        # ":memory:" keeps the inventory free of database files; the table is the served one.
        tools = eco_server_tools(":memory:", INVENTORY_RUN, robot)
        servers.append({"server": ECO_SERVER, "label": "로봇 MCP", "robot": robot,
                        "command": f"autolab robot-mcp --work-dir <dir> --run-id <run> --robot {robot}",
                        "binding": f"실행 하나와 로봇 {robot}에 결속",
                        "tools": _tool_rows(tools)})
    for server in servers:
        key = (server["server"], server.get("robot"))
        for tool in server["tools"]:
            seen = calls.get(key + (tool["name"],))
            if recording == "unreadable":
                tool["usage"] = {"state": "log_unavailable", "calls": None, "by_origin": None, "last_ok": None,
                                 "last_error": None}
            elif seen is None:
                tool["usage"] = {"state": "never_called", "calls": 0, "by_origin": {"operation": 0, "probe": 0},
                                 "last_ok": None, "last_error": None}
            else:
                tool["usage"] = {k: seen[k] for k in ("state", "calls", "by_origin", "last_ok", "last_error")}
        server["transport_errors"] = transport.get(key, {"count": 0, "last": None})
    skills = sorted({tool["name"] for server in servers for tool in server["tools"] if tool["kind"] == "skill"})
    return servers, skills


def _resolve(reference):
    module, _, attribute = reference.partition(":")
    value = importlib.import_module(module)
    for part in attribute.split("."):
        value = getattr(value, part)
    return value


def support_matrix():
    path = Path(__file__).resolve().parent / "data" / "support.json"
    if not path.is_file():  # without the internal review table, the public support scope is shown
        from .contracts import support_scope
        return support_scope()
    matrix = json.loads(path.read_text(encoding="utf-8"))
    matrix["bundled"] = True
    for item in matrix["items"]:
        missing = []
        for reference in item["code"]:
            try:
                _resolve(reference)
            except (ImportError, AttributeError):
                missing.append(reference)
        item["code_missing"] = missing
    counts = {}
    for item in matrix["items"]:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    matrix["counts"] = counts
    matrix["sha256"] = _sha256(path)
    return matrix


def inventory(work_dir):
    from .management import installed_version

    from .mcp_calls import usage

    servers, skills = mcp_servers(work_dir)
    recording = usage(work_dir)[2]
    return {"schema": "autolab.inventory.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "version": installed_version(), "code": code_structure(),
            "mcp": {"servers": servers, "skills": skills, "recording": recording,
                    "unsupported_skills_note": "스킬은 skill_observe(합성 관측) 하나뿐이다. "
                                               "로봇 동작 스킬은 미지원이다."},
            "support": support_matrix()}
