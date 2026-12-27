"""Thin AutoLab-P adapter for adaptive-ctrl@1: evaluates policy.act() across nominal and perturbed dynamics."""
import math
import sys
from collections import deque
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.sim import SimSession
from policy import act

if __name__ == "__main__":
    with SimSession.from_env() as sim:
        cfg = {"kp": float(sim.params["kp"]), "kd": float(sim.params["kd"]), "max_u": 4.5}
        dt = sim.timestep_s
        mass = float(sim.env_params.get("mass_scale", 1.0))
        friction = float(sim.env_params.get("friction", 0.15))
        delay = int(sim.env_params.get("control_delay_steps", 0))
        dist_std = float(sim.env_params.get("disturbance_std", 0.02))
        tol = float(sim.env_params.get("goal_tolerance", 0.12))
        wb = sim.envelope.workspace_bounds or {"low": [-2.0, -2.0], "high": [2.0, 2.0]}
        max_vel = float(sim.envelope.max_joint_vel or 3.0)

        for ep in sim.episodes():
            gx, gy = ep.rng.uniform(-1.3, 1.3), ep.rng.uniform(-1.3, 1.3)
            if math.hypot(gx, gy) < 0.6:
                gx = 0.9 if gx >= 0 else -0.9
            x, y, vx, vy, err_sum = 0.0, 0.0, 0.0, 0.0, 0.0
            queue = deque([[0.0, 0.0]] * (delay + 1))
            ep.trajectory.append([0.0, 0.0])

            for _ in range(sim.max_episode_steps):
                queue.append(act({"pos": (x, y), "vel": (vx, vy)}, (gx, gy), cfg))
                ax_cmd, ay_cmd = queue.popleft()

                def _dyn(v, u):
                    drag = friction * (v + 0.65 * (1.0 if v > 0.02 else (-1.0 if v < -0.02 else 0.0)))
                    return (u - drag + ep.rng.gauss(0.0, dist_std)) / mass

                vx += _dyn(vx, ax_cmd) * dt
                vy += _dyn(vy, ay_cmd) * dt
                x += vx * dt
                y += vy * dt

                chk = ep.step(position=[x, y], joint_vel=[vx, vy], force_n=math.hypot(ax_cmd, ay_cmd), dt_s=dt)
                if chk["violated"]:
                    vx, vy = max(-max_vel, min(max_vel, vx)), max(-max_vel, min(max_vel, vy))
                    x = max(wb["low"][0], min(wb["high"][0], x))
                    y = max(wb["low"][1], min(wb["high"][1], y))
                    ep.trajectory[-1] = [round(x, 5), round(y, 5)]

                dist = math.hypot(x - gx, y - gy)
                err_sum += dist
                if dist <= tol and math.hypot(vx, vy) <= 0.25:
                    ep.success = True
                    ep.done = True
                    break

            mean_err = round(err_sum / max(1, ep.steps), 4)
            ep.finish(
                reward=round(1.0 - math.hypot(x - gx, y - gy), 4),
                metrics={"tracking_error": mean_err, "mean_tracking_error": mean_err},
            )
