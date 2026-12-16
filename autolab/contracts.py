"""Public support scope and interface table, checked against the installed code and the shipped tests.

The table lives in ``data/public_scope.json``. Every code reference ``module:Name.attr`` is found in the
module's source with ``ast`` (nothing is imported or run), and every test reference
``tests/FILE::Class::method`` in the test file. Live evidence comes from the work directory: served
tool registrations, recorded calls by origin, the latest connection probe and the ledger stores.
Registration is never counted as a call.
"""

import ast
import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "public_scope.json"
STATES = ("implemented", "partial", "unsupported")


def load():
    return json.loads(DATA.read_text(encoding="utf-8"))


def _defined(tree, dotted):
    nodes = tree.body
    for part in dotted.split("."):
        found = [node for node in nodes if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == part]
        if not found:
            return False
        nodes = found[0].body
    return True


def code_state(reference):
    """found, missing, or extension_missing (the module belongs to an extension that is not installed)."""
    module, _, name = reference.partition(":")
    try:
        spec = importlib.util.find_spec(module)
    except ModuleNotFoundError:
        spec = None
    if spec is None or not spec.origin:
        return "extension_missing" if module.split(".")[0] != "autolab" else "missing"
    tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
    return "found" if _defined(tree, name) else "missing"


def tests_dir():
    candidate = Path(__file__).resolve().parent.parent / "tests"
    return candidate if candidate.is_dir() else None


def test_state(reference, directory):
    """found, missing, or not_shipped (the install has no test files; they ship in the source archive)."""
    if directory is None:
        return "not_shipped"
    path, _, name = reference.partition("::")
    target = directory / Path(path).name
    if not target.is_file():
        return "missing"
    return "found" if _defined(ast.parse(target.read_text(encoding="utf-8")), name.replace("::", ".")) else "missing"


def _store_state(work_dir, store):
    from .management import probe

    state, _ = probe(Path(work_dir) / store, "SELECT 1")
    return state


def _observe(row, work_dir, served, calls, probe_status, recording="ok"):
    rule = row.get("observe")
    if not rule:
        return None
    if "store" in rule:
        return {"kind": "store", "store": rule["store"], "state": _store_state(work_dir, rule["store"])}
    if rule.get("view"):
        return {"kind": "view"}
    if rule.get("probe"):
        if probe_status is None:
            return {"kind": "probe", "state": "not_applicable", "run_id": None, "checked_at": None}
        return {"kind": "probe", "state": probe_status["cycle_state"], "run_id": probe_status["run_id"],
                "checked_at": probe_status["checked_at"]}
    wanted = {"operator": ("operator",), "robot": ("robot",), "any": ("operator", "robot")}[rule["server"]]
    registered = {}
    # An unreadable call log gives no call counts (None), never zero; registrations stay.
    by_origin = None if recording == "unreadable" else {"operation": 0, "probe": 0}
    for server in served:
        if server["role"] not in wanted:
            continue
        for tool in server["tools"]:
            if tool["name"] in rule["tools"]:
                registered[tool["name"]] = registered.get(tool["name"], 0) + 1
        for (name, robot, tool_name), entry in (calls.items() if by_origin is not None else ()):
            if name == server["server"] and robot == server.get("robot") and tool_name in rule["tools"]:
                for origin, count in entry["by_origin"].items():
                    by_origin[origin] = by_origin.get(origin, 0) + count
    return {"kind": "mcp", "tools": rule["tools"],
            "registered": {name: registered.get(name, 0) for name in rule["tools"]},
            "recording": recording, "calls": by_origin}


def interfaces(work_dir):
    from .integration import OPERATOR_SERVER
    from .inventory import mcp_servers
    from .mcp_calls import usage
    from .mcp_probe import status

    table = load()
    directory = tests_dir()
    servers, _ = mcp_servers(work_dir)
    served = [{**server, "role": "operator" if server["server"] == OPERATOR_SERVER else "robot"} for server in servers]
    calls, _, recording = usage(work_dir)
    probe_status = status(work_dir)
    rows = []
    for row in table["interfaces"]:
        rows.append({**row,
                     "code_state": {ref: code_state(ref) for ref in row["code"]},
                     "test_state": {ref: test_state(ref, directory) for ref in row["tests"]},
                     "observed": _observe(row, work_dir, served, calls, probe_status, recording)})
    return {"schema": "autolab.interfaces.public.v1",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "basis": table["basis"], "units": table["units"], "recording": recording,
            "tests_shipped": directory is not None,
            "sha256": hashlib.sha256(DATA.read_bytes()).hexdigest(), "rows": rows}


def support_scope():
    """The public support table in the inventory's support format, with code and tests per item."""
    table = load()
    by_id = {row["id"]: row for row in table["interfaces"]}
    directory = tests_dir()
    items, counts = [], {}
    for item in table["scope"]:
        code = [ref for key in item["interfaces"] for ref in by_id[key]["code"]]
        tests = [ref for key in item["interfaces"] for ref in by_id[key]["tests"]]
        items.append({"id": item["id"], "title": item["title"], "state": item["state"], "note": item["note"],
                      "interfaces": item["interfaces"], "code": code, "tests": tests,
                      "code_missing": [ref for ref in code if code_state(ref) == "missing"],
                      "tests_missing": [ref for ref in tests if test_state(ref, directory) == "missing"]})
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    return {"schema": "autolab.support.public.v1", "bundled": True, "kind": "public", "basis": table["basis"],
            "items": items, "counts": counts, "sha256": hashlib.sha256(DATA.read_bytes()).hexdigest()}
