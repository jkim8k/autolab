"""Astra one-skill-at-a-time supervisor: epoch fencing, failure-signature/cycle breaker, episodic memory, chunk compiler.

Key mechanisms:
  - (session_id, epoch) fencing: stale decisions from earlier turns or sessions are rejected fail-closed.
  - reason_class() numeric masking + failure_signature() (MAX_IDENTICAL_ATTEMPTS = 2).
  - Pure observation/action cycle-period (2..6) detector breaking repetitive skill loops.
  - EpisodicMemory notebook (remember/recall) enabling occluded Memory benchmark tasks.
  - Skill-to-continuous-action-chunk compiler outputting bounded [dx, dy, dz, dyaw, gripper] chunks.
"""

import hashlib
import json
import math
import re
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from astra_client import AstraBrain, assert_sensor_only, sanitize_for_log

MAX_IDENTICAL_ATTEMPTS = 2
MIN_CYCLE_PERIOD = 2
MAX_CYCLE_PERIOD = 6

_NUM_RE = re.compile(r"[-+]?(?:\d+\.\d+|\d+)(?:[eE][-+]?\d+)?")
_HEX_RE = re.compile(r"\b(?:0x)?[0-9a-f]{8,}\b", re.I)


def _canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def reason_class(reason):
    """Mask volatile numbers/coordinates/IDs so drifted repeats share one canonical failure class."""
    text = str(reason or "ok").strip().lower()
    text = _HEX_RE.sub("<id>", text)
    text = _NUM_RE.sub("<num>", text)
    return re.sub(r"\s+", " ", text)[:120]


def failure_signature(skill, args, reason):
    """Deterministic failure signature over (skill, normalized args, reason_class)."""
    norm_args = {}
    for k, v in sorted((args or {}).items()):
        if isinstance(v, float):
            norm_args[k] = round(v, 3)
        else:
            norm_args[k] = v
    payload = {"skill": str(skill), "args": norm_args, "reason_class": reason_class(reason)}
    return hashlib.sha256(_canon(payload).encode("utf-8")).hexdigest()[:16]


def detect_cycle(signatures, *, min_period=MIN_CYCLE_PERIOD, max_period=MAX_CYCLE_PERIOD):
    """Pure cycle detector over recent observation/skill signatures for periods 2..6."""
    n = len(signatures)
    for period in range(int(min_period), int(max_period) + 1):
        if n >= 2 * period and signatures[-period:] == signatures[-2 * period:-period]:
            return {"cycle_detected": True, "period": period}
    return {"cycle_detected": False, "period": None}


class EpisodicMemory:
    """Episode-scoped memory notebook (remember/recall) cleared cleanly on reset."""

    def __init__(self):
        self._store = {}
        self.writes = 0
        self.reads = 0

    def reset(self):
        self._store.clear()
        self.writes = 0
        self.reads = 0

    def remember(self, key, value, *, step=0):
        k = str(key)
        self._store[k] = {"value": value, "step": int(step)}
        self.writes += 1
        return {"key": k, "value": value, "step": int(step)}

    def recall(self, key):
        k = str(key)
        self.reads += 1
        entry = self._store.get(k)
        return entry["value"] if entry is not None else None

    def snapshot(self):
        return {k: v["value"] for k, v in sorted(self._store.items())}


def compile_skill_to_chunks(skill, args, obs, *, max_delta=0.06, horizon=4):
    """Compile one discrete skill + egocentric obs into bounded continuous [dx, dy, dz, dyaw, gripper] chunks."""
    ee = list(obs.get("proprio_ee") or [0.0, 0.0, 0.25])
    detections = {d["name"]: d for d in (obs.get("wrist_rgb_detections") or []) if isinstance(d, dict) and "name" in d}
    grip_cur = 0.0 if obs.get("holding") else 1.0

    def _chunk_toward(goal_xyz, grip_val, steps=horizon, step_lim=max_delta):
        out = []
        cx, cy, cz = float(ee[0]), float(ee[1]), float(ee[2])
        gx, gy, gz = float(goal_xyz[0]), float(goal_xyz[1]), float(goal_xyz[2])
        for _ in range(steps):
            dx = max(-step_lim, min(step_lim, (gx - cx) / max(1, steps)))
            dy = max(-step_lim, min(step_lim, (gy - cy) / max(1, steps)))
            dz = max(-step_lim, min(step_lim, (gz - cz) / max(1, steps)))
            cx, cy, cz = cx + dx, cy + dy, cz + dz
            out.append([round(dx, 5), round(dy, 5), round(dz, 5), 0.0, float(grip_val)])
        return out

    target_name = args.get("target") or args.get("zone")
    det = detections.get(target_name) if target_name else None
    rel_pos = list(det["egocentric_offset"]) if det and "egocentric_offset" in det else None
    goal = [ee[0] + rel_pos[0], ee[1] + rel_pos[1], ee[2] + rel_pos[2]] if rel_pos else list(ee)

    if skill in ("observe_scene", "remember_fact", "recall_fact", "finish_task"):
        return [[0.0, 0.0, 0.0, 0.0, grip_cur]]
    if skill == "approach_target":
        return _chunk_toward([goal[0], goal[1], max(0.12, goal[2] + 0.04)], 1.0)
    if skill == "grasp_target":
        return [[0.0, 0.0, -0.02, 0.0, 0.0], [0.0, 0.0, 0.04, 0.0, 0.0]]
    if skill == "fine_align":
        return _chunk_toward(goal, 0.0, steps=4, step_lim=0.01)
    if skill == "compliant_insert":
        return [[0.0, 0.0, -0.015, 0.0, 0.0] for _ in range(4)]
    if skill == "open_container":
        return _chunk_toward([goal[0] + 0.08, goal[1], max(0.14, goal[2] + 0.05)], 1.0, steps=3)
    if skill == "place_in_zone":
        return _chunk_toward([goal[0], goal[1], max(0.06, goal[2])], 0.0, steps=3) + [[0.0, 0.0, 0.04, 0.0, 1.0]]
    return [[0.0, 0.0, 0.0, 0.0, grip_cur]]


