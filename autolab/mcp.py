"""The operations MCP server: twelve tools over stdio (newline-delimited JSON-RPC 2.0), each one pipeline call (I4).

MODULE_VERSION 1.3 (1.1: spec_list; exp_plan/exp_run take modules, options, require_modules, target;
1.2: spec_register, exp_list, per-experiment lock for parallel runs;
1.3: exp_run runs in an independent setsid process that survives MCP exit, plus run_log and run_artifact)
IN : JSON-RPC lines (strict JSON: no NaN/Infinity); tools/call {name, arguments} type-checked against TOOLS
OUT: JSON-RPC responses; a tool answer is {content: [{type: text, text: JSON}], isError}
No tool runs an arbitrary command. The caller is fixed at start (--caller) and is exp_run's granted_by. Every
tools/call is recorded in events (actor mcp:<caller>, kind call). exp_run returns once the detached child running
pipeline.run_experiment holds the experiment lock (refusals before that write 0).
"""

import argparse
import json
import math
import os
import sys

from . import pipeline

MODULE_VERSION = "1.3"
PROTOCOL = "2024-11-05"
TARGET = {"type": "string", "description": "an exp_id or a run_id"}
EXP = {"description": "exp.yaml path, or the experiment document itself", "type": ["string", "object"]}
LAUNCH = {
    "exp": EXP,
    "modules": {"type": "object", "description": "module pins {runtime?, executor?, arms? {arm: pin|null}, "
                "benchmark?}; with exp they replace those keys, without exp runtime and benchmark are required "
                "(executor is required for ab/before_after and optional for single)"},
    "options": {"type": "object", "description": "override fields on exp or build without exp: {name, version, "
                "design ab|before_after|single, params, arm_params, seeds, tier, evaluator, metric, supported_if, "
                "not_supported_if, max_seconds}; supported_if/not_supported_if are optional for single"},
    "require_modules": {"type": "object", "description": "{module: version}; any difference is refused "
                        "(module_version_mismatch) before a write"},
    "target": {"type": "object", "description": "launch target {node?, gpu?: uuid | nvidia-smi index | 'cpu0'}; "
               "outside the plan digest; never falls back to another device"},
}
TOOLS = {
    "pool_status": ("Nodes, devices, provisioned venvs and caches, active units and the pool's policy.", {}, []),
    "spec_list": ("Registered runtime/executor/benchmark pins with params, evaluators and metrics. Read only.",
                  {"kind": {"type": "string"}}, []),
    "spec_register": ("Validate and pin runtime, executor or benchmark spec files (immutable; bump version to change).",
                      {"paths": {"type": "array", "minItems": 1, "items": {"type": "string"}}}, ["paths"]),
    "exp_list": ("List experiments, newest first, with state, verdict, tier and run count. Read only.",
                 {"state": {"type": "string", "enum": ["running", "stopped", "done"]},
                  "verdict": {"type": "string"},
                  "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, []),
    "exp_plan": ("Resolve an experiment (exp and/or module pins): the exp document, pins, composition and plan "
                 "digests, placement preview on the target, limits. No side effects.", LAUNCH, []),
    "exp_run": ("Run the experiment of the reviewed plan digest in an independent detached session (survives MCP "
                "exit); answers once the child holds the experiment lock. Distinct experiments run in parallel "
                "across devices; a changed plan, a running duplicate experiment, a module version mismatch or an "
                "unplaceable target is refused with no write.",
                {**LAUNCH, "plan_digest": {"type": "string"}}, ["plan_digest"]),
    "exp_status": ("States and causes of every slot and run; with wait_seconds, waits for a change.",
                   {"exp_id": {"type": "string"}, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}},
                   ["exp_id"]),
    "exp_cancel": ("Stop an experiment (its running run is cleaned on its node) or one run.", {"target": TARGET},
                   ["target"]),
    "exp_compare": ("Per-arm metrics, delta and interval, the pre-registered verdict, tiers and problems. Pure "
                    "read unless record_conclusion is true (every slot must be final).",
                    {"exp_id": {"type": "string"}, "record_conclusion": {"type": "boolean"}}, ["exp_id"]),
    "exp_trace": ("Spec -> digest -> binding -> environment -> evidence -> verdict -> conclusion.",
                  {"target": TARGET}, ["target"]),
    "run_log": ("Read-only log tail of a run (live job.log while running, ledger log_tail after exit) plus "
                "exit status, refusal and 5 axes.",
                {"run_id": {"type": "string"}, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}},
                ["run_id"]),
    "run_artifact": ("List sealed outputs of a run (omit path) or read one verified artifact by exact manifest "
                     "path (SHA-256 checked, read only).",
                     {"run_id": {"type": "string"}, "path": {"type": "string"},
                      "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}}, ["run_id"]),
}


class ToolError(RuntimeError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(f"{reason}: {message}")


def _type_ok(value, rule):
    if "enum" in rule and value not in rule["enum"]:
        return False
    kinds = rule.get("type") if isinstance(rule.get("type"), list) else [rule.get("type")]
    for kind in kinds:
        if kind == "string" and isinstance(value, str) or kind == "boolean" and isinstance(value, bool) or \
                kind == "object" and isinstance(value, dict):
            return True
        if kind == "integer" and isinstance(value, int) and not isinstance(value, bool) and \
                rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf):
            return True
        if kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool) and \
                math.isfinite(value) and rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf):
            return True
        if kind == "array" and isinstance(value, list) and len(value) >= rule.get("minItems", 0) and \
                ("items" not in rule or all(_type_ok(item, rule["items"]) for item in value)):
            return True
    return False


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def strict_loads(text):
    return json.loads(text, parse_constant=_no_constant)


