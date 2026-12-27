"""AutoLab-P MCP server: 20 tools over stdio JSON-RPC 2.0 (8 Physical AI/Sim + 12 core AutoLab), via autolab_p.pipeline (P3).

MODULE_VERSION 1.2 (1.0: env/phys/core tools; 1.1: sim_probe/init/onboard; 1.2: exp_plan/exp_run 20-tool superset)
"""

import argparse, json, math, os, sys
from . import pipeline

MODULE_VERSION = "1.2"
PROTOCOL, SERVER_VERSION = "2024-11-05", "0.3.4"
_STR, _OBJ = {"type": "string"}, {"type": "object"}
_ENG = {"type": "string", "enum": ["mujoco", "isaacsim", "isaaclab"]}
TARGET = {"type": "string", "description": "an exp_id or a run_id"}
CORE_LAUNCH = {"exp": {"type": ["string", "object"]}, "modules": _OBJ, "options": _OBJ, "require_modules": _OBJ, "target": _OBJ}
PHYS_LAUNCH = {**CORE_LAUNCH, "environment": {"type": ["string", "object"]}}
_lkw = lambda a, keys: {k: a.get(k) for k in keys}
_CK, _PK = ("modules", "options", "target", "require_modules"), ("environment", "modules", "options", "target", "require_modules")

_SPEC = {
    "env_list": ("List registered Physical AI environment@v pins. Read only.", {}, [], lambda s, a: pipeline.list_envs(s.lab)),
    "env_register": ("Validate and pin immutable autolab_p.environment.v1 spec files.", {"paths": {"type": "array", "minItems": 1, "items": _STR}}, ["paths"], lambda s, a: pipeline.register_env(s.lab, a["paths"])),
    "phys_plan": ("Plan a Physical AI experiment with bound environment@v. Read only.", PHYS_LAUNCH, [], lambda s, a: pipeline.plan_physical(s.lab, a.get("exp"), **_lkw(a, _PK))),
    "phys_run": ("Run an approved Physical AI plan in a detached setsid session (fail-closed hardware_clearance).", {**PHYS_LAUNCH, "plan_digest": _STR, "hardware_clearance": _OBJ}, ["plan_digest"],
                 lambda s, a: pipeline.run_physical(s.lab, a.get("exp"), a["plan_digest"], s.caller, hardware_clearance=a.get("hardware_clearance"), detach=True, actor=f"mcp:{s.caller}", surface=f"autolab-p mcp {MODULE_VERSION}", **_lkw(a, _PK))),
    "phys_inspect": ("Inspect sealed Physical AI evidence (episodes, safety, trajectory, room, intervention). Read only.", {"target": TARGET}, ["target"], lambda s, a: pipeline.inspect_physical(s.lab, a["target"])),
    "sim_probe": ("Inspect a Python venv/conda/python.sh or container image for simulator readiness. Read only.",
                  {"engine": {"type": "string", "enum": ["auto", "mujoco", "isaacsim", "isaaclab"]}, "python_path": _STR, "image": _STR}, [],
                  lambda s, a: pipeline.probe_sim(engine=a.get("engine", "auto"), python_path=a.get("python_path"), image=a.get("image"))),
    "sim_init": ("Scaffold a MuJoCo, Isaac Sim, or Isaac Lab project.",
                 {"engine": _ENG, "out_dir": _STR, "name": _STR, "scene": _STR, "dof": {"type": "integer", "minimum": 1, "maximum": 128},
                  "timestep_s": {"type": "number", "minimum": 1e-6, "maximum": 10.0}, "episodes": {"type": "integer", "minimum": 1, "maximum": 10000}, "runtime_pin": _STR}, ["engine", "out_dir"],
                 lambda s, a: pipeline.init_project(a["engine"], a["out_dir"], name=a.get("name"), scene=a.get("scene"), dof=a.get("dof", 7), timestep_s=a.get("timestep_s"), episodes=a.get("episodes", 20), runtime_pin=a.get("runtime_pin"))),
    "sim_onboard": ("Capture a simulator Python venv or create a pinned @sha256: container runtime spec.",
                    {"engine": _ENG, "name": _STR, "out_dir": _STR, "python_path": _STR, "image": _STR, "version": _STR,
                     "accelerator": {"type": "string", "enum": ["auto", "cpu", "nvidia"]}, "arch": {"type": "string", "enum": ["x86_64", "aarch64"]},
                     "gpu_access": {"type": "string", "enum": ["gpus", "cdi", "none"]}, "provides": {"type": "array", "items": _STR},
                     "tier": {"type": "string", "enum": ["real", "smoke", "dryrun"]}, "register": {"type": "boolean"}, "provision_node": _STR}, ["engine", "name", "out_dir"],
                    lambda s, a: pipeline.onboard_sim(s.lab, engine=a["engine"], name=a["name"], out_dir=a["out_dir"], python_path=a.get("python_path"), image=a.get("image"), version=a.get("version", "1"),
                                                      accelerator=a.get("accelerator", "auto"), arch=a.get("arch"), gpu_access=a.get("gpu_access"), provides=a.get("provides"), tier=a.get("tier", "real"),
                                                      register=a.get("register") is True, provision_node=a.get("provision_node"))),
    "pool_status": ("Probe compute pool nodes, devices, venvs, caches and quiet policy.", {}, [], lambda s, a: pipeline.pool_status(s.lab)),
    "spec_list": ("List registered AutoLab runtime/executor/benchmark pins. Read only.", {"kind": _STR}, [], lambda s, a: pipeline.specs(s.lab, a.get("kind"))),
    "spec_register": ("Validate and pin AutoLab runtime, executor or benchmark spec files.", {"paths": {"type": "array", "minItems": 1, "items": _STR}}, ["paths"], lambda s, a: pipeline.register(s.lab, a["paths"])),
    "exp_plan": ("Plan a core AutoLab experiment without physical environment binding. Read only.", CORE_LAUNCH, [], lambda s, a: pipeline.core_plan(s.lab, a.get("exp"), **_lkw(a, _CK))),
    "exp_run": ("Launch an approved core AutoLab plan in an independent detached setsid session.", {**CORE_LAUNCH, "plan_digest": _STR}, ["plan_digest"],
                lambda s, a: pipeline.core_run(s.lab, a.get("exp"), a["plan_digest"], s.caller, detach=True, actor=f"mcp:{s.caller}", surface=f"autolab-p mcp {MODULE_VERSION}", **_lkw(a, _CK))),
    "exp_list": ("List experiments, newest first. Read only.", {"state": {"type": "string", "enum": ["running", "stopped", "done"]}, "verdict": _STR, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, [],
                 lambda s, a: pipeline.experiments(s.lab, state=a.get("state"), verdict=a.get("verdict"), limit=a.get("limit", 50))),
    "exp_status": ("States and progress of every slot and run; wait_seconds optional.", {"exp_id": _STR, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}}, ["exp_id"],
                   lambda s, a: pipeline.status(s.lab, a["exp_id"], a.get("wait_seconds", 0))),
    "exp_cancel": ("Stop a running experiment or run.", {"target": TARGET}, ["target"], lambda s, a: pipeline.cancel(s.lab, a["target"])),
    "exp_compare": ("Compare arms and verdict (read only unless record_conclusion=true).", {"exp_id": _STR, "record_conclusion": {"type": "boolean"}}, ["exp_id"],
                    lambda s, a: pipeline.compare(s.lab, a["exp_id"], record=a.get("record_conclusion") is True)),
    "exp_trace": ("Full provenance trace (specs, runs, 5 axes, evidence, conclusion).", {"target": TARGET}, ["target"], lambda s, a: pipeline.trace(s.lab, a["target"])),
    "run_log": ("Read-only live or recorded log tail of a run plus 5 axes.", {"run_id": _STR, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}}, ["run_id"],
                lambda s, a: pipeline.run_log(s.lab, a["run_id"], tail_bytes=a.get("tail_bytes", 16384))),
    "run_artifact": ("List sealed outputs or read one SHA-256 verified artifact.", {"run_id": _STR, "path": _STR, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}}, ["run_id"],
                     lambda s, a: pipeline.artifact_read(s.lab, a["run_id"], path=a.get("path"), max_bytes=a.get("max_bytes", 32768))),
}
TOOLS = {k: v[:3] for k, v in _SPEC.items()}

