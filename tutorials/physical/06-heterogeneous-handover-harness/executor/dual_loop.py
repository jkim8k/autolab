"""Dual-loop per-robot harness components: StateWordHook, CardSelector, PlanProgress, HostGate, FaultInjector."""

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from protocol import ROBOT_MOBILE, ROBOT_TABLE

STATE_WORDS = (
    "<searching>",
    "<approaching>",
    "<grasping>",
    "<carrying>",
    "<handover_offering>",
    "<handover_receiving>",
    "<placing>",
    "<recovering>",
    "<blocked>",
    "<uncertain>",
)

ALLOWED_SKILLS = {
    ROBOT_MOBILE: frozenset({
        "navigate_to_point", "approach_object", "grasp_object", "lift_object",
        "move_to_handover_zone", "offer_object", "release_object", "retract_arm", "hold_object",
    }),
    ROBOT_TABLE: frozenset({
        "prepare_receive", "move_to_handover_zone", "close_gripper", "confirm_retention",
        "move_to_bin", "place_in_bin", "retract_arm", "hold_object",
    }),
}

P_CARDS = {
    "P01": "Decompose handover into host-verifiable milestones (skill:*, room:*, transfer:*).",
    "P02": "Enforce capability catalogs: fixed table_arm cannot invoke base navigation skills.",
    "P03": "Coordinate peers strictly via Room messages and semantic_status (zero cross-robot raw sensors).",
    "P04": "Require fresh receiver readiness and active bilateral grasp overlap before opening giver jaw.",
    "P05": "Verify unsupported receiver-only retention (>=0.2s, <=3mm jaw creep) before placing.",
    "P06": "On blocked state or protocol cancel, keep local holds and replan from host-verified state.",
    "P07": "Reject unverified peer completion claims; require host-verified bin placement evidence.",
}

C_CARDS = {
    "<searching>": ("C01", "Locate target object using own local observation before moving."),
    "<approaching>": ("C02", "Keep approach velocity inside SafetyEnvelope limits."),
    "<grasping>": ("C03", "Close gripper to nominal grip width and confirm own contact before lift."),
    "<carrying>": ("C04", "Maintain firm grasp while moving to the shared handover zone."),
    "<handover_offering>": ("C05", "Post offer in Room and wait for verified release_guard before opening jaw."),
    "<handover_receiving>": ("C06", "Close receiver jaw onto object and publish fresh readiness with jaw width."),
    "<placing>": ("C07", "After receiver-only retention is verified, transport object cleanly into bin."),
    "<recovering>": ("C08", "Preserve active grip on fault/cancel, realign pose, and refresh handover epoch."),
    "<blocked>": ("C09", "Halt blocked action safely without releasing object and trigger bounded outer replan."),
    "<uncertain>": ("C10", "Request fresh semantic status confirmation before committing irreversible skills."),
}

FAULT_MODES = ("none", "bridge_delay", "readiness_drop", "handover_offset", "false_done_claim")


class StateWordHook:
    """Computes one of 10 state words strictly from a robot's own local semantic state."""

    @staticmethod
    def classify(own_state):
        if own_state.get("blocked"):
            return "<blocked>"
        if own_state.get("recovering"):
            return "<recovering>"
        if own_state.get("uncertain"):
            return "<uncertain>"
        role = own_state.get("role", "giver")
        phase = own_state.get("handover_phase", "idle")
        if role == "giver":
            if phase in ("offered", "receiver_ready", "releasing"):
                return "<handover_offering>"
            if own_state.get("holding"):
                return "<carrying>"
            if own_state.get("at_object"):
                return "<grasping>"
            return "<approaching>" if own_state.get("target_visible", True) else "<searching>"
        if phase in ("offered", "receiver_ready", "releasing", "awaiting_receiver_retention"):
            return "<handover_receiving>"
        if own_state.get("holding"):
            return "<placing>" if own_state.get("at_bin") or phase == "complete" else "<carrying>"
        return "<approaching>" if own_state.get("target_visible", True) else "<searching>"


# SWAP POINT: Replace CardSelector / HostGate with your own high-level skill selector or planner policy.
class CardSelector:
    """Selects P01-P07 planning cards and at most 2 C-cards per turn; NEVER grants motor permission."""

    @staticmethod
    def select(state_word, *, is_replan=False, secondary_word=None):
        p_ids = ["P06", "P07"] if is_replan else ["P01", "P02", "P03", "P04", "P05"]
        chosen = []
        for word in (state_word, secondary_word):
            if word in C_CARDS:
                cid, text = C_CARDS[word]
                if not any(c["id"] == cid for c in chosen):
                    chosen.append({"id": cid, "word": word, "guidance": text})
            if len(chosen) >= 2:
                break
        return {
            "plan_cards": [{"id": pid, "guidance": P_CARDS[pid]} for pid in p_ids],
            "context_cards": chosen,
            "grants_motor_permission": False,
        }


