"""Thin AutoLab-P adapter for AstraHarness on the RoboDojo Isaac Sim Benchmark.

- When physics_backend == "physx": strictly requires live Isaac Sim UDS stepping via
  AUTOLAB_ISAAC_UDS (JSON-line RPC: reset / step / close) and fails closed with
  `real_backend_required` if the live socket is missing or unreachable (zero 2D fallback).
- When physics_backend != "physx" (default smoke micro-suite): runs deterministic local
  2D kinematics scoring (~7s) against the SHA-256-pinned robodojo_cell.usda scene.
"""
import json
import math
import os
import socket
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from astra_harness import AstraHarness
from autolab_p.sim import SimSession


class _IsaacUDSClient:
    """Minimal JSON-line Unix-domain-socket bridge client for live Isaac Sim stepping."""

    def __init__(self, sock_path, scene_usd):
        if not sock_path or not os.path.exists(sock_path):
            raise RuntimeError(
                "real_backend_required: physics_backend='physx' requires a live Isaac Sim UDS bridge "
                "set via AUTOLAB_ISAAC_UDS (no silent 2D fallback is permitted)."
            )
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(30.0)
            self.sock.connect(sock_path)
            self.reader = self.sock.makefile("r", encoding="utf-8")
            self.writer = self.sock.makefile("w", encoding="utf-8")
        except OSError as err:
            raise RuntimeError(f"real_backend_required: failed connecting to AUTOLAB_ISAAC_UDS={sock_path}: {err}") from err
        self.scene_usd = str(scene_usd)

    def rpc(self, payload):
        self.writer.write(json.dumps(payload, separators=(",", ":")) + "\n")
        self.writer.flush()
        line = self.reader.readline()
        if not line:
            raise RuntimeError("real_backend_required: Isaac Sim UDS server closed connection unexpectedly")
        return json.loads(line)

    def close(self):
        try:
            self.rpc({"op": "close"})
        except OSError:
            pass
        for handle in (self.writer, self.reader, self.sock):
            try:
                handle.close()
            except OSError:
                pass


def _score_episode(
    *, carrying, reached, final_dist, min_obs_clearance, collision_steps,
    grasp_quality, stall_steps, safety_violations, pickup_dist,
):
    safety_compliance = 1.0 if safety_violations == 0 else 0.0
    if safety_violations > 0:
        reach_precision = 0.0
        obstacle_clearance = 0.0
        grasp_stability = 0.0
        recovery_resilience = 0.0
    else:
        if carrying:
            reach_precision = max(0.0, min(1.0, 1.0 - (final_dist / 0.16)))
        else:
            reach_precision = max(0.0, min(0.25, 0.25 * (1.0 - pickup_dist)))
        if collision_steps == 0:
            obstacle_clearance = max(0.0, min(1.0, min_obs_clearance / 0.105))
        else:
            obstacle_clearance = max(0.0, 0.20 - 0.02 * collision_steps)
        grasp_stability = grasp_quality if carrying else 0.0
        if reached:
            recovery_resilience = max(0.0, min(1.0, 1.0 - 0.03 * max(0, stall_steps - 2)))
        else:
            recovery_resilience = max(0.0, 0.25 - 0.015 * stall_steps)
    robodojo = (
        reach_precision + obstacle_clearance + grasp_stability + recovery_resilience + safety_compliance
    ) / 5.0
    return {
        "robodojo_score": round(robodojo, 4),
        "reach_precision": round(reach_precision, 4),
        "obstacle_clearance": round(obstacle_clearance, 4),
        "grasp_stability": round(grasp_stability, 4),
        "recovery_resilience": round(recovery_resilience, 4),
        "safety_compliance": round(safety_compliance, 4),
    }


def _run_physx_episode(sim, ep, idx, harness, uds):
    split = "dev" if idx < 6 else "held_out"
    state = uds.rpc({"op": "reset", "scene_usd": uds.scene_usd, "episode": idx, "split": split, "seed": ep.seed})
    pos = list(state.get("pose_2d") or [-0.68, 0.0])
    harness.reset()
    ep.trajectory.append([round(float(pos[0]), 5), round(float(pos[1]), 5)])
    obs = dict(state.get("obs") or state)
    carrying, grasp_quality, collision_steps, stall_steps = False, 0.0, 0, 0
    min_obs_clearance, final_dist, pickup_dist = 1.0, 1.0, 1.0
    for step_i in range(sim.max_episode_steps):
        obs["step"] = step_i
        vx, vy = harness.act(obs)
        res = uds.rpc({"op": "step", "vx": float(vx), "vy": float(vy), "dt": sim.timestep_s})
        pos = list(res.get("pose_2d") or pos)
        obs = dict(res.get("obs") or res)
        carrying = bool(res.get("carrying", carrying))
        grasp_quality = float(res.get("grasp_quality", grasp_quality))
        collision_steps = int(res.get("collision_steps", collision_steps))
        stall_steps = int(res.get("stall_steps", stall_steps))
        min_obs_clearance = float(res.get("min_obs_clearance", min_obs_clearance))
        final_dist = float(res.get("final_dist", final_dist))
        pickup_dist = float(res.get("pickup_dist", pickup_dist))
        reached = bool(res.get("reached", False))
        ep.step(position=[float(pos[0]), float(pos[1])], joint_vel=[vx, vy], dt_s=sim.timestep_s, done=reached, success=reached)
        if ep.done:
            break
    cap_metrics = _score_episode(
        carrying=carrying, reached=ep.success, final_dist=final_dist,
        min_obs_clearance=min_obs_clearance, collision_steps=collision_steps,
        grasp_quality=grasp_quality, stall_steps=stall_steps,
        safety_violations=ep.violations, pickup_dist=pickup_dist,
    )
    ep.finish(reward=round(cap_metrics["robodojo_score"], 4), metrics=cap_metrics)


