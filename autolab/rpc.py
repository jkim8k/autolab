"""Shared strict JSON-RPC 2.0 stdio server and schema validation for MCP surfaces.

MODULE_VERSION 1.2 (1.1: minLength/maxLength; 1.2: structured ToolError detail, closest_tools, schema & hint_resolver)
"""

import difflib
import json
import math
import sys

MODULE_VERSION = "1.2"
PROTOCOL = "2024-11-05"

_DEFAULT_HINTS = {
    "no_pool": (
        "No pool.yaml is configured yet. Create pool.yaml in AUTOLAB_HOME (or run pool init) "
        "and retry; pool.yaml hot-reloads without restarting MCP."
    ),
    "unknown_experiment": "Experiment ID not found. Call exp_list to inspect valid exp_id values.",
    "unknown_run": "Run ID not found. Call exp_status or exp_trace with the exp_id to inspect valid run_id values.",
    "plan_digest_mismatch": (
        "Plan digest does not match the current spec or options. Call exp_plan first and pass "
        "the returned plan_digest verbatim."
    ),
    "unknown_spec": (
        "Spec pin is not registered. Call spec_list to view registered pins or spec_register to pin the YAML first."
    ),
    "spec_exists": (
        "Pinned specs are immutable. Increment the spec version field (e.g. version: '2') and register the new version."
    ),
    "not_found": "Target resource was not found. Verify the identifier or path and list available entries first.",
}


class ToolError(RuntimeError):
    """Raised when an MCP tool call names an unknown tool or invalid arguments."""

    def __init__(self, reason, message, detail=None):
        self.reason = reason
        self.detail = dict(detail) if isinstance(detail, dict) else None
        super().__init__(f"{reason}: {message}")


def type_ok(value, rule):
    if "enum" in rule and value not in rule["enum"]:
        return False
    raw_type = rule.get("type")
    kinds = raw_type if isinstance(raw_type, list) else [raw_type]
    lo = rule.get("minimum", -math.inf)
    hi = rule.get("maximum", math.inf)
    for kind in kinds:
        if kind == "string" and isinstance(value, str):
            if rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", math.inf):
                return True
        if kind == "boolean" and isinstance(value, bool):
            return True
        if kind == "object" and isinstance(value, dict):
            return True
        if kind == "integer" and isinstance(value, int) and not isinstance(value, bool):
            if lo <= value <= hi:
                return True
        if kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(value) and lo <= value <= hi:
                return True
        if kind == "array" and isinstance(value, list) and len(value) >= rule.get("minItems", 0):
            if "items" not in rule or all(type_ok(item, rule["items"]) for item in value):
                return True
    return False


def _reject_constant(name):
    raise ValueError(f"{name} is not JSON")


def strict_loads(text):
    return json.loads(text, parse_constant=_reject_constant)


def error_payload(err, hint_resolver=None):
    reason = getattr(err, "reason", None) or type(err).__name__
    payload = {"error": reason, "message": str(err)}
    detail = getattr(err, "detail", None)
    if isinstance(detail, dict):
        payload.update(detail)
    problems = getattr(err, "problems", None)
    if problems:
        payload["problems"] = problems
    if not payload.get("hint"):
        hint = hint_resolver(reason, err, payload) if callable(hint_resolver) else None
        if not hint:
            hint = _DEFAULT_HINTS.get(reason)
        if isinstance(hint, str) and hint.strip():
            payload["hint"] = hint.strip()
    return reason, payload


class JsonRpcServer:
    """Line-oriented JSON-RPC 2.0 dispatcher shared by AutoLab MCP servers."""

    def __init__(self, *, server_name, server_version, spec_map, context=None, on_call=None, hint_resolver=None):
        self.server_name = server_name
        self.server_version = server_version
        self.spec_map = spec_map
        self.context = context
        self.on_call = on_call
        self.hint_resolver = hint_resolver
        self.tools = {name: entry[:3] for name, entry in spec_map.items()}

    def call(self, name, arguments):
        if name not in self.spec_map:
            closest = difflib.get_close_matches(str(name), sorted(self.spec_map), n=3, cutoff=0.4)
            hint = (
                f"Did you mean: {', '.join(closest)}? Call tools/list to inspect all {len(self.spec_map)} tools."
                if closest
                else f"Call tools/list to inspect all {len(self.spec_map)} available tools."
            )
            raise ToolError("unknown_tool", str(name), detail={"closest_tools": closest, "hint": hint})
        _, props, required, handler = self.spec_map[name]
        extra = sorted(set(arguments) - set(props))
        missing = [key for key in required if key not in arguments]
        wrong = sorted(key for key, value in arguments.items() if key in props and not type_ok(value, props[key]))
        if extra or missing or wrong:
            parts = []
            if missing:
                parts.append(f"Provide required field(s): {', '.join(missing)}")
            if extra:
                parts.append(f"Remove unexpected field(s): {', '.join(extra)}")
            if wrong:
                exp_t = ", ".join(f"{k}={props[k].get('type', 'valid')}" for k in wrong)
                parts.append(f"Fix type/value for: {exp_t}")
            msg = f"unknown {extra} missing {missing}" if (extra or missing) else f"wrong type for {wrong}"
            raise ToolError(
                "bad_arguments",
                msg,
                detail={
                    "missing": missing,
                    "unknown": extra,
                    "wrong_type": wrong,
                    "expected_schema": {"required": list(required), "properties": props},
                    "hint": "; ".join(parts) + ".",
                },
            )
        return handler(self.context, arguments)

    def handle(self, message):
        method = message.get("method")
        ident = message.get("id")
        if ident is None:
            return None
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.server_name, "version": self.server_version},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": name,
                            "description": desc,
                            "inputSchema": {
                                "type": "object",
                                "properties": props,
                                "required": req,
                                "additionalProperties": False,
                            },
                        }
                        for name, (desc, props, req) in self.tools.items()
                    ]
                }
            elif method == "tools/call":
                params = message.get("params")
                if not isinstance(params, dict) or not isinstance(params.get("name"), str) or not params["name"]:
                    return {
                        "jsonrpc": "2.0",
                        "id": ident,
                        "error": {"code": -32602, "message": "params"},
                    }
                if "arguments" not in params or params["arguments"] is None:
                    arguments = {}
                else:
                    arguments = params["arguments"]
                if not isinstance(arguments, dict):
                    return {
                        "jsonrpc": "2.0",
                        "id": ident,
                        "error": {"code": -32602, "message": "params"},
                    }
                result = self._dispatch_tool(params["name"], arguments)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": ident,
                    "error": {"code": -32601, "message": f"no method {method}"},
                }
        except Exception as err:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": str(err)}}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _dispatch_tool(self, name, arguments):
        try:
            answer = self.call(name, arguments)
            failed = False
            outcome = "ok"
        except Exception as err:
            reason, answer = error_payload(err, hint_resolver=self.hint_resolver)
            failed = True
            outcome = f"error: {reason}"
        if self.on_call is not None:
            self.on_call(str(name), arguments, outcome)
        text = json.dumps(answer, sort_keys=True, default=str)
        return {"content": [{"type": "text", "text": text}], "isError": failed}

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        for line in reader:
            if not line.strip():
                continue
            try:
                message = strict_loads(line)
            except ValueError:
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
            else:
                response = self.handle(message) if isinstance(message, dict) else None
            if response is not None:
                writer.write(json.dumps(response, default=str) + "\n")
                writer.flush()
