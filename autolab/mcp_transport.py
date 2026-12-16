"""Minimal stdio transport shared by the AutoLab composition root."""

import json
import sqlite3
import sys

from .local_runs import RunError


PROTOCOL = "2024-11-05"


def tool_list(tools):
    for name, (_, types, required) in tools.items():
        yield {"name": name, "inputSchema": {"type": "object", "additionalProperties": False,
                   "properties": {key: {"type": kind} for key, kind in types.items()}, "required": list(required)}}


class TransportError(ValueError):
    """A frame that is not a usable request; code is the recorded transport error code."""

    def __init__(self, code, message, rpc=-32602):
        super().__init__(message)
        self.code, self.rpc = code, rpc


def tool_call(tools, params, log=None, gate=None):
    name, args = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str):
        raise TransportError("invalid_request", "tool name must be a string")
    if name not in tools:
        raise TransportError("unknown_tool", "tool is not available on this server")
    function, types, required = tools[name]
    python_types = {"string": str, "integer": int}
    if (not isinstance(args, dict) or set(args) - types.keys() or set(required) - args.keys()
            or any(type(value) is not python_types[types[key]] for key, value in args.items())):
        if log:
            log.tool(name, "invalid_arguments")
        raise ValueError("invalid tool arguments")
    run_id = args.get("run_id")
    if gate is not None:
        # The caller is checked before the tool runs: a refused call reaches no experiment store.
        from .access import Denied
        try:
            gate.check(name, args)
        except Denied as error:
            if log:
                log.tool(name, "denied", run_id)
            return {"content": [{"type": "text", "text": f"denied ({error.reason}): {error}"}], "isError": True}
    try:
        result = {"content": [{"type": "text", "text": json.dumps(function(**args), ensure_ascii=False)}]}
    except sqlite3.Error as error:
        code, result = "store_error", {"content": [{"type": "text", "text": str(error)}], "isError": True}
    except (ValueError, RunError) as error:
        code, result = "run_error", {"content": [{"type": "text", "text": str(error)}], "isError": True}
    else:
        code = None
    if log:
        log.tool(name, code, run_id)
    return result


def serve(name, tools, source=None, sink=None, log=None, gate=None):
    source = sys.stdin if source is None else source
    sink = sys.stdout if sink is None else sink
    initialized = False
    for line in source:
        identifier = None
        try:
            try:
                request = json.loads(line)
            except json.JSONDecodeError as error:
                raise TransportError("parse_error", "could not parse JSON", -32700) from error
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise TransportError("invalid_request", "invalid JSON-RPC request")
            method = request.get("method")
            if "id" not in request:
                continue
            identifier = request["id"]
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise TransportError("invalid_request", "params must be an object")
            if method == "initialize":
                initialized = True
                body = {"result": {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                                   "serverInfo": {"name": name, "version": "0.1.0"}}}
            elif method == "ping":
                body = {"result": {}}
            elif not initialized:
                raise TransportError("not_initialized", "server is not initialized", -32002)
            elif method == "tools/list":
                body = {"result": {"tools": list(tool_list(tools))}}
            elif method == "tools/call":
                body = {"result": tool_call(tools, params, log, gate)}
            else:
                raise TransportError("method_not_found", "method not found", -32601)
        except TransportError as error:
            if log:
                log.transport(error.code)
            body = {"error": {"code": error.rpc, "message": str(error)}}
        except ValueError as error:
            body = {"error": {"code": -32602, "message": str(error)}}
        print(json.dumps({"jsonrpc": "2.0", "id": identifier, **body}, ensure_ascii=False), file=sink, flush=True)