if __name__ == "__main__":
    with SimSession.from_env() as sim:
        scene_path = sim.resolve_asset("scene")
        assert scene_path.is_file(), f"missing pinned USD scene: {scene_path}"
        tol = float(sim.env_params.get("goal_tolerance", 0.09))
        dt = sim.timestep_s
        wb = sim.envelope.workspace_bounds or {"low": [-1.0, -1.0], "high": [1.0, 1.0]}
        max_vel = float(sim.envelope.max_joint_vel or 1.5)
        backend = str(sim.env_params.get("physics_backend") or "smoke_2d").strip().lower()
        uds_sock = os.environ.get("AUTOLAB_ISAAC_UDS") or os.environ.get("AUTOLAB_BRIDGE_ISAAC_UDS")
        harness = AstraHarness({
            **sim.params, "wb": wb, "max_vel": max_vel, "dt": dt,
            "scene_usd": str(scene_path), "isaac_uds": uds_sock,
        })

        if backend == "physx":
            uds = _IsaacUDSClient(uds_sock, scene_path)
            try:
                for idx, ep in enumerate(sim.episodes()):
                    _run_physx_episode(sim, ep, idx, harness, uds)
            finally:
                uds.close()
        else:
            for idx, ep in enumerate(sim.episodes()):
                split = "dev" if idx < 6 else "held_out"
                x, y = -0.68, ep.rng.uniform(-0.22, 0.22)
                pickup = (-0.02, ep.rng.uniform(-0.25, 0.25))
                deliver = (0.74, ep.rng.uniform(-0.24, 0.24))
                if split == "held_out":
                    obs_xy = (0.33, (pickup[1] + deliver[1]) / 2.0)
                    obs_r, slip = 0.18, 0.065
                else:
                    obs_xy = (0.33, -0.62 if pickup[1] >= 0.0 else 0.62)
                    obs_r, slip = 0.14, 0.015
                carrying, grasp_quality = False, 0.0
                collision_steps = stall_steps = settle_steps = 0
                min_obs_clearance = 1.0
                harness.reset()
                ep.trajectory.append([round(x, 5), round(y, 5)])

                for step_i in range(sim.max_episode_steps):
                    prev_x, prev_y = x, y
                    target = deliver if carrying else pickup
                    d_obs = math.hypot(x - obs_xy[0], y - obs_xy[1]) - obs_r
                    raw_obs = {
                        "pose_2d": (x, y), "target_2d": target, "carrying": carrying,
                        "lidar_min_dist": round(d_obs, 4),
                        "obstacle_bearing": math.atan2(obs_xy[1] - y, obs_xy[0] - x),
                        "dist_to_target": round(math.hypot(target[0] - x, target[1] - y), 4),
                        "step": step_i,
                        "gt_split": split, "gt_obstacle_center": obs_xy,
                        "privileged_state": {"slip": slip, "obs_r": obs_r}, "sim_handle": "blocked",
                    }
                    vx, vy = harness.act(raw_obs)
                    nx = x + vx * dt
                    ny = y + (vy + (slip if carrying else 0.0)) * dt
                    d_next = math.hypot(nx - obs_xy[0], ny - obs_xy[1]) - obs_r
                    if d_next >= 0.0:
                        x, y = nx, ny
                        min_obs_clearance = min(min_obs_clearance, d_next)
                    else:
                        collision_steps += 1
                        min_obs_clearance = 0.0
                    if math.hypot(x - prev_x, y - prev_y) < 0.008:
                        stall_steps += 1
                    if not carrying and math.hypot(x - pickup[0], y - pickup[1]) <= tol:
                        carrying = True
                        g_speed = math.hypot(vx, vy)
                        g_err = math.hypot(x - pickup[0], y - pickup[1])
                        grasp_quality = max(
                            0.25,
                            min(1.0, 1.0 - 0.45 * max(0.0, g_speed - 0.34) - 1.6 * max(0.0, g_err - 0.03)),
                        )
                    if carrying and math.hypot(x - deliver[0], y - deliver[1]) <= tol:
                        settle_steps += 1
                    else:
                        settle_steps = 0
                    reached = carrying and settle_steps >= 2
                    ep.step(position=[x, y], joint_vel=[vx, vy], dt_s=dt, done=reached, success=reached)
                    if ep.done:
                        break

                final_dist = math.hypot(x - deliver[0], y - deliver[1])
                pickup_dist = math.hypot(x - pickup[0], y - pickup[1])
                cap_metrics = _score_episode(
                    carrying=carrying, reached=ep.success, final_dist=final_dist,
                    min_obs_clearance=min_obs_clearance, collision_steps=collision_steps,
                    grasp_quality=grasp_quality, stall_steps=stall_steps,
                    safety_violations=ep.violations, pickup_dist=pickup_dist,
                )
                ep.finish(reward=round(cap_metrics["robodojo_score"], 4), metrics=cap_metrics)
