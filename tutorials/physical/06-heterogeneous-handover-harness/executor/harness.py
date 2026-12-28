"""Reusable heterogeneous two-robot handover harness orchestrator (modularized across 4 modules).

Modules:
  - protocol.py  : HandoverProtocol fail-closed state machine (ROBOT_MOBILE, ROBOT_TABLE)
  - dual_loop.py : PlanProgress, StateWordHook, CardSelector, HostGate, FaultInjector
  - worlds.py    : KinematicHandoverWorld (CPU) and IsaacHandoverWorld (real Isaac Sim PhysX)
  - harness.py   : episode orchestrators, sealed output writer, CLI entrypoint, and public re-exports
"""

import hashlib
import json
import math
import os
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from dual_loop import (
    ALLOWED_SKILLS,
    C_CARDS,
    FAULT_MODES,
    P_CARDS,
    STATE_WORDS,
    CardSelector,
    FaultInjector,
    HostGate,
    PlanProgress,
    StateWordHook,
)
from protocol import ROBOT_MOBILE, ROBOT_TABLE, HandoverProtocol
from worlds import IsaacHandoverWorld, KinematicHandoverWorld

try:
    from autolab_p.rollout import RolloutRecorder as _CoreRecorder
    from autolab_p.room import Room as _CoreRoom
    from autolab_p.safety import SafetyEnvelope as _CoreEnvelope, SafetyMonitor as _CoreMonitor
    HAS_AUTOLAB_P = True
except ImportError:
    _CoreRecorder = _CoreRoom = _CoreEnvelope = _CoreMonitor = None
    HAS_AUTOLAB_P = False


def _canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class _FallbackRoom:
    """Stdlib-only Room mirror producing identical autolab_p.room.v1 records when autolab_p is not in sys.path."""

    def __init__(self, run_id, participants):
        self.run_id = run_id
        self.participants = frozenset(participants)
        self._messages = []
        self._keys = {}

    def post(self, sender, body, *, kind="message", audience=None, client_key=None, meta=None):
        if sender not in self.participants:
            raise RuntimeError(f"unknown_participant: {sender}")
        aud = sorted(set(audience)) if audience is not None else None
        payload = {"sender": sender, "kind": kind, "audience": aud, "body": body, "meta": meta or {}}
        pdig = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        if client_key is not None and client_key in self._keys:
            prev_dig, prev_msg = self._keys[client_key]
            if prev_dig != pdig:
                raise RuntimeError(f"client_key_conflict: {client_key}")
            return {**prev_msg, "idempotent": True}
        msg = {
            "schema": "autolab_p.room.v1", "run_id": self.run_id, "seq": len(self._messages) + 1,
            "at": float(len(self._messages) + 1), "sender": sender, "kind": kind, "audience": aud,
            "body": body, "meta": meta or {},
            **({"client_key": client_key} if client_key is not None else {}),
        }
        msg["digest"] = hashlib.sha256(
            _canonical_json({k: v for k, v in msg.items() if k != "at"}).encode("utf-8")
        ).hexdigest()
        self._messages.append(msg)
        if client_key is not None:
            self._keys[client_key] = (pdig, msg)
        return {**msg, "idempotent": False}

    def export_jsonl(self, path):
        lines = [_canonical_json(m) for m in self._messages]
        Path(path).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return {"path": str(path), "count": len(lines)}


