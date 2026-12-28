"""User tracking policy module for physical/02-sim-to-sim-transfer.

# SWAP POINT: Replace act(obs, goal, cfg) with your own adaptive or learned dynamics controller.
"""
import math


def act(obs, goal, cfg):
    """Compute bounded 2D PD force command [ux, uy] toward goal."""
    x, y = obs["pos"]
    vx, vy = obs["vel"]
    gx, gy = goal
    kp, kd = float(cfg["kp"]), float(cfg["kd"])
    ux, uy = kp * (gx - x) - kd * vx, kp * (gy - y) - kd * vy
    mag = math.hypot(ux, uy)
    max_u = float(cfg.get("max_u", 4.5))
    if mag > max_u:
        ux, uy = ux * max_u / mag, uy * max_u / mag
    return [ux, uy]
