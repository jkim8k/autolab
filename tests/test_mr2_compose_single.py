"""M-R2 regression tests:
  M-R2a: spec.compose allows options overrides (name, version, params, arm_params, seeds, tier, evaluator,
         metric, supported_if, not_supported_if, max_seconds) on top of an exp file/document without mutating
         the original, producing a new deterministic plan_digest and running end-to-end.
  M-R2b: 'single' measurement design (executor optional, criteria.compare omitted, verdict 'measured' when no
         thresholds, or 'supported'/'not_supported'/'inconclusive' with thresholds, fail-closed on errors/tier),
         UI rendering of 'single' experiments (/, /exp/<id>, /api/exp/<id>, strict CSP, ledger sha256 unchanged),
         and compare still strictly required for ab / before_after / grid.
"""

import hashlib
import http.client
import json
import threading
import unittest
from pathlib import Path

from support import EX, LabCase, synthetic

from autolab import mcp, pipeline, spec, ui


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class MR2aComposeOverrides(LabCase):
    def test_exp_file_options_override_preserves_original_changes_plan_digest_and_runs(self):
        lab = self.lab()
        self.examples(lab)
        exp_path = EX / "linear/exp-ab.yaml"
        original_bytes = exp_path.read_bytes()
        original_doc = spec.load(exp_path, "exp")
        base_plan = pipeline.plan(lab, exp_path)

        # Override params (merged into left compared arm 'fit'), seeds, max_seconds, name, version
        opts = {
            "name": "linear-override",
            "version": "2",
            "params": {"steps": 120, "lr": 0.04},
            "seeds": [1, 2],
            "max_seconds": 25,
        }
        overridden = pipeline.plan(lab, exp_path, options=opts)
        self.assertEqual(exp_path.read_bytes(), original_bytes)                  # original file untouched
        self.assertNotEqual(overridden["plan_digest"], base_plan["plan_digest"])
        self.assertEqual(overridden["exp"]["name"], "linear-override")
        self.assertEqual(overridden["exp"]["version"], "2")
        self.assertEqual(overridden["exp"]["seeds"], [1, 2])
        self.assertEqual(overridden["exp"]["design"]["arms"]["fit"]["params"], {"steps": 120, "lr": 0.04})
        self.assertEqual(overridden["exp"]["compute"]["max_seconds_per_run"], 25)
        self.assertEqual(overridden["exp"]["design"]["arms"]["base"]["max_seconds_per_run"], 25)

        # Deterministic reproducibility: same options -> identical plan_digest
        again = pipeline.plan(lab, original_doc, options=opts)
        self.assertEqual(again["plan_digest"], overridden["plan_digest"])
        self.assertEqual(original_doc["name"], "linear-fit-vs-base")             # input dict untouched

        # Runs end-to-end with the overridden plan_digest
        con = pipeline.run_experiment(lab, exp_path, overridden["plan_digest"], "owner", options=opts)
        self.assertEqual(con["verdict"], "supported", con)
        self.assertEqual(sorted(con["arms"]["fit"]["values"]), ["1", "2"])

        # arm_params overrides a specific named arm on ab; unknown arm or bad design change refused
        arm_plan = pipeline.plan(lab, exp_path, options={"arm_params": {"fit": {"steps": 80}}, "seeds": [1]})
        self.assertEqual(arm_plan["exp"]["design"]["arms"]["fit"]["params"], {"steps": 80, "lr": 0.05})
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, exp_path, options={"arm_params": {"ghost": {"steps": 10}}})
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, exp_path, options={"design": "single"})
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, exp_path, options={"unknown_option": 1})

    def test_options_override_on_before_after_and_grid_axis_conflict_rejected(self):
        lab = self.lab()
        self.examples(lab)
        ba_path = EX / "threshold/exp-before-after.yaml"
        ba_plan = pipeline.plan(lab, ba_path, options={"params": {"rounds": 15}, "seeds": [1]})
        self.assertEqual(ba_plan["exp"]["design"]["params"]["rounds"], 15)
        self.assertEqual(ba_plan["exp"]["seeds"], [1])

        grid_doc = spec.load(EX / "threshold/exp-grid.yaml", "exp")
        grid_axis = next(iter(grid_doc["design"]["grid"]))
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, grid_doc, options={"params": {grid_axis: 1}})


