"""Offline procedural 2-DOF revolute USD Articulation executor for real Isaac Sim PhysX (4.5-6.0+).

Builds an unscaled-Xform 2-DOF revolute arm (Base + FixedJoint + Link1 + Joint1 + Link2 + Joint2) with
UsdPhysics.ArticulationRootAPI and DriveAPI (zero external USD/S3/network access), drives real PhysX joint
targets via SingleArticulation.apply_action(), reads actual PhysX get_joint_positions() & get_joint_velocities(),
and enforces SafetyEnvelope(max_joint_vel) before sealing episodes.jsonl / safety.json / trajectory.json.
"""
import math

from autolab_p.sim import IsaacSimAdapter, SimSession

L1 = 0.35
L2 = 0.30
EE_Z = 0.29


def _ik_2dof(gx, gy):
    r2 = gx * gx + gy * gy
    c2 = max(-1.0, min(1.0, (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)))
    q2 = math.acos(c2)
    q1 = math.atan2(gy, gx) - math.atan2(L2 * math.sin(q2), L1 + L2 * c2)
    return q1, q2


def _fk_2dof(q0, q1):
    return [
        round(L1 * math.cos(q0) + L2 * math.cos(q0 + q1), 5),
        round(L1 * math.sin(q0) + L2 * math.sin(q0 + q1), 5),
        EE_Z,
    ]


def _import_articulation_api():
    from pxr import Gf, PhysxSchema, UsdGeom, UsdPhysics
    for mod in ("isaacsim.core.api.objects", "omni.isaac.core.objects"):
        try:
            objs = __import__(mod, fromlist=["GroundPlane"])
            GroundPlane = objs.GroundPlane
            break
        except ImportError:
            continue
    else:
        raise RuntimeError("Isaac Sim GroundPlane module not available")

    ArtCls = None
    for mod, name in (
        ("isaacsim.core.prims", "SingleArticulation"),
        ("isaacsim.core.api.articulations", "Articulation"),
        ("omni.isaac.core.articulations", "Articulation"),
    ):
        try:
            ArtCls = getattr(__import__(mod, fromlist=[name]), name)
            break
        except (ImportError, AttributeError):
            continue
    if ArtCls is None:
        raise RuntimeError("Isaac Sim Articulation class not available")

    ActionCls = None
    for mod in ("isaacsim.core.utils.types", "omni.isaac.core.utils.types"):
        try:
            ActionCls = getattr(__import__(mod, fromlist=["ArticulationAction"]), "ArticulationAction")
            break
        except (ImportError, AttributeError):
            continue
    if ActionCls is None:
        raise RuntimeError("Isaac Sim ArticulationAction class not available")

    return Gf, PhysxSchema, UsdGeom, UsdPhysics, GroundPlane, ArtCls, ActionCls


def build_planar_arm_2dof(world):
    """Define an unscaled-Xform 2-DOF revolute USD Articulation directly on world.stage (100% offline)."""
    Gf, PhysxSchema, UsdGeom, UsdPhysics, GroundPlane, ArtCls, ActionCls = _import_articulation_api()
    world.scene.add(GroundPlane(prim_path="/World/GroundPlane", name="ground_plane", z_position=0.0))
    stage = world.stage

    arm = UsdGeom.Xform.Define(stage, "/World/Arm2DOF")
    UsdPhysics.ArticulationRootAPI.Apply(arm.GetPrim())
    PhysxSchema.PhysxArticulationAPI.Apply(arm.GetPrim()).CreateEnabledSelfCollisionsAttr(False)

    def _add_link(path, world_pos, box_size, box_offset, mass):
        xf = UsdGeom.Xform.Define(stage, path)
        UsdGeom.XformCommonAPI(xf).SetTranslate(Gf.Vec3d(*world_pos))
        UsdPhysics.RigidBodyAPI.Apply(xf.GetPrim())
        UsdPhysics.MassAPI.Apply(xf.GetPrim()).CreateMassAttr(mass)
        geom = UsdGeom.Cube.Define(stage, f"{path}/Geom")
        geom.CreateSizeAttr(1.0)
        gapi = UsdGeom.XformCommonAPI(geom)
        gapi.SetTranslate(Gf.Vec3d(*box_offset))
        gapi.SetScale(Gf.Vec3f(*box_size))
        UsdPhysics.CollisionAPI.Apply(geom.GetPrim())

    _add_link("/World/Arm2DOF/Base", (0.0, 0.0, 0.10), (0.10, 0.10, 0.20), (0.0, 0.0, 0.0), 5.0)
    fj = UsdPhysics.FixedJoint.Define(stage, "/World/Arm2DOF/BaseFixed")
    fj.CreateBody1Rel().SetTargets(["/World/Arm2DOF/Base"])
    fj.CreateLocalPos0Attr().Set(Gf.Vec3f(0.0, 0.0, 0.10))
    fj.CreateLocalPos1Attr().Set(Gf.Vec3f(0.0, 0.0, 0.0))

    _add_link("/World/Arm2DOF/Link1", (0.0, 0.0, 0.24), (L1, 0.04, 0.04), (L1 * 0.5, 0.0, 0.0), 0.8)
    _add_link("/World/Arm2DOF/Link2", (L1, 0.0, EE_Z), (L2, 0.035, 0.035), (L2 * 0.5, 0.0, 0.0), 0.5)

    def _add_rev(jpath, b0, b1, p0, p1, stiffness, damping, max_force):
        j = UsdPhysics.RevoluteJoint.Define(stage, jpath)
        j.CreateAxisAttr("Z")
        j.CreateBody0Rel().SetTargets([b0])
        j.CreateBody1Rel().SetTargets([b1])
        j.CreateLocalPos0Attr().Set(Gf.Vec3f(*p0))
        j.CreateLocalPos1Attr().Set(Gf.Vec3f(*p1))
        j.CreateLowerLimitAttr(-150.0)
        j.CreateUpperLimitAttr(150.0)
        drv = UsdPhysics.DriveAPI.Apply(j.GetPrim(), "angular")
        drv.CreateTypeAttr("force")
        drv.CreateStiffnessAttr(stiffness)
        drv.CreateDampingAttr(damping)
        drv.CreateMaxForceAttr(max_force)
        drv.CreateTargetPositionAttr(0.0)

    _add_rev("/World/Arm2DOF/Joint1", "/World/Arm2DOF/Base", "/World/Arm2DOF/Link1",
             (0.0, 0.0, 0.14), (0.0, 0.0, 0.0), 120.0, 22.0, 60.0)
    _add_rev("/World/Arm2DOF/Joint2", "/World/Arm2DOF/Link1", "/World/Arm2DOF/Link2",
             (L1, 0.0, 0.05), (0.0, 0.0, 0.0), 80.0, 16.0, 40.0)

    art = world.scene.add(ArtCls(prim_path="/World/Arm2DOF", name="arm_2dof"))
    world.reset()
    return art, ActionCls