class Server:
    def __init__(self, lab, caller):
        if not caller:
            raise ValueError("the server needs a caller")
        self.lab, self.caller = lab, caller

    def call(self, name, arguments):
        if name not in TOOLS:
            raise ToolError("unknown_tool", str(name))
        _, props, required = TOOLS[name]
        extra, missing = set(arguments) - set(props), [k for k in required if k not in arguments]
        if extra or missing:
            raise ToolError("bad_arguments", f"unknown {sorted(extra)} missing {missing}")
        wrong = sorted(k for k, v in arguments.items() if not _type_ok(v, props[k]))
        if wrong:
            raise ToolError("bad_arguments", f"wrong type for {wrong}")
        lab = self.lab
        if name == "pool_status":
            return pipeline.pool_status(lab)
        if name == "spec_list":
            return pipeline.specs(lab, arguments.get("kind"))
        if name == "spec_register":
            return pipeline.register(lab, arguments["paths"])
        if name == "exp_list":
            return pipeline.experiments(lab, state=arguments.get("state"), verdict=arguments.get("verdict"),
                                        limit=arguments.get("limit", 50))
        launch = {k: arguments.get(k) for k in ("modules", "options", "target", "require_modules")}
        if name == "exp_plan":
            return pipeline.plan(lab, arguments.get("exp"), **launch)
        if name == "exp_run":
            return pipeline.start_detached(lab, arguments.get("exp"), arguments["plan_digest"], self.caller,
                                           actor=f"mcp:{self.caller}", surface=f"mcp {MODULE_VERSION}", **launch)
        if name == "exp_status":
            return pipeline.status(lab, arguments["exp_id"], arguments.get("wait_seconds", 0))
        if name == "exp_cancel":
            return pipeline.cancel(lab, arguments["target"])
        if name == "exp_compare":
            return pipeline.compare(lab, arguments["exp_id"], record=arguments.get("record_conclusion") is True)
        if name == "run_log":
            return pipeline.run_log(lab, arguments["run_id"], tail_bytes=arguments.get("tail_bytes", 16384))
        if name == "run_artifact":
            return pipeline.artifact_read(lab, arguments["run_id"], path=arguments.get("path"),
                                          max_bytes=arguments.get("max_bytes", 32768))
        return pipeline.trace(lab, arguments["target"])

    def handle(self, message):
        """One JSON-RPC message -> a response, or None for a notification."""
        method, ident = message.get("method"), message.get("id")
        if ident is None:
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "autolab", "version": "0.2.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": n, "description": t, "inputSchema": {
                    "type": "object", "properties": p, "required": r, "additionalProperties": False}}
                    for n, (t, p, r) in TOOLS.items()]}
            elif method == "tools/call":
                params = message.get("params")
                arguments = (params.get("arguments") or {}) if isinstance(params, dict) else None
                if not isinstance(arguments, dict):
                    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "params"}}
                result = self._tool(params.get("name"), arguments)
            else:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"no method {method}"}}
        except Exception as error:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": str(error)}}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _tool(self, name, arguments):
        try:
            answer, failed, outcome = self.call(name, arguments), False, "ok"
        except Exception as error:
            reason = getattr(error, "reason", None) or type(error).__name__
            answer = {"error": reason, "message": str(error), **(getattr(error, "detail", None) or {}),
                      **({"problems": error.problems} if getattr(error, "problems", None) else {})}
            failed, outcome = True, f"error: {reason}"
        try:
            pipeline.record_call(self.lab, self.caller, str(name), arguments, outcome)
        except (ValueError, TypeError):
            pipeline.record_call(self.lab, self.caller, str(name), {"unrecordable_arguments": True}, outcome)
        return {"content": [{"type": "text", "text": json.dumps(answer, sort_keys=True, default=str)}],
                "isError": failed}

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        for line in reader:
            if not line.strip():
                continue
            try:
                message = strict_loads(line)
            except ValueError:
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            else:
                response = self.handle(message) if isinstance(message, dict) else None
            if response is not None:
                writer.write(json.dumps(response, default=str) + "\n")
                writer.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True, help="who this server acts for (the approval's granted_by)")
    args = parser.parse_args(argv)
    Server(pipeline.Lab(args.home, args.pool), args.caller).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
