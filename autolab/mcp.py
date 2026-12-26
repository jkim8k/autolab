"""Operations MCP server: twelve tools over stdio JSON-RPC 2.0, each one pipeline call (I4).

MODULE_VERSION 1.3 (1.1: module pins/target; 1.2: spec_register, exp_list, per-exp lock; 1.3: setsid exp_run, run_log, run_artifact)
"""

import argparse, json, math, os, sys
from . import pipeline

MODULE_VERSION = "1.3"
PROTOCOL = "2024-11-05"
_STR, _OBJ = {"type": "string"}, {"type": "object"}
TARGET = {"type": "string", "description": "an exp_id or a run_id"}
LAUNCH = {"exp": {"type": ["string", "object"], "description": "exp.yaml path or experiment document"}, "modules": _OBJ, "options": _OBJ, "require_modules": _OBJ, "target": _OBJ}
_lkw = lambda a: {k: a.get(k) for k in ("modules", "options", "target", "require_modules")}
_SPEC = {
    "pool_status": ("Probe pool nodes, devices, venvs, caches and policy.", {}, [], lambda s, a: pipeline.pool_status(s.lab)),
    "spec_list": ("List registered runtime/executor/benchmark pins. Read only.", {"kind": _STR}, [], lambda s, a: pipeline.specs(s.lab, a.get("kind"))),
    "spec_register": ("Validate and pin runtime, executor or benchmark spec files.", {"paths": {"type": "array", "minItems": 1, "items": _STR}}, ["paths"], lambda s, a: pipeline.register(s.lab, a["paths"])),
    "exp_list": ("List experiments, newest first. Read only.", {"state": {"type": "string", "enum": ["running", "stopped", "done"]}, "verdict": _STR, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, [], lambda s, a: pipeline.experiments(s.lab, state=a.get("state"), verdict=a.get("verdict"), limit=a.get("limit", 50))),
    "exp_plan": ("Resolve an experiment: digests, slots and placement preview. Read only.", LAUNCH, [], lambda s, a: pipeline.plan(s.lab, a.get("exp"), **_lkw(a))),
    "exp_run": ("Run a reviewed plan digest in an independent detached session (survives MCP exit).", {**LAUNCH, "plan_digest": _STR}, ["plan_digest"], lambda s, a: pipeline.start_detached(s.lab, a.get("exp"), a["plan_digest"], s.caller, actor=f"mcp:{s.caller}", surface=f"mcp {MODULE_VERSION}", **_lkw(a))),
    "exp_status": ("States and causes of every slot and run; optional wait_seconds.", {"exp_id": _STR, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}}, ["exp_id"], lambda s, a: pipeline.status(s.lab, a["exp_id"], a.get("wait_seconds", 0))),
    "exp_cancel": ("Stop an experiment or one run and clean up its node.", {"target": TARGET}, ["target"], lambda s, a: pipeline.cancel(s.lab, a["target"])),
    "exp_compare": ("Compare arms, delta, interval and verdict; pure read unless record_conclusion=true.", {"exp_id": _STR, "record_conclusion": {"type": "boolean"}}, ["exp_id"], lambda s, a: pipeline.compare(s.lab, a["exp_id"], record=a.get("record_conclusion") is True)),
    "exp_trace": ("Trace spec -> digest -> binding -> environment -> evidence -> conclusion.", {"target": TARGET}, ["target"], lambda s, a: pipeline.trace(s.lab, a["target"])),
    "run_log": ("Read-only log tail of a run (live or recorded) plus exit status and 5 axes.", {"run_id": _STR, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}}, ["run_id"], lambda s, a: pipeline.run_log(s.lab, a["run_id"], tail_bytes=a.get("tail_bytes", 16384))),
    "run_artifact": ("List sealed outputs (omit path) or read one SHA-256 verified artifact.", {"run_id": _STR, "path": _STR, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}}, ["run_id"], lambda s, a: pipeline.artifact_read(s.lab, a["run_id"], path=a.get("path"), max_bytes=a.get("max_bytes", 32768))),
}
TOOLS = {k: v[:3] for k, v in _SPEC.items()}

class ToolError(RuntimeError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(f"{reason}: {message}")

def _type_ok(value, rule):
    if "enum" in rule and value not in rule["enum"]:
        return False
    kinds = rule.get("type") if isinstance(rule.get("type"), list) else [rule.get("type")]
    lo, hi = rule.get("minimum", -math.inf), rule.get("maximum", math.inf)
    for kind in kinds:
        if (kind == "string" and isinstance(value, str)) or (kind == "boolean" and isinstance(value, bool)) or (kind == "object" and isinstance(value, dict)):
            return True
        if kind == "integer" and isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi:
            return True
        if kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and lo <= value <= hi:
            return True
        if kind == "array" and isinstance(value, list) and len(value) >= rule.get("minItems", 0) and ("items" not in rule or all(_type_ok(i, rule["items"]) for i in value)):
            return True
    return False

def strict_loads(text):
    return json.loads(text, parse_constant=lambda name: (_ for _ in ()).throw(ValueError(f"{name} is not JSON")))

class Server:
    def __init__(self, lab, caller):
        if not caller:
            raise ValueError("the server needs a caller")
        self.lab, self.caller = lab, caller

    def call(self, name, arguments):
        if name not in _SPEC:
            raise ToolError("unknown_tool", str(name))
        _, props, required, fn = _SPEC[name]
        extra, missing = set(arguments) - set(props), [k for k in required if k not in arguments]
        if extra or missing:
            raise ToolError("bad_arguments", f"unknown {sorted(extra)} missing {missing}")
        wrong = sorted(k for k, v in arguments.items() if not _type_ok(v, props[k]))
        if wrong:
            raise ToolError("bad_arguments", f"wrong type for {wrong}")
        return fn(self, arguments)

    def handle(self, message):
        method, ident = message.get("method"), message.get("id")
        if ident is None:
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "autolab", "version": "0.2.3"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": n, "description": t, "inputSchema": {"type": "object", "properties": p, "required": r, "additionalProperties": False}} for n, (t, p, r) in TOOLS.items()]}
            elif method == "tools/call":
                params = message.get("params")
                arguments = (params.get("arguments") or {}) if isinstance(params, dict) else None
                if not isinstance(arguments, dict):
                    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "params"}}
                result = self._tool(params.get("name"), arguments)
            else:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"no method {method}"}}
        except Exception as err:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": str(err)}}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _tool(self, name, arguments):
        try:
            answer, failed, outcome = self.call(name, arguments), False, "ok"
        except Exception as err:
            reason = getattr(err, "reason", None) or type(err).__name__
            answer = {"error": reason, "message": str(err), **(getattr(err, "detail", None) or {}), **({"problems": err.problems} if getattr(err, "problems", None) else {})}
            failed, outcome = True, f"error: {reason}"
        try:
            pipeline.record_call(self.lab, self.caller, str(name), arguments, outcome)
        except (ValueError, TypeError):
            pipeline.record_call(self.lab, self.caller, str(name), {"unrecordable_arguments": True}, outcome)
        return {"content": [{"type": "text", "text": json.dumps(answer, sort_keys=True, default=str)}], "isError": failed}

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        for line in reader:
            if not line.strip(): continue
            try: msg = strict_loads(line)
            except ValueError: resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            else: resp = self.handle(msg) if isinstance(msg, dict) else None
            if resp is not None:
                writer.write(json.dumps(resp, default=str) + "\n")
                writer.flush()

def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True)
    args = parser.parse_args(argv)
    Server(pipeline.Lab(args.home, args.pool), args.caller).serve()
    return 0

if __name__ == "__main__": sys.exit(main())
