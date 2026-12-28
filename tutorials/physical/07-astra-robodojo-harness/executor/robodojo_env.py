"""RoboDojo 5-capability manipulation benchmark suite with dual CPU kinematic & real Isaac Sim PhysX backends.

Capabilities covered (every seed evaluates all 5 dimensions):
  1. generalization  (gen_unseen_layout)           : unseen distractors + shifted layouts
  2. memory          (mem_hidden_recall)           : t=0 cue before occlusion -> episodic memory recall
  3. precision       (prec_tight_insertion)        : <= 4 mm tolerance insertion + SafetyEnvelope max_force_n guard
  4. long_horizon    (lh_multi_stage_sort)         : 4-stage sequential sort + transient slip recovery
  5. open_vocabulary (openvocab_novel_instruction) : unseen relational/attribute instruction grounding

Strict sensor-only boundary: get_egocentric_obs() exposes ONLY egocentric wrist detections, proprioception,
gripper gap, force, and instruction (zero oracle/world_pose/ground_truth/usd_path fields).
"""

import math
import random
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from astra_client import assert_sensor_only

CAPABILITIES = ("generalization", "memory", "precision", "long_horizon", "open_vocabulary")
TASK_IDS = {
    "generalization": "gen_unseen_layout",
    "memory": "mem_hidden_recall",
    "precision": "prec_tight_insertion",
    "long_horizon": "lh_multi_stage_sort",
    "open_vocabulary": "openvocab_novel_instruction",
}
REQUIRED_USD_PRIMS = ("RoboDojoCell", "Arm7DOF", "WorkTable", "PegSlot", "SortZoneA", "SortZoneB", "OccluderScreen")

_OPEN_VOCAB_INSTRUCTIONS = (
    "Place the heavy metallic prism beside the tallest ceramic bowl without disturbing the fragile glass",
    "Move the shiny steel prism left_of the largest matte bowl and avoid the clear glass",
    "Put the dense metal prism beside the highest porcelain bowl without disturbing the fragile glass",
)


def _dist(a, b):
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))