class ToolError(RuntimeError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(f"{reason}: {message}")

def _type_ok(value, rule):
    if "enum" in rule and value not in rule["enum"]: return False
    kinds = rule.get("type") if isinstance(rule.get("type"), list) else [rule.get("type")]
    lo, hi = rule.get("minimum", -math.inf), rule.get("maximum", math.inf)
    for kind in kinds:
        if (kind == "string" and isinstance(value, str)) or (kind == "boolean" and isinstance(value, bool)) or (kind == "object" and isinstance(value, dict)): return True
        if kind == "integer" and isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi: return True
        if kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and lo <= value <= hi: return True
        if kind == "array" and isinstance(value, list) and len(value) >= rule.get("minItems", 0) and ("items" not in rule or all(_type_ok(i, rule["items"]) for i in value)): return True
    return False

def strict_loads(text):
    return json.loads(text, parse_constant=lambda name: (_ for _ in ()).throw(ValueError(f"{name} is not JSON")))

class Server:
    def __init__(self, lab, caller):
        if not caller: raise ValueError("the server needs a caller")
        self.lab, self.caller = lab, caller

    def call(self, name, arguments):
        if name not in _SPEC: raise ToolError("unknown_tool", str(name))
        _, props, required, fn = _SPEC[name]
        extra, missing = set(arguments) - set(props), [k for k in required if k not in arguments]
        if extra or missing: raise ToolError("bad_arguments", f"unknown {sorted(extra)} missing {missing}")
        wrong = sorted(k for k, v in arguments.items() if not _type_ok(v, props[k]))
        if wrong: raise ToolError("bad_arguments", f"wrong type for {wrong}")
        return fn(self, arguments)

    def handle(self, message):
        method, ident = message.get("method"), message.get("id")
        if ident is None: return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "autolab-p", "version": SERVER_VERSION}}
            elif method == "ping": result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": n, "description": t, "inputSchema": {"type": "object", "properties": p, "required": r, "additionalProperties": False}} for n, (t, p, r) in TOOLS.items()]}
            elif method == "tools/call":
                params = message.get("params")
                arguments = (params.get("arguments") or {}) if isinstance(params, dict) else None
                if not isinstance(arguments, dict): return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "params"}}
                result = self._tool(params.get("name"), arguments)
            else:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"no method {method}"}}
        except Exception as err:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": str(err)}}
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    def _tool(self, name, arguments):
        try: answer, failed, outcome = self.call(name, arguments), False, "ok"
        except Exception as err:
            reason = getattr(err, "reason", None) or type(err).__name__
            answer = {"error": reason, "message": str(err), **(getattr(err, "detail", None) or {}), **({"problems": err.problems} if getattr(err, "problems", None) else {})}
            failed, outcome = True, f"error: {reason}"
        try: pipeline.record_call(self.lab, self.caller, str(name), arguments, outcome)
        except Exception: pass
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
    parser = argparse.ArgumentParser(prog="autolab-p-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True)
    args = parser.parse_args(argv)
    Server(pipeline.PhysLab(args.home, args.pool), args.caller).serve()
    return 0

if __name__ == "__main__": sys.exit(main())
