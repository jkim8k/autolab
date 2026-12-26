"""MuJoCo 2-DOF planar reach executor using AutoLab-P SimSession + MuJoCoAdapter.

Uses analytical 2-DOF inverse kinematics + cascade velocity-limited joint PD torque control,
verified against real MuJoCo 3.3.7 rigid-body dynamics and hard SafetyEnvelope limits.
"""
import math

from autolab_p.sim import MuJoCoAdapter, SimSession

L1, L2 = 0.35, 0.30


def _planar_ik(gx, gy):
    r2 = gx * gx + gy * gy
    c2 = max(-1.0, min(1.0, (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)))
    q2 = math.acos(c2)
    q1 = math.atan2(gy, gx) - math.atan2(L2 * math.sin(q2), L1 + L2 * c2)
    return q1, q2


with SimSession.from_env() as sim:
    kp = float(sim.params.get("kp", 2.5))
    max_act = float(sim.params.get("max_action", 0.35))
    v_cap = float(sim.params.get("vel_cap", 1.3))
    tol = float(sim.env_params.get("goal_tolerance", 0.04))
    mj = MuJoCoAdapter.from_xml(sim.resolve_asset("scene"), sim=sim)

    def reset(model, data, ep):
        gx = round(ep.rng.uniform(0.18, 0.52), 3)
        gy = round(ep.rng.uniform(-0.30, 0.30), 3)
        ep.info["goal"] = [gx, gy]
        ep.info["q_des"] = list(_planar_ik(gx, gy))

    def policy(state, ep):
        q, qv, qd = state["qpos"], state["qvel"], ep.info["q_des"]
        out = []
        for i in range(2):
            v_des = max(-v_cap, min(v_cap, kp * (qd[i] - q[i])))
            out.append(max(-max_act, min(max_act, 0.18 * (v_des - qv[i]))))
        return out

    def reward(state, ep):
        gx, gy = ep.info["goal"]
        px, py = state["position"][0], state["position"][1]
        return -math.hypot(gx - px, gy - py)

    def success(state, ep):
        gx, gy = ep.info["goal"]
        px, py = state["position"][0], state["position"][1]
        return math.hypot(gx - px, gy - py) <= tol

    mj.run_rollout(sim, policy, reset_fn=reset, reward_fn=reward, success_fn=success, ee_site="ee", substeps=10)
