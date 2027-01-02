"""User Isaac Sim / Isaac Lab policy module for physical/05-isaac-sim-control.

# SWAP POINT: Replace compute_action(), compute_articulation_action(), or compute_isaaclab_action()
# with your own robotics controller or learned policy (PyTorch / ONNX / NumPy).
"""
import math

L1 = 0.35
L2 = 0.30
EE_Z = 0.29


def ik_2dof(gx, gy):
    """Analytical 2-DOF planar inverse kinematics."""
    r2 = gx * gx + gy * gy
    c2 = max(-1.0, min(1.0, (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)))
    q2 = math.acos(c2)
    q1 = math.atan2(gy, gx) - math.atan2(L2 * math.sin(q2), L1 + L2 * c2)
    return q1, q2


def fk_2dof(q0, q1):
    """2-DOF planar forward kinematics in world coordinates."""
    return [
        round(L1 * math.cos(q0) + L2 * math.cos(q0 + q1), 5),
        round(L1 * math.sin(q0) + L2 * math.sin(q0 + q1), 5),
        EE_Z,
    ]


def compute_action(obs, goal, cfg):
    """Velocity-limited XY Cartesian command [vx, vy, 0.0] for standalone PhysX World."""
    pos = obs["position"]
    kp = float(cfg.get("kp", 4.0))
    v_cap = float(cfg.get("vel_cap", 1.2))
    vx = max(-v_cap, min(v_cap, kp * (goal[0] - pos[0])))
    vy = max(-v_cap, min(v_cap, kp * (goal[1] - pos[1])))
    return [vx, vy, 0.0]


def compute_articulation_action(q_now, q_cmd, q_des, dt, cfg):
    """Rate-limited 2-DOF joint position target update for PhysX Articulation."""
    kp = float(cfg.get("kp", 3.0))
    vel_cap = float(cfg.get("vel_cap", 1.2))
    step_lim = vel_cap * float(dt)
    out = []
    for i in range(2):
        dq = max(-step_lim, min(step_lim, kp * (float(q_des[i]) - float(q_now[i])) * float(dt)))
        out.append(max(-2.5, min(2.5, float(q_cmd[i]) + dq)))
    return out


def compute_isaaclab_action(obs, action_space, cfg):
    """Vectorized Isaac Lab policy hook (replace with your trained Torch/NumPy policy forward pass)."""
    return action_space.sample()
