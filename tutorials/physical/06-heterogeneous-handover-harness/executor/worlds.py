"""Dual handover simulation backends: KinematicHandoverWorld (CPU) and IsaacHandoverWorld (real Isaac Sim PhysX).

IsaacHandoverWorld resolves and verifies the pinned USD stage asset ('scene') via SimSession.resolve_asset(),
spawns procedural offline PhysX prims (GroundPlane, 5-face FixedCuboid goal bin, DynamicCuboid object, and
orthogonal FixedCuboid twin jaw pads for mobile_arm and table_arm), and reads real PhysX poses/velocities.
"""

import math
import random
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from protocol import ROBOT_MOBILE, ROBOT_TABLE

REQUIRED_USD_PRIMS = ("HandoverCell", "MobileArm", "TableArm", "TargetObject", "GoalBin")


# SWAP POINT: Subclass or replace KinematicHandoverWorld / IsaacHandoverWorld with your own simulator backend.
class KinematicHandoverWorld:
    """Deterministic 3D kinematic/contact handover world for immediate CPU execution (~5 s)."""

    def __init__(self, *, timestep_s=0.05, bin_bounds=None, seed=0):
        self.dt = float(timestep_s)
        self.bin_bounds = bin_bounds or {"low": [0.42, -0.18, 0.0], "high": [0.78, 0.18, 0.25]}
        self.rng = random.Random(int(seed))
        self.t_s = 0.0
        self.step_idx = 0
        self.obj_pos = [-0.55, 0.0, 0.05]
        self.obj_vel = [0.0, 0.0, 0.0]
        self.giver_pos = [-0.65, 0.0, 0.25]
        self.receiver_pos = [0.35, 0.0, 0.35]
        self.giver_closed = False
        self.receiver_closed = False
        self.giver_contact = False
        self.receiver_contact = False
        self.giver_jaw_gap_m = 0.090
        self.receiver_jaw_gap_m = 0.090
        self.obj_support_contact = True
        self.obj_on_floor_drop = False
        self.interpenetration = False
        self.last_robot_contact = None
        self.handover_offset_m = 0.0
        self.jaw_pads_active = False
        self.scene_usd_verified = False

    def reset(self, *, seed=0):
        self.rng = random.Random(int(seed))
        jx = round(self.rng.uniform(-0.03, 0.03), 4)
        jy = round(self.rng.uniform(-0.03, 0.03), 4)
        self.t_s = 0.0
        self.step_idx = 0
        self.obj_pos = [-0.55 + jx, jy, 0.05]
        self.obj_vel = [0.0, 0.0, 0.0]
        self.giver_pos = [-0.65, jy, 0.25]
        self.receiver_pos = [0.35, 0.0, 0.35]
        self.giver_closed = False
        self.receiver_closed = False
        self.giver_contact = False
        self.receiver_contact = False
        self.giver_jaw_gap_m = 0.090
        self.receiver_jaw_gap_m = 0.090
        self.obj_support_contact = True
        self.obj_on_floor_drop = False
        self.interpenetration = False
        self.last_robot_contact = None
        self.handover_offset_m = 0.0

    def _in_bin(self, pos):
        lo, hi = self.bin_bounds["low"], self.bin_bounds["high"]
        return lo[0] <= pos[0] <= hi[0] and lo[1] <= pos[1] <= hi[1] and lo[2] <= pos[2] <= hi[2]

    def _advance_physics(self, *, fault_active=None):
        self.step_idx += 1
        self.t_s = round(self.step_idx * self.dt, 6)
        if self.giver_contact and self.giver_closed:
            self.obj_pos = [self.giver_pos[0], self.giver_pos[1], self.giver_pos[2]]
            self.obj_vel = [0.0, 0.0, 0.0]
            self.obj_support_contact = self.obj_pos[2] <= 0.06
            self.last_robot_contact = ROBOT_MOBILE
        elif self.receiver_contact and self.receiver_closed:
            self.obj_pos = [self.receiver_pos[0], self.receiver_pos[1], self.receiver_pos[2]]
            self.obj_vel = [0.0, 0.0, 0.0]
            self.obj_support_contact = self.obj_pos[2] <= 0.06
            self.last_robot_contact = ROBOT_TABLE
        else:
            if self.obj_pos[2] > 0.05:
                self.obj_vel = [0.0, 0.0, -0.8]
                self.obj_pos = [self.obj_pos[0], self.obj_pos[1], max(0.05, self.obj_pos[2] - 0.12)]
                if self.obj_pos[2] <= 0.05:
                    self.obj_support_contact = True
                    self.obj_vel = [0.0, 0.0, 0.0]
                    if not self._in_bin(self.obj_pos):
                        self.obj_on_floor_drop = True
            else:
                self.obj_vel = [0.0, 0.0, 0.0]
                self.obj_support_contact = True
        if self.receiver_contact and self.receiver_closed:
            self.last_robot_contact = ROBOT_TABLE
        elif self.giver_contact and self.giver_closed:
            self.last_robot_contact = ROBOT_MOBILE
        return self.observe(fault_active=fault_active)

    def move_giver(self, target, *, fault_active=None):
        self.giver_pos = [round(float(target[0]), 4), round(float(target[1]), 4), round(float(target[2]), 4)]
        return self._advance_physics(fault_active=fault_active)

    def move_receiver(self, target, *, fault_active=None):
        self.receiver_pos = [round(float(target[0]), 4), round(float(target[1]), 4), round(float(target[2]), 4)]
        return self._advance_physics(fault_active=fault_active)

    def grasp_giver(self, *, fault_active=None):
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(self.giver_pos, self.obj_pos)))
        self.giver_closed = True
        self.giver_jaw_gap_m = 0.048 if dist <= 0.08 else 0.010
        self.giver_contact = dist <= 0.08
        return self._advance_physics(fault_active=fault_active)

    def close_receiver(self, *, fault_active=None):
        eff_target = [self.obj_pos[0], self.obj_pos[1] + self.handover_offset_m, self.obj_pos[2]]
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(self.receiver_pos, eff_target)))
        self.receiver_closed = True
        if dist <= 0.05:
            self.receiver_contact = True
            self.receiver_jaw_gap_m = 0.048
        else:
            self.receiver_contact = False
            self.receiver_jaw_gap_m = 0.012
        return self._advance_physics(fault_active=fault_active)

    def open_receiver(self, *, fault_active=None):
        self.receiver_closed = False
        self.receiver_contact = False
        self.receiver_jaw_gap_m = 0.090
        return self._advance_physics(fault_active=fault_active)

    def open_giver(self, *, fault_active=None):
        self.giver_closed = False
        self.giver_contact = False
        self.giver_jaw_gap_m = 0.090
        return self._advance_physics(fault_active=fault_active)

    def tick(self, *, fault_active=None):
        return self._advance_physics(fault_active=fault_active)

    def observe(self, *, episode_id=None, fault_active=None, closed=False):
        in_bin = self._in_bin(self.obj_pos)
        return {
            "schema": "autolab_p.handover_obs.v1",
            **({"episode_id": episode_id} if episode_id is not None else {}),
            "step": self.step_idx,
            "t_s": round(self.t_s, 6),
            "obj_pos": [round(v, 5) for v in self.obj_pos],
            "obj_vel": [round(v, 5) for v in self.obj_vel],
            "bin_bounds": self.bin_bounds,
            "obj_in_bin": in_bin,
            "obj_on_bin_floor": in_bin and self.obj_support_contact and self.obj_pos[2] <= 0.08,
            "obj_on_floor_drop": self.obj_on_floor_drop,
            "obj_support_contact": self.obj_support_contact,
            "giver_contact": self.giver_contact,
            "receiver_contact": self.receiver_contact,
            "giver_closed": self.giver_closed,
            "receiver_closed": self.receiver_closed,
            "giver_jaw_gap_m": round(self.giver_jaw_gap_m, 5),
            "receiver_jaw_gap_m": round(self.receiver_jaw_gap_m, 5),
            "bilateral_overlap": bool(self.giver_contact and self.receiver_contact
                                      and self.giver_closed and self.receiver_closed),
            "interpenetration": self.interpenetration,
            "last_robot_contact": self.last_robot_contact,
            "observer_error": False,
            "fault_active": fault_active,
            "jaw_pads_active": self.jaw_pads_active,
            "scene_usd_verified": self.scene_usd_verified,
            "closed": bool(closed),
        }

    def semantic_status(self, robot_id):
        """Peer-safe semantic status only (never exposes raw cross-robot joint/force/camera arrays)."""
        if robot_id == ROBOT_MOBILE:
            return {"robot": ROBOT_MOBILE, "holding": self.giver_contact and self.giver_closed,
                    "at_handover_zone": abs(self.giver_pos[0]) <= 0.08}
        return {"robot": ROBOT_TABLE, "holding": self.receiver_contact and self.receiver_closed,
                "at_handover_zone": abs(self.receiver_pos[0]) <= 0.08}