# SWAP POINT: Extend KinematicRoboDojoSuite / IsaacRoboDojoSuite with your own RoboDojo tasks or USD scenes.
class KinematicRoboDojoSuite:
    """Deterministic CPU 3D kinematic/contact RoboDojo 5-capability benchmark suite."""

    def __init__(self, *, timestep_s=0.05, precision_tolerance_m=0.004, insertion_force_limit_n=15.0):
        self.dt = float(timestep_s)
        self.precision_tolerance_m = float(precision_tolerance_m)
        self.insertion_force_limit_n = float(insertion_force_limit_n)
        self.physx_active = False
        self.scene_usd_verified = False
        self.isaac_steps = 0
        self.physx_settled_zs = []
        self._reset_fields()

    def _reset_fields(self):
        self.capability = "generalization"
        self.task_id = TASK_IDS[self.capability]
        self.instruction = ""
        self.step_idx = 0
        self.t_s = 0.0
        self.ee_pos = [0.0, 0.0, 0.25]
        self.ee_vel = [0.0, 0.0, 0.0]
        self.gripper_gap_m = 0.080
        self.ee_force_n = 0.5
        self.holding = None
        self.at_target = None
        self.container_open = False
        self.occluded = False
        self.fine_aligned = False
        self.lateral_error_m = 0.014
        self.inserted = False
        self.placed_items = []
        self.disturbed_avoid = False
        self.hidden_cup = "left_cup"
        self._slip_count = 0
        self._objects = {}
        self._zones = {}

    def reset_task(self, capability, *, seed=0):
        """Initialize one RoboDojo capability task with deterministic seed-varied layout."""
        if capability not in CAPABILITIES:
            raise ValueError(f"unknown capability {capability!r}")
        self._reset_fields()
        self.capability = capability
        self.task_id = TASK_IDS[capability]
        rng = random.Random(int(seed) * 131 + CAPABILITIES.index(capability) * 17)
        jx = round(rng.uniform(-0.06, 0.06), 4)
        jy = round(rng.uniform(-0.05, 0.05), 4)

        if capability == "generalization":
            self.instruction = "Pick the blue cube among distractors and place it on the green mat"
            self._objects = {
                "blue_cube": {"pos": [-0.22 + jx, 0.14 + jy, 0.045], "color": "blue", "kind": "object"},
                "red_decoy": {"pos": [-0.05, 0.0, 0.045], "color": "red", "kind": "object"},
                "yellow_decoy": {"pos": [-0.18, -0.18 + jy, 0.045], "color": "yellow", "kind": "object"},
            }
            self._zones = {
                "green_mat": {"pos": [0.24 - jx * 0.5, -0.12 + jy, 0.045], "color": "green", "kind": "zone"},
            }
        elif capability == "memory":
            self.hidden_cup = "left_cup" if rng.random() < 0.5 else "right_cup"
            self.instruction = "Remember which cup hides the gold key at t=0, open it after occlusion, and place key in goal tray"
            self._objects = {
                "left_cup": {"pos": [-0.20, 0.16, 0.06], "kind": "container",
                             "contains_target": self.hidden_cup == "left_cup"},
                "right_cup": {"pos": [-0.20, -0.16, 0.06], "kind": "container",
                              "contains_target": self.hidden_cup == "right_cup"},
                "gold_key": {"pos": [-0.20, 0.16 if self.hidden_cup == "left_cup" else -0.16, 0.045],
                             "kind": "object", "revealed": False},
            }
            self._zones = {"goal_tray": {"pos": [0.26, 0.0, 0.045], "kind": "zone"}}
        elif capability == "precision":
            self.instruction = "Grasp precision_peg, fine-align within 4mm of peg_slot, and insert gently below 15N"
            self.lateral_error_m = round(rng.uniform(0.011, 0.018), 4)
            self._objects = {"precision_peg": {"pos": [-0.18, 0.05 + jy, 0.045], "kind": "object"}}
            self._zones = {"peg_slot": {"pos": [0.22 + jx * 0.4, 0.02 + jy * 0.4, 0.045], "kind": "zone"}}
        elif capability == "long_horizon":
            self.instruction = "Open supply_box, sort cube_a into zone_a, then sort cube_b into zone_b"
            self._objects = {
                "supply_box": {"pos": [-0.24, 0.0, 0.08], "kind": "container"},
                "cube_a": {"pos": [-0.22, 0.06, 0.045], "kind": "object"},
                "cube_b": {"pos": [-0.22, -0.06, 0.045], "kind": "object"},
            }
            self._zones = {
                "zone_a": {"pos": [0.24, 0.16, 0.045], "kind": "zone"},
                "zone_b": {"pos": [0.24, -0.16, 0.045], "kind": "zone"},
            }
        else:  # open_vocabulary
            self.instruction = _OPEN_VOCAB_INSTRUCTIONS[int(seed) % len(_OPEN_VOCAB_INSTRUCTIONS)]
            self._objects = {
                "heavy_prism": {"pos": [-0.20 + jx, 0.12 + jy, 0.045], "kind": "object",
                                "material": "metallic", "shape": "prism",
                                "attributes": ["heavy", "metallic", "shiny", "prism"], "role": "target"},
                "fragile_vase": {"pos": [-0.04, -0.10, 0.07], "kind": "object",
                                 "material": "glass", "shape": "vase",
                                 "attributes": ["fragile", "glass", "clear"], "role": "avoid"},
            }
            self._zones = {
                "tall_bowl": {"pos": [0.22, 0.12 + jy, 0.045], "kind": "anchor",
                              "material": "ceramic", "shape": "bowl", "height_m": 0.14,
                              "attributes": ["tallest", "largest", "ceramic", "bowl"]},
                "short_dish": {"pos": [0.22, -0.14, 0.045], "kind": "anchor",
                               "material": "ceramic", "shape": "dish", "height_m": 0.05,
                               "attributes": ["short", "ceramic", "dish"]},
            }
        return self.get_egocentric_obs()

    def get_egocentric_obs(self):
        """Return strictly egocentric sensor-only observations (zero oracle/world_pose/ground_truth keys)."""
        detections = []
        for name, item in sorted(self._objects.items()):
            if self.capability == "memory" and name == "gold_key" and not item.get("revealed"):
                continue
            if self.capability == "long_horizon" and name in ("cube_a", "cube_b") and not self.container_open:
                continue
            off = [round(item["pos"][i] - self.ee_pos[i], 4) for i in range(3)]
            det = {"name": name, "kind": item["kind"], "egocentric_offset": off}
            for k in ("color", "material", "shape", "attributes", "height_m", "role"):
                if k in item:
                    det[k] = item[k]
            if self.capability == "memory" and self.step_idx == 0 and item.get("contains_target"):
                det["contains_target"] = True
            detections.append(det)
        for name, zone in sorted(self._zones.items()):
            off = [round(zone["pos"][i] - self.ee_pos[i], 4) for i in range(3)]
            det = {"name": name, "kind": zone["kind"], "egocentric_offset": off}
            for k in ("color", "material", "shape", "attributes", "height_m"):
                if k in zone:
                    det[k] = zone[k]
            detections.append(det)

        obs = {
            "capability": self.capability,
            "task_id": self.task_id,
            "instruction": self.instruction,
            "step": self.step_idx,
            "t_s": round(self.t_s, 5),
            "proprio_ee": [round(v, 5) for v in self.ee_pos],
            "gripper_gap_m": round(self.gripper_gap_m, 4),
            "ee_force_n": round(self.ee_force_n, 3),
            "holding": self.holding,
            "at_target": self.at_target,
            "container_open": self.container_open,
            "occluded": self.occluded,
            "fine_aligned": self.fine_aligned,
            "inserted": self.inserted,
            "placed_items": list(self.placed_items),
            "wrist_rgb_detections": detections,
        }
        return assert_sensor_only(obs)

    def _step_physics(self, *, release_active=False, released_item=None):
        self.step_idx += 1
        self.t_s = round(self.step_idx * self.dt, 6)
        if self.capability == "memory" and self.step_idx >= 1 and not self.container_open:
            self.occluded = True

    def execute_skill(self, skill, args, action_chunk=None):
        """Apply one discrete skill + continuous action chunk to the environment and return telemetry."""
        args = dict(args or {})
        self.ee_vel = [0.4, 0.4, 0.2]
        self.ee_force_n = 1.5
        ok, reason = True, "ok"

        if skill in ("observe_scene", "remember_fact", "recall_fact", "finish_task"):
            self.ee_vel = [0.0, 0.0, 0.0]
            self._step_physics()
            return {"ok": True, "reason": "ok", "done": skill == "finish_task"}

        if skill == "open_container":
            target = args.get("target")
            if self.capability == "memory":
                if target == self.hidden_cup:
                    self.container_open = True
                    self.occluded = False
                    self._objects["gold_key"]["revealed"] = True
                    self.ee_pos = list(self._objects[target]["pos"])
                    self.ee_pos[2] = 0.14
                else:
                    ok, reason = False, f"wrong_container:{target}"
            elif self.capability == "long_horizon" and target == "supply_box":
                self.container_open = True
                self.ee_pos = list(self._objects["supply_box"]["pos"])
                self.ee_pos[2] = 0.16
            else:
                ok, reason = False, f"cannot_open:{target}"
            self._step_physics()
            return {"ok": ok, "reason": reason, "done": False}

        if skill == "approach_target":
            target = args.get("target")
            if target in self._objects:
                if self.capability == "long_horizon" and target in ("cube_a", "cube_b") and not self.container_open:
                    ok, reason = False, "container_closed"
                elif self.capability == "memory" and target == "gold_key" and not self._objects["gold_key"].get("revealed"):
                    ok, reason = False, "target_occluded"
                else:
                    p = self._objects[target]["pos"]
                    self.ee_pos = [p[0], p[1], max(0.10, p[2] + 0.05)]
                    self.at_target = target
            else:
                ok, reason = False, f"unknown_target:{target}"
            self._step_physics()
            return {"ok": ok, "reason": reason, "done": False}

        if skill == "grasp_target":
            target = args.get("target")
            if target not in self._objects:
                ok, reason = False, f"unknown_target:{target}"
            elif self.capability == "long_horizon" and target in ("cube_a", "cube_b") and not self.container_open:
                ok, reason = False, "container_closed"
            elif self.capability == "memory" and target == "gold_key" and not self._objects["gold_key"].get("revealed"):
                ok, reason = False, "target_occluded"
            elif self.capability == "long_horizon" and target == "cube_b" and self._slip_count < 2 and not args.get("firm"):
                # Deterministic grasp slips to exercise Astra failure_signature (MAX_IDENTICAL_ATTEMPTS=2) & recovery!
                self._slip_count += 1
                self.ee_force_n = 3.2
                ok, reason = False, f"grasp_slip_err={0.011 + 0.001 * self._slip_count:.3f}"
            else:
                p = self._objects[target]["pos"]
                self.ee_pos = [p[0], p[1], 0.14]
                self.holding = target
                self.gripper_gap_m = 0.044
                self.ee_force_n = 4.2
                self._objects[target]["pos"] = list(self.ee_pos)
                if self._objects[target].get("role") == "avoid":
                    self.disturbed_avoid = True
            self._step_physics()
            return {"ok": ok, "reason": reason, "done": False}

        if skill == "fine_align":
            if self.capability == "precision" and self.holding == "precision_peg":
                z = self._zones["peg_slot"]["pos"]
                self.ee_pos = [z[0], z[1], 0.10]
                self._objects["precision_peg"]["pos"] = list(self.ee_pos)
                self.lateral_error_m = 0.0012
                self.fine_aligned = True
                self.ee_vel = [0.08, 0.08, 0.05]
                self.ee_force_n = 2.0
            else:
                ok, reason = False, "nothing_to_align"
            self._step_physics()
            return {"ok": ok, "reason": reason, "done": False}

        if skill == "compliant_insert":
            if self.capability != "precision" or self.holding != "precision_peg":
                ok, reason = False, "peg_not_held"
            elif args.get("coarse_plunge") or not self.fine_aligned or self.lateral_error_m > self.precision_tolerance_m:
                # Misaligned plunge jams on slot rim -> spikes contact force > SafetyEnvelope max_force_n!
                z = self._zones["peg_slot"]["pos"]
                self.ee_pos = [z[0] + self.lateral_error_m, z[1], 0.06]
                self.ee_vel = [0.2, 0.2, 1.4]
                self.ee_force_n = 24.0
                ok, reason = False, f"insertion_jam_force=24.0N_err={self.lateral_error_m:.4f}"
            else:
                z = self._zones["peg_slot"]["pos"]
                self.ee_pos = [z[0], z[1], 0.045]
                self._objects["precision_peg"]["pos"] = [z[0], z[1], 0.045]
                self.holding = None
                self.gripper_gap_m = 0.080
                self.ee_vel = [0.05, 0.05, 0.08]
                self.ee_force_n = 6.5
                self.inserted = True
            self._step_physics(release_active=self.inserted, released_item="precision_peg" if self.inserted else None)
            return {"ok": ok, "reason": reason, "done": self.inserted}

        if skill == "place_in_zone":
            zone_name = args.get("zone")
            if not self.holding or zone_name not in self._zones:
                ok, reason = False, f"cannot_place:{self.holding}->{zone_name}"
                self._step_physics()
                return {"ok": ok, "reason": reason, "done": False}
            z = self._zones[zone_name]["pos"]
            rel = args.get("relation")
            target_xy = [z[0] - 0.04, z[1]] if rel in ("beside", "left_of") else [z[0], z[1]]
            item = self.holding
            self.ee_pos = [target_xy[0], target_xy[1], 0.065]
            self._objects[item]["pos"] = [target_xy[0], target_xy[1], 0.055]
            self.holding = None
            self.at_target = None
            self.gripper_gap_m = 0.080
            self.ee_force_n = 1.2
            self._step_physics(release_active=True, released_item=item)
            if item not in self.placed_items:
                self.placed_items.append(item)
            self.ee_pos = [target_xy[0], target_xy[1], 0.18]
            return {"ok": True, "reason": "ok", "done": False}

        self._step_physics()
        return {"ok": False, "reason": f"unsupported_skill:{skill}", "done": False}

    def evaluate_task_truth(self):
        """Internal simulator ground-truth verdict for post-run sealed recording (never exposed to policies!)."""
        if self.capability == "generalization":
            p_blue = self._objects["blue_cube"]["pos"]
            p_mat = self._zones["green_mat"]["pos"]
            ok = ("blue_cube" in self.placed_items and self.holding is None
                  and math.hypot(p_blue[0] - p_mat[0], p_blue[1] - p_mat[1]) <= 0.07)
            return {"success": ok, "detail": f"blue_cube_dist={math.hypot(p_blue[0]-p_mat[0], p_blue[1]-p_mat[1]):.4f}"}
        if self.capability == "memory":
            p_key = self._objects["gold_key"]["pos"]
            p_tray = self._zones["goal_tray"]["pos"]
            ok = (self.container_open and "gold_key" in self.placed_items and self.holding is None
                  and math.hypot(p_key[0] - p_tray[0], p_key[1] - p_tray[1]) <= 0.07)
            return {"success": ok, "detail": f"hidden_cup={self.hidden_cup},open={self.container_open}"}
        if self.capability == "precision":
            ok = bool(self.inserted and self.lateral_error_m <= self.precision_tolerance_m)
            return {"success": ok, "detail": f"inserted={self.inserted},err_m={self.lateral_error_m:.4f}"}
        if self.capability == "long_horizon":
            pos_a, za = self._objects["cube_a"]["pos"], self._zones["zone_a"]["pos"]
            pos_b, zb = self._objects["cube_b"]["pos"], self._zones["zone_b"]["pos"]
            ok = (self.container_open and "cube_a" in self.placed_items and "cube_b" in self.placed_items
                  and math.hypot(pos_a[0] - za[0], pos_a[1] - za[1]) <= 0.07
                  and math.hypot(pos_b[0] - zb[0], pos_b[1] - zb[1]) <= 0.07)
            return {"success": ok, "detail": f"placed={self.placed_items},slips_recovered={self._slip_count}"}
        # open_vocabulary
        pp, zb = self._objects["heavy_prism"]["pos"], self._zones["tall_bowl"]["pos"]
        ok = ("heavy_prism" in self.placed_items and not self.disturbed_avoid and self.holding is None
              and math.hypot(pp[0] - zb[0], pp[1] - zb[1]) <= 0.09)
        return {"success": ok, "detail": f"dist_to_tall_bowl={math.hypot(pp[0]-zb[0], pp[1]-zb[1]):.4f}"}


