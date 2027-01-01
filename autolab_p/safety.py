"""Hard safety envelopes, runtime safety monitoring, and fail-closed hardware clearance gating.

MODULE_VERSION 1.2 (1.1: fail-loud inverted bounds & non-finite clamping; 1.2: Python 3.10+ public API type hints)
"""

from __future__ import annotations

from collections.abc import Sequence
import math
import time
from typing import Any

MODULE_VERSION = "1.2"
SAFETY_SCHEMA = "autolab_p.safety.v1"
INTERVENTION_STATES = ("armed", "not_triggered", "applied", "observed", "released")
HARDWARE_MODES = ("hardware_in_loop", "real_robot")


class SafetyError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def _check_finite_num(val: Any, label: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise ValueError(f"non_finite_control_value: {label} must be finite, got {val!r}")
    return float(val)


def _validate_bounds(bounds: dict[str, list[float]] | None) -> dict[str, list[float]] | None:
    if bounds is None:
        return None
    if (
        not isinstance(bounds, dict)
        or not isinstance(bounds.get("low"), list)
        or not isinstance(bounds.get("high"), list)
    ):
        raise ValueError("invalid_workspace_bounds: workspace_bounds must map 'low' and 'high' lists")
    low, high = bounds["low"], bounds["high"]
    if not low or len(low) != len(high):
        raise ValueError("invalid_workspace_bounds: 'low' and 'high' must be non-empty lists of equal length")
    for idx, (lo, hi) in enumerate(zip(low, high)):
        lo_f = _check_finite_num(lo, f"workspace_bounds.low[{idx}]")
        hi_f = _check_finite_num(hi, f"workspace_bounds.high[{idx}]")
        if lo_f > hi_f:
            raise ValueError(f"invalid_workspace_bounds: axis {idx} has low={lo_f} > high={hi_f}")
    return bounds


class SafetyEnvelope:
    def __init__(
        self, *, on_violation: str = "stop", workspace_bounds: dict[str, list[float]] | None = None,
        max_joint_vel: float | None = None, max_force_n: float | None = None,
        max_steps: int | None = None, watchdog_s: float | None = None, require_clearance: bool = False,
    ) -> None:
        self.on_violation = on_violation
        self.workspace_bounds = _validate_bounds(workspace_bounds)
        for name, val in (("max_joint_vel", max_joint_vel), ("max_force_n", max_force_n), ("watchdog_s", watchdog_s)):
            if val is not None and _check_finite_num(val, name) < 0:
                raise ValueError(f"invalid_safety_limit: {name} must be >= 0, got {val!r}")
        if max_steps is not None and (isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1):
            raise ValueError(f"invalid_safety_limit: max_steps must be an integer >= 1, got {max_steps!r}")
        self.max_joint_vel, self.max_force_n, self.max_steps = max_joint_vel, max_force_n, max_steps
        self.watchdog_s, self.require_clearance = watchdog_s, bool(require_clearance)

    @classmethod
    def from_env(cls, env_spec: dict[str, Any] | None) -> SafetyEnvelope:
        saf = (env_spec or {}).get("safety") or {}
        need_clear = bool(saf.get("require_clearance") or (env_spec or {}).get("mode") in HARDWARE_MODES)
        return cls(
            on_violation=saf.get("on_violation", "stop"), workspace_bounds=saf.get("workspace_bounds"),
            max_joint_vel=saf.get("max_joint_vel"), max_force_n=saf.get("max_force_n"),
            max_steps=saf.get("max_steps"), watchdog_s=saf.get("watchdog_s"), require_clearance=need_clear,
        )

    def to_dict(self) -> dict[str, Any]:
        keys = (
            "on_violation", "workspace_bounds", "max_joint_vel",
            "max_force_n", "max_steps", "watchdog_s", "require_clearance",
        )
        return {key: getattr(self, key) for key in keys if getattr(self, key) is not None}

    def check_step(
        self, *, position: Sequence[float] | None = None, joint_vel: float | Sequence[float] | None = None,
        force_n: float | None = None, step: int | None = None, dt_s: float | None = None,
    ) -> list[dict[str, Any]]:
        violations: list[dict[str, Any]] = []
        if position is not None and self.workspace_bounds is not None:
            low, high = self.workspace_bounds["low"], self.workspace_bounds["high"]
            if len(position) != len(low):
                violations.append({
                    "kind": "workspace_bounds", "limit": self.workspace_bounds,
                    "observed": list(position), "detail": "position dimension mismatch",
                })
            else:
                for idx, (val, lo, hi) in enumerate(zip(position, low, high)):
                    if not math.isfinite(val) or val < lo or val > hi:
                        violations.append({
                            "kind": "workspace_bounds", "limit": [lo, hi],
                            "observed": val if math.isfinite(val) else str(val),
                            "detail": f"axis {idx} out of bounds [{lo}, {hi}]",
                        })
                        break
        if joint_vel is not None and self.max_joint_vel is not None:
            vals = list(joint_vel) if isinstance(joint_vel, (list, tuple)) else [joint_vel]
            peak = max((abs(v) if math.isfinite(v) else math.inf for v in vals), default=0.0)
            if peak > self.max_joint_vel:
                violations.append({
                    "kind": "max_joint_vel", "limit": self.max_joint_vel,
                    "observed": peak if math.isfinite(peak) else "non_finite",
                    "detail": f"|vel| {peak:.4f} > {self.max_joint_vel}",
                })
        if force_n is not None and self.max_force_n is not None:
            obs = abs(force_n) if math.isfinite(force_n) else math.inf
            if obs > self.max_force_n:
                violations.append({
                    "kind": "max_force_n", "limit": self.max_force_n,
                    "observed": obs if math.isfinite(obs) else "non_finite",
                    "detail": f"|force| {obs:.4f} > {self.max_force_n}",
                })
        if step is not None and self.max_steps is not None and step > self.max_steps:
            violations.append({
                "kind": "max_steps", "limit": self.max_steps,
                "observed": step, "detail": f"step {step} > {self.max_steps}",
            })
        if dt_s is not None and self.watchdog_s is not None and (not math.isfinite(dt_s) or dt_s > self.watchdog_s):
            violations.append({
                "kind": "watchdog_s", "limit": self.watchdog_s,
                "observed": dt_s if math.isfinite(dt_s) else str(dt_s),
                "detail": f"dt {dt_s} > watchdog {self.watchdog_s}s",
            })
        return violations

    def clamp_velocity(self, joint_vel: float | Sequence[float]) -> float | list[float]:
        if isinstance(joint_vel, (list, tuple)):
            vals = [_check_finite_num(v, "joint_vel") for v in joint_vel]
            lim = self.max_joint_vel
            return vals if lim is None else [max(-lim, min(lim, v)) for v in vals]
        val = _check_finite_num(joint_vel, "joint_vel")
        return val if self.max_joint_vel is None else max(-self.max_joint_vel, min(self.max_joint_vel, val))

    def clamp_position(self, position: Sequence[float]) -> list[float]:
        vals = [_check_finite_num(v, "position") for v in position]
        if self.workspace_bounds is None:
            return vals
        lo, hi = self.workspace_bounds["low"], self.workspace_bounds["high"]
        if len(vals) != len(lo):
            raise ValueError(f"position dimension {len(vals)} != workspace_bounds dimension {len(lo)}")
        return [max(a, min(b, v)) for v, a, b in zip(vals, lo, hi)]


class SafetyMonitor:
    def __init__(self, envelope: SafetyEnvelope, *, armed: bool = True) -> None:
        self.envelope, self.armed, self.steps_checked = envelope, bool(armed), 0
        self.violations: list[dict[str, Any]] = []
        self.observations: list[dict[str, Any]] = []
        self._released, self._release_reason = False, None

    def check(
        self, episode: str, step: int, *, position: Sequence[float] | None = None,
        joint_vel: float | Sequence[float] | None = None, force_n: float | None = None, dt_s: float | None = None,
    ) -> dict[str, Any]:
        self.steps_checked += 1
        found = self.envelope.check_step(position=position, joint_vel=joint_vel, force_n=force_n, step=step, dt_s=dt_s)
        if not found:
            return {"violated": False, "action": None, "violations": []}
        action = self.envelope.on_violation
        self.violations.extend({"episode": episode, "step": step, "action": action, **item} for item in found)
        return {"violated": True, "action": action, "violations": found}

    def record_observed(self, episode: str, step: int, kind: str, detail: str = "") -> None:
        self.observations.append({"episode": episode, "step": step, "kind": str(kind), "detail": str(detail)})

    def release(self, reason: str = "operator_release") -> None:
        self._released, self._release_reason = True, str(reason)

    @property
    def intervention(self) -> str:
        if self._released:
            return "released"
        if self.violations:
            return "applied"
        if self.observations:
            return "observed"
        return "armed" if self.armed and self.steps_checked == 0 else "not_triggered"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": SAFETY_SCHEMA, "armed": self.armed, "envelope": self.envelope.to_dict(),
            "intervention": self.intervention, "steps_checked": self.steps_checked,
            "violation_count": len(self.violations),
            "violated_episodes": sorted({v["episode"] for v in self.violations}),
            "violations": list(self.violations), "observations": list(self.observations),
        }
        if self._released:
            out["release_reason"] = self._release_reason
        return out


def clearance_required(env_spec: dict[str, Any] | None) -> bool:
    return (env_spec or {}).get("mode") in HARDWARE_MODES or bool(
        ((env_spec or {}).get("safety") or {}).get("require_clearance")
    )


def require_clearance(env_spec: dict[str, Any], hardware_clearance: dict[str, Any] | None) -> dict[str, Any] | None:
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
    if exp is not None and (
        isinstance(exp, bool) or not isinstance(exp, (int, float)) or not math.isfinite(exp) or exp <= time.time()
    ):
        raise SafetyError(
            "hardware_clearance_expired", f"hardware_clearance for {pin} is expired or invalid", {"environment": pin}
        )
    out: dict[str, Any] = {"approved_by": by.strip(), "reason": reason.strip()}
    if hardware_clearance.get("ticket"):
        out["ticket"] = str(hardware_clearance["ticket"]).strip()
    if exp is not None:
        out["expires_at"] = float(exp)
    return out
