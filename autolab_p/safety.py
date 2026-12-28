"""Hard safety envelopes, runtime safety monitoring, and fail-closed hardware clearance gating.

MODULE_VERSION 1.0 (SafetyEnvelope, SafetyMonitor five-state intervention axis, fail-closed require_clearance)
"""

import math
import time

MODULE_VERSION = "1.0"
SAFETY_SCHEMA = "autolab_p.safety.v1"
INTERVENTION_STATES = ("armed", "not_triggered", "applied", "observed", "released")
HARDWARE_MODES = ("hardware_in_loop", "real_robot")


class SafetyError(RuntimeError):
    def __init__(self, reason, message, detail=None):
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


class SafetyEnvelope:
    def __init__(
        self,
        *,
        on_violation="stop",
        workspace_bounds=None,
        max_joint_vel=None,
        max_force_n=None,
        max_steps=None,
        watchdog_s=None,
        require_clearance=False,
    ):
        self.on_violation = on_violation
        self.workspace_bounds = workspace_bounds
        self.max_joint_vel = max_joint_vel
        self.max_force_n = max_force_n
        self.max_steps = max_steps
        self.watchdog_s = watchdog_s
        self.require_clearance = bool(require_clearance)

    @classmethod
    def from_env(cls, env_spec):
        saf = (env_spec or {}).get("safety") or {}
        need_clear = bool(saf.get("require_clearance") or env_spec.get("mode") in HARDWARE_MODES)
        return cls(
            on_violation=saf.get("on_violation", "stop"),
            workspace_bounds=saf.get("workspace_bounds"),
            max_joint_vel=saf.get("max_joint_vel"),
            max_force_n=saf.get("max_force_n"),
            max_steps=saf.get("max_steps"),
            watchdog_s=saf.get("watchdog_s"),
            require_clearance=need_clear,
        )

    def to_dict(self):
        keys = (
            "on_violation",
            "workspace_bounds",
            "max_joint_vel",
            "max_force_n",
            "max_steps",
            "watchdog_s",
            "require_clearance",
        )
        return {key: getattr(self, key) for key in keys if getattr(self, key) is not None}

    def check_step(self, *, position=None, joint_vel=None, force_n=None, step=None, dt_s=None):
        violations = []
        if position is not None and self.workspace_bounds is not None:
            low, high = self.workspace_bounds["low"], self.workspace_bounds["high"]
            if len(position) != len(low):
                violations.append(
                    {
                        "kind": "workspace_bounds",
                        "limit": self.workspace_bounds,
                        "observed": list(position),
                        "detail": "position dimension mismatch",
                    }
                )
            else:
                for idx, (val, lo, hi) in enumerate(zip(position, low, high)):
                    if not math.isfinite(val) or val < lo or val > hi:
                        violations.append(
                            {
                                "kind": "workspace_bounds",
                                "limit": [lo, hi],
                                "observed": val,
                                "detail": f"axis {idx} out of bounds [{lo}, {hi}]",
                            }
                        )
                        break
        if joint_vel is not None and self.max_joint_vel is not None:
            vals = list(joint_vel) if isinstance(joint_vel, (list, tuple)) else [joint_vel]
            peak = max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0)
            if peak > self.max_joint_vel:
                violations.append(
                    {
                        "kind": "max_joint_vel",
                        "limit": self.max_joint_vel,
                        "observed": peak,
                        "detail": f"|vel| {peak:.4f} > {self.max_joint_vel}",
                    }
                )
        if force_n is not None and self.max_force_n is not None:
            obs = abs(force_n) if math.isfinite(force_n) else math.inf
            if obs > self.max_force_n:
                violations.append(
                    {
                        "kind": "max_force_n",
                        "limit": self.max_force_n,
                        "observed": obs,
                        "detail": f"|force| {obs:.4f} > {self.max_force_n}",
                    }
                )
        if step is not None and self.max_steps is not None and step > self.max_steps:
            violations.append(
                {
                    "kind": "max_steps",
                    "limit": self.max_steps,
                    "observed": step,
                    "detail": f"step {step} > {self.max_steps}",
                }
            )
        if dt_s is not None and self.watchdog_s is not None and (not math.isfinite(dt_s) or dt_s > self.watchdog_s):
            violations.append(
                {
                    "kind": "watchdog_s",
                    "limit": self.watchdog_s,
                    "observed": dt_s,
                    "detail": f"dt {dt_s} > watchdog {self.watchdog_s}s",
                }
            )
        return violations

    def clamp_velocity(self, joint_vel):
        if self.max_joint_vel is None:
            return list(joint_vel) if isinstance(joint_vel, (list, tuple)) else joint_vel
        lim = self.max_joint_vel
        if isinstance(joint_vel, (list, tuple)):
            return [max(-lim, min(lim, v)) for v in joint_vel]
        return max(-lim, min(lim, joint_vel))

    def clamp_position(self, position):
        if self.workspace_bounds is None:
            return list(position)
        lo, hi = self.workspace_bounds["low"], self.workspace_bounds["high"]
        return [max(a, min(b, v)) for v, a, b in zip(position, lo, hi)]


