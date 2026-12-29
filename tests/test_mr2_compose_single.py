"""M-R2 regression tests: spec.compose options overrides on exp files and 'single' measurement design + UI."""

import http.client, threading, unittest
from autolab import mcp, pipeline, spec, ui
from support import EX, LabCase, sha, synthetic


class MR2aComposeOverrides(LabCase):
    def test_exp_file_options_override_preserves_original_changes_plan_digest_and_runs(self):
        lab = self.lab()
        self.examples(lab)
        exp_path = EX / "linear/exp-ab.yaml"
        orig_bytes, orig_doc, base_plan = exp_path.read_bytes(), spec.load(exp_path, "exp"), pipeline.plan(lab, exp_path)
        opts = {"name": "linear-override", "version": "2", "params": {"steps": 120, "lr": 0.04}, "seeds": [1, 2], "max_seconds": 25}
        ov = pipeline.plan(lab, exp_path, options=opts)
        self.assertEqual(exp_path.read_bytes(), orig_bytes)
        self.assertNotEqual(ov["plan_digest"], base_plan["plan_digest"])
        self.assertEqual((ov["exp"]["name"], ov["exp"]["version"], ov["exp"]["seeds"], ov["exp"]["design"]["arms"]["fit"]["params"],
                          ov["exp"]["compute"]["max_seconds_per_run"], ov["exp"]["design"]["arms"]["base"]["max_seconds_per_run"]),
                         ("linear-override", "2", [1, 2], {"steps": 120, "lr": 0.04}, 25, 25))
        self.assertEqual((pipeline.plan(lab, orig_doc, options=opts)["plan_digest"], orig_doc["name"]), (ov["plan_digest"], "linear-fit-vs-base"))
        con = pipeline.run_experiment(lab, exp_path, ov["plan_digest"], "owner", options=opts)
        self.assertEqual((con["verdict"], sorted(con["arms"]["fit"]["values"])), ("supported", ["1", "2"]))
        self.assertEqual(pipeline.plan(lab, exp_path, options={"arm_params": {"fit": {"steps": 80}}, "seeds": [1]})["exp"]["design"]["arms"]["fit"]["params"], {"steps": 80, "lr": 0.05})
        for bad in ({"arm_params": {"ghost": {"steps": 10}}}, {"design": "single"}, {"unknown_option": 1}):
            with self.assertRaises(spec.SpecError): pipeline.plan(lab, exp_path, options=bad)

    def test_options_override_on_before_after_and_grid_axis_conflict_rejected(self):
        lab = self.lab()
        self.examples(lab)
        ba = pipeline.plan(lab, EX / "threshold/exp-before-after.yaml", options={"params": {"rounds": 15}, "seeds": [1]})
        self.assertEqual((ba["exp"]["design"]["params"]["rounds"], ba["exp"]["seeds"]), (15, [1]))
        grid = spec.load(EX / "threshold/exp-grid.yaml", "exp")
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, grid, options={"params": {next(iter(grid["design"]["grid"])): 1}})


