"""Operations MCP server: twelve tools over stdio JSON-RPC 2.0, each one pipeline call (I4).

MODULE_VERSION 2.0 (1.3: setsid exp_run, run_log, run_artifact; 2.0: shared rpc engine, unified v0.4.0)
"""

import argparse
import os
import sys

from . import pipeline

MODULE_VERSION = "2.0"
SERVER_VERSION = "0.12.0"
PROTOCOL = pipeline.rpc.PROTOCOL
ToolError = pipeline.rpc.ToolError
strict_loads = pipeline.rpc.strict_loads
_type_ok = pipeline.rpc.type_ok

_STR = {"type": "string"}
_OBJ = {"type": "object"}
TARGET = {"type": "string", "description": "an exp_id or a run_id"}
LAUNCH = {
    "exp": {"type": ["string", "object"], "description": "exp.yaml path or experiment document"},
    "modules": _OBJ,
    "options": _OBJ,
    "require_modules": _OBJ,
    "target": _OBJ,
}


def _launch_kw(args):
    return {key: args.get(key) for key in ("modules", "options", "target", "require_modules")}


_SPEC = {
    "pool_status": (
        "Probe pool nodes, devices, venvs, caches and policy.",
        {},
        [],
        lambda srv, args: pipeline.pool_status(srv.lab),
    ),
    "spec_list": (
        "List registered runtime/executor/benchmark pins. Read only.",
        {"kind": _STR},
        [],
        lambda srv, args: pipeline.specs(srv.lab, args.get("kind")),
    ),
    "spec_register": (
        "Validate and pin runtime, executor or benchmark spec files.",
        {"paths": {"type": "array", "minItems": 1, "items": _STR}},
        ["paths"],
        lambda srv, args: pipeline.register(srv.lab, args["paths"]),
    ),
    "exp_list": (
        "List experiments, newest first. Read only.",
        {
            "state": {"type": "string", "enum": ["running", "stopped", "done"]},
            "verdict": _STR,
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        [],
        lambda srv, args: pipeline.experiments(
            srv.lab,
            state=args.get("state"),
            verdict=args.get("verdict"),
            limit=args.get("limit", 50),
        ),
    ),
    "exp_plan": (
        "Resolve an experiment: digests, slots and placement preview. Read only.",
        LAUNCH,
        [],
        lambda srv, args: pipeline.plan(srv.lab, args.get("exp"), **_launch_kw(args)),
    ),
    "exp_run": (
        "Run a reviewed plan digest in an independent detached session (survives MCP exit).",
        {**LAUNCH, "plan_digest": {"type": "string", "minLength": 1}},
        ["plan_digest"],
        lambda srv, args: pipeline.start_detached(
            srv.lab,
            args.get("exp"),
            args["plan_digest"],
            srv.caller,
            actor=f"mcp:{srv.caller}",
            surface=f"mcp {MODULE_VERSION}",
            **_launch_kw(args),
        ),
    ),
    "exp_status": (
        "States and causes of every slot and run; optional wait_seconds.",
        {"exp_id": _STR, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}},
        ["exp_id"],
        lambda srv, args: pipeline.status(srv.lab, args["exp_id"], args.get("wait_seconds", 0)),
    ),
    "exp_cancel": (
        "Stop an experiment or one run and clean up its node.",
        {"target": TARGET},
        ["target"],
        lambda srv, args: pipeline.cancel(srv.lab, args["target"]),
    ),
    "exp_compare": (
        "Compare arms, delta, interval and verdict; pure read unless record_conclusion=true.",
        {"exp_id": _STR, "record_conclusion": {"type": "boolean"}},
        ["exp_id"],
        lambda srv, args: pipeline.compare(srv.lab, args["exp_id"], record=args.get("record_conclusion") is True),
    ),
    "exp_trace": (
        "Trace spec -> digest -> binding -> environment -> evidence -> conclusion.",
        {"target": TARGET},
        ["target"],
        lambda srv, args: pipeline.trace(srv.lab, args["target"]),
    ),
    "run_log": (
        "Read-only log tail of a run (live or recorded) plus exit status and 5 axes.",
        {"run_id": _STR, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}},
        ["run_id"],
        lambda srv, args: pipeline.run_log(srv.lab, args["run_id"], tail_bytes=args.get("tail_bytes", 16384)),
    ),
    "run_artifact": (
        "List sealed outputs (omit path) or read one SHA-256 verified artifact.",
        {"run_id": _STR, "path": _STR, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}},
        ["run_id"],
        lambda srv, args: pipeline.artifact_read(
            srv.lab,
            args["run_id"],
            path=args.get("path"),
            max_bytes=args.get("max_bytes", 32768),
        ),
    ),
}
TOOLS = {name: entry[:3] for name, entry in _SPEC.items()}


class Server:
    def __init__(self, lab, caller):
        if not caller:
            raise ValueError("the server needs a caller")
        self.lab = lab
        self.caller = caller
        self._rpc = pipeline.rpc.JsonRpcServer(
            server_name="autolab",
            server_version=SERVER_VERSION,
            spec_map=_SPEC,
            context=self,
            on_call=self._record,
        )

    def _record(self, name, arguments, outcome):
        if self.lab.read_only:
            return
        try:
            try:
                pipeline.record_call(self.lab, self.caller, name, arguments, outcome)
            except (ValueError, TypeError):
                pipeline.record_call(self.lab, self.caller, name, {"unrecordable_arguments": True}, outcome)
        except (pipeline.DB_ERROR, pipeline.LedgerError, OSError) as err:
            sys.stderr.write(f"autolab-mcp: audit log failed for {name}: {err}\n")

    def call(self, name, arguments):
        return self._rpc.call(name, arguments)

    def _tool(self, name, arguments):
        return self._rpc._dispatch_tool(name, arguments)

    def handle(self, message):
        return self._rpc.handle(message)

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        self._rpc.serve(reader, writer)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True)
    args = parser.parse_args(argv)
    Server(pipeline.Lab(args.home, args.pool), args.caller).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
