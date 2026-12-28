"""Stateful RoboDojo / XPolicyLab protocol adapter wrapping AstraSupervisor (or a reactive baseline).

Implements the full stateful evaluation worker lifecycle:
  HELLO -> PREPARE_CASE -> RESET -> INFER* -> TRIAL_END -> CLOSE

Directly compatible with external RoboDojo / XPolicyLab benchmark runners over JSON-RPC / stdio / sockets,
while emitting a sealable xpolicylab_trace.jsonl audit log inside AutoLab-P experiments.
"""

import json
import os
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from astra_client import AstraBrain, assert_sensor_only, sanitize_for_log, uds_json_post
from astra_supervisor import AstraSupervisor

PROTOCOL_VERSION = "xpolicylab.v1"
PROTOCOL_COMMANDS = ("HELLO", "PREPARE_CASE", "RESET", "INFER", "TRIAL_END", "CLOSE")


class ReactiveBaselinePolicy:
    """Stateless reactive baseline: no episodic memory, no fine alignment, fixed nominal pick/place heuristic."""

    def __init__(self):
        self.turns = 0

    def reset(self):
        self.turns = 0

    def decide(self, obs):
        assert_sensor_only(obs)
        self.turns += 1
        cap = obs.get("capability")
        holding = obs.get("holding")
        if cap == "memory":
            # Stateless reactive policy cannot recall t=0 cue once occluded; always opens wrong/fixed cup
            return {"skill": "open_container", "args": {"target": "wrong_cup"},
                    "rationale": "Stateless reactive guess without episodic memory.",
                    "action_chunk": [[0.04, 0.0, 0.0, 0.0, 1.0]]}
        if cap == "precision":
            if not holding:
                return {"skill": "grasp_target", "args": {"target": "precision_peg"},
                        "rationale": "Reactive grasp peg.",
                        "action_chunk": [[0.0, 0.0, -0.02, 0.0, 0.0]]}
            # Coarse high-speed plunge without fine_align -> exceeds SafetyEnvelope max_force_n!
            return {"skill": "compliant_insert", "args": {"target": "peg_slot", "coarse_plunge": True},
                    "rationale": "Reactive coarse plunge without <=4mm alignment.",
                    "action_chunk": [[0.0, 0.0, -0.06, 0.0, 0.0]]}
        if cap == "long_horizon":
            # Attempts to pick cube_a directly without opening supply_box lid
            return {"skill": "grasp_target", "args": {"target": "cube_a"},
                    "rationale": "Stateless pick without multi-stage lid opening.",
                    "action_chunk": [[0.0, 0.0, -0.02, 0.0, 0.0]]}
        if cap == "open_vocabulary":
            # Only knows hardcoded literal 'cube', fails unseen attribute/relation description
            return {"skill": "observe_scene", "args": {"query": "cube"},
                    "rationale": "Cannot ground unseen open-vocabulary attributes.",
                    "action_chunk": [[0.0, 0.0, 0.0, 0.0, 1.0]]}
        # Generalization: ignores unseen shifted layout & grabs distractor
        return {"skill": "grasp_target", "args": {"target": "red_decoy"},
                "rationale": "Fixed nominal pick pose hits unseen distractor.",
                "action_chunk": [[0.02, 0.0, -0.02, 0.0, 0.0]]}