def _verify_usd_scene(scene_path):
    """Verify the pinned handover_cell.usda prim hierarchy (and open via pxr.Usd when in real Isaac Sim)."""
    text = Path(scene_path).read_text(encoding="utf-8")
    missing = [name for name in REQUIRED_USD_PRIMS if f'"{name}"' not in text]
    if missing:
        raise RuntimeError(f"handover USD scene missing required prims: {missing}")
    try:
        from pxr import Usd
    except ImportError:
        return True
    stage = Usd.Stage.Open(str(scene_path))
    if stage is None or not stage.GetPrimAtPath("/HandoverCell").IsValid():
        raise RuntimeError(f"failed to open valid /HandoverCell USD stage from {scene_path}")
    return True


class IsaacHandoverWorld(KinematicHandoverWorld):
    """Real PhysX Isaac Sim World-backed handover backend using autolab_p.sim.IsaacSimAdapter.

    Spawns procedural offline PhysX prims:
      - GroundPlane (/World/GroundPlane)
      - FixedCuboid goal bin floor + 4 perimeter walls (/World/GoalBinFloor, /World/GoalBinWall*)
      - DynamicCuboid target object (/World/TargetObject) driven by real PhysX gravity & contact on release
      - Orthogonal FixedCuboid twin jaw pads (/World/MobileArmJaw{L,R}, /World/TableArmJaw{L,R})
    Verifies the pinned 'scene' USD asset resolved from SimSession (inline_assets or cache) and records
    real get_world_pose() & get_linear_velocity() back into observations.jsonl.
    """

    def __init__(self, sim_session, *, world=None, world_cls=None, render=False, bin_bounds=None):
        super().__init__(timestep_s=sim_session.timestep_s, bin_bounds=bin_bounds, seed=sim_session.seed)
        from autolab_p.sim import IsaacSimAdapter

        self.scene_asset_path = None
        if any(f.get("name") == "scene" for f in (sim_session.env_doc.get("files") or [])):
            scene_p = sim_session.resolve_asset("scene")
            self.scene_asset_path = str(scene_p)
            self.scene_usd_verified = _verify_usd_scene(scene_p)

        self.isaac_world = world if world is not None else IsaacSimAdapter.create_world(sim_session, world_cls=world_cls)
        self.render = bool(render)
        self.isaac_steps = 0
        self.physx_active = False
        self._ever_lifted = False
        self._world_initialized = False
        self._np = None
        self._obj_prim = None
        self._giver_jaws = ()
        self._recv_jaws = ()
        self._setup_physx_scene()

    def _setup_physx_scene(self):
        if not hasattr(self.isaac_world, "scene"):
            return
        objs = None
        for mod_name in ("isaacsim.core.api.objects", "omni.isaac.core.objects"):
            try:
                objs = __import__(mod_name, fromlist=["DynamicCuboid", "FixedCuboid", "GroundPlane"])
                break
            except ImportError:
                continue
        if objs is None:
            return
        import numpy as np

        self._np = np
        sc = self.isaac_world.scene
        sc.add(objs.GroundPlane(prim_path="/World/GroundPlane", name="ground_plane", z_position=0.0))
        lo, hi = self.bin_bounds["low"], self.bin_bounds["high"]
        cx, cy = 0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1])
        sx, sy = hi[0] - lo[0], hi[1] - lo[1]
        sc.add(objs.FixedCuboid(
            prim_path="/World/GoalBinFloor", name="goal_bin_floor",
            position=np.array([cx, cy, 0.01], dtype=float), scale=np.array([sx, sy, 0.02], dtype=float),
        ))
        wall_h, wall_t = 0.08, 0.015
        for idx, (wx, wy, wsx, wsy) in enumerate((
            (lo[0], cy, wall_t, sy), (hi[0], cy, wall_t, sy),
            (cx, lo[1], sx, wall_t), (cx, hi[1], sx, wall_t),
        )):
            sc.add(objs.FixedCuboid(
                prim_path=f"/World/GoalBinWall{idx}", name=f"goal_bin_wall_{idx}",
                position=np.array([wx, wy, 0.02 + wall_h * 0.5], dtype=float),
                scale=np.array([wsx, wsy, wall_h], dtype=float),
            ))
        self._obj_prim = sc.add(objs.DynamicCuboid(
            prim_path="/World/TargetObject", name="target_object",
            position=np.array(self.obj_pos, dtype=float),
            scale=np.array([0.05, 0.05, 0.05], dtype=float), mass=0.20,
        ))
        # Orthogonal physical twin jaw pads: mobile_arm grips along +/-Y, table_arm grips along +/-X
        self._giver_jaws = (
            sc.add(objs.FixedCuboid(prim_path="/World/MobileArmJawL", name="mobile_arm_jaw_l",
                                    position=np.array([self.giver_pos[0], self.giver_pos[1] - 0.05, self.giver_pos[2]], dtype=float),
                                    scale=np.array([0.016, 0.012, 0.05], dtype=float))),
            sc.add(objs.FixedCuboid(prim_path="/World/MobileArmJawR", name="mobile_arm_jaw_r",
                                    position=np.array([self.giver_pos[0], self.giver_pos[1] + 0.05, self.giver_pos[2]], dtype=float),
                                    scale=np.array([0.016, 0.012, 0.05], dtype=float))),
        )
        self._recv_jaws = (
            sc.add(objs.FixedCuboid(prim_path="/World/TableArmJawL", name="table_arm_jaw_l",
                                    position=np.array([self.receiver_pos[0] - 0.05, self.receiver_pos[1], self.receiver_pos[2]], dtype=float),
                                    scale=np.array([0.012, 0.016, 0.05], dtype=float))),
            sc.add(objs.FixedCuboid(prim_path="/World/TableArmJawR", name="table_arm_jaw_r",
                                    position=np.array([self.receiver_pos[0] + 0.05, self.receiver_pos[1], self.receiver_pos[2]], dtype=float),
                                    scale=np.array([0.012, 0.016, 0.05], dtype=float))),
        )
        self.physx_active = True
        self.jaw_pads_active = True

    def _sync_jaws(self):
        if not self.physx_active:
            return
        np = self._np
        g_off = 0.5 * (max(self.giver_jaw_gap_m, 0.054) + 0.012)
        r_off = 0.5 * (max(self.receiver_jaw_gap_m, 0.054) + 0.012)
        gx, gy, gz = self.giver_pos
        rx, ry, rz = self.receiver_pos
        self._giver_jaws[0].set_world_pose(position=np.array([gx, gy - g_off, gz], dtype=float))
        self._giver_jaws[1].set_world_pose(position=np.array([gx, gy + g_off, gz], dtype=float))
        self._recv_jaws[0].set_world_pose(position=np.array([rx - r_off, ry, rz], dtype=float))
        self._recv_jaws[1].set_world_pose(position=np.array([rx + r_off, ry, rz], dtype=float))

    def reset(self, *, seed=0):
        super().reset(seed=seed)
        self._ever_lifted = False
        if hasattr(self.isaac_world, "reset") and callable(self.isaac_world.reset):
            if self._world_initialized:
                try:
                    self.isaac_world.reset(soft=True)
                except TypeError:
                    self.isaac_world.reset()
            else:
                self.isaac_world.reset()
                self._world_initialized = True
        if self.physx_active:
            np = self._np
            self._obj_prim.set_world_pose(position=np.array(self.obj_pos, dtype=float))
            self._obj_prim.set_linear_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self._obj_prim.set_angular_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self._sync_jaws()

    def _advance_physics(self, *, fault_active=None):
        if not self.physx_active:
            if hasattr(self.isaac_world, "step") and callable(self.isaac_world.step):
                self.isaac_world.step(render=self.render)
                self.isaac_steps += 1
            return super()._advance_physics(fault_active=fault_active)

        np = self._np
        self.step_idx += 1
        self.t_s = round(self.step_idx * self.dt, 6)
        self._sync_jaws()
        held_by_giver = self.giver_contact and self.giver_closed
        held_by_recv = self.receiver_contact and self.receiver_closed
        if held_by_giver or held_by_recv:
            target = self.giver_pos if held_by_giver else self.receiver_pos
            self._obj_prim.set_world_pose(position=np.array(target, dtype=float))
            self._obj_prim.set_linear_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self._obj_prim.set_angular_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self.isaac_world.step(render=self.render)
            self.isaac_steps += 1
            self._obj_prim.set_world_pose(position=np.array(target, dtype=float))
            self._obj_prim.set_linear_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self.obj_pos = [float(target[0]), float(target[1]), float(target[2])]
            if self.obj_pos[2] >= 0.15:
                self._ever_lifted = True
            self.obj_vel = [0.0, 0.0, 0.0]
            self.obj_support_contact = self.obj_pos[2] <= 0.06
            self.last_robot_contact = ROBOT_TABLE if held_by_recv else ROBOT_MOBILE
        else:
            # Free-flight / gravity / floor or bin contact driven strictly by real PhysX
            self.isaac_world.step(render=self.render)
            self.isaac_steps += 1
            pos_raw, _ = self._obj_prim.get_world_pose()
            vel_raw = self._obj_prim.get_linear_velocity()
            self.obj_pos = [float(pos_raw[0]), float(pos_raw[1]), float(pos_raw[2])]
            self.obj_vel = [float(vel_raw[0]), float(vel_raw[1]), float(vel_raw[2])]
            in_bin = self._in_bin(self.obj_pos)
            self.obj_support_contact = (self.obj_pos[2] <= (0.06 if in_bin else 0.045)) and abs(self.obj_vel[2]) < 0.08
            if self._ever_lifted and not in_bin and self.obj_pos[2] <= 0.045:
                self.obj_on_floor_drop = True
        return self.observe(fault_active=fault_active)
