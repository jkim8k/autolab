"""v0.6.0 Tests: All 5 famous benchmark harnesses E2E, one-shot setup_problem CLI/MCP, and SWE + Astra RoboDojo 3-round Auto Mode."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
import yaml

from autolab_p import agent, mcp as phys_mcp, pipeline, ui
from support import AUTOLAB_ROOT, ROOT, PhysCase, job_python, local_node, pool_doc, write_yaml


class BenchmarkHarnessesAndSetupTests(PhysCase):
    use_job_python = True

    def test_all_5_famous_benchmark_harnesses_e2e_with_dev_held_out_and_anti_maxing(self):
        _, lab = self.make_phys_lab("b5", with_cache=False)
        specs = (
            ("benchmarks/01-swe-agent-harness", "exp-swe-ab.yaml", False, "held_out_resolve_rate", "avg_tool_calls"),
            ("benchmarks/02-math-reasoning-harness", "exp-math-ab.yaml", False, "perturbed_accuracy", "verified_ratio"),
            ("benchmarks/03-tool-use-agent-bench", "exp-tool-ab.yaml", False, "held_out_success", "policy_compliance"),
            ("benchmarks/04-rag-qa-harness", "exp-rag-ab.yaml", False, "held_out_f1", "groundedness"),
            ("benchmarks/05-astra-robodojo-isaac-bench", "exp-robodojo-ab.yaml", True, "held_out_score", "reach_precision"),
        )
        for tid, exp_name, is_phys, ho_key, aux_key in specs:
            tdir = ROOT / "tutorials" / tid
            mf = yaml.safe_load((tdir / "template.yaml").read_text(encoding="utf-8"))
            if mf["register"]["environments"]:
                pipeline.register_env(lab, [tdir / x for x in mf["register"]["environments"]])
            pipeline.register(lab, [tdir / x for x in mf["register"]["specs"]])
            pl = (pipeline.plan_physical if is_phys else pipeline.core_plan)(lab, tdir / exp_name)
            done = (pipeline.run_physical if is_phys else pipeline.core_run)(
                lab, tdir / exp_name, pl["plan_digest"], "owner", detach=False,
            )
            self.assertEqual((done["verdict"], done["final"], bool(done["problems"])), ("supported", True, False), (tid, done))
            self.assertGreater(done["delta"]["mean"], 0.25, (tid, done))
            tr = pipeline.trace(lab, done["exp_id"])
            evals = [r for r in tr["runs"] if r["stage"] == "eval" and r["slot"].startswith("verified/")]
            self.assertEqual(len(evals), 3, tid)
            sec = evals[0]["metrics"]["secondary"]
            self.assertIn(ho_key, sec, (tid, sec))
            self.assertIn("generalization_gap", sec, (tid, sec))
            self.assertIn(aux_key, sec, (tid, sec))
            if is_phys:
                insp = pipeline.inspect_physical(lab, done["exp_id"])
                self.assertEqual(set(insp["interventions"]), {"applied", "not_triggered"}, insp)
                self.assertTrue(any("trajectory.svg" in r["artifacts"] for r in insp["runs"]))

    def test_oneshot_setup_cli_and_mcp_29th_tool_from_empty_home(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-v060-setup-")
        self.addCleanup(d.cleanup)
        tmp = Path(d.name)
        pypath = [str(ROOT), str(AUTOLAB_ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        sub_env = {**os.environ, "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath))}

        # 1. One-shot CLI `autolab-p setup` on completely empty home (auto pool init + install + problem + register + baseline)
        cli_home = tmp / "cli-home"
        res = subprocess.run(
            [
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(cli_home),
                "setup", "benchmarks/02-math-reasoning-harness",
                "--problem-id", "math-one-shot", "--run-baseline", "--lang", "ko",
                "--source", str(ROOT / "tutorials"),
            ],
            env=sub_env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stdout + "\n" + res.stderr)
        doc = json.loads(res.stdout)
        self.assertEqual(doc["problem_id"], "math-one-shot")
        self.assertTrue(doc["pool_initialized"] and doc["template_installed"] and doc["overview_saved"])
        self.assertEqual(doc["verdict"], "supported")
        self.assertIsNotNone(doc["held_out_score"])
        self.assertIsNotNone(doc["generalization_gap"])
        self.assertTrue((cli_home / "pool.yaml").is_file())
        self.assertTrue((cli_home / "problems/math-one-shot.json").is_file())

        # 2. 29th MCP tool `setup_problem` via stdio JSON-RPC
        mcp_home = tmp / "mcp-home"
        srv = phys_mcp.Server(phys_pipeline := pipeline.PhysLab(mcp_home), "owner")
        out_list = io.StringIO()
        srv.serve(io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"), out_list)
        tools = {t["name"] for t in json.loads(out_list.getvalue())["result"]["tools"]}
        self.assertEqual(len(tools), 29)
        self.assertIn("setup_problem", tools)

        out_setup = io.StringIO()
        call_msg = {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {
                "name": "setup_problem",
                "arguments": {
                    "template_id": "benchmarks/04-rag-qa-harness",
                    "problem_id": "rag-mcp-boot",
                    "run_baseline": True,
                    "lang": "en",
                    "source": str(ROOT / "tutorials"),
                },
            },
        }
        srv.serve(io.StringIO(json.dumps(call_msg) + "\n"), out_setup)
        resp = json.loads(out_setup.getvalue())["result"]
        self.assertFalse(resp["isError"], resp)
        sdoc = json.loads(resp["content"][0]["text"])
        self.assertEqual((sdoc["problem_id"], sdoc["verdict"], sdoc["overview_saved"]), ("rag-mcp-boot", "supported", True))
        self.assertGreaterEqual(sdoc["held_out_score"], 0.70)

    def test_swe_bench_2round_auto_mode_closes_generalization_gap_and_renders_in_studio_ui(self):
        _, lab = self.make_phys_lab("swe-auto", with_cache=False)
        setup_res = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="swe-auto-demo", run_baseline=True, lang="ko",
            source=ROOT / "tutorials",
        )
        self.assertEqual(setup_res["verdict"], "supported")
        self.assertAlmostEqual(setup_res["held_out_score"], 0.6667, places=3)
        self.assertAlmostEqual(setup_res["generalization_gap"], 0.3333, places=3)

        # Launch 2-round autonomous Auto Mode on SWE-bench harness
        agent.start_auto(
            lab, problem_id="swe-auto-demo",
            goal="held-out 일반화 격차 0 달성 및 평균 도구 호출 수 절감",
            max_rounds=2, lang="ko",
        )
        deadline = time.monotonic() + 120
        sess = None
        while time.monotonic() < deadline:
            sess = agent.load_auto_session(lab.home)
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.4)
        self.assertIsNotNone(sess)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(sess["rounds"]), 2)
        for r in sess["rounds"]:
            self.assertEqual(r["verdict"], "supported", r)
            self.assertAlmostEqual(r["held_out_score"], 1.0, places=3, msg=r)
            self.assertAlmostEqual(r["generalization_gap"], 0.0, places=3, msg=r)
            self.assertIn("a/agent.py", r["code_diff"])
            self.assertIn("가설 설득력 확인", r["persuasiveness"])

        # Studio UI renders held-out chips, SWE sample hypotheses, and 50/50 /templates cleanly
        ro = pipeline.PhysLab(lab.home, self.pool, read_only=True, allow_missing=True)
        _, _, prob_html, _, _ = ui.view_problem(ro, "swe-auto-demo", lang="ko", prop=True, agent_enabled=True)
        self.assertIn("held-out", prob_html)
        self.assertIn("regression_check", prob_html)
        self.assertIn("가설 설득력 확인", prob_html)

        _, _, tpl_html, _, _ = ui.view_templates(ro, lang="ko", prop=True)
        self.assertIn("Part A — 입문 스타터 (5종", tpl_html)
        self.assertIn("Part B — 유명 벤치마크 하네스 (5종", tpl_html)
        self.assertIn("SWE-bench", tpl_html)
        self.assertIn("RoboDojo", tpl_html)
        self.assertIn("autolab-p setup benchmarks/01-swe-agent-harness --run-baseline", tpl_html)

    def test_astra_robodojo_3round_auto_mode_progressive_scores_and_claude_guard(self):
        # 1. Verify AstraHarness MITNC-1.0 Claude refusal & sensor-only privileged key stripping
        h_path = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/harness-verified/astra_harness.py"
        spec = importlib.util.spec_from_file_location("astra_harness_test", h_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with self.assertRaises(ValueError) as ctx:
            mod.AstraHarness({"brain_backend": "claude-code"})
        self.assertIn("claude_code_prohibited", str(ctx.exception))
        h = mod.AstraHarness({"brain_backend": "heuristic_astra"})
        h.act({
            "pose_2d": (0.0, 0.0), "target_2d": (0.5, 0.0),
            "gt_split": "held_out", "gt_obstacle_center": (0.3, 0.0),
            "privileged_state": {"slip": 0.06}, "sim_handle": "blocked",
        })
        self.assertEqual(h.stripped_privileged_count, 4)

        # 2. One-shot setup + 3-round progressive Auto Mode on RoboDojo Isaac Sim Astra benchmark
        _, lab = self.make_phys_lab("astra-auto", with_cache=False)
        setup_res = pipeline.setup_problem(
            lab, template_id="benchmarks/05-astra-robodojo-isaac-bench",
            problem_id="astra-robodojo-3r", run_baseline=True, lang="ko",
            source=ROOT / "tutorials",
        )
        self.assertEqual(setup_res["verdict"], "supported")
        self.assertGreater(setup_res["generalization_gap"], 0.35)
        bm_before = next(s["digest"] for s in pipeline.specs(lab, "benchmark") if "robodojo-isaac-bench@1" in s["pin"])

        agent.start_auto(
            lab, problem_id="astra-robodojo-3r",
            goal="RoboDojo 5역량 점수 및 held-out 일반화 3라운드 자율 개선",
            max_rounds=3, lang="ko",
        )
        deadline = time.monotonic() + 180
        sess = None
        while time.monotonic() < deadline:
            sess = agent.load_auto_session(lab.home)
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.4)
        self.assertIsNotNone(sess)
        self.assertEqual(sess["status"], "done", sess)
        rounds = sess["rounds"]
        self.assertEqual(len(rounds), 3)
        # Distinct scientific hypotheses & non-empty real code diffs on astra_harness.py every round
        self.assertEqual(len({r["hypothesis"] for r in rounds}), 3, [r["hypothesis"] for r in rounds])
        for r in rounds:
            self.assertEqual(r["verdict"], "supported", r)
            self.assertEqual(r["total_violations"], 0, r)
            self.assertIn("a/astra_harness.py", r["code_diff"])
        # Strictly progressive robodojo_score & held_out_score, shrinking generalization gap, immutable benchmark@1
        scores = [setup_res["primary_score"], *(r["score"] for r in rounds)]
        self.assertLess(scores[0], scores[1], scores)
        self.assertLess(scores[1], scores[2], scores)
        self.assertLess(scores[2], scores[3], scores)
        self.assertGreater(rounds[2]["held_out_score"], setup_res["held_out_score"] + 0.45, rounds)
        self.assertLess(abs(rounds[2]["generalization_gap"]), 0.12, rounds)
        bm_after = next(s["digest"] for s in pipeline.specs(lab, "benchmark") if "robodojo-isaac-bench@1" in s["pin"])
        self.assertEqual(bm_before, bm_after)

        # 3. Studio UI renders Astra RoboDojo Problem Workspace with champion & held-out chips
        ro = pipeline.PhysLab(lab.home, self.pool, read_only=True, allow_missing=True)
        _, _, prob_html, _, _ = ui.view_problem(ro, "astra-robodojo-3r", lang="ko", prop=True, agent_enabled=True)
        self.assertIn("RoboDojo", prob_html)
        self.assertIn("held-out", prob_html)
        self.assertIn("replan_on_stall", prob_html)
        self.assertIn("가설 설득력 확인", prob_html)


if __name__ == "__main__":
    unittest.main()