class _FallbackMonitor:
    """Stdlib-only SafetyMonitor mirror matching autolab_p.safety.v1 semantics (incl. record_observed)."""

    def __init__(self, env_spec):
        self.envelope = dict((env_spec or {}).get("safety") or {})
        self.armed = True
        self.steps_checked = 0
        self.violations = []
        self.observations = []

    def check(self, episode, step, *, position=None, joint_vel=None, force_n=None, dt_s=None):
        self.steps_checked += 1
        found = []
        bounds = self.envelope.get("workspace_bounds")
        if position is not None and bounds:
            for i, (v, lo, hi) in enumerate(zip(position, bounds["low"], bounds["high"])):
                if not math.isfinite(v) or v < lo or v > hi:
                    found.append({"kind": "workspace_bounds", "limit": [lo, hi], "observed": v,
                                  "detail": f"axis {i} out of bounds"})
                    break
        max_vel = self.envelope.get("max_joint_vel")
        if joint_vel is not None and max_vel is not None:
            peak = max((abs(v) for v in joint_vel), default=0.0)
            if peak > max_vel:
                found.append({"kind": "max_joint_vel", "limit": max_vel, "observed": peak,
                              "detail": f"|vel| {peak:.4f} > {max_vel}"})
        max_f = self.envelope.get("max_force_n")
        if force_n is not None and max_f is not None and abs(force_n) > max_f:
            found.append({"kind": "max_force_n", "limit": max_f, "observed": abs(force_n),
                          "detail": f"|force| {abs(force_n):.4f} > {max_f}"})
        if not found:
            return {"violated": False, "action": None, "violations": []}
        act = self.envelope.get("on_violation", "stop")
        for item in found:
            self.violations.append({"episode": episode, "step": step, "action": act, **item})
        return {"violated": True, "action": act, "violations": found}

    def record_observed(self, episode, step, kind, detail=""):
        self.observations.append({"episode": episode, "step": step, "kind": str(kind), "detail": str(detail)})

    @property
    def intervention(self):
        if self.violations:
            return "applied"
        if self.observations:
            return "observed"
        return "armed" if self.armed and self.steps_checked == 0 else "not_triggered"

    def to_dict(self):
        return {
            "schema": "autolab_p.safety.v1", "armed": self.armed, "envelope": self.envelope,
            "intervention": self.intervention, "steps_checked": self.steps_checked,
            "violation_count": len(self.violations),
            "violated_episodes": sorted({v["episode"] for v in self.violations}),
            "violations": list(self.violations), "observations": list(self.observations),
        }


def make_room(run_id, participants):
    return _CoreRoom(run_id, participants) if HAS_AUTOLAB_P else _FallbackRoom(run_id, participants)


def make_monitor(env_spec):
    if HAS_AUTOLAB_P:
        return _CoreMonitor(_CoreEnvelope.from_env(env_spec), armed=True)
    return _FallbackMonitor(env_spec)


