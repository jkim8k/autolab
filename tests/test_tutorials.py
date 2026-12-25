"""End-to-end verification of all four tutorials under tutorials/:
  01-linear-ab          : CPU E2E A/B + follow-up (@1 -> @2) supported
  02-sgd-ablation       : CPU E2E 5-seed before_after + ablation + exec reuse + @2 supported
  03-prompt-policy-eval : CPU E2E multi-evaluator (strict + lenient) + concurrent parallel launch supported
  04-math-grpo          : Spec registration + fail-closed placement without GPU/model/network
"""

import json
import sys
import unittest
from unittest import mock

from support import ROOT, LabCase, write_yaml

from autolab import pipeline, runner, spec
from test_plugin_math_grpo import CACHE, GPU0, GPU1, SPECS as GRPO_SPECS, answer as grpo_answer, example_pool, lock_sha

TUTORIALS = ROOT / "tutorials"


class TutorialTests(LabCase):
    def test_01_linear_ab_and_followup_supported(self):
        t1 = TUTORIALS / "01-linear-ab"
        lab = self.lab()
        pipeline.register(lab, [
            t1 / "runtime/runtime.yaml",
            t1 / "executor/executor.yaml",
            t1 / "executor-2/executor.yaml",
            t1 / "benchmark/benchmark.yaml",
        ])
        con1 = self.run_exp(lab, t1 / "exp-ab.yaml")
        self.assertEqual(con1["verdict"], "supported", con1)
        self.assertTrue(con1["final"] and not con1["problems"])
        self.assertGreaterEqual(con1["delta"]["mean"], 0.5)

        con2 = self.run_exp(lab, t1 / "exp-followup.yaml")
        self.assertEqual(con2["verdict"], "supported", con2)
        self.assertTrue(con2["final"] and not con2["problems"])
        self.assertGreaterEqual(con2["delta"]["mean"], 0.3)

    def test_02_sgd_ablation_before_after_reuse_and_second_executor(self):
        t2 = TUTORIALS / "02-sgd-ablation"
        lab = self.lab()
        pipeline.register(lab, [
            t2 / "runtime/runtime.yaml",
            t2 / "executor/executor.yaml",
            t2 / "executor-2/executor.yaml",
            t2 / "benchmark/benchmark.yaml",
        ])

        con_ba = self.run_exp(lab, t2 / "exp-before-after.yaml")
        self.assertEqual(con_ba["verdict"], "supported", con_ba)
        self.assertEqual(len(con_ba["arms"]["after"]["values"]), 5)
        self.assertAlmostEqual(con_ba["arms"]["before"]["mean"], 0.5, places=2)
        self.assertGreaterEqual(con_ba["delta"]["mean"], 0.25)

        con_ab = self.run_exp(lab, t2 / "exp-ablation.yaml")
        self.assertEqual(con_ab["verdict"], "supported", con_ab)
        self.assertGreaterEqual(con_ab["delta"]["mean"], 0.05)

        # Follow-up reusing exact momentum exec params triggers exec_reused
        plan_reuse = pipeline.plan(
            lab,
            modules={"runtime": "sgd-cpu@1", "executor": "logreg-sgd@1", "benchmark": "logreg-bench@1"},
            options={
                "name": "sgd-reuse-check",
                "design": "before_after",
                "params": {"steps": 25, "lr": 0.25, "l2": 0.001, "momentum": 0.85},
                "seeds": [1, 2],
                "tier": "smoke",
                "supported_if": ">= 0.20",
                "not_supported_if": "<= 0.0",
            },
        )
        con_reuse = pipeline.run_experiment(
            lab, None, plan_reuse["plan_digest"], "owner",
            modules={"runtime": "sgd-cpu@1", "executor": "logreg-sgd@1", "benchmark": "logreg-bench@1"},
            options={
                "name": "sgd-reuse-check",
                "design": "before_after",
                "params": {"steps": 25, "lr": 0.25, "l2": 0.001, "momentum": 0.85},
                "seeds": [1, 2],
                "tier": "smoke",
                "supported_if": ">= 0.20",
                "not_supported_if": "<= 0.0",
            },
        )
        self.assertEqual(con_reuse["verdict"], "supported", con_reuse)
        reused = pipeline.trace(lab, con_reuse["exp_id"])["reused"]
        self.assertEqual(len(reused), 2, reused)

        # Upgraded executor logreg-sgd@2 (standardized SGD) also reaches supported
        plan_2 = pipeline.plan(
            lab,
            modules={"runtime": "sgd-cpu@1", "executor": "logreg-sgd@2", "benchmark": "logreg-bench@1"},
            options={
                "name": "sgd-std-check",
                "design": "before_after",
                "params": {"steps": 20, "lr": 0.25, "l2": 0.001, "momentum": 0.0, "standardize": True},
                "seeds": [1, 2, 3],
                "tier": "smoke",
                "supported_if": ">= 0.30",
                "not_supported_if": "<= 0.0",
            },
        )
        con_2 = pipeline.run_experiment(
            lab, None, plan_2["plan_digest"], "owner",
            modules={"runtime": "sgd-cpu@1", "executor": "logreg-sgd@2", "benchmark": "logreg-bench@1"},
            options={
                "name": "sgd-std-check",
                "design": "before_after",
                "params": {"steps": 20, "lr": 0.25, "l2": 0.001, "momentum": 0.0, "standardize": True},
                "seeds": [1, 2, 3],
                "tier": "smoke",
                "supported_if": ">= 0.30",
                "not_supported_if": "<= 0.0",
            },
        )
        self.assertEqual(con_2["verdict"], "supported", con_2)

    def test_03_prompt_policy_eval_multi_evaluator_and_parallel_launch(self):
        t3 = TUTORIALS / "03-prompt-policy-eval"
        pool_path = write_yaml(self.tmp / "pool-two-t3.yaml", {
            "schema": "autolab.pool.v1",
            "name": "tutorial-parallel",
            "version": "1",
            "nodes": [
                {"name": "node-a", "transport": "local", "accelerators": ["cpu"], "runtimes": ["host"],
                 "root": str(self.tmp / "t3-node-a"), "python": sys.executable},
                {"name": "node-b", "transport": "local", "accelerators": ["cpu"], "runtimes": ["host"],
                 "root": str(self.tmp / "t3-node-b"), "python": sys.executable},
            ],
            "approval": {"default": "owner"},
        })
        lab = pipeline.Lab(self.tmp / "home-t3", pool_path)
        pipeline.register(lab, [
            t3 / "runtime/runtime.yaml",
            t3 / "policy-1/executor.yaml",
            t3 / "policy-2/executor.yaml",
            t3 / "benchmark/benchmark.yaml",
        ])

        con = self.run_exp(lab, t3 / "exp-policy-ab.yaml")
        self.assertEqual(con["verdict"], "supported", con)
        self.assertGreaterEqual(con["delta"]["mean"], 0.30)

        # Verify both strict and lenient evaluators ran for every slot and expose the strict/lenient gap on policy@1
        eval_rows = [r for r in lab.ledger.runs_of(con["exp_id"]) if r["stage"] == "eval"]
        self.assertEqual({r["evaluator"] for r in eval_rows}, {"strict", "lenient"})
        base_strict = [r["metrics"]["primary"]["value"] for r in eval_rows
                       if r["slot"].startswith("baseline/") and r["evaluator"] == "strict"]
        base_lenient = [r["metrics"]["primary"]["value"] for r in eval_rows
                        if r["slot"].startswith("baseline/") and r["evaluator"] == "lenient"]
        self.assertTrue(base_strict and base_lenient)
        self.assertGreater(sum(base_lenient) / len(base_lenient), sum(base_strict) / len(base_strict) + 0.4)

        # Launch two distinct parameter experiments concurrently on node-a and node-b
        plan_a = pipeline.plan(lab, t3 / "exp-parallel-a.yaml")
        plan_b = pipeline.plan(lab, t3 / "exp-parallel-b.yaml")
        sa = pipeline.start_background(lab, t3 / "exp-parallel-a.yaml", plan_a["plan_digest"], "owner",
                                       actor="test", target={"node": "node-a"})
        sb = pipeline.start_background(lab, t3 / "exp-parallel-b.yaml", plan_b["plan_digest"], "owner",
                                       actor="test", target={"node": "node-b"})
        lab.threads[sa["exp_id"]].join(60)
        lab.threads[sb["exp_id"]].join(60)
        self.assertEqual(lab.ledger.conclusion(sa["exp_id"])["verdict"], "supported")
        self.assertEqual(lab.ledger.conclusion(sb["exp_id"])["verdict"], "supported")

    def test_04_math_grpo_specs_register_and_fail_closed_without_gpu(self):
        t4 = TUTORIALS / "04-math-grpo"
        lab = pipeline.Lab(self.tmp / "home-t4", example_pool(["nvidia"], [GPU1]))
        registered = pipeline.register(lab, [t4 / s for s in GRPO_SPECS])
        self.assertEqual(len(registered), 4)
        with mock.patch.object(runner, "probe", lambda node, images=(): grpo_answer([GPU0])):
            preview = pipeline.plan(lab, t4 / "exp-t12.yaml")["placement"]
        self.assertEqual(preview["exec:grpo@1"]["refused"], "no_placement")
        self.assertIn("cache_missing: qwen2.5-0.5b-instruct", json.dumps(preview))
        venvs = [{"lock_sha256": lock_sha("gpu-x86_64.lock"), "python_version": "3.12"}]
        with mock.patch.object(runner, "probe", lambda node, images=(): grpo_answer([GPU0, GPU1], [CACHE], venvs)):
            placed = pipeline.plan(lab, t4 / "exp-t12.yaml")["placement"]
        self.assertEqual(placed["exec:grpo@1"]["binding"]["gpu_uuid"], GPU1)


if __name__ == "__main__":
    unittest.main()
