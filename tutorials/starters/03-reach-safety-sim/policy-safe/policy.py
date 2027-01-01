"""User policy module for physical/01-reach-safety-sim (safety-aware controller @2).

# SWAP POINT: Replace act(obs, goal, cfg) with your safety-aware robotics policy.
"""
import math


def _fk(l1, l2, q1, q2):
    return l1 * math.cos(q1) + l2 * math.cos(q1 + q2), l1 * math.sin(q1) + l2 * math.sin(q1 + q2)


def _wrap(angle):
    return (angle + math.tau / 2.0) % math.tau - math.tau / 2.0


def act(obs, goal, cfg):
    """Velocity- and workspace-aware 2-DOF joint controller respecting SafetyEnvelope limits."""
    q1, q2 = obs["q"]
    gq1, gq2 = goal["q_des"]
    kp = float(cfg["kp"])
    safe_lim = float(cfg["safe_lim"])
    l1, l2, dt = float(cfg["l1"]), float(cfg["l2"]), float(cfg["dt"])
    wb = cfg["wb"]
    dq1 = max(-safe_lim, min(safe_lim, kp * _wrap(gq1 - q1)))
    dq2 = max(-safe_lim, min(safe_lim, kp * _wrap(gq2 - q2)))
    nx, ny = _fk(l1, l2, q1 + dq1 * dt, q2 + dq2 * dt)
    if not (wb["low"][0] + 0.02 <= nx <= wb["high"][0] - 0.02
            and wb["low"][1] + 0.02 <= ny <= wb["high"][1] - 0.02):
        dq1, dq2 = dq1 * 0.25, dq2 * 0.25
    return dq1, dq2
