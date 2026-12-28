"""AutoLab-P MCP server: 20 tools over stdio JSON-RPC 2.0 via autolab_p.pipeline (P3).

MODULE_VERSION 2.0 (1.2: 20-tool superset; 2.0: shared rpc engine, unified v0.4.0)
"""

import argparse
import os
import sys

from . import pipeline

MODULE_VERSION = "2.0"
SERVER_VERSION = "0.4.1"
PROTOCOL = pipeline.rpc.PROTOCOL
ToolError = pipeline.rpc.ToolError
strict_loads = pipeline.rpc.strict_loads

_STR, _OBJ = {"type": "string"}, {"type": "object"}
_ENG = {"type": "string", "enum": ["mujoco", "isaacsim", "isaaclab"]}
TARGET = {"type": "string", "description": "an exp_id or a run_id"}
CORE_LAUNCH = {
    "exp": {"type": ["string", "object"]},
    "modules": _OBJ,
    "options": _OBJ,
    "require_modules": _OBJ,
    "target": _OBJ,
}
PHYS_LAUNCH = {**CORE_LAUNCH, "environment": {"type": ["string", "object"]}}
_CORE_KEYS = ("modules", "options", "target", "require_modules")
_PHYS_KEYS = ("environment", "modules", "options", "target", "require_modules")


def _pick(args, keys):
    return {key: args.get(key) for key in keys}