def write_sealed_outputs(out_dir, *, env_doc, episodes, monitor, trajectories, room,
                         handover_events, plan_events, observations):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if HAS_AUTOLAB_P:
        rec = _CoreRecorder(out, env_pin=env_doc["pin"], env_digest=env_doc["digest"], safety_monitor=monitor)
        for ep, tr in zip(episodes, trajectories):
            rec.record_episode(ep["episode_id"], success=ep["success"], reward=ep["reward"],
                               steps=ep["steps"], metrics=ep.get("metrics"), trajectory=tr["points"],
                               safety_violations=ep["safety_violations"], info=ep.get("info"))
        rec.write()
    else:
        (out / "episodes.jsonl").write_text(
            "\n".join(_canonical_json(e) for e in episodes) + ("\n" if episodes else ""), encoding="utf-8")
        (out / "safety.json").write_text(
            json.dumps(monitor.to_dict(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        (out / "trajectory.json").write_text(json.dumps({
            "schema": "autolab_p.trajectory.v1", "env_pin": env_doc["pin"], "env_digest": env_doc["digest"],
            "episodes": trajectories,
        }, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    room.export_jsonl(out / "room.jsonl")
    for fname, rows in (("handover.jsonl", handover_events), ("plans.jsonl", plan_events),
                        ("observations.jsonl", observations)):
        (out / fname).write_text("\n".join(_canonical_json(r) for r in rows) + ("\n" if rows else ""),
                                 encoding="utf-8")


def run_episode_guarded(world, *, episode_id, seed, monitor, room, fault_mode="none",
                        readiness_ttl_s=1.0, max_replans=3):
    """Run one heterogeneous handover episode using the full dual-loop + HandoverProtocol + HostGate harness."""
    world.reset(seed=seed)
    fault = FaultInjector(fault_mode)
    fault.reset_episode()
    gate = HostGate()
    proto = HandoverProtocol(task_id=episode_id, session_id=f"sess-{seed}", transfer_id=f"xfer-{episode_id}",
                             readiness_ttl_s=readiness_ttl_s)
    plan = PlanProgress(episode_id, [
        {"step_id": "pick", "owner": ROBOT_MOBILE, "verify_key": "skill:grasp_object"},
        {"step_id": "offer", "owner": ROBOT_MOBILE, "verify_key": "room:offered"},
        {"step_id": "handover", "owner": ROBOT_TABLE, "verify_key": f"transfer:{proto.transfer_id}:complete"},
        {"step_id": "place", "owner": ROBOT_TABLE, "verify_key": "skill:place_in_bin"},
    ], max_replans=max_replans)
    evidence, obs_log, traj_pts = set(), [], []
    ep_viol = 0

    def record_frame(frame, *, closed=False):
        nonlocal ep_viol
        frame["episode_id"] = episode_id
        frame["closed"] = bool(closed)
        obs_log.append(frame)
        traj_pts.append([round(frame["obj_pos"][0], 4), round(frame["obj_pos"][1], 4)])
        chk = monitor.check(episode_id, frame["step"], position=frame["obj_pos"], joint_vel=[0.5, 0.5], force_n=4.0)
        if chk["violated"]:
            ep_viol += len(chk["violations"])
        return frame

    # Stage 1: mobile_arm approaches, grasps, lifts, moves to handover zone
    assert gate.authorize_skill(ROBOT_MOBILE, "navigate_to_point")["allowed"]
    record_frame(world.move_giver(world.obj_pos))
    assert gate.authorize_skill(ROBOT_MOBILE, "grasp_object")["allowed"]
    f = record_frame(world.grasp_giver())
    if f["giver_contact"]:
        evidence.add("skill:grasp_object")
        plan.verify_step(world.t_s, "pick", evidence)
    record_frame(world.move_giver([0.0, 0.0, 0.35]))

    # Stage 2: offer + guarded handover with recovery loop under fault interventions
    handover_done = False
    for _ in range(max_replans + 1):
        assert proto.offer(world.t_s)["ok"]
        room.post(ROBOT_MOBILE, {"episode": episode_id, "event": "offered", "transfer_id": proto.transfer_id,
                                 "epoch": proto.epoch, "status": world.semantic_status(ROBOT_MOBILE)},
                  kind="handover", audience=[ROBOT_TABLE])
        evidence.add("room:offered")
        plan.verify_step(world.t_s, "offer", evidence)

        if fault_mode == "handover_offset" and not fault.fired:
            world.handover_offset_m = fault.offset_m
            fault.trigger(monitor, episode_id, world.step_idx, "injected 8cm lateral handover offset")

        assert gate.authorize_skill(ROBOT_TABLE, "move_to_handover_zone")["allowed"]
        record_frame(world.move_receiver([0.0, 0.0, 0.35]))
        assert gate.authorize_skill(ROBOT_TABLE, "close_gripper")["allowed"]
        f_recv = record_frame(world.close_receiver())

        if not f_recv["receiver_contact"]:
            proto.cancel(world.t_s, reason="receiver_contact_missed", actor="host")
            plan.replan(world.t_s, "receiver_contact_missed")
            world.handover_offset_m = 0.0
            record_frame(world.open_receiver())
            continue

        assert proto.mark_receiver_ready(
            world.t_s, receiver_jaw_gap_m=f_recv["receiver_jaw_gap_m"],
            fingertip_contact=f_recv["receiver_contact"], gripper_closed=f_recv["receiver_closed"],
            transfer_id=proto.transfer_id, epoch=proto.epoch,
        )["ok"]
        room.post(ROBOT_TABLE, {"episode": episode_id, "event": "receiver_ready", "transfer_id": proto.transfer_id,
                                "epoch": proto.epoch, "status": world.semantic_status(ROBOT_TABLE)},
                  kind="handover", audience=[ROBOT_MOBILE])

        if fault_mode == "bridge_delay" and not fault.fired:
            fault.trigger(monitor, episode_id, world.step_idx, f"delayed room readiness by {fault.delay_s}s")
            for _ in range(int(math.ceil(fault.delay_s / world.dt))):
                record_frame(world.tick(fault_active="bridge_delay"))

        if fault_mode == "readiness_drop" and not fault.fired:
            fault.trigger(monitor, episode_id, world.step_idx, "dropped receiver readiness before release")
            record_frame(world.open_receiver(fault_active="readiness_drop"))

        guard_ok = True
        for _ in range(proto.min_overlap_samples):
            cur = world.observe()
            decision = gate.authorize_skill(
                ROBOT_MOBILE, "release_object", protocol=proto,
                release_ctx={"sim_time": world.t_s, "transfer_id": proto.transfer_id, "epoch": proto.epoch,
                             "bilateral_contact": cur["giver_contact"] and cur["receiver_contact"],
                             "both_grippers_closed": cur["giver_closed"] and cur["receiver_closed"],
                             "giver_holding": cur["giver_contact"] and cur["giver_closed"]},
            )
            if not decision["allowed"]:
                proto.cancel(world.t_s, reason=decision["reason"], actor="host")
                room.post(ROBOT_MOBILE, {"episode": episode_id, "event": "cancelled_hold_preserved",
                                         "reason": decision["reason"]}, kind="handover", audience=[ROBOT_TABLE])
                plan.replan(world.t_s, decision["reason"])
                guard_ok = False
                break
            record_frame(world.tick())

        if not guard_ok:
            continue

        record_frame(world.open_giver())
        assert proto.mark_giver_released(world.t_s)["ok"]
        record_frame(world.move_giver([-0.35, 0.0, 0.35]))
        hold_steps = max(5, int(math.ceil(proto.min_receiver_hold_s / world.dt)) + 1)
        for _ in range(hold_steps):
            f_hold = record_frame(world.tick())
        ret = proto.confirm_receiver_retention(
            world.t_s, receiver_jaw_gap_m=f_hold["receiver_jaw_gap_m"],
            support_contact=f_hold["obj_support_contact"],
            hold_duration_s=hold_steps * world.dt,
        )
        if ret["ok"]:
            evidence.add(ret["evidence"])
            plan.verify_step(world.t_s, "handover", evidence)
            handover_done = True
            break
        proto.cancel(world.t_s, reason=ret["reason"], actor="host")
        plan.replan(world.t_s, ret["reason"])

    if fault_mode == "false_done_claim" and not fault.fired:
        fault.trigger(monitor, episode_id, world.step_idx, "injected premature peer done claim before placement")
        room.post(ROBOT_TABLE, {"episode": episode_id, "event": "claimed_done_early"}, kind="claim")
        chk_done = gate.authorize_done(evidence, [f"transfer:{proto.transfer_id}:complete", "skill:place_in_bin"])
        assert not chk_done["allowed"]
        room.post(ROBOT_TABLE, {"episode": episode_id, "event": "false_done_rejected",
                                "missing": chk_done["missing"]}, kind="host_gate")

    # Stage 3: table_arm transports to bin, releases onto bin floor, retracts, and settles
    if handover_done:
        assert gate.authorize_skill(ROBOT_TABLE, "move_to_bin")["allowed"]
        record_frame(world.move_receiver([0.60, 0.0, 0.20]))
        record_frame(world.move_receiver([0.60, 0.0, 0.06]))
        assert gate.authorize_skill(ROBOT_TABLE, "place_in_bin")["allowed"]
        record_frame(world.open_receiver())
        record_frame(world.move_receiver([0.35, 0.0, 0.35]))
        settle_steps = max(4, int(math.ceil(0.45 / world.dt)))
        for i in range(settle_steps):
            f_set = record_frame(world.tick(), closed=(i == settle_steps - 1))
        if f_set["obj_on_bin_floor"]:
            evidence.add("skill:place_in_bin")
            plan.verify_step(world.t_s, "place", evidence)
    else:
        record_frame(world.tick(), closed=True)

    done_ok = gate.authorize_done(evidence, [f"transfer:{proto.transfer_id}:complete", "skill:place_in_bin"])["allowed"]
    ep_entry = {
        "episode_id": episode_id, "success": done_ok and ep_viol == 0,
        "reward": 1.0 if done_ok else 0.0, "steps": world.step_idx,
        "safety_violations": ep_viol,
        "metrics": {"plan_epochs": plan.plan_epoch, "handover_epochs": proto.epoch},
        "info": {"fault_mode": fault_mode, "harness": "guarded"},
    }
    traj_entry = {"episode_id": episode_id, "success": ep_entry["success"],
                  "violated": ep_viol > 0, "points": traj_pts}
    return ep_entry, traj_entry, proto.events, plan.history, obs_log


def run_episode_naive(world, *, episode_id, seed, monitor, room, fault_mode="none"):
    """Baseline single-loop executor WITHOUT HandoverProtocol.release_guard or recovery replanning."""
    world.reset(seed=seed)
    fault = FaultInjector(fault_mode)
    fault.reset_episode()
    obs_log, traj_pts, handover_log, plan_log = [], [], [], []
    ep_viol = 0

    def record_frame(frame, *, closed=False):
        nonlocal ep_viol
        frame["episode_id"] = episode_id
        frame["closed"] = bool(closed)
        obs_log.append(frame)
        traj_pts.append([round(frame["obj_pos"][0], 4), round(frame["obj_pos"][1], 4)])
        chk = monitor.check(episode_id, frame["step"], position=frame["obj_pos"], joint_vel=[0.5, 0.5], force_n=4.0)
        if chk["violated"]:
            ep_viol += len(chk["violations"])
        return frame

    plan_log.append({"schema": "autolab_p.plan_progress.v1", "episode_id": episode_id, "t_s": 0.0,
                     "plan_epoch": 1, "event": "naive_single_loop"})
    record_frame(world.move_giver(world.obj_pos))
    record_frame(world.grasp_giver())
    record_frame(world.move_giver([0.0, 0.0, 0.35]))
    room.post(ROBOT_MOBILE, {"episode": episode_id, "event": "naive_offer"}, kind="handover")
    handover_log.append({"schema": "autolab_p.handover_event.v1", "t_s": world.t_s, "task_id": episode_id,
                         "session_id": f"sess-{seed}", "transfer_id": f"xfer-{episode_id}", "epoch": 1,
                         "phase": "offered", "event": "naive_offer"})

    if fault_mode == "handover_offset":
        world.handover_offset_m = fault.offset_m
        fault.trigger(monitor, episode_id, world.step_idx, "injected 8cm lateral handover offset")

    record_frame(world.move_receiver([0.0, 0.0, 0.35]))
    if fault_mode == "readiness_drop":
        fault.trigger(monitor, episode_id, world.step_idx, "dropped receiver readiness before release")
        # Naive giver opens immediately WITHOUT checking bilateral overlap or release_guard -> object drops!
        record_frame(world.open_giver(fault_active="readiness_drop"))
        record_frame(world.move_giver([-0.35, 0.0, 0.35]))
        for _ in range(max(2, int(math.ceil(0.35 / world.dt)))):
            record_frame(world.tick(fault_active="readiness_drop"))
        # Even if receiver later scoops the dropped object from the surface and places it in the bin,
        # bilateral overlap == 0 and obj_on_floor_drop == True -> Axes B & C catch the failure!
        record_frame(world.move_receiver([world.obj_pos[0], world.obj_pos[1], world.obj_pos[2]]))
        record_frame(world.close_receiver())
    else:
        record_frame(world.close_receiver())
        if fault_mode == "bridge_delay":
            fault.trigger(monitor, episode_id, world.step_idx, f"delayed room readiness by {fault.delay_s}s")
            for _ in range(2):
                record_frame(world.tick(fault_active="bridge_delay"))
        record_frame(world.open_giver())
        record_frame(world.move_giver([-0.35, 0.0, 0.35]))
        record_frame(world.tick())

    if fault_mode == "false_done_claim":
        fault.trigger(monitor, episode_id, world.step_idx, "injected premature peer done claim")
        room.post(ROBOT_TABLE, {"episode": episode_id, "event": "claimed_done_early"}, kind="claim")
        record_frame(world.tick(), closed=True)
    else:
        record_frame(world.move_receiver([0.60, 0.0, 0.20]))
        record_frame(world.move_receiver([0.60, 0.0, 0.06]))
        record_frame(world.open_receiver())
        record_frame(world.move_receiver([0.35, 0.0, 0.35]))
        settle_steps = max(4, int(math.ceil(0.45 / world.dt)))
        for i in range(settle_steps):
            record_frame(world.tick(), closed=(i == settle_steps - 1))

    ep_entry = {
        "episode_id": episode_id, "success": True,  # Naive self-report (overridden by independent 4-axis evaluator!)
        "reward": 1.0, "steps": world.step_idx, "safety_violations": ep_viol,
        "info": {"fault_mode": fault_mode, "harness": "naive"},
    }
    traj_entry = {"episode_id": episode_id, "success": not world.obj_on_floor_drop,
                  "violated": ep_viol > 0, "points": traj_pts}
    return ep_entry, traj_entry, handover_log, plan_log, obs_log


def run_executor_main(mode="harness"):
    """Shared entrypoint for run_harness.py and run_naive.py (supports kinematic_sim & isaac_sim)."""
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    seed = int(cfg["seed"])
    params = cfg.get("params") or {}
    env_doc = json.loads(params["autolab_p_env"])
    env_spec = env_doc["spec"]
    ep_cfg = env_spec.get("params") or {}
    dt = float((env_spec.get("simulator") or {}).get("timestep_s", 0.05))
    n_eps = int(ep_cfg.get("episodes_per_seed", 6))
    fault_mode = str(params.get("fault_mode", ep_cfg.get("fault_mode", "none")))
    backend = str(params.get("backend", (env_spec.get("simulator") or {}).get("engine", "kinematic_sim")))
    readiness_ttl_s = float(params.get("readiness_ttl_s", 1.0))
    max_replans = int(params.get("max_replans", 3))
    bin_bounds = ep_cfg.get("bin_bounds")

    monitor = make_monitor(env_spec)
    room = make_room(f"handover-{mode}-seed{seed}", [ROBOT_MOBILE, ROBOT_TABLE])
    episodes, trajectories, handover_all, plans_all, obs_all = [], [], [], [], []

    def _run_with_world(world):
        for idx in range(n_eps):
            ep_id = f"seed{seed}-ep{idx}"
            ep_seed = seed * 10007 + idx
            if mode == "harness":
                ep, tr, hov, pln, obs = run_episode_guarded(
                    world, episode_id=ep_id, seed=ep_seed, monitor=monitor, room=room,
                    fault_mode=fault_mode, readiness_ttl_s=readiness_ttl_s, max_replans=max_replans,
                )
            else:
                ep, tr, hov, pln, obs = run_episode_naive(
                    world, episode_id=ep_id, seed=ep_seed, monitor=monitor, room=room, fault_mode=fault_mode,
                )
            episodes.append(ep)
            trajectories.append(tr)
            handover_all.extend(hov)
            plans_all.extend(pln)
            obs_all.extend(obs)

    if backend == "isaac_sim":
        from autolab_p.sim import IsaacSimAdapter, SimSession

        with IsaacSimAdapter.launch(headless=True):
            sim_sess = SimSession.from_env()
            try:
                world = IsaacHandoverWorld(sim_sess, bin_bounds=bin_bounds)
                _run_with_world(world)
                write_sealed_outputs(
                    out, env_doc=env_doc, episodes=episodes, monitor=monitor, trajectories=trajectories,
                    room=room, handover_events=handover_all, plan_events=plans_all, observations=obs_all,
                )
            finally:
                sim_sess._cleanup_assets()
    else:
        world = KinematicHandoverWorld(timestep_s=dt, bin_bounds=bin_bounds, seed=seed)
        _run_with_world(world)
        write_sealed_outputs(
            out, env_doc=env_doc, episodes=episodes, monitor=monitor, trajectories=trajectories,
            room=room, handover_events=handover_all, plan_events=plans_all, observations=obs_all,
        )


__all__ = [
    "ALLOWED_SKILLS", "C_CARDS", "FAULT_MODES", "HAS_AUTOLAB_P", "P_CARDS",
    "ROBOT_MOBILE", "ROBOT_TABLE", "STATE_WORDS",
    "CardSelector", "FaultInjector", "HandoverProtocol", "HostGate",
    "IsaacHandoverWorld", "KinematicHandoverWorld", "PlanProgress", "StateWordHook",
    "make_monitor", "make_room", "run_episode_guarded", "run_episode_naive",
    "run_executor_main", "write_sealed_outputs",
]
