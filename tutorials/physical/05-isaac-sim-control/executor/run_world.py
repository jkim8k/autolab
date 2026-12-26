"""Standalone Isaac Sim PhysX World executor using AutoLab-P SimSession + IsaacSimAdapter (4.0-6.0+).

Spawns procedural offline GroundPlane + DynamicCuboid (zero S3/network access), drives velocity-limited
reaching via PhysX linear velocity, steps real PhysX, reads get_world_pose() & get_linear_velocity(),
and seals episodes.jsonl / safety.json / trajectory.json BEFORE SimulationApp.close().
"""
import math

from autolab_p.sim import IsaacSimAdapter, SimSession


def _import_objects():
    for mod in ("isaacsim.core.api.objects", "omni.isaac.core.objects"):
        try:
            m = __import__(mod, fromlist=["DynamicCuboid", "GroundPlane"])
            return m.DynamicCuboid, m.GroundPlane
        except ImportError:
            continue
    raise RuntimeError("Isaac Sim core objects module not available")


with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:
    import numpy as np

    kp = float(sim.params.get("kp", 4.0))
    tol = float(sim.env_params.get("goal_tolerance", 0.06))
    v_cap = float(sim.params.get("vel_cap", 1.2))
    DynamicCuboid, GroundPlane = _import_objects()

    world = IsaacSimAdapter.create_world(sim)
    world.scene.add(GroundPlane(prim_path="/World/GroundPlane", name="ground_plane", z_position=0.0))
    body = world.scene.add(DynamicCuboid(
        prim_path="/World/AgentBody",
        name="agent_body",
        position=np.array([0.0, 0.0, 0.05], dtype=float),
        scale=np.array([0.06, 0.06, 0.06], dtype=float),
        mass=0.25,
    ))
    world.reset()

    class _SoftResetWorld:
        """Keep PhysX playing across episodes (soft reset avoids Isaac Sim 6.0 headless stop/play stalls)."""

        def __init__(self, inner):
            self._inner = inner

        def reset(self, soft=True):
            try:
                self._inner.reset(soft=True)
            except TypeError:
                self._inner.reset()

        def step(self, render=False):
            self._inner.step(render=render)

    def reset(w, ep):
        gx = round(ep.rng.uniform(0.18, 0.50), 3)
        gy = round(ep.rng.uniform(-0.30, 0.30), 3)
        ep.info["goal"] = [gx, gy, 0.03]
        body.set_world_pose(position=np.array([0.0, 0.0, 0.05], dtype=float))
        body.set_linear_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
        body.set_angular_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
        for _ in range(3):
            w.step(render=False)

    def step(w, ep):
        pos_raw, _ = body.get_world_pose()
        pos = [float(pos_raw[0]), float(pos_raw[1]), float(pos_raw[2])]
        g = ep.info["goal"]
        vx = max(-v_cap, min(v_cap, kp * (g[0] - pos[0])))
        vy = max(-v_cap, min(v_cap, kp * (g[1] - pos[1])))
        cmd = ep.guard_action([vx, vy, 0.0])
        body.set_linear_velocity(np.array([float(cmd[0]), float(cmd[1]), 0.0], dtype=float))
        w.step(render=False)
        nxt_raw, _ = body.get_world_pose()
        vel_raw = body.get_linear_velocity()
        nxt = [float(nxt_raw[0]), float(nxt_raw[1]), float(nxt_raw[2])]
        vel = [float(vel_raw[0]), float(vel_raw[1]), float(vel_raw[2])]
        dist = math.hypot(nxt[0] - g[0], nxt[1] - g[1])
        return {
            "step_world": False,
            "position": nxt,
            "joint_vel": vel,
            "reward": -dist,
            "done": dist <= tol,
            "success": dist <= tol,
        }

    IsaacSimAdapter.run_world_rollout(sim, _SoftResetWorld(world), step_fn=step, reset_fn=reset)