class MR2bSingleDesignAndUI(LabCase):
    def _serve(self, lab):
        httpd = ui.server(pipeline.Lab(lab.home, read_only=True), "127.0.0.1", 0)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return httpd.server_address[1]

    def _get(self, port, path):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_single_without_executor_and_without_thresholds_returns_measured_and_renders_in_ui(self):
        lab = self.lab()
        self.examples(lab)
        srv = mcp.Server(lab, "owner")
        args = {"modules": {"runtime": "cpu-python@1", "benchmark": "linear-check@1"},
                "options": {"name": "base-measure", "design": "single", "seeds": [1, 2], "tier": "smoke"}}
        pl = srv.call("exp_plan", args)
        self.assertEqual((pl["exp"]["design"]["kind"], "compare" in pl["exp"]["criteria"], len(pl["slots"])), ("single", False, 2))
        st = srv.call("exp_run", {**args, "plan_digest": pl["plan_digest"]})
        lab.threads[st["exp_id"]].join(60)
        con = lab.ledger.conclusion(st["exp_id"])
        self.assertEqual((con["verdict"], con["delta"], con["final"], bool(con["problems"]), sorted(con["arms"]["run"]["values"])),
                         ("measured", None, True, False, ["1", "2"]))
        before, port = sha(lab.home / "autolab.sqlite"), self._serve(lab)
        for path in ("/", f"/exp/{st['exp_id']}", f"/api/exp/{st['exp_id']}"):
            status, headers, _ = self._get(port, path)
            self.assertEqual(status, 200)
            self.assertTrue("default-src 'none'" in headers["Content-Security-Policy"] and "unsafe-inline" not in headers["Content-Security-Policy"])
        html_body = self._get(port, f"/exp/{st['exp_id']}")[2].decode("utf-8")
        for tok in ('<span class="b info">measured</span>', "<h3>Measure accuracy</h3>", '<svg class="chart"'): self.assertIn(tok, html_body)
        self.assertNotIn("None = None", html_body)
        self.assertEqual(sha(lab.home / "autolab.sqlite"), before)

    def test_single_with_executor_and_thresholds_and_failure_inconclusive(self):
        lab = self.lab()
        self.examples(lab)
        mods = {"runtime": "cpu-python@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"}
        def run_opts(m, opts):
            return pipeline.run_experiment(lab, None, pipeline.plan(lab, None, modules=m, options=opts)["plan_digest"], "owner", modules=m, options=opts)
        con = run_opts(mods, {"name": "single-sup", "design": "single", "params": {"steps": 150, "lr": 0.05}, "seeds": [1, 2], "tier": "smoke", "supported_if": ">= 0.8", "not_supported_if": "< 0.2"})
        self.assertTrue(con["verdict"] == "supported" and con["delta"] is None and con["arms"]["run"]["mean"] >= 0.8)
        self.assertEqual(run_opts(mods, {"name": "single-ns", "design": "single", "params": {"steps": 1, "lr": 0.001}, "seeds": [1], "tier": "smoke", "supported_if": ">= 0.8", "not_supported_if": "< 0.5"})["verdict"], "not_supported")
        pipeline.register(lab, synthetic(self.tmp / "fail-single", exit_code=2, name="single-fail")["specs"])
        con_f = run_opts({"runtime": "cpu-python@1", "executor": "work@1", "benchmark": "check@1"}, {"name": "single-fail", "design": "single", "params": {"exit": 2}, "seeds": [1], "tier": "smoke"})
        self.assertTrue(con_f["verdict"] == "inconclusive" and con_f["problems"])
        con_w = run_opts(mods, {"name": "single-weak", "design": "single", "params": {"steps": 150, "lr": 0.05}, "seeds": [1], "tier": "real"})
        self.assertTrue(con_w["verdict"] == "inconclusive" and any("weaker_evidence" in p for p in con_w["problems"]))

    def test_compare_still_required_for_ab_before_after_grid_and_forbidden_for_single(self):
        lab = self.lab()
        self.examples(lab)
        for path in (EX / "linear/exp-ab.yaml", EX / "threshold/exp-before-after.yaml", EX / "threshold/exp-grid.yaml"):
            doc = spec.load(path, "exp")
            del doc["criteria"]["compare"]
            with self.assertRaises(spec.SpecError) as caught: spec.plan(lab.ledger, doc)
            self.assertIn("requires criteria.compare", str(caught.exception))
        with self.assertRaises(spec.SpecError) as caught:
            spec.plan(lab.ledger, {"schema": "autolab.exp.v1", "name": "bad-single", "version": "1", "evidence_tier": "smoke",
                                   "runtime": "cpu-python@1", "benchmark": "linear-check@1", "design": {"kind": "single"}, "seeds": [1],
                                   "criteria": {"evaluator": "strict", "metric": "accuracy", "compare": "run - run"}})
        self.assertIn("must not set criteria.compare", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
