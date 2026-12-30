"""End-to-end verification of AI/ML Easy Starters (01..02) under tutorials/starters/."""

import unittest

from autolab import pipeline
from support import ROOT, LabCase

STARTERS = ROOT / "tutorials/starters"


class StarterCoreTutorialTests(LabCase):
    def test_01_linear_ab_and_followup_supported(self):
        t1, lab = STARTERS / "01-linear-ab", self.lab()
        pipeline.register(
            lab,
            [t1 / p for p in ("runtime/runtime.yaml", "executor/executor.yaml", "executor-2/executor.yaml", "benchmark/benchmark.yaml")],
        )
        for exp, min_d in (("exp-ab.yaml", 0.5), ("exp-followup.yaml", 0.3)):
            con = self.run_exp(lab, t1 / exp)
            self.assertEqual((con["verdict"], con["final"], bool(con["problems"])), ("supported", True, False))
            self.assertGreaterEqual(con["delta"]["mean"], min_d)

    def test_02_sgd_ablation_before_after_reuse_and_second_executor(self):
        t2, lab = STARTERS / "02-sgd-ablation", self.lab()
        pipeline.register(
            lab,
            [t2 / p for p in ("runtime/runtime.yaml", "executor/executor.yaml", "executor-2/executor.yaml", "benchmark/benchmark.yaml")],
        )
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


if __name__ == "__main__":
    unittest.main()
