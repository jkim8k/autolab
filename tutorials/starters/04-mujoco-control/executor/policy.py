"""User MuJoCo policy and task hooks for physical/04-mujoco-control.

# SWAP POINT: Replace make_policy(cfg), reset_fn, reward_fn, and success_fn with your own MuJoCo task & controller.
"""
import math

L1, L2 = 0.35, 0.30


def planar_ik(gx, gy):
    """Analytical 2-DOF planar inverse kinematics."""
    r2 = gx * gx + gy * gy
    c2 = max(-1.0, min(1.0, (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)))
    q2 = math.acos(c2)
    q1 = math.atan2(gy, gx) - math.atan2(L2 * math.sin(q2), L1 + L2 * c2)
    return q1, q2


def reset_fn(model, data, ep):
    """Sample a reachable planar goal and store desired joint angles on ep.info."""
    gx = round(ep.rng.uniform(0.18, 0.52), 3)
    gy = round(ep.rng.uniform(-0.30, 0.30), 3)
    ep.info["goal"] = [gx, gy]
    ep.info["q_des"] = list(planar_ik(gx, gy))


def make_policy(cfg):
    """Build cascade velocity-limited joint PD torque controller from executor params."""
    kp = float(cfg.get("kp", 2.5))
    max_act = float(cfg.get("max_action", 0.35))
    v_cap = float(cfg.get("vel_cap", 1.3))

    def policy(state, ep):
        q, qv, qd = state["qpos"], state["qvel"], ep.info["q_des"]
        out = []
        for i in range(2):
            v_des = max(-v_cap, min(v_cap, kp * (qd[i] - q[i])))
            out.append(max(-max_act, min(max_act, 0.18 * (v_des - qv[i]))))
        return out

    return policy


def reward_fn(state, ep):
    """Negative Euclidean distance from end-effector site to goal."""
    gx, gy = ep.info["goal"]
    px, py = state["position"][0], state["position"][1]
    return -math.hypot(gx - px, gy - py)


def success_fn(state, ep, tol=0.04):
    """True when end-effector reaches within goal tolerance."""
    gx, gy = ep.info["goal"]
    px, py = state["position"][0], state["position"][1]
    return math.hypot(gx - px, gy - py) <= tol
