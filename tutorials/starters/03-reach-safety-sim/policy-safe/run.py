"""Thin AutoLab-P adapter for reach-policy@2: runs 2-DOF planar sim using policy.act()."""
import math
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.sim import SimSession
from policy import act


def _fk(l1, l2, q1, q2):
    return l1 * math.cos(q1) + l2 * math.cos(q1 + q2), l1 * math.sin(q1) + l2 * math.sin(q1 + q2)


def _ik(l1, l2, gx, gy):
    c2 = max(-1.0, min(1.0, (gx * gx + gy * gy - l1 * l1 - l2 * l2) / (2.0 * l1 * l2)))
    q2 = math.acos(c2)
    return math.atan2(gy, gx) - math.atan2(l2 * math.sin(q2), l1 + l2 * c2), q2


if __name__ == "__main__":
    with SimSession.from_env() as sim:
        l1, l2 = [float(v) for v in sim.env_params.get("link_lengths", [0.65, 0.55])]
        tol = float(sim.env_params.get("goal_tolerance", 0.08))
        dt = sim.timestep_s
        wb = sim.envelope.workspace_bounds or {"low": [-0.95, -0.95], "high": [0.95, 0.95]}
        cfg = {
            "kp": float(sim.params["kp"]),
            "safe_lim": float(sim.envelope.max_joint_vel or 1.5) * float(sim.params["vel_margin"]),
            "l1": l1,
            "l2": l2,
            "dt": dt,
            "wb": wb,
        }

        for ep in sim.episodes():
            ang = ep.rng.uniform(-math.tau / 2.0, math.tau / 2.0)
            rad = ep.rng.uniform(0.35, 0.78)
            gx, gy = rad * math.cos(ang), rad * math.sin(ang)
            q1, q2 = 0.3, 1.8
            gq1, gq2 = _ik(l1, l2, gx, gy)
            x, y = _fk(l1, l2, q1, q2)
            ep.trajectory.append([round(x, 5), round(y, 5)])

            for _ in range(sim.max_episode_steps):
                dq1, dq2 = act({"q": (q1, q2), "ee": (x, y)}, {"xy": (gx, gy), "q_des": (gq1, gq2)}, cfg)
                q1 += dq1 * dt
                q2 += dq2 * dt
                x, y = _fk(l1, l2, q1, q2)
                reached = math.hypot(x - gx, y - gy) <= tol
                ep.step(position=[x, y], joint_vel=[dq1, dq2], dt_s=dt, done=reached, success=reached)
                if ep.done:
                    break

            dist = math.hypot(x - gx, y - gy)
            ep.finish(reward=round(1.0 - dist, 4), metrics={"final_error": round(dist, 4)})
