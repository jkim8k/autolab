"""Compose the experiment backend and physical framework for the CPU product.

The physical framework (ECO, RHUB) is optional: without the autolab_physical extension the
operator server has no room tools, and ECO cannot start. A run made from the basic edition
(a composition without a ``physical`` module) never reaches ECO or RHUB, even when the
extension is installed.

Each server process checks its caller with an access Gate before every tool call (see
autolab.access). In an open work directory nothing is checked.
"""

import importlib.util
import os

from .access import TOKEN_ENV, Denied, Gate
from .local_runs import RunError
from .mcp_calls import CallLog
from .mcp_transport import serve
from .operator import operator_tools
from .service import open_runs

OPERATOR_SERVER = "autolab-operations"
ECO_SERVER = "autolab-eco-skill"
ECO_ROBOTS = ("ranger_piper", "xarm")
PHYSICAL_ROLE = "physical"


def physical_installed():
    return importlib.util.find_spec("autolab_physical") is not None


def require_physical_run(work_dir, run_id):
    """Refuse a run that is not bound to a physical composition; return its view."""
    runs = open_runs(work_dir)
    view = runs.view(run_id)
    if PHYSICAL_ROLE not in runs.spec(run_id)["modules"]:
        raise RunError("run uses the basic edition: the robot MCP and message rooms are disabled for it")
    return view


def operator_server_tools(work_dir):
    """The exact tool table served by `autolab operator-mcp`."""
    tools = operator_tools(work_dir)
    if physical_installed():
        from autolab_physical.eco import human_tools
        tools.update(human_tools(work_dir / "room.sqlite", lambda run_id: require_physical_run(work_dir, run_id)))
    return tools


def sample_observation(_run_id, _robot):
    return {"kind": "synthetic", "visible_object": "book"}


def eco_server_tools(room_database, run_id, robot):
    """The exact tool table served by `autolab eco-mcp` for one run and robot."""
    from autolab_physical.eco import eco_tools
    return eco_tools(room_database, run_id, robot, sample_observation)


def _study(work_dir, run_id):
    try:
        return open_runs(work_dir).view(run_id)["study"]
    except (RunError, ValueError, OSError):
        return None


def operator_scope(work_dir):
    def scope_of(tool, arguments):
        if tool in ("run_launch", "run_submit"):
            return [("create", arguments.get("study"), None, None)]
        if tool == "run_history":
            study = arguments.get("study")
            return [("study", study, None, None)] if study else [("list", None, None, None)]
        if tool == "run_compare":
            return [("run", _study(work_dir, run), run, None) for run in (arguments.get("run_a"), arguments.get("run_b"))]
        if "run_id" in arguments:
            run = arguments["run_id"]
            return [("run", _study(work_dir, run), run, None)]
        if tool == "ui_status":
            return [("list", None, None, None)]
        return [("none", None, None, None)]

    return scope_of


def caller_token():
    return os.environ.get(TOKEN_ENV) or None


def serve_operator(work_dir, origin="operation", probe_id=None, token=None):
    gate = Gate(work_dir, OPERATOR_SERVER, token if token is not None else caller_token(), operator_scope(work_dir))
    log = CallLog(work_dir, OPERATOR_SERVER, origin=origin, probe_id=probe_id)
    serve(OPERATOR_SERVER, operator_server_tools(work_dir), log=log, gate=gate)


def serve_eco(work_dir, run_id, robot, origin="operation", probe_id=None, token=None):
    if not physical_installed():
        raise RunError("AutoLab-P extension is not installed: the robot MCP is not available")
    if robot not in ECO_ROBOTS:
        raise ValueError("unknown robot")
    study = require_physical_run(work_dir, run_id)["study"]
    gate = Gate(work_dir, ECO_SERVER, token if token is not None else caller_token(),
                lambda tool, arguments: [("run", study, run_id, robot)])
    # The whole process is bound to one run and robot: refuse to start for a caller outside it.
    if gate.mode == "enforced":
        gate.check("skill_observe", {})
    log = CallLog(work_dir, ECO_SERVER, origin=origin, run_id=run_id, robot_id=robot, probe_id=probe_id)
    serve(ECO_SERVER, eco_server_tools(work_dir / "room.sqlite", run_id, robot), log=log, gate=gate)
