"""End-to-end verification of all four Non-Physical AI tutorials under tutorials/non_physical/."""

import json, sys, unittest
from unittest import mock

from autolab import pipeline, runner
from support import ROOT, LabCase, local_node, pool_doc, write_yaml
from test_plugin_math_grpo import CACHE, GPU0, GPU1, SPECS as GRPO_SPECS, answer as grpo_answer, example_pool, lock_sha

TUTORIALS = ROOT / "tutorials/non_physical"


class TutorialTests(LabCase):
    def test_01_linear_ab_and_followup_supported(self):
        t1, lab = TUTORIALS / "01-linear-ab", self.lab()
        pipeline.register(lab, [t1 / p for p in ("runtime/runtime.yaml", "executor/executor.yaml", "executor-2/executor.yaml", "benchmark/benchmark.yaml")])
        for exp, min_d in (("exp-ab.yaml", 0.5), ("exp-followup.yaml", 0.3)):
            con = self.run_exp(lab, t1 / exp)
            self.assertEqual((con["verdict"], con["final"], bool(con["problems"])), ("supported", True, False))
            self.assertGreaterEqual(con["delta"]["mean"], min_d)

    def test_02_sgd_ablation_before_after_reuse_and_second_executor(self):
        t2, lab = TUTORIALS / "02-sgd-ablation", self.lab()
        pipeline.register(lab, [t2 / p for p in ("runtime/runtime.yaml", "executor/executor.yaml", "executor-2/executor.yaml", "benchmark/benchmark.yaml")])
        con_ba = self.run_exp(lab, t2 / "exp-before-after.yaml")
        self.assertEqual((con_ba["verdict"], len(con_ba["arms"]["after"]["values"])), ("supported", 5))
        self.assertAlmostEqual(con_ba["arms"]["before"]["mean"], 0.5, places=2)
        self.assertGreaterEqual(con_ba["delta"]["mean"], 0.25)
        con_ab = self.run_exp(lab, t2 / "exp-ablation.yaml")
        self.assertTrue(con_ab["verdict"] == "supported" and con_ab["delta"]["mean"] >= 0.05)
        for mods, opts, want_reused in (
            ({"runtime": "sgd-cpu@1", "executor": "logreg-sgd@1", "benchmark": "logreg-bench@1"},
             {"name": "sgd-reuse-check", "design": "before_after", "params": {"steps": 25, "lr": 0.25, "l2": 0.001, "momentum": 0.85},
              "seeds": [1, 2], "tier": "smoke", "supported_if": ">= 0.20", "not_supported_if": "<= 0.0"}, 2),
            ({"runtime": "sgd-cpu@1", "executor": "logreg-sgd@2", "benchmark": "logreg-bench@1"},
             {"name": "sgd-std-check", "design": "before_after", "params": {"steps": 20, "lr": 0.25, "l2": 0.001, "momentum": 0.0, "standardize": True},
              "seeds": [1, 2, 3], "tier": "smoke", "supported_if": ">= 0.30", "not_supported_if": "<= 0.0"}, None),
        ):
            pl = pipeline.plan(lab, modules=mods, options=opts)
            con = pipeline.run_experiment(lab, None, pl["plan_digest"], "owner", modules=mods, options=opts)
            self.assertEqual(con["verdict"], "supported", con)
            if want_reused is not None:
                self.assertEqual(len(pipeline.trace(lab, con["exp_id"])["reused"]), want_reused)

    def test_03_prompt_policy_eval_multi_evaluator_and_parallel_launch(self):
        t3 = TUTORIALS / "03-prompt-policy-eval"
        p = write_yaml(self.tmp / "pool-two-t3.yaml", pool_doc("tutorial-parallel", [
            local_node(self.tmp / "t3-node-a", "node-a", sys.executable),
            local_node(self.tmp / "t3-node-b", "node-b", sys.executable)]))
        lab = pipeline.Lab(self.tmp / "home-t3", p)
        pipeline.register(lab, [t3 / x for x in ("runtime/runtime.yaml", "policy-1/executor.yaml", "policy-2/executor.yaml", "benchmark/benchmark.yaml")])
        con = self.run_exp(lab, t3 / "exp-policy-ab.yaml")
        self.assertTrue(con["verdict"] == "supported" and con["delta"]["mean"] >= 0.30)
        evals = [r for r in lab.ledger.runs_of(con["exp_id"]) if r["stage"] == "eval"]
        self.assertEqual({r["evaluator"] for r in evals}, {"strict", "lenient"})
        bs = [r["metrics"]["primary"]["value"] for r in evals if r["slot"].startswith("baseline/") and r["evaluator"] == "strict"]
        bl = [r["metrics"]["primary"]["value"] for r in evals if r["slot"].startswith("baseline/") and r["evaluator"] == "lenient"]
        self.assertTrue(bs and bl and sum(bl) / len(bl) > sum(bs) / len(bs) + 0.4)
        sa = pipeline.start_background(lab, t3 / "exp-parallel-a.yaml", pipeline.plan(lab, t3 / "exp-parallel-a.yaml")["plan_digest"], "owner", actor="test", target={"node": "node-a"})
        sb = pipeline.start_background(lab, t3 / "exp-parallel-b.yaml", pipeline.plan(lab, t3 / "exp-parallel-b.yaml")["plan_digest"], "owner", actor="test", target={"node": "node-b"})
        lab.threads[sa["exp_id"]].join(60)
        lab.threads[sb["exp_id"]].join(60)
        self.assertEqual((lab.ledger.conclusion(sa["exp_id"])["verdict"], lab.ledger.conclusion(sb["exp_id"])["verdict"]), ("supported", "supported"))

    def test_04_math_grpo_specs_register_and_fail_closed_without_gpu(self):
        t4 = TUTORIALS / "04-math-grpo"
        lab = pipeline.Lab(self.tmp / "home-t4", example_pool(["nvidia"], [GPU1]))
        self.assertEqual(len(pipeline.register(lab, [t4 / s for s in GRPO_SPECS])), 4)
        with mock.patch.object(runner, "probe", lambda node, images=(): grpo_answer([GPU0])):
            prev = pipeline.plan(lab, t4 / "exp-t12.yaml")["placement"]
        self.assertEqual(prev["exec:grpo@1"]["refused"], "no_placement")
        self.assertIn("cache_missing: qwen2.5-0.5b-instruct", json.dumps(prev))
        venvs = [{"lock_sha256": lock_sha("gpu-x86_64.lock"), "python_version": "3.12"}]
        with mock.patch.object(runner, "probe", lambda node, images=(): grpo_answer([GPU0, GPU1], [CACHE], venvs)):
            self.assertEqual(pipeline.plan(lab, t4 / "exp-t12.yaml")["placement"]["exec:grpo@1"]["binding"]["gpu_uuid"], GPU1)


if __name__ == "__main__":
    unittest.main()