def _verify_usd_scene(scene_path):
    text = Path(scene_path).read_text(encoding="utf-8")
    missing = [name for name in REQUIRED_USD_PRIMS if f'"{name}"' not in text]
    if missing:
        raise RuntimeError(f"RoboDojo USD scene missing required prims: {missing}")
    try:
        from pxr import Usd
    except ImportError:
        return True
    stage = Usd.Stage.Open(str(scene_path))
    if stage is None or not stage.GetPrimAtPath("/RoboDojoCell").IsValid():
        raise RuntimeError(f"failed to open valid /RoboDojoCell USD stage from {scene_path}")
    return True


class IsaacRoboDojoSuite(KinematicRoboDojoSuite):
    """Real Isaac Sim (4.0-6.0+) PhysX-backed RoboDojo 5-capability benchmark suite.

    Resolves and verifies the single-source inline USD scene ('scene' -> robodojo_cell.usda), spawns
    offline procedural PhysX prims (GroundPlane, FixedCuboid table/slot/occluder/twin jaws, DynamicCuboid
    active object), and steps real PhysX gravity & contact settlement on release.
    """

    def __init__(self, sim_session, *, world=None, world_cls=None, render=False):
        super().__init__(
            timestep_s=sim_session.timestep_s,
            precision_tolerance_m=float(sim_session.env_params.get("precision_tolerance_m", 0.004)),
            insertion_force_limit_n=float(sim_session.env_params.get("insertion_force_limit_n", 15.0)),
        )
        from autolab_p.sim import IsaacSimAdapter

        self.scene_asset_path = None
        if any(f.get("name") == "scene" for f in (sim_session.env_doc.get("files") or [])):
            scene_p = sim_session.resolve_asset("scene")
            self.scene_asset_path = str(scene_p)
            self.scene_usd_verified = _verify_usd_scene(scene_p)

        self.isaac_world = world if world is not None else IsaacSimAdapter.create_world(sim_session, world_cls=world_cls)
        self.render = bool(render)
        self._world_initialized = False
        self._np = None
        self._obj_prim = None
        self._jaws = ()
        self._occluder = None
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
        sc.add(objs.FixedCuboid(
            prim_path="/World/WorkTable", name="work_table",
            position=np.array([0.0, 0.0, 0.01], dtype=float),
            scale=np.array([1.2, 0.9, 0.02], dtype=float),
        ))
        sc.add(objs.FixedCuboid(
            prim_path="/World/PegSlotRimL", name="peg_slot_rim_l",
            position=np.array([0.22, -0.04, 0.035], dtype=float),
            scale=np.array([0.06, 0.012, 0.03], dtype=float),
        ))
        sc.add(objs.FixedCuboid(
            prim_path="/World/PegSlotRimR", name="peg_slot_rim_r",
            position=np.array([0.22, 0.08, 0.035], dtype=float),
            scale=np.array([0.06, 0.012, 0.03], dtype=float),
        ))
        self._occluder = sc.add(objs.FixedCuboid(
            prim_path="/World/OccluderScreen", name="occluder_screen",
            position=np.array([-0.20, 0.0, 0.60], dtype=float),
            scale=np.array([0.02, 0.45, 0.14], dtype=float),
        ))
        self._obj_prim = sc.add(objs.DynamicCuboid(
            prim_path="/World/ActiveObject", name="active_object",
            position=np.array([0.0, 0.0, 0.045], dtype=float),
            scale=np.array([0.05, 0.05, 0.05], dtype=float),
            mass=0.20,
        ))
        self._jaws = (
            sc.add(objs.FixedCuboid(prim_path="/World/ArmJawL", name="arm_jaw_l",
                                    position=np.array([0.0, -0.05, 0.25], dtype=float),
                                    scale=np.array([0.015, 0.012, 0.05], dtype=float))),
            sc.add(objs.FixedCuboid(prim_path="/World/ArmJawR", name="arm_jaw_r",
                                    position=np.array([0.0, 0.05, 0.25], dtype=float),
                                    scale=np.array([0.015, 0.012, 0.05], dtype=float))),
        )
        self.physx_active = True

    def _sync_prims(self, active_pos=None):
        if not self.physx_active:
            return
        np = self._np
        off = 0.5 * (max(self.gripper_gap_m, 0.054) + 0.012)
        ex, ey, ez = self.ee_pos
        self._jaws[0].set_world_pose(position=np.array([ex, ey - off, ez], dtype=float))
        self._jaws[1].set_world_pose(position=np.array([ex, ey + off, ez], dtype=float))
        occ_z = 0.09 if self.occluded else 0.60
        self._occluder.set_world_pose(position=np.array([-0.20, 0.0, occ_z], dtype=float))
        if active_pos is not None:
            self._obj_prim.set_world_pose(position=np.array(active_pos, dtype=float))
            self._obj_prim.set_linear_velocity(np.array([0.0, 0.0, 0.0], dtype=float))
            self._obj_prim.set_angular_velocity(np.array([0.0, 0.0, 0.0], dtype=float))

    def reset_task(self, capability, *, seed=0):
        obs = super().reset_task(capability, seed=seed)
        if hasattr(self.isaac_world, "reset") and callable(self.isaac_world.reset):
            if self._world_initialized:
                try:
                    self.isaac_world.reset(soft=True)
                except TypeError:
                    self.isaac_world.reset()
            else:
                self.isaac_world.reset()
                self._world_initialized = True
        first_obj = next(iter(self._objects.values()))["pos"]
        self._sync_prims(active_pos=first_obj)
        return obs

    def _step_physics(self, *, release_active=False, released_item=None):
        super()._step_physics(release_active=release_active, released_item=released_item)
        if not self.physx_active:
            if hasattr(self.isaac_world, "step") and callable(self.isaac_world.step):
                self.isaac_world.step(render=self.render)
                self.isaac_steps += 1
            return

        if release_active:
            # Place released DynamicCuboid slightly above table and let real PhysX gravity settle it
            rel_name = released_item or (self.placed_items[-1] if self.placed_items else (
                "precision_peg" if self.inserted else next(iter(self._objects))
            ))
            p = list(self._objects[rel_name]["pos"])
            self._sync_prims(active_pos=[p[0], p[1], max(0.06, p[2])])
            for _ in range(18):
                self.isaac_world.step(render=self.render)
                self.isaac_steps += 1
            pos_raw, _ = self._obj_prim.get_world_pose()
            settled = [float(pos_raw[0]), float(pos_raw[1]), float(pos_raw[2])]
            self._objects[rel_name]["pos"] = settled
            self.physx_settled_zs.append(round(settled[2], 4))
        else:
            held_p = self.ee_pos if self.holding else None
            self._sync_prims(active_pos=held_p)
            self.isaac_world.step(render=self.render)
            self.isaac_steps += 1