class PlanProgress:
    """Outer-loop plan_epoch tracker with host-verified step completion and bounded replanning."""

    def __init__(self, episode_id, steps, *, max_replans=3):
        self.episode_id = episode_id
        self.plan_epoch = 1
        self.max_replans = int(max_replans)
        self.replans_used = 0
        self.steps = [dict(s, done=False) for s in steps]
        self.history = []
        self._log(0.0, "initial_plan", cards=CardSelector.select("<approaching>", is_replan=False))

    def _log(self, sim_time, event, **extra):
        rec = {
            "schema": "autolab_p.plan_progress.v1",
            "episode_id": self.episode_id,
            "t_s": round(float(sim_time), 5),
            "plan_epoch": self.plan_epoch,
            "event": event,
            "completed_steps": [s["step_id"] for s in self.steps if s["done"]],
            **extra,
        }
        self.history.append(rec)
        return rec

    def verify_step(self, sim_time, step_id, host_evidence):
        step = next((s for s in self.steps if s["step_id"] == step_id), None)
        if step is None:
            return {"verified": False, "reason": "unknown_step"}
        key = step["verify_key"]
        if key not in host_evidence:
            self._log(sim_time, "step_verify_refused", step_id=step_id, required=key)
            return {"verified": False, "reason": "missing_host_evidence", "required": key}
        step["done"] = True
        self._log(sim_time, "step_verified", step_id=step_id, verify_key=key)
        return {"verified": True, "step_id": step_id, "verify_key": key}

    def replan(self, sim_time, reason):
        if self.replans_used >= self.max_replans:
            self._log(sim_time, "replan_refused", reason="replan_budget_exhausted", trigger=reason)
            return {"allowed": False, "reason": "replan_budget_exhausted"}
        self.replans_used += 1
        self.plan_epoch += 1
        cards = CardSelector.select("<blocked>", is_replan=True, secondary_word="<recovering>")
        self._log(sim_time, "replan", trigger=str(reason), plan_cards=[c["id"] for c in cards["plan_cards"]],
                  context_cards=[c["id"] for c in cards["context_cards"]])
        return {"allowed": True, "plan_epoch": self.plan_epoch, "cards": cards}


class HostGate:
    """Strict host authority boundary: filters per-robot skills, enforces release_guard, rejects bogus done."""

    def authorize_skill(self, robot_id, skill_name, *, protocol=None, release_ctx=None):
        allowed = ALLOWED_SKILLS.get(robot_id)
        if allowed is None:
            return {"allowed": False, "reason": "unknown_robot", "robot": robot_id, "skill": skill_name}
        if skill_name not in allowed:
            return {"allowed": False, "reason": "capability_forbidden", "robot": robot_id, "skill": skill_name}
        if skill_name == "release_object":
            if protocol is None or release_ctx is None:
                return {"allowed": False, "reason": "missing_release_guard", "robot": robot_id, "skill": skill_name}
            guard = protocol.release_guard(**release_ctx)
            if not guard["allowed"]:
                return {"allowed": False, "reason": guard["reason"], "robot": robot_id, "skill": skill_name}
        return {"allowed": True, "reason": "ok", "robot": robot_id, "skill": skill_name}

    def authorize_done(self, host_evidence, required_keys):
        missing = [k for k in required_keys if k not in host_evidence]
        if missing:
            return {"allowed": False, "reason": "unverified_done_claim", "missing": missing}
        return {"allowed": True, "reason": "ok", "missing": []}


class FaultInjector:
    """Simulator-only fault injection feeding AutoLab's intervention='observed' axis without leaking to policy."""

    def __init__(self, mode="none", *, delay_s=1.25, offset_m=0.08):
        if mode not in FAULT_MODES:
            raise ValueError(f"unsupported fault_mode {mode!r}; expected one of {FAULT_MODES}")
        self.mode = mode
        self.delay_s = float(delay_s)
        self.offset_m = float(offset_m)
        self.fired = False

    def reset_episode(self):
        self.fired = False

    def trigger(self, monitor, episode_id, step, detail):
        self.fired = True
        monitor.record_observed(episode_id, step, f"fault:{self.mode}", detail)
        return {"fault": self.mode, "step": step, "detail": detail}
