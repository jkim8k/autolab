"""Fail-closed heterogeneous handover transfer protocol bound to (transfer_id, task_id, session_id, epoch).

Enforces:
  - Readiness TTL freshness before every giver jaw-opening step (release_guard)
  - Active bilateral grasp overlap (>= min_overlap_samples) before release
  - Hold-preserving cancellation (cancel NEVER opens either gripper)
  - Unsupported receiver-only post-release retention proof (<= 3 mm jaw narrowing, >= 0.20 s hold)
"""

ROBOT_MOBILE = "mobile_arm"
ROBOT_TABLE = "table_arm"


class HandoverProtocol:
    """Fail-closed handover transfer state machine bound to (transfer_id, task_id, session_id, epoch)."""

    PHASES = ("idle", "offered", "receiver_ready", "releasing", "awaiting_receiver_retention", "complete", "cancelled")

    def __init__(self, *, task_id, session_id, transfer_id="xfer-1", readiness_ttl_s=1.0,
                 max_jaw_narrowing_m=0.003, min_receiver_hold_s=0.20, min_overlap_samples=3):
        self.task_id = str(task_id)
        self.session_id = str(session_id)
        self.transfer_id = str(transfer_id)
        self.epoch = 0
        self.phase = "idle"
        self.readiness_ttl_s = float(readiness_ttl_s)
        self.max_jaw_narrowing_m = float(max_jaw_narrowing_m)
        self.min_receiver_hold_s = float(min_receiver_hold_s)
        self.min_overlap_samples = int(min_overlap_samples)
        self.ready_at = None
        self.ready_jaw_gap_m = None
        self.released_at = None
        self.overlap_confirmed_steps = 0
        self.events = []

    def _emit(self, sim_time, event, **extra):
        rec = {
            "schema": "autolab_p.handover_event.v1",
            "t_s": round(float(sim_time), 5),
            "task_id": self.task_id,
            "session_id": self.session_id,
            "transfer_id": self.transfer_id,
            "epoch": self.epoch,
            "phase": self.phase,
            "event": event,
            **extra,
        }
        self.events.append(rec)
        return rec

    def _binding_ok(self, transfer_id, epoch):
        if transfer_id is not None and str(transfer_id) != self.transfer_id:
            return False, "transfer_id_mismatch"
        if epoch is not None and int(epoch) != self.epoch:
            return False, "epoch_mismatch"
        return True, None

    def offer(self, sim_time, *, giver=ROBOT_MOBILE, receiver=ROBOT_TABLE):
        if self.phase not in ("idle", "cancelled"):
            return {"ok": False, "reason": f"cannot_offer_in_{self.phase}"}
        self.epoch += 1
        self.phase = "offered"
        self.ready_at = None
        self.ready_jaw_gap_m = None
        self.released_at = None
        self.overlap_confirmed_steps = 0
        self._emit(sim_time, "offered", giver=giver, receiver=receiver)
        return {"ok": True, "transfer_id": self.transfer_id, "epoch": self.epoch, "phase": self.phase}

    def mark_receiver_ready(self, sim_time, *, receiver_jaw_gap_m, fingertip_contact=True,
                            gripper_closed=True, transfer_id=None, epoch=None):
        ok, err = self._binding_ok(transfer_id, epoch)
        if not ok:
            self._emit(sim_time, "ready_refused", reason=err)
            return {"ok": False, "reason": err}
        if self.phase != "offered":
            return {"ok": False, "reason": f"unexpected_phase_{self.phase}"}
        if not (fingertip_contact and gripper_closed):
            self._emit(sim_time, "ready_refused", reason="receiver_not_grasping")
            return {"ok": False, "reason": "receiver_not_grasping"}
        self.ready_at = float(sim_time)
        self.ready_jaw_gap_m = float(receiver_jaw_gap_m)
        self.phase = "receiver_ready"
        self._emit(sim_time, "receiver_ready", receiver_jaw_gap_m=round(self.ready_jaw_gap_m, 5))
        return {"ok": True, "epoch": self.epoch, "ready_at": self.ready_at, "phase": self.phase}

    def release_guard(self, sim_time, *, transfer_id, epoch, bilateral_contact,
                      both_grippers_closed, giver_holding=True):
        """Fail-closed check required before EVERY giver jaw-opening step."""
        ok, err = self._binding_ok(transfer_id, epoch)
        if not ok:
            self._emit(sim_time, "release_refused", reason=err)
            return {"allowed": False, "reason": err}
        if self.phase not in ("receiver_ready", "releasing"):
            self._emit(sim_time, "release_refused", reason=f"invalid_phase_{self.phase}")
            return {"allowed": False, "reason": f"invalid_phase_{self.phase}"}
        if self.ready_at is None or (float(sim_time) - self.ready_at) > self.readiness_ttl_s:
            self._emit(sim_time, "release_refused", reason="stale_readiness")
            return {"allowed": False, "reason": "stale_readiness"}
        if not giver_holding:
            self._emit(sim_time, "release_refused", reason="giver_not_holding")
            return {"allowed": False, "reason": "giver_not_holding"}
        if not (bilateral_contact and both_grippers_closed):
            self._emit(sim_time, "release_refused", reason="no_bilateral_overlap")
            return {"allowed": False, "reason": "no_bilateral_overlap"}
        self.phase = "releasing"
        self.overlap_confirmed_steps += 1
        self._emit(sim_time, "release_allowed", overlap_confirmed_steps=self.overlap_confirmed_steps)
        return {"allowed": True, "overlap_confirmed_steps": self.overlap_confirmed_steps, "phase": self.phase}

    def mark_giver_released(self, sim_time):
        if self.phase != "releasing" or self.overlap_confirmed_steps < self.min_overlap_samples:
            self._emit(sim_time, "release_complete_refused", reason="insufficient_overlap_steps",
                       overlap_confirmed_steps=self.overlap_confirmed_steps)
            return {"ok": False, "reason": "insufficient_overlap_steps"}
        self.phase = "awaiting_receiver_retention"
        self.released_at = float(sim_time)
        self._emit(sim_time, "giver_released")
        return {"ok": True, "phase": self.phase}

    def confirm_receiver_retention(self, sim_time, *, receiver_jaw_gap_m, support_contact, hold_duration_s):
        """Post-release receiver-only retention proof: <= 3 mm jaw narrowing and >= 0.2 s unsupported hold."""
        if self.phase != "awaiting_receiver_retention":
            return {"ok": False, "reason": f"invalid_phase_{self.phase}"}
        if support_contact:
            self._emit(sim_time, "retention_refused", reason="external_support_contact")
            return {"ok": False, "reason": "external_support_contact"}
        narrowing = (self.ready_jaw_gap_m - float(receiver_jaw_gap_m)) if self.ready_jaw_gap_m is not None else 0.0
        if narrowing > self.max_jaw_narrowing_m:
            self._emit(sim_time, "retention_refused", reason="jaw_narrowing_slip",
                       jaw_narrowing_m=round(narrowing, 5))
            return {"ok": False, "reason": "jaw_narrowing_slip", "jaw_narrowing_m": narrowing}
        if float(hold_duration_s) < self.min_receiver_hold_s:
            self._emit(sim_time, "retention_refused", reason="hold_duration_too_short",
                       hold_duration_s=round(float(hold_duration_s), 5))
            return {"ok": False, "reason": "hold_duration_too_short"}
        self.phase = "complete"
        self._emit(sim_time, "complete", jaw_narrowing_m=round(narrowing, 5),
                   hold_duration_s=round(float(hold_duration_s), 5))
        return {"ok": True, "phase": self.phase, "evidence": f"transfer:{self.transfer_id}:complete"}

    def cancel(self, sim_time, *, reason, actor="host"):
        """Fail-closed cancellation: NEVER opens either gripper; each robot keeps its local hold."""
        self.phase = "cancelled"
        self.ready_at = None
        self._emit(sim_time, "cancelled", reason=str(reason), actor=str(actor),
                   open_giver_gripper=False, open_receiver_gripper=False, hold_policy="preserve_local_hold")
        return {"ok": True, "phase": self.phase, "open_giver_gripper": False,
                "open_receiver_gripper": False, "reason": str(reason)}