class SafetyMonitor:
    def __init__(self, envelope, *, armed=True):
        self.envelope, self.armed, self.steps_checked = envelope, bool(armed), 0
        self.violations, self.observations = [], []
        self._released, self._release_reason = False, None

    def check(self, episode, step, *, position=None, joint_vel=None, force_n=None, dt_s=None):
        self.steps_checked += 1
        found = self.envelope.check_step(
            position=position, joint_vel=joint_vel, force_n=force_n, step=step, dt_s=dt_s
        )
        if not found:
            return {"violated": False, "action": None, "violations": []}
        action = self.envelope.on_violation
        self.violations.extend({"episode": episode, "step": step, "action": action, **item} for item in found)
        return {"violated": True, "action": action, "violations": found}

    def record_observed(self, episode, step, kind, detail=""):
        self.observations.append({"episode": episode, "step": step, "kind": str(kind), "detail": str(detail)})

    def release(self, reason="operator_release"):
        self._released, self._release_reason = True, str(reason)

    @property
    def intervention(self):
        if self._released:
            return "released"
        if self.violations:
            return "applied"
        if self.observations:
            return "observed"
        return "armed" if self.armed and self.steps_checked == 0 else "not_triggered"

    def to_dict(self):
        out = {
            "schema": SAFETY_SCHEMA,
            "armed": self.armed,
            "envelope": self.envelope.to_dict(),
            "intervention": self.intervention,
            "steps_checked": self.steps_checked,
            "violation_count": len(self.violations),
            "violated_episodes": sorted({v["episode"] for v in self.violations}),
            "violations": list(self.violations),
            "observations": list(self.observations),
        }
        if self._released:
            out["release_reason"] = self._release_reason
        return out


def clearance_required(env_spec):
    return (env_spec or {}).get("mode") in HARDWARE_MODES or bool(
        ((env_spec or {}).get("safety") or {}).get("require_clearance")
    )


def require_clearance(env_spec, hardware_clearance):
    if not clearance_required(env_spec):
        return None
    pin, mode = f"{env_spec.get('name')}@{env_spec.get('version')}", env_spec.get("mode")
    if not isinstance(hardware_clearance, dict):
        msg = f"environment {pin} (mode={mode}) requires explicit hardware_clearance {{approved_by, reason}}"
        raise SafetyError("hardware_clearance_required", msg, {"environment": pin, "mode": mode})
    by, reason = hardware_clearance.get("approved_by"), hardware_clearance.get("reason")
    if not isinstance(by, str) or not by.strip() or not isinstance(reason, str) or not reason.strip():
        msg = f"hardware_clearance for {pin} must include non-empty strings 'approved_by' and 'reason'"
        raise SafetyError("hardware_clearance_required", msg, {"environment": pin, "mode": mode})
    exp = hardware_clearance.get("expires_at")
    if exp is not None and (isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp <= time.time()):
        raise SafetyError(
            "hardware_clearance_expired", f"hardware_clearance for {pin} is expired or invalid", {"environment": pin}
        )
    out = {"approved_by": by.strip(), "reason": reason.strip()}
    if hardware_clearance.get("ticket"):
        out["ticket"] = str(hardware_clearance["ticket"]).strip()
    if exp is not None:
        out["expires_at"] = float(exp)
    return out
