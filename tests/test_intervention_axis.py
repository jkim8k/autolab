"""Regression tests for judge 1.2 optional intervention axis in metrics.json (domain-neutral)."""

import unittest
from autolab import judge, pipeline, ui
from autolab.digest import digest_of
from autolab.store import file_sha256
from support import EX, LabCase, write_yaml


class InterventionAxisTests(LabCase):
    def _make_benchmark(self, name, intervention_value):
        bdir = self.tmp / f"bench-{name}"
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "data.json").write_text("[]", encoding="utf-8")
        (bdir / "eval.py").write_text(
            f"import json, os\nfrom pathlib import Path\n"
            f"Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({{"
            f"'schema': 'autolab.metrics.v1', 'primary': {{'name': 'score', 'value': 0.9}}, 'n': 10, "
            f"'official': 'success', 'task': 'success', 'intervention': {intervention_value!r}}}), encoding='utf-8')\n", encoding="utf-8")
        return write_yaml(bdir / "benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": f"bench-{name}", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data.json"], "digest": "sha256:" + digest_of({"data.json": file_sha256(bdir / "data.json")})},
            "evaluators": [{"name": "check", "version": "1", "entry": "eval.py"}],
            "metrics": {"primary": {"name": "score", "higher_is_better": True}},
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}}})

    def _single_exp(self, name, bm_pin):
        return {"schema": "autolab.exp.v1", "name": name, "version": "1", "evidence_tier": "smoke", "runtime": "cpu-python@1",
                "benchmark": bm_pin, "design": {"kind": "single"}, "seeds": [1],
                "criteria": {"evaluator": "check", "metric": "score"}, "compute": {"max_seconds_per_run": 60}}

    def test_valid_intervention_applied_recorded_in_ledger_and_highlighted_in_ui(self):
        declared = {"primary": {"name": "score", "higher_is_better": True}}
        for state in judge.INTERVENTION:
            checked = judge.check_metrics({"schema": "autolab.metrics.v1", "primary": {"name": "score", "value": 1.0}, "intervention": state}, declared)
            self.assertEqual((checked["intervention"], judge.axes({"state": "ended", "exit_code": 0, "collection": "collected"}, checked)["intervention"]), (state, state))
        self.assertEqual(judge.axes({"state": "ended", "exit_code": 0, "collection": "collected"},
                                    judge.check_metrics({"schema": "autolab.metrics.v1", "primary": {"name": "score", "value": 1.0}}, declared))["intervention"], "not_triggered")
        lab = self.lab()
        pipeline.register(lab, [EX / "runtime/cpu-python.yaml", self._make_benchmark("applied", "applied")])
        con = self.run_exp(lab, self._single_exp("guard-applied", "bench-applied@1"))
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertEqual((con["verdict"], len(runs), runs[0]["intervention"]), ("measured", 1, "applied"))
        ro = pipeline.Lab(lab.home, read_only=True)
        _, _, exp_html, _, _ = ui.view_exp(ro, con["exp_id"])
        self.assertTrue("intervention: applied" in exp_html and ">5/5 ok</span>" not in exp_html)
        _, _, run_html, _, _ = ui.view_run(ro, runs[0]["run_id"])
        self.assertTrue("intervention" in run_html and ">applied</span>" in run_html)

    def test_invalid_intervention_value_rejected_as_metrics_rejected(self):
        with self.assertRaises(ValueError):
            judge.check_metrics({"schema": "autolab.metrics.v1", "primary": {"name": "score", "value": 1.0}, "intervention": "bogus"},
                                {"primary": {"name": "score", "higher_is_better": True}})
        lab = self.lab()
        pipeline.register(lab, [EX / "runtime/cpu-python.yaml", self._make_benchmark("bogus", "bogus")])
        con = self.run_exp(lab, self._single_exp("guard-bogus", "bench-bogus@1"))
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertEqual((con["verdict"], len(runs), runs[0]["official"], runs[0]["intervention"]), ("inconclusive", 1, "not_judged", "not_triggered"))
        self.assertTrue((runs[0]["refusal"] or "").startswith("metrics_rejected:"))


if __name__ == "__main__":
    unittest.main()
