"""End-to-end and unit verification of Tutorial 06: Heterogeneous Robot Handover Harness (CPU + Isaac Sim)."""

import json, sys, unittest
from unittest import mock
import yaml

from autolab import pipeline as core_pipeline, ui as core_ui
from autolab_p import env as env_module, pipeline, sim
from fakes import fake_isaac_env
from support import ROOT, PhysCase, load_mod, sha

T6 = ROOT / "tutorials/physical/06-heterogeneous-handover-harness"
HARNESS = load_mod("t6_harness", T6 / "executor/harness.py")
SCORE = load_mod("t6_score", T6 / "benchmark/score.py")


class Tutorial06HandoverHarnessTests(PhysCase):
    def test_cpu_ab_experiment_readiness_drop_supported_and_sealed_artifacts(self):
        pipeline.register_env(self.lab, [T6 / "environment/env-kinematic.yaml"])
        pipeline.register(self.lab, [T6 / "runtime/runtime-cpu.yaml", T6 / "executor/executor-naive.yaml",
                                     T6 / "executor/executor-harness.yaml", T6 / "benchmark/benchmark.yaml"])
        planned = pipeline.plan_physical(self.lab, T6 / "exp-handover-ab.yaml")
        self.assertIn("hetero-handover-sim@1", planned["environments"])
        self.assertFalse(planned["clearance_required"])
        done = pipeline.run_physical(self.lab, T6 / "exp-handover-ab.yaml", planned["plan_digest"], "owner")
        self.assertEqual((done["verdict"], done["final"], bool(done["problems"]), done["arms"]["harness"]["mean"],
                          done["arms"]["naive"]["mean"], done["delta"]["mean"]), ("supported", True, False, 1.0, 0.0, 1.0))
        traced = pipeline.trace(self.lab, done["exp_id"])
        evals = {r["slot"]: r for r in traced["runs"] if r["stage"] == "eval"}
        execs = {r["slot"]: r for r in traced["runs"] if r["stage"] == "exec"}
        self.assertEqual(len(evals), 6)
        self.assertTrue(all(r["intervention"] == "observed" for r in evals.values()), evals)
        expected = {"episodes.jsonl", "safety.json", "trajectory.json", "room.jsonl", "handover.jsonl", "plans.jsonl", "observations.jsonl"}
        for slot in ("naive/1", "harness/1"):
            self.assertEqual({f["path"] for f in pipeline.artifact_read(self.lab, execs[slot]["run_id"])["files"]}, expected)
        n_rep = json.loads(pipeline.artifact_read(self.lab, evals["naive/1"]["run_id"], path="abcd_report.json")["text"])
        h_rep = json.loads(pipeline.artifact_read(self.lab, evals["harness/1"]["run_id"], path="abcd_report.json")["text"])
        self.assertEqual((n_rep["summary"]["goal_rate"], n_rep["summary"]["collab_rate"], n_rep["summary"]["joint_abc_rate"]), (1.0, 0.0, 0.0))
        self.assertTrue(all(e["overlap_samples"] == 0 and e["B_collaboration"] == "failure" for e in n_rep["episodes"]))
        self.assertEqual([h_rep["summary"][k] for k in ("joint_abc_rate", "collab_rate", "validity_rate", "evidence_rate", "overlap_rate")], [1.0] * 5)
        svg = pipeline.artifact_read(self.lab, evals["harness/1"]["run_id"], path="trajectory.svg")["text"]
        self.assertIn("<polyline", svg)
        self.assertNotIn("<script", svg)
        insp = pipeline.inspect_physical(self.lab, done["exp_id"])
        self.assertEqual(insp["verdict"], "supported")
        self.assertIn("observed", insp["interventions"])
        self.assertTrue(all((r["room_messages"] or 0) > 0 for r in insp["runs"] if r["stage"] == "exec"))
        _, _, exp_html, _, _ = core_ui.view_exp(core_pipeline.Lab(self.lab.home, read_only=True), done["exp_id"])
        self.assertIn("intervention: observed", exp_html)

    def test_all_five_fault_modes_guarded_recovers_while_naive_fails(self):
        contract = json.loads((T6 / "benchmark/data/spec.json").read_text(encoding="utf-8"))
        env_spec = yaml.safe_load((T6 / "environment/env-kinematic.yaml").read_text(encoding="utf-8"))
        for mode in HARNESS.FAULT_MODES:
            world, mon = HARNESS.KinematicHandoverWorld(timestep_s=0.05, seed=1), HARNESS.make_monitor(env_spec)
            room = HARNESS.make_room(f"test-{mode}", [HARNESS.ROBOT_MOBILE, HARNESS.ROBOT_TABLE])
            _, _, _, _, obs = HARNESS.run_episode_guarded(world, episode_id=f"ep-{mode}", seed=101, monitor=mon, room=room, fault_mode=mode)
            res = SCORE.evaluate_episode_abcd(f"ep-{mode}", obs, violated_eps=set(), contract=contract)
            self.assertTrue(res["joint_abcd"], (mode, res))
            self.assertEqual(mon.intervention, "not_triggered" if mode == "none" else "observed")
        for mode, bad_axis in (("readiness_drop", "B_collaboration"), ("handover_offset", "B_collaboration"), ("false_done_claim", "A_goal")):
            world, mon = HARNESS.KinematicHandoverWorld(timestep_s=0.05, seed=1), HARNESS.make_monitor(env_spec)
            room = HARNESS.make_room(f"naive-{mode}", [HARNESS.ROBOT_MOBILE, HARNESS.ROBOT_TABLE])
            _, _, _, _, obs = HARNESS.run_episode_naive(world, episode_id=f"ep-n-{mode}", seed=101, monitor=mon, room=room, fault_mode=mode)
            res = SCORE.evaluate_episode_abcd(f"ep-n-{mode}", obs, violated_eps=set(), contract=contract)
            self.assertFalse(res["joint_abcd"], (mode, res))
            self.assertEqual(res[bad_axis], "failure", (mode, res))

    def test_handover_protocol_state_words_cards_and_host_gate_invariants(self):
        proto = HARNESS.HandoverProtocol(task_id="t1", session_id="s1", transfer_id="x1", readiness_ttl_s=0.5)
        self.assertTrue(proto.offer(0.0)["ok"])
        self.assertTrue(proto.mark_receiver_ready(0.1, receiver_jaw_gap_m=0.048, transfer_id="x1", epoch=1)["ok"])
        self.assertEqual(proto.release_guard(0.9, transfer_id="x1", epoch=1, bilateral_contact=True, both_grippers_closed=True)["reason"], "stale_readiness")
        self.assertEqual(proto.release_guard(0.2, transfer_id="x1", epoch=99, bilateral_contact=True, both_grippers_closed=True)["reason"], "epoch_mismatch")
        c = proto.cancel(0.95, reason="stale_readiness")
        self.assertFalse(c["open_giver_gripper"] or c["open_receiver_gripper"])
        self.assertEqual(proto.offer(1.0)["epoch"], 2)
        self.assertTrue(proto.mark_receiver_ready(1.05, receiver_jaw_gap_m=0.048, transfer_id="x1", epoch=2)["ok"])
        for t in (1.10, 1.15, 1.20):
            self.assertTrue(proto.release_guard(t, transfer_id="x1", epoch=2, bilateral_contact=True, both_grippers_closed=True)["allowed"])
        self.assertTrue(proto.mark_giver_released(1.25)["ok"])
        for kw, reason in (({"t": 1.50, "receiver_jaw_gap_m": 0.040, "support_contact": False, "hold_duration_s": 0.25}, "jaw_narrowing_slip"),
                           ({"t": 1.50, "receiver_jaw_gap_m": 0.047, "support_contact": True, "hold_duration_s": 0.25}, "external_support_contact"),
                           ({"t": 1.30, "receiver_jaw_gap_m": 0.047, "support_contact": False, "hold_duration_s": 0.05}, "hold_duration_too_short")):
            res = proto.confirm_receiver_retention(kw.pop("t"), **kw)
            self.assertEqual((res["ok"], res["reason"]), (False, reason))
        ok = proto.confirm_receiver_retention(1.50, receiver_jaw_gap_m=0.046, support_contact=False, hold_duration_s=0.25)
        self.assertEqual((ok["ok"], ok["phase"]), (True, "complete"))
        self.assertEqual(len(HARNESS.STATE_WORDS), 10)
        self.assertEqual(HARNESS.StateWordHook.classify({"blocked": True}), "<blocked>")
        self.assertEqual(HARNESS.StateWordHook.classify({"role": "giver", "handover_phase": "offered"}), "<handover_offering>")
        self.assertEqual(HARNESS.StateWordHook.classify({"role": "receiver", "handover_phase": "receiver_ready"}), "<handover_receiving>")
        cards = HARNESS.CardSelector.select("<blocked>", is_replan=True, secondary_word="<recovering>")
        self.assertFalse(cards["grants_motor_permission"])
        self.assertLessEqual(len(cards["context_cards"]), 2)
        self.assertEqual([x["id"] for x in cards["plan_cards"]], ["P06", "P07"])
        gate = HARNESS.HostGate()
        self.assertTrue(gate.authorize_skill(HARNESS.ROBOT_MOBILE, "navigate_to_point")["allowed"])
        self.assertEqual(gate.authorize_skill(HARNESS.ROBOT_TABLE, "navigate_to_point")["reason"], "capability_forbidden")
        self.assertEqual(gate.authorize_done({"transfer:x1:complete"}, ["transfer:x1:complete", "skill:place_in_bin"])["reason"], "unverified_done_claim")
        plan = HARNESS.PlanProgress("ep0", [{"step_id": "s1", "owner": HARNESS.ROBOT_MOBILE, "verify_key": "skill:grasp"}], max_replans=1)
        self.assertTrue(plan.replan(0.5, "fault1")["allowed"] and not plan.replan(0.6, "fault2")["allowed"])

    def test_isaac_handover_world_mock_and_exp_isaac_fail_closed_placement(self):
        for f in ("protocol.py", "dual_loop.py", "worlds.py", "harness.py"):
            self.assertTrue((T6 / "executor" / f).is_file(), f)
        self.assertFalse((T6 / "executor/handover_cell.usda").exists())
        pipeline.register_env(self.lab, [T6 / "environment/env-isaac.yaml"])
        pipeline.register(self.lab, [T6 / "runtime/runtime-isaac.yaml", T6 / "executor/executor-isaac.yaml",
                                     T6 / "executor/executor-naive-isaac.yaml", T6 / "benchmark/benchmark.yaml"])
        rec = pipeline.resolve_env(self.lab, "hetero-handover-isaac@1")
        self.assertEqual(([f["name"] for f in rec["files"]], rec["files"][0]["sha256"]), (["scene"], sha(T6 / "environment/handover_cell.usda")))
        pl = pipeline.plan_physical(self.lab, T6 / "exp-handover-isaac.yaml")
        self.assertEqual((pl["environments"]["hetero-handover-isaac@1"]["simulator"], pl["clearance_required"],
                          pl["placement"]["exec:handover-harness-isaac@1"]["refused"]), ("isaac_sim", False, "no_placement"))
        p_ab = pipeline.plan_physical(self.lab, T6 / "exp-handover-isaac-ab.yaml")
        self.assertEqual((len(p_ab["slots"]), p_ab["placement"]["exec:handover-harness-isaac@1"]["refused"],
                          p_ab["placement"]["exec:handover-naive-isaac@1"]["refused"]), (4, "no_placement", "no_placement"))
        closed, jdir = [], self.tmp / "isaac-job"
        jdir.mkdir()
        cfg_p = jdir / "autolab-config.json"
        cfg_p.write_text(json.dumps({"seed": 3, "params": {env_module.ENV_PARAM_KEY: env_module.encode_env_param(rec, self.lab.home)}, "caches": {}}), encoding="utf-8")
        contract = json.loads((T6 / "benchmark/data/spec.json").read_text(encoding="utf-8"))
        with mock.patch.dict(sys.modules, fake_isaac_env(closed)):
            with sim.IsaacSimAdapter.launch(headless=True), sim.SimSession.from_env(config_path=cfg_p, out_dir=self.tmp / "isaac-out") as sess:
                world = HARNESS.IsaacHandoverWorld(sess)
                self.assertTrue(world.scene_usd_verified)
                self.assertAlmostEqual(world.isaac_world.physics_dt, 0.016667)
                mon, room = HARNESS.make_monitor(rec["spec"]), HARNESS.make_room("isaac-test", [HARNESS.ROBOT_MOBILE, HARNESS.ROBOT_TABLE])
                _, _, _, _, obs = HARNESS.run_episode_guarded(world, episode_id="isaac-ep0", seed=3, monitor=mon, room=room, fault_mode="readiness_drop")
        self.assertEqual((len(closed), world.isaac_world.resets, mon.intervention), (1, 1, "observed"))
        self.assertGreater(world.isaac_steps, 20)
        self.assertTrue(SCORE.evaluate_episode_abcd("isaac-ep0", obs, violated_eps=set(), contract=contract)["joint_abcd"])
        self.assertTrue(obs[-1]["scene_usd_verified"])
        t5_docker = ROOT / "tutorials/physical/05-isaac-sim-control/docker"
        self.assertTrue((t5_docker / "Dockerfile.isaac-sim").is_file() and (t5_docker / "python3-shim.sh").is_file())

    def test_isaac_handover_world_twin_jaw_pads_and_module_exports(self):
        self.assertEqual((HARNESS.HandoverProtocol.__module__, HARNESS.HostGate.__module__, HARNESS.IsaacHandoverWorld.__module__), ("protocol", "dual_loop", "worlds"))
        self.assertIs(HARNESS.HandoverProtocol, sys.modules["protocol"].HandoverProtocol)
        self.assertIs(HARNESS.HostGate, sys.modules["dual_loop"].HostGate)
        self.assertIs(HARNESS.IsaacHandoverWorld, sys.modules["worlds"].IsaacHandoverWorld)
        added = {}
        class _Scene:
            def add(self, p):
                added[p.prim_path] = p
                return p
        class _PhysxWorld:
            def __init__(self): self.scene, self.steps = _Scene(), 0
            def reset(self, soft=False): pass
            def step(self, render=False):
                self.steps += 1
                added["/World/TargetObject"].pos[2] = max(0.025, added["/World/TargetObject"].pos[2] - 0.05)
        pipeline.register_env(self.lab, [T6 / "environment/env-isaac.yaml"])
        rec = pipeline.resolve_env(self.lab, "hetero-handover-isaac@1")
        jdir = self.tmp / "jaw-job"
        jdir.mkdir()
        cfg_p = jdir / "autolab-config.json"
        cfg_p.write_text(json.dumps({"seed": 1, "params": {env_module.ENV_PARAM_KEY: env_module.encode_env_param(rec, self.lab.home)}, "caches": {}}), encoding="utf-8")
        with mock.patch.dict(sys.modules, fake_isaac_env()):
            with sim.SimSession.from_env(config_path=cfg_p, out_dir=self.tmp / "jaw-out") as sess:
                world = HARNESS.IsaacHandoverWorld(sess, world=_PhysxWorld())
                self.assertTrue(world.physx_active and world.jaw_pads_active and world.scene_usd_verified)
                for p in ("/World/GroundPlane", "/World/GoalBinFloor", "/World/TargetObject",
                          "/World/MobileArmJawL", "/World/MobileArmJawR", "/World/TableArmJawL", "/World/TableArmJawR"):
                    self.assertIn(p, added)
                world.reset(seed=1)
                frame = world.observe()
                self.assertTrue(frame["jaw_pads_active"] and frame["scene_usd_verified"])


if __name__ == "__main__":
    unittest.main()
