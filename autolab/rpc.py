"""Shared strict JSON-RPC 2.0 stdio server and schema validation for MCP surfaces.

MODULE_VERSION 1.1 (1.1: enforce string minLength/maxLength in type_ok)
"""

import json
import math
import sys

MODULE_VERSION = "1.1"
PROTOCOL = "2024-11-05"


class ToolError(RuntimeError):
    """Raised when an MCP tool call names an unknown tool or invalid arguments."""

    def __init__(self, reason, message):
        self.reason = reason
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


def error_payload(err):
    reason = getattr(err, "reason", None) or type(err).__name__
    payload = {"error": reason, "message": str(err)}
    detail = getattr(err, "detail", None)
    if isinstance(detail, dict):
        payload.update(detail)
    problems = getattr(err, "problems", None)
    if problems:
        payload["problems"] = problems
    return reason, payload


class JsonRpcServer:
    """Line-oriented JSON-RPC 2.0 dispatcher shared by AutoLab MCP servers."""

    def __init__(self, *, server_name, server_version, spec_map, context=None, on_call=None):
        self.server_name = server_name
        self.server_version = server_version
        self.spec_map = spec_map
        self.context = context
        self.on_call = on_call
        self.tools = {name: entry[:3] for name, entry in spec_map.items()}

    def call(self, name, arguments):
        if name not in self.spec_map:
            raise ToolError("unknown_tool", str(name))
        _, props, required, handler = self.spec_map[name]
        extra = set(arguments) - set(props)
        missing = [key for key in required if key not in arguments]
        if extra or missing:
            raise ToolError("bad_arguments", f"unknown {sorted(extra)} missing {missing}")
        wrong = sorted(key for key, value in arguments.items() if not type_ok(value, props[key]))
        if wrong:
            raise ToolError("bad_arguments", f"wrong type for {wrong}")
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
            reason, answer = error_payload(err)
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