class MR2bSingleDesignAndUI(LabCase):
    def _serve(self, lab):
        ro = pipeline.Lab(lab.home, read_only=True)
        httpd = ui.server(ro, "127.0.0.1", 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thread.join(5)))
        return httpd.server_address[1]

    def _get(self, port, path):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def test_single_without_executor_and_without_thresholds_returns_measured_and_renders_in_ui(self):
        lab = self.lab()
        self.examples(lab)
        server = mcp.Server(lab, "owner")

        # Baseline measurement: no executor, no supported_if/not_supported_if -> verdict == 'measured'
        args = {
            "modules": {"runtime": "cpu-python@1", "benchmark": "linear-check@1"},
            "options": {"name": "base-measure", "design": "single", "seeds": [1, 2], "tier": "smoke"},
        }
        planned = server.call("exp_plan", args)
        self.assertEqual(planned["exp"]["design"]["kind"], "single")
        self.assertNotIn("compare", planned["exp"]["criteria"])
        self.assertEqual(len(planned["slots"]), 2)

        started = server.call("exp_run", {**args, "plan_digest": planned["plan_digest"]})
        lab.threads[started["exp_id"]].join(60)
        con = lab.ledger.conclusion(started["exp_id"])
        self.assertEqual(con["verdict"], "measured", con)
        self.assertIsNone(con["delta"])
        self.assertTrue(con["final"] and not con["problems"])
        self.assertIn("run", con["arms"])
        self.assertEqual(sorted(con["arms"]["run"]["values"]), ["1", "2"])

        # UI renders single measurement cleanly with strict CSP and untouched ledger
        before_sha = _sha(lab.home / "autolab.sqlite")
        port = self._serve(lab)
        for path in ("/", f"/exp/{started['exp_id']}", f"/api/exp/{started['exp_id']}"):
            status, headers, body = self._get(port, path)
            self.assertEqual(status, 200, (path, body[:300]))
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        exp_html = self._get(port, f"/exp/{started['exp_id']}")[2].decode("utf-8")
        self.assertIn('<span class="b info">measured</span>', exp_html)
        self.assertIn("<h3>Measure accuracy</h3>", exp_html)
        self.assertIn('<svg class="chart"', exp_html)
        self.assertNotIn("None = None", exp_html)
        self.assertEqual(_sha(lab.home / "autolab.sqlite"), before_sha)

    def test_single_with_executor_and_thresholds_and_failure_inconclusive(self):
        lab = self.lab()
        self.examples(lab)

        # 1. With executor + supported_if met -> supported
        mods = {"runtime": "cpu-python@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"}
        sup_opts = {"name": "single-sup", "design": "single", "params": {"steps": 150, "lr": 0.05},
                    "seeds": [1, 2], "tier": "smoke", "supported_if": ">= 0.8", "not_supported_if": "< 0.2"}
        pl = pipeline.plan(lab, None, modules=mods, options=sup_opts)
        con = pipeline.run_experiment(lab, None, pl["plan_digest"], "owner", modules=mods, options=sup_opts)
        self.assertEqual(con["verdict"], "supported", con)
        self.assertIsNone(con["delta"])
        self.assertGreaterEqual(con["arms"]["run"]["mean"], 0.8)

        # 2. With executor + not_supported_if met -> not_supported
        ns_opts = {"name": "single-ns", "design": "single", "params": {"steps": 1, "lr": 0.001},
                   "seeds": [1], "tier": "smoke", "supported_if": ">= 0.8", "not_supported_if": "< 0.5"}
        pl_ns = pipeline.plan(lab, None, modules=mods, options=ns_opts)
        con_ns = pipeline.run_experiment(lab, None, pl_ns["plan_digest"], "owner", modules=mods, options=ns_opts)
        self.assertEqual(con_ns["verdict"], "not_supported", con_ns)

        # 3. Failing exec -> inconclusive even with no thresholds
        fx = synthetic(self.tmp / "fail-single", exit_code=2, name="single-fail")
        pipeline.register(lab, fx["specs"])
        fail_mods = {"runtime": "cpu-python@1", "executor": "work@1", "benchmark": "check@1"}
        fail_opts = {"name": "single-fail", "design": "single", "params": {"exit": 2}, "seeds": [1], "tier": "smoke"}
        pl_f = pipeline.plan(lab, None, modules=fail_mods, options=fail_opts)
        con_f = pipeline.run_experiment(lab, None, pl_f["plan_digest"], "owner", modules=fail_mods, options=fail_opts)
        self.assertEqual(con_f["verdict"], "inconclusive", con_f)
        self.assertTrue(con_f["problems"])

        # 4. Weaker tier (smoke run in real single experiment) -> inconclusive
        weak_opts = {"name": "single-weak", "design": "single", "params": {"steps": 150, "lr": 0.05},
                     "seeds": [1], "tier": "real"}
        pl_w = pipeline.plan(lab, None, modules=mods, options=weak_opts)
        con_w = pipeline.run_experiment(lab, None, pl_w["plan_digest"], "owner", modules=mods, options=weak_opts)
        self.assertEqual(con_w["verdict"], "inconclusive", con_w)
        self.assertTrue(any("weaker_evidence" in p for p in con_w["problems"]))

    def test_compare_still_required_for_ab_before_after_grid_and_forbidden_for_single(self):
        lab = self.lab()
        self.examples(lab)
        for path in (EX / "linear/exp-ab.yaml", EX / "threshold/exp-before-after.yaml", EX / "threshold/exp-grid.yaml"):
            doc = spec.load(path, "exp")
            del doc["criteria"]["compare"]
            with self.subTest(path=path.name):
                with self.assertRaises(spec.SpecError) as caught:
                    spec.plan(lab.ledger, doc)
                self.assertIn("requires criteria.compare", str(caught.exception))

        single_with_compare = {
            "schema": "autolab.exp.v1", "name": "bad-single", "version": "1", "evidence_tier": "smoke",
            "runtime": "cpu-python@1", "benchmark": "linear-check@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "strict", "metric": "accuracy", "compare": "run - run"},
        }
        with self.assertRaises(spec.SpecError) as caught:
            spec.plan(lab.ledger, single_with_compare)
        self.assertIn("must not set criteria.compare", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