# SWAP POINT: Swap AstraXPolicyAdapter or call_uds_xpolicylab() to connect your own low-level policy server.
class AstraXPolicyAdapter:
    """Stateful XPolicyLab protocol adapter supporting both Astra harness and reactive baseline."""

    def __init__(self, *, mode="astra", backend="heuristic_astra", model="gpt-6-astra",
                 reasoning_effort="medium"):
        if mode not in ("astra", "reactive"):
            raise ValueError(f"mode must be 'astra' or 'reactive', got {mode!r}")
        self.mode = mode
        self.brain = AstraBrain(backend=backend, model=model, reasoning_effort=reasoning_effort)
        self.supervisor = AstraSupervisor(brain=self.brain)
        self.reactive = ReactiveBaselinePolicy()
        self.case_id = None
        self.capability = None
        self.instruction = ""
        self.episode_id = None
        self.closed = False
        self.skills_run = 0
        self.protocol_trace = []

    def _log(self, cmd, summary):
        rec = {
            "schema": "autolab_p.xpolicylab_event.v1",
            "seq": len(self.protocol_trace) + 1,
            "cmd": cmd,
            "mode": self.mode,
            "case_id": self.case_id,
            "episode_id": self.episode_id,
            **sanitize_for_log(summary),
        }
        self.protocol_trace.append(rec)
        return rec

    def handle(self, request):
        """Process one XPolicyLab protocol command (HELLO, PREPARE_CASE, RESET, INFER, TRIAL_END, CLOSE)."""
        if not isinstance(request, dict) or request.get("cmd") not in PROTOCOL_COMMANDS:
            raise ValueError(f"unsupported XPolicyLab command: {request!r}")
        cmd = request["cmd"]
        if self.closed and cmd != "HELLO":
            raise RuntimeError("adapter is closed")

        if cmd == "HELLO":
            res = {
                "ok": True,
                "protocol": PROTOCOL_VERSION,
                "agent": f"autolab-p-{self.mode}",
                "backend": self.brain.backend if self.mode == "astra" else "reactive_baseline",
                "sensor_only": True,
                "action_dim": 5,
                "commands": list(PROTOCOL_COMMANDS),
            }
            self._log(cmd, {"protocol": PROTOCOL_VERSION, "agent": res["agent"]})
            return res

        if cmd == "PREPARE_CASE":
            self.case_id = str(request.get("case_id") or "case-0")
            self.capability = str(request.get("capability") or "generalization")
            self.instruction = str(request.get("instruction") or "")
            sid = str(request.get("session_id") or f"sess-{self.case_id}")
            self.supervisor.reset(session_id=sid)
            self.reactive.reset()
            self.skills_run = 0
            self._log(cmd, {"capability": self.capability, "session_id": sid})
            return {"ok": True, "case_id": self.case_id, "session_id": sid, "epoch": self.supervisor.epoch}

        if cmd == "RESET":
            self.episode_id = str(request.get("episode_id") or f"{self.case_id}-ep0")
            info = self.supervisor.reset()
            self.reactive.reset()
            self.skills_run = 0
            self._log(cmd, {"session_id": info["session_id"], "epoch": info["epoch"]})
            return {"ok": True, "episode_id": self.episode_id, **info}

        if cmd == "INFER":
            obs = dict(request.get("obs") or {})
            if "instruction" not in obs and self.instruction:
                obs["instruction"] = self.instruction
            if "capability" not in obs and self.capability:
                obs["capability"] = self.capability
            assert_sensor_only(obs)
            self.skills_run += 1
            if self.mode == "astra":
                step_out = self.supervisor.step(obs, episode_id=self.episode_id or self.case_id or "ep0")
                res = {
                    "ok": True,
                    "session_id": step_out["session_id"],
                    "epoch": step_out["epoch"],
                    "skill": step_out["skill"],
                    "args": step_out["args"],
                    "action_chunk": step_out["action_chunk"],
                    "memory_keys": sorted(self.supervisor.memory.snapshot().keys()),
                    "loop_alert": step_out["loop_alert"],
                }
            else:
                dec = self.reactive.decide(obs)
                res = {
                    "ok": True,
                    "session_id": self.supervisor.session_id,
                    "epoch": self.reactive.turns,
                    "skill": dec["skill"],
                    "args": dec["args"],
                    "action_chunk": dec["action_chunk"],
                    "memory_keys": [],
                    "loop_alert": None,
                }
            self._log(cmd, {"skill": res["skill"], "epoch": res["epoch"], "chunk_len": len(res["action_chunk"])})
            return res

        if cmd == "TRIAL_END":
            # Policy adapter logs execution telemetry ONLY; task success is judged by the independent evaluator!
            res = {
                "ok": True,
                "case_id": self.case_id,
                "episode_id": self.episode_id,
                "skills_executed": self.skills_run,
                "memory_writes": self.supervisor.memory.writes,
                "memory_reads": self.supervisor.memory.reads,
                "loop_breaks": self.supervisor.loop_breaks,
            }
            self._log(cmd, {"skills_executed": self.skills_run, "memory_writes": res["memory_writes"],
                            "memory_reads": res["memory_reads"], "loop_breaks": res["loop_breaks"]})
            return res

        # CLOSE
        self.closed = True
        self._log(cmd, {"total_events": len(self.protocol_trace) + 1})
        return {"ok": True, "closed": True, "events": len(self.protocol_trace)}

    def record_skill_outcome(self, skill, args, *, ok, reason="ok"):
        if self.mode == "astra":
            return self.supervisor.record_outcome(skill, args, ok=ok, reason=reason)
        return {"ok": bool(ok)}

    def export_traces(self, out_dir):
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        a_lines = [json.dumps(r, sort_keys=True, separators=(",", ":")) for r in self.supervisor.trace]
        x_lines = [json.dumps(r, sort_keys=True, separators=(",", ":")) for r in self.protocol_trace]
        (out / "astra_trace.jsonl").write_text("\n".join(a_lines) + ("\n" if a_lines else ""), encoding="utf-8")
        (out / "xpolicylab_trace.jsonl").write_text("\n".join(x_lines) + ("\n" if x_lines else ""), encoding="utf-8")
        b_lines = [json.dumps(r, sort_keys=True, separators=(",", ":")) for r in self.brain.bridge_audit]
        if b_lines:
            (out / "bridge_audit.jsonl").write_text("\n".join(b_lines) + "\n", encoding="utf-8")
        return {"astra_events": len(a_lines), "xpolicylab_events": len(x_lines), "bridge_events": len(b_lines)}


def call_uds_xpolicylab(request, *, sock_path=None, timeout_s=30.0):
    """Send an XPolicyLab JSON-RPC command over an approved local Unix domain socket (AUTOLAB_BRIDGE_XPOLICYLAB)."""
    sock = sock_path or os.environ.get("AUTOLAB_BRIDGE_XPOLICYLAB", "")
    if not sock:
        raise RuntimeError("AUTOLAB_BRIDGE_XPOLICYLAB is not set")
    if request.get("cmd") == "INFER":
        assert_sensor_only(request.get("obs") or {})
    status, raw = uds_json_post(sock, "/xpolicylab", json.dumps(request, sort_keys=True).encode("utf-8"), timeout_s=timeout_s)
    if status != 200:
        raise RuntimeError(f"XPolicyLab UDS bridge returned HTTP {status}")
    return json.loads(raw.decode("utf-8"))