class AstraSupervisor:
    """Epoch-fenced one-skill-at-a-time Astra supervisor with loop breaker and episodic memory."""

    def __init__(self, *, session_id="sess-1", brain=None, max_identical_attempts=MAX_IDENTICAL_ATTEMPTS):
        self.session_id = str(session_id)
        self.epoch = 0
        self.brain = brain if brain is not None else AstraBrain(backend="heuristic_astra")
        self.max_identical_attempts = int(max_identical_attempts)
        self.memory = EpisodicMemory()
        self._failure_counts = {}
        self._obs_skill_ring = []
        self._recent_history = []
        self.loop_breaks = 0
        self.trace = []

    def reset(self, *, session_id=None):
        if session_id is not None:
            self.session_id = str(session_id)
        self.epoch += 1
        self.memory.reset()
        self._failure_counts.clear()
        self._obs_skill_ring.clear()
        self._recent_history.clear()
        self.loop_breaks = 0
        return {"session_id": self.session_id, "epoch": self.epoch}

    def check_fence(self, *, session_id, epoch):
        """Fail-closed (session_id, epoch) fence rejecting stale planner/worker responses."""
        if str(session_id) != self.session_id:
            return {"ok": False, "reason": "session_mismatch"}
        if int(epoch) != self.epoch:
            return {"ok": False, "reason": "epoch_mismatch"}
        return {"ok": True, "reason": "ok"}

    def record_outcome(self, skill, args, *, ok, reason="ok"):
        """Update failure_signature counters and recent skill history after executing a skill."""
        rec = {"epoch": self.epoch, "skill": skill, "args": dict(args or {}), "ok": bool(ok),
               "reason_class": reason_class(reason)}
        self._recent_history.append(rec)
        if not ok:
            sig = failure_signature(skill, args, reason)
            cnt = self._failure_counts.get(sig, 0) + 1
            self._failure_counts[sig] = cnt
            return {"ok": False, "signature": sig, "attempts": cnt,
                    "blocked": cnt >= self.max_identical_attempts}
        return {"ok": True, "signature": None, "attempts": 0, "blocked": False}

    def step(self, obs, *, episode_id="ep0"):
        """Execute one epoch-fenced planning turn: sensor gate -> loop check -> decide -> memory -> action chunks."""
        assert_sensor_only(obs)
        self.epoch += 1
        cur_epoch = self.epoch

        # Check pure cycle detector and failure-signature budget before planning
        cyc = detect_cycle(self._obs_skill_ring)
        blocked_sigs = [s for s, c in self._failure_counts.items() if c >= self.max_identical_attempts]
        loop_alert = None
        if cyc["cycle_detected"] or blocked_sigs:
            self.loop_breaks += 1
            loop_alert = {
                "cycle_detected": cyc["cycle_detected"],
                "cycle_period": cyc["period"],
                "blocked_signatures": blocked_sigs,
                "reapproach": True,
            }
            self._obs_skill_ring.clear()
            self._failure_counts.clear()

        decision = self.brain.decide(
            obs,
            memory_notes=self.memory.snapshot(),
            recent_history=self._recent_history,
            loop_alert=loop_alert,
        )
        skill, args = decision["skill"], decision["args"]

        # Handle internal episodic memory skills
        mem_event = None
        if skill == "remember_fact":
            mem_event = self.memory.remember(args.get("key", "fact"), args.get("value"), step=obs.get("step", 0))
        elif skill == "recall_fact":
            val = self.memory.recall(args.get("key", "fact"))
            self.memory.remember("_recalled", True, step=obs.get("step", 0))
            mem_event = {"key": args.get("key", "fact"), "recalled": val}

        # Record pure observation + skill signature for cycle detection
        obs_sig = hashlib.sha256(_canon({
            "holding": obs.get("holding"),
            "at_target": obs.get("at_target"),
            "container_open": obs.get("container_open"),
            "placed": obs.get("placed_items"),
            "skill": skill,
            "target": args.get("target") or args.get("zone"),
        }).encode("utf-8")).hexdigest()[:12]
        self._obs_skill_ring.append(obs_sig)

        chunks = compile_skill_to_chunks(skill, args, obs)
        entry = {
            "schema": "autolab_p.astra_trace.v1",
            "episode_id": str(episode_id),
            "session_id": self.session_id,
            "epoch": cur_epoch,
            "step": int(obs.get("step", 0)),
            "capability": obs.get("capability"),
            "backend": self.brain.backend,
            "skill": skill,
            "args": sanitize_for_log(args),
            "rationale": decision["rationale"],
            "memory_event": mem_event,
            "loop_alert": loop_alert,
            "chunk_len": len(chunks),
            "sensor_only_keys": sorted(obs.keys()),
        }
        self.trace.append(entry)
        return {
            "session_id": self.session_id,
            "epoch": cur_epoch,
            "skill": skill,
            "args": args,
            "rationale": decision["rationale"],
            "action_chunk": chunks,
            "memory_event": mem_event,
            "loop_alert": loop_alert,
        }