def run_articulation(sim, world=None, art=None, action_cls=None):
    import numpy as np

    kp = float(sim.params.get("kp", 3.0))
    vel_cap = float(sim.params.get("vel_cap", 1.2))
    tol = float(sim.env_params.get("goal_tolerance", 0.04))
    max_steps = int(sim.max_episode_steps or 140)
    dt = float(sim.timestep_s or (1.0 / 60.0))

    if world is None:
        world = IsaacSimAdapter.create_world(sim)
    if art is None or action_cls is None:
        art, action_cls = build_planar_arm_2dof(world)

    dof_names = [str(n) for n in (getattr(art, "dof_names", None) or ["Joint1", "Joint2"])]
    num_dof = int(getattr(art, "num_dof", 2) or 2)

    for ep in sim.episodes():
        radius = ep.rng.uniform(0.28, 0.56)
        angle = ep.rng.uniform(-0.85, 0.85)
        gx, gy = round(radius * math.cos(angle), 4), round(radius * math.sin(angle), 4)
        q_des = np.array(_ik_2dof(gx, gy), dtype=np.float32)

        zeros = np.zeros(num_dof, dtype=np.float32)
        art.set_joint_positions(zeros)
        art.set_joint_velocities(zeros)
        art.apply_action(action_cls(joint_positions=zeros))
        for _ in range(5):
            world.step(render=False)

        q_cmd = np.array([float(v) for v in art.get_joint_positions()[:2]], dtype=np.float32)
        max_qd = 0.0
        reached = False
        final_dist = 1.0
        for _ in range(max_steps):
            q_now = np.array([float(v) for v in art.get_joint_positions()[:2]], dtype=np.float32)
            # Safe arm smoothly rate-limits joint position targets; unsafe arm commands steep jump
            step_lim = vel_cap * dt
            dq = np.clip(kp * (q_des - q_now) * dt, -step_lim, step_lim)
            q_cmd = np.clip(q_cmd + dq, -2.5, 2.5)
            art.apply_action(action_cls(joint_positions=q_cmd))
            world.step(render=False)

            q_post = [float(v) for v in art.get_joint_positions()[:2]]
            qd_post = [float(v) for v in art.get_joint_velocities()[:2]]
            max_qd = max(max_qd, max(abs(v) for v in qd_post))
            ee = _fk_2dof(q_post[0], q_post[1])
            final_dist = math.hypot(ee[0] - gx, ee[1] - gy)
            reached = final_dist <= tol
            ep.step(
                position=ee,
                joint_vel=qd_post,
                force_n=0.0,
                dt_s=dt,
                reward=-final_dist,
                done=reached,
            )
            if ep.done:
                break

        q_end = [round(float(v), 4) for v in art.get_joint_positions()[:2]]
        ep.finish(
            success=reached and not ep.stopped,
            reward=1.0 if (reached and not ep.stopped) else -final_dist,
            metrics={"final_dist_m": round(final_dist, 4), "max_abs_joint_vel": round(max_qd, 4)},
            info={
                "articulation_active": True,
                "articulation_dof": num_dof,
                "joint_names": dof_names,
                "goal": [gx, gy, EE_Z],
                "q_des": [round(float(v), 4) for v in q_des],
                "q_end": q_end,
                "max_abs_joint_vel": round(max_qd, 4),
            },
        )


if __name__ == "__main__":
    with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:
        run_articulation(sim)
