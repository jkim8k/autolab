"""Regression tests for judge 1.2 optional intervention axis in metrics.json (domain-neutral)."""

import json
import textwrap
import unittest

from support import EX, LabCase, write_yaml

from autolab import judge, pipeline, ui
from autolab.digest import digest_of
from autolab.store import file_sha256


class InterventionAxisTests(LabCase):
    def _make_benchmark(self, name, intervention_value):
        bdir = self.tmp / f"bench-{name}"
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "data.json").write_text("[]", encoding="utf-8")
        (bdir / "eval.py").write_text(textwrap.dedent(f"""\
            import json, os
            from pathlib import Path
            out = Path(os.environ["AUTOLAB_OUTPUT"])
            doc = {{
                "schema": "autolab.metrics.v1",
                "primary": {{"name": "score", "value": 0.9}},
                "n": 10,
                "official": "success",
                "task": "success",
                "intervention": {intervention_value!r},
            }}
            (out / "metrics.json").write_text(json.dumps(doc), encoding="utf-8")
        """), encoding="utf-8")
        data_digest = "sha256:" + digest_of({"data.json": file_sha256(bdir / "data.json")})
        return write_yaml(bdir / "benchmark.yaml", {
            "schema": "autolab.benchmark.v1",
            "name": f"bench-{name}",
            "version": "1",
            "evidence_tier": "smoke",
            "data": {"files": ["data.json"], "digest": data_digest},
            "evaluators": [{"name": "check", "version": "1", "entry": "eval.py"}],
            "metrics": {"primary": {"name": "score", "higher_is_better": True}},
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        })

    def test_valid_intervention_applied_recorded_in_ledger_and_highlighted_in_ui(self):
        # Pure unit check across all five valid enum values + default omission
        declared = {"primary": {"name": "score", "higher_is_better": True}}
        for state in judge.INTERVENTION:
            checked = judge.check_metrics({"schema": "autolab.metrics.v1", "primary": {"name": "score", "value": 1.0},
                                           "intervention": state}, declared)
            self.assertEqual(checked["intervention"], state)
            ax = judge.axes({"state": "ended", "exit_code": 0, "collection": "collected"}, checked)
            self.assertEqual(ax["intervention"], state)
        default_ax = judge.axes({"state": "ended", "exit_code": 0, "collection": "collected"},
                                judge.check_metrics({"schema": "autolab.metrics.v1",
                                                     "primary": {"name": "score", "value": 1.0}}, declared))
        self.assertEqual(default_ax["intervention"], "not_triggered")

        # End-to-end: evaluator emits intervention="applied" -> ledger runs.intervention == "applied" & UI highlights it
        lab = self.lab()
        bm = self._make_benchmark("applied", "applied")
        pipeline.register(lab, [EX / "runtime/cpu-python.yaml", bm])
        exp = {
            "schema": "autolab.exp.v1", "name": "guard-applied", "version": "1", "evidence_tier": "smoke",
            "runtime": "cpu-python@1", "benchmark": "bench-applied@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "check", "metric": "score"},
            "compute": {"max_seconds_per_run": 60},
        }
        con = self.run_exp(lab, exp)
        self.assertEqual(con["verdict"], "measured")
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["intervention"], "applied")
        ro_lab = pipeline.Lab(lab.home, read_only=True)
        _, _, exp_html, _, _ = ui.view_exp(ro_lab, con["exp_id"])
        self.assertIn("intervention: applied", exp_html)
        self.assertNotIn(">5/5 ok</span>", exp_html)
        _, _, run_html, _, _ = ui.view_run(ro_lab, runs[0]["run_id"])
        self.assertIn("intervention", run_html)
        self.assertIn(">applied</span>", run_html)

    def test_invalid_intervention_value_rejected_as_metrics_rejected(self):
        declared = {"primary": {"name": "score", "higher_is_better": True}}
        with self.assertRaises(ValueError):
            judge.check_metrics({"schema": "autolab.metrics.v1", "primary": {"name": "score", "value": 1.0},
                                 "intervention": "bogus"}, declared)

        lab = self.lab()
        bm = self._make_benchmark("bogus", "bogus")
        pipeline.register(lab, [EX / "runtime/cpu-python.yaml", bm])
        exp = {
            "schema": "autolab.exp.v1", "name": "guard-bogus", "version": "1", "evidence_tier": "smoke",
            "runtime": "cpu-python@1", "benchmark": "bench-bogus@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "check", "metric": "score"},
            "compute": {"max_seconds_per_run": 60},
        }
        con = self.run_exp(lab, exp)
        self.assertEqual(con["verdict"], "inconclusive")
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertEqual(len(runs), 1)
        self.assertTrue((runs[0]["refusal"] or "").startswith("metrics_rejected:"), runs[0]["refusal"])
        self.assertEqual(runs[0]["official"], "not_judged")
        self.assertEqual(runs[0]["intervention"], "not_triggered")


if __name__ == "__main__":
    unittest.main()