_SPEC = {
    "env_list": (
        "List registered Physical AI environment@v pins. Read only.",
        {},
        [],
        lambda s, a: pipeline.list_envs(s.lab),
    ),
    "env_register": (
        "Validate and pin immutable autolab_p.environment.v1 spec files.",
        {"paths": {"type": "array", "minItems": 1, "items": _STR}},
        ["paths"],
        lambda s, a: pipeline.register_env(s.lab, a["paths"]),
    ),
    "phys_plan": (
        "Plan a Physical AI experiment with bound environment@v. Read only.",
        PHYS_LAUNCH,
        [],
        lambda s, a: pipeline.plan_physical(s.lab, a.get("exp"), **_pick(a, _PHYS_KEYS)),
    ),
    "phys_run": (
        "Run an approved Physical AI plan in a detached setsid session (fail-closed hardware_clearance).",
        {**PHYS_LAUNCH, "plan_digest": _STR, "hardware_clearance": _OBJ},
        ["plan_digest"],
        lambda s, a: pipeline.run_physical(
            s.lab,
            a.get("exp"),
            a["plan_digest"],
            s.caller,
            hardware_clearance=a.get("hardware_clearance"),
            detach=True,
            actor=f"mcp:{s.caller}",
            surface=f"autolab-p mcp {MODULE_VERSION}",
            **_pick(a, _PHYS_KEYS),
        ),
    ),
    "phys_inspect": (
        "Inspect sealed Physical AI evidence (episodes, safety, trajectory, room, intervention). Read only.",
        {"target": TARGET},
        ["target"],
        lambda s, a: pipeline.inspect_physical(s.lab, a["target"]),
    ),
    "sim_probe": (
        "Inspect a Python venv/conda/python.sh or container image for simulator readiness. Read only.",
        {
            "engine": {"type": "string", "enum": ["auto", "mujoco", "isaacsim", "isaaclab"]},
            "python_path": _STR,
            "image": _STR,
        },
        [],
        lambda s, a: pipeline.probe_sim(
            engine=a.get("engine", "auto"), python_path=a.get("python_path"), image=a.get("image")
        ),
    ),
    "sim_init": (
        "Scaffold a MuJoCo, Isaac Sim, or Isaac Lab project.",
        {
            "engine": _ENG,
            "out_dir": _STR,
            "name": _STR,
            "scene": _STR,
            "dof": {"type": "integer", "minimum": 1, "maximum": 128},
            "timestep_s": {"type": "number", "minimum": 1e-6, "maximum": 10.0},
            "episodes": {"type": "integer", "minimum": 1, "maximum": 10000},
            "runtime_pin": _STR,
        },
        ["engine", "out_dir"],
        lambda s, a: pipeline.init_project(
            a["engine"],
            a["out_dir"],
            name=a.get("name"),
            scene=a.get("scene"),
            dof=a.get("dof", 7),
            timestep_s=a.get("timestep_s"),
            episodes=a.get("episodes", 20),
            runtime_pin=a.get("runtime_pin"),
        ),
    ),
    "sim_onboard": (
        "Capture a simulator Python venv or create a pinned @sha256: container runtime spec.",
        {
            "engine": _ENG,
            "name": _STR,
            "out_dir": _STR,
            "python_path": _STR,
            "image": _STR,
            "version": _STR,
            "accelerator": {"type": "string", "enum": ["auto", "cpu", "nvidia"]},
            "arch": {"type": "string", "enum": ["x86_64", "aarch64"]},
            "gpu_access": {"type": "string", "enum": ["gpus", "cdi", "none"]},
            "provides": {"type": "array", "items": _STR},
            "tier": {"type": "string", "enum": ["real", "smoke", "dryrun"]},
            "register": {"type": "boolean"},
            "provision_node": _STR,
        },
        ["engine", "name", "out_dir"],
        lambda s, a: pipeline.onboard_sim(
            s.lab,
            engine=a["engine"],
            name=a["name"],
            out_dir=a["out_dir"],
            python_path=a.get("python_path"),
            image=a.get("image"),
            version=a.get("version", "1"),
            accelerator=a.get("accelerator", "auto"),
            arch=a.get("arch"),
            gpu_access=a.get("gpu_access"),
            provides=a.get("provides"),
            tier=a.get("tier", "real"),
            register=a.get("register") is True,
            provision_node=a.get("provision_node"),
        ),
    ),
    "pool_status": (
        "Probe compute pool nodes, devices, venvs, caches and quiet policy.",
        {},
        [],
        lambda s, a: pipeline.pool_status(s.lab),
    ),
    "spec_list": (
        "List registered AutoLab runtime/executor/benchmark pins. Read only.",
        {"kind": _STR},
        [],
        lambda s, a: pipeline.specs(s.lab, a.get("kind")),
    ),
    "spec_register": (
        "Validate and pin AutoLab runtime, executor or benchmark spec files.",
        {"paths": {"type": "array", "minItems": 1, "items": _STR}},
        ["paths"],
        lambda s, a: pipeline.register(s.lab, a["paths"]),
    ),
    "exp_plan": (
        "Plan a core AutoLab experiment without physical environment binding. Read only.",
        CORE_LAUNCH,
        [],
        lambda s, a: pipeline.core_plan(s.lab, a.get("exp"), **_pick(a, _CORE_KEYS)),
    ),
    "exp_run": (
        "Launch an approved core AutoLab plan in an independent detached setsid session.",
        {**CORE_LAUNCH, "plan_digest": _STR},
        ["plan_digest"],
        lambda s, a: pipeline.core_run(
            s.lab,
            a.get("exp"),
            a["plan_digest"],
            s.caller,
            detach=True,
            actor=f"mcp:{s.caller}",
            surface=f"autolab-p mcp {MODULE_VERSION}",
            **_pick(a, _CORE_KEYS),
        ),
    ),
    "exp_list": (
        "List experiments, newest first. Read only.",
        {
            "state": {"type": "string", "enum": ["running", "stopped", "done"]},
            "verdict": _STR,
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        [],
        lambda s, a: pipeline.experiments(
            s.lab, state=a.get("state"), verdict=a.get("verdict"), limit=a.get("limit", 50)
        ),
    ),
    "exp_status": (
        "States and progress of every slot and run; wait_seconds optional.",
        {"exp_id": _STR, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}},
        ["exp_id"],
        lambda s, a: pipeline.status(s.lab, a["exp_id"], a.get("wait_seconds", 0)),
    ),
    "exp_cancel": (
        "Stop a running experiment or run.",
        {"target": TARGET},
        ["target"],
        lambda s, a: pipeline.cancel(s.lab, a["target"]),
    ),
    "exp_compare": (
        "Compare arms and verdict (read only unless record_conclusion=true).",
        {"exp_id": _STR, "record_conclusion": {"type": "boolean"}},
        ["exp_id"],
        lambda s, a: pipeline.compare(s.lab, a["exp_id"], record=a.get("record_conclusion") is True),
    ),
    "exp_trace": (
        "Full provenance trace (specs, runs, 5 axes, evidence, conclusion).",
        {"target": TARGET},
        ["target"],
        lambda s, a: pipeline.trace(s.lab, a["target"]),
    ),
    "run_log": (
        "Read-only live or recorded log tail of a run plus 5 axes.",
        {"run_id": _STR, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}},
        ["run_id"],
        lambda s, a: pipeline.run_log(s.lab, a["run_id"], tail_bytes=a.get("tail_bytes", 16384)),
    ),
    "run_artifact": (
        "List sealed outputs or read one SHA-256 verified artifact.",
        {"run_id": _STR, "path": _STR, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}},
        ["run_id"],
        lambda s, a: pipeline.artifact_read(
            s.lab, a["run_id"], path=a.get("path"), max_bytes=a.get("max_bytes", 32768)
        ),
    ),
}
TOOLS = {name: entry[:3] for name, entry in _SPEC.items()}


class Server:
    def __init__(self, lab, caller):
        if not caller:
            raise ValueError("the server needs a caller")
        self.lab, self.caller = lab, caller
        self._rpc = pipeline.rpc.JsonRpcServer(
            server_name="autolab-p",
            server_version=SERVER_VERSION,
            spec_map=_SPEC,
            context=self,
            on_call=self._record,
        )

    def _record(self, name, arguments, outcome):
        try:
            pipeline.record_call(self.lab, self.caller, name, arguments, outcome)
        except Exception:
            pass

    def call(self, name, arguments):
        return self._rpc.call(name, arguments)

    def _tool(self, name, arguments):
        return self._rpc._dispatch_tool(name, arguments)

    def handle(self, message):
        return self._rpc.handle(message)

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        self._rpc.serve(reader, writer)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-p-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True)
    args = parser.parse_args(argv)
    Server(pipeline.PhysLab(args.home, args.pool), args.caller).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
