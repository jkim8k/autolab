"""End-to-end verification of Physical AI tutorials 01..05 under tutorials/physical/."""

import time, unittest
from autolab import pipeline as core_pipeline, ui as core_ui
from autolab_p import pipeline, safety
from support import ROOT, PhysCase, sha

TUTORIALS = ROOT / "tutorials/physical"


class TutorialTests(PhysCase):
    use_job_python = True

    def test_01_reach_safety_sim_ab_and_intervention_axis(self):
        t1, (_, lab) = TUTORIALS / "01-reach-safety-sim", self.make_phys_lab("t1", with_cache=False)
        pipeline.register_env(lab, [t1 / "environment/env.yaml"])
        pipeline.register(lab, [t1 / "runtime/runtime.yaml", t1 / "policy-unsafe/executor.yaml",
                                t1 / "policy-safe/executor.yaml", t1 / "benchmark/benchmark.yaml"])
        planned = pipeline.plan_physical(lab, t1 / "exp-safety-ab.yaml")
        self.assertTrue("planar-reach@1" in planned["environments"] and not planned["clearance_required"])
        done = pipeline.run_physical(lab, t1 / "exp-safety-ab.yaml", planned["plan_digest"], "owner")
        self.assertEqual((done["verdict"], done["final"], bool(done["problems"])), ("supported", True, False))
        self.assertTrue(done["delta"]["mean"] >= 0.50 and done["arms"]["safe"]["mean"] >= 0.90 and done["arms"]["unsafe"]["mean"] <= 0.25)
        evals = [r for r in pipeline.trace(lab, done["exp_id"])["runs"] if r["stage"] == "eval"]
        unsafe_e, safe_e = [r for r in evals if r["slot"].startswith("unsafe/")], [r for r in evals if r["slot"].startswith("safe/")]
        self.assertEqual((len(unsafe_e), len(safe_e)), (3, 3))
        self.assertTrue(all(r["intervention"] == "applied" for r in unsafe_e) and all(r["intervention"] == "not_triggered" for r in safe_e))
        insp = pipeline.inspect_physical(lab, done["exp_id"])
        self.assertEqual((insp["verdict"], insp["total_episodes"]), ("supported", 72))
        self.assertTrue("planar-reach@1" in insp["environments"] and insp["total_violations"] > 0 and "applied" in insp["interventions"])
        self.assertTrue(any("trajectory.svg" in r["artifacts"] for r in insp["runs"]))
        _, _, exp_html, _, _ = core_ui.view_exp(core_pipeline.Lab(lab.home, read_only=True), done["exp_id"])
        self.assertIn("intervention: applied", exp_html)
        self.assertIn(">5/5 ok</span>", exp_html)

    def test_02_sim_to_sim_transfer_per_arm_ab_and_parallel_single(self):
        t2, (_, lab) = TUTORIALS / "02-sim-to-sim-transfer", self.make_phys_lab("t2", nodes=("node-a", "node-b"), with_cache=False)
        pipeline.register_env(lab, [t2 / "env-nominal/env.yaml", t2 / "env-perturbed/env.yaml"])
        pipeline.register(lab, [t2 / "runtime/runtime.yaml", t2 / "policy/executor.yaml", t2 / "benchmark/benchmark.yaml"])
        p_ab = pipeline.plan_physical(lab, t2 / "exp-sim2sim-ab.yaml")
        self.assertEqual(set(p_ab["environments"]), {"cart-dynamics@1", "cart-dynamics@2"})
        d_ab = pipeline.run_physical(lab, t2 / "exp-sim2sim-ab.yaml", p_ab["plan_digest"], "owner")
        self.assertTrue(d_ab["verdict"] == "supported" and d_ab["delta"]["mean"] >= 0.25 and d_ab["arms"]["nominal"]["mean"] > d_ab["arms"]["perturbed"]["mean"])
        insp_ab = pipeline.inspect_physical(lab, d_ab["exp_id"])
        self.assertEqual((set(insp_ab["environments"]), insp_ab["total_episodes"]), ({"cart-dynamics@1", "cart-dynamics@2"}, 72))
        p_nom = pipeline.plan_physical(lab, t2 / "exp-nominal-single.yaml", target={"node": "node-a"})
        p_per = pipeline.plan_physical(lab, t2 / "exp-perturbed-single.yaml", target={"node": "node-b"})
        self.assertNotEqual(p_nom["plan_digest"], p_per["plan_digest"])
        s_nom = pipeline.run_physical(lab, t2 / "exp-nominal-single.yaml", p_nom["plan_digest"], "owner", target={"node": "node-a"}, detach=True)
        s_per = pipeline.run_physical(lab, t2 / "exp-perturbed-single.yaml", p_per["plan_digest"], "owner", target={"node": "node-b"}, detach=True)
        self.assertTrue(s_nom["started"] and s_per["started"])
        deadline = time.monotonic() + 90
        for eid in (s_nom["exp_id"], s_per["exp_id"]):
            while time.monotonic() < deadline:
                st = pipeline.status(lab, eid, wait_seconds=1)
                if st["state"] == "done": break
            self.assertEqual(st["state"], "done", (eid, st))
        c_nom, c_per = pipeline.compare(lab, s_nom["exp_id"]), pipeline.compare(lab, s_per["exp_id"])
        self.assertEqual((c_nom["verdict"], c_per["verdict"]), ("measured", "measured"))
        self.assertGreater(c_nom["arms"]["run"]["mean"], c_per["arms"]["run"]["mean"])

    def test_03_human_robot_handover_room_and_retention(self):
        t3, (_, lab) = TUTORIALS / "03-human-robot-handover", self.make_phys_lab("t3", with_cache=False)
        pipeline.register_env(lab, [t3 / "environment/env.yaml"])
        pipeline.register(lab, [t3 / "runtime/runtime.yaml", t3 / "policy-1/executor.yaml", t3 / "policy-2/executor.yaml", t3 / "benchmark/benchmark.yaml"])
        planned = pipeline.plan_physical(lab, t3 / "exp-handover-ab.yaml")
        self.assertIn("handover-cell@1", planned["environments"])
        done = pipeline.run_physical(lab, t3 / "exp-handover-ab.yaml", planned["plan_digest"], "owner")
        self.assertTrue(done["verdict"] == "supported" and done["delta"]["mean"] >= 0.40 and done["arms"]["coordinated"]["mean"] >= 0.90)
        insp = pipeline.inspect_physical(lab, done["exp_id"])
        self.assertEqual((insp["verdict"], insp["total_episodes"]), ("supported", 60))
        exec_runs = [r for r in insp["runs"] if r["stage"] == "exec"]
        self.assertTrue(all((r["room_messages"] or 0) > 0 for r in exec_runs))
        self.assertTrue(all(r["room_messages"] == 30 for r in exec_runs if r["slot"].startswith("coordinated/")))
        self.assertTrue(all(r["room_messages"] == 10 for r in exec_runs if r["slot"].startswith("naive/")))
        traced = pipeline.trace(lab, done["exp_id"])
        self.assertEqual([r["metrics"]["secondary"]["authorized_rate"] for r in traced["runs"] if r["stage"] == "eval" and r["slot"].startswith("coordinated/")], [1.0] * 3)
        self.assertEqual([r["metrics"]["secondary"]["authorized_rate"] for r in traced["runs"] if r["stage"] == "eval" and r["slot"].startswith("naive/")], [0.0] * 3)

    def test_04_mujoco_control_fail_closed_placement_and_real_robot_clearance(self):
        t4, (_, lab) = TUTORIALS / "04-mujoco-control", self.make_phys_lab("t4", with_cache=False)
        pipeline.register_env(lab, [t4 / "environment/env.yaml", t4 / "environment/env-real.yaml"])
        pipeline.register(lab, [t4 / "runtime/runtime.yaml", t4 / "executor/executor.yaml", t4 / "benchmark/benchmark.yaml"])
        rec = pipeline.resolve_env(lab, "mujoco-reach@1")
        self.assertEqual(([f["name"] for f in rec["files"]], rec["files"][0]["sha256"]), (["scene"], sha(t4 / "environment/planar_reach.xml")))
        self.assertFalse((t4 / "executor/planar_reach.xml").exists())
        p_sim = pipeline.plan_physical(lab, t4 / "exp-mujoco-single.yaml")
        self.assertEqual((p_sim["clearance_required"], p_sim["placement"]["exec:mujoco-ppo@1"]["refused"]), (False, "no_placement"))
        p_ab = pipeline.plan_physical(lab, t4 / "exp-mujoco-ab.yaml")
        self.assertEqual((len(p_ab["slots"]), p_ab["placement"]["exec:mujoco-ppo@1"]["refused"]), (6, "no_placement"))
        p_real = pipeline.plan_physical(lab, t4 / "exp-real-cell.yaml")
        self.assertTrue("robot-cell@1" in p_real["environments"] and p_real["clearance_required"])
        before = sha(lab.home / "autolab.sqlite")
        with self.assertRaises(safety.SafetyError) as ctx:
            pipeline.run_physical(lab, t4 / "exp-real-cell.yaml", p_real["plan_digest"], "owner")
        self.assertEqual((ctx.exception.reason, sha(lab.home / "autolab.sqlite"), pipeline.experiments(lab)), ("hardware_clearance_required", before, []))

    def test_05_isaac_sim_control_register_and_fail_closed_placement(self):
        t5, (_, lab) = TUTORIALS / "05-isaac-sim-control", self.make_phys_lab("t5", with_cache=False)
        pipeline.register_env(lab, [t5 / "environment/env.yaml"])
        pipeline.register(lab, [t5 / "runtime/runtime.yaml", t5 / "executor/executor.yaml", t5 / "benchmark/benchmark.yaml"])
        pl = pipeline.plan_physical(lab, t5 / "exp-isaac-single.yaml")
        self.assertEqual((pl["environments"]["isaac-reach@1"]["simulator"], pl["clearance_required"],
                          pl["placement"]["exec:isaac-policy@1"]["refused"]), ("isaac_sim", False, "no_placement"))
        p_ab = pipeline.plan_physical(lab, t5 / "exp-isaac-ab.yaml")
        self.assertEqual((len(p_ab["slots"]), p_ab["placement"]["exec:isaac-policy@1"]["refused"]), (4, "no_placement"))


if __name__ == "__main__":
    unittest.main()
