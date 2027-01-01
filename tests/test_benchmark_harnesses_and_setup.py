"""v0.7.0 Tests: All 5 benchmark micro-suites E2E, one-shot setup_problem CLI/MCP, and real AI-driven Auto Mode."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import yaml

from autolab_p import agent, certification, mcp as phys_mcp, pipeline, ui
from support import AUTOLAB_ROOT, ROOT, PhysCase, serve_http


def _mock_openai_server(case, responder):
    idx = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
            body = json.loads(raw.decode("utf-8"))
            i = idx["n"]
            idx["n"] += 1
            obj = responder(i, body)
            out = json.dumps({"choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, fmt, *args):
            pass

    port = serve_http(case, Handler)
    return f"http://127.0.0.1:{port}/v1"


class BenchmarkHarnessesAndSetupTests(PhysCase):
    use_job_python = True

    def test_all_5_famous_benchmark_harnesses_e2e_with_dev_held_out_and_anti_maxing(self):
        _, lab = self.make_phys_lab("b5", with_cache=False)
        specs = (
            ("benchmarks/01-swe-agent-harness", "exp-swe-ab.yaml", False, "dev_resolve_rate", "avg_tool_calls", 1),
            ("benchmarks/02-math-reasoning-harness", "exp-math-ab.yaml", False, "dev_accuracy", "verified_ratio", 1),
            ("benchmarks/03-tool-use-agent-bench", "exp-tool-ab.yaml", False, "dev_success", "policy_compliance", 1),
            ("benchmarks/04-rag-qa-harness", "exp-rag-ab.yaml", False, "dev_f1", "groundedness", 1),
            ("benchmarks/05-astra-robodojo-isaac-bench", "exp-robodojo-ab.yaml", True, "dev_score", "reach_precision", 3),
        )
        for tid, exp_name, is_phys, dev_key, aux_key, exp_seeds in specs:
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
            self.assertEqual(len(evals), exp_seeds, tid)
            sec = evals[0]["metrics"]["secondary"]
            self.assertIn(dev_key, sec, (tid, sec))
            self.assertIn(aux_key, sec, (tid, sec))
            # EV-01: dev exploration MUST NOT emit held_out / perturbed / generalization_gap!
            for leaked in ("held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1", "held_out_score", "generalization_gap"):
                self.assertNotIn(leaked, sec, (tid, leaked, sec))
            if is_phys:
                insp = pipeline.inspect_physical(lab, done["exp_id"])
                self.assertEqual(set(insp["interventions"]), {"applied", "not_triggered"}, insp)
                self.assertTrue(any("trajectory.svg" in r["artifacts"] for r in insp["runs"]))

    def test_oneshot_setup_cli_and_mcp_29th_tool_from_empty_home(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-v070-setup-")
        self.addCleanup(d.cleanup)
        tmp = Path(d.name)
        pypath = [str(ROOT), str(AUTOLAB_ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        sub_env = {**os.environ, "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath))}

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
        self.assertIsNone(doc["held_out_score"])
        self.assertGreaterEqual(doc["primary_score"], 0.80)
        self.assertTrue((cli_home / "pool.yaml").is_file())
        self.assertTrue((cli_home / "problems/math-one-shot.json").is_file())

        mcp_home = tmp / "mcp-home"
        srv = phys_mcp.Server(pipeline.PhysLab(mcp_home), "owner")
        out_list = io.StringIO()
        srv.serve(io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"), out_list)
        tools = {t["name"] for t in json.loads(out_list.getvalue())["result"]["tools"]}
        self.assertEqual(len(tools), 43)
        self.assertTrue({
            "setup_problem", "problem_observe", "candidate_stage", "candidate_run",
            "exp_review", "message_trace",
            "decision_list", "decision_draft", "research_resume", "results_import", "project_check",
        }.issubset(tools))

        out_setup = io.StringIO()
        call_msg = {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {
                "name": "setup_problem",
                "arguments": {
                    "template_id": "benchmarks/04-rag-qa-harness", "problem_id": "rag-mcp-boot",
                    "run_baseline": True, "lang": "en", "source": str(ROOT / "tutorials"),
                },
            },
        }
        srv.serve(io.StringIO(json.dumps(call_msg) + "\n"), out_setup)
        resp = json.loads(out_setup.getvalue())["result"]
        self.assertFalse(resp["isError"], resp)
        sdoc = json.loads(resp["content"][0]["text"])
        self.assertEqual((sdoc["problem_id"], sdoc["verdict"], sdoc["overview_saved"]), ("rag-mcp-boot", "supported", True))
        self.assertIsNone(sdoc["held_out_score"])
        self.assertGreaterEqual(sdoc["primary_score"], 0.90)

    def test_swe_bench_real_ai_auto_mode_closes_generalization_gap_and_renders_pure_ko(self):
        _, lab = self.make_phys_lab("swe-auto", with_cache=False)
        setup_res = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="swe-auto-demo", run_baseline=True, lang="ko",
            source=ROOT / "tutorials",
        )
        self.assertEqual(setup_res["verdict"], "supported")
        self.assertIsNone(setup_res["held_out_score"])
        self.assertAlmostEqual(setup_res["primary_score"], 1.0, places=3)

        orig_agent_py = (ROOT / "tutorials/benchmarks/01-swe-agent-harness/harness-verified/agent.py").read_text(encoding="utf-8")

        def swe_ai(idx, body):
            # EV-01: Auto Mode prompt MUST NOT contain held_out_resolve_rate or generalization_gap JSON keys!
            prompt_txt = json.dumps(body, ensure_ascii=False)
            self.assertNotIn("held_out_resolve_rate", prompt_txt)
            self.assertNotIn('"generalization_gap"', prompt_txt)
            if idx == 0:
                return {
                    "analysis": "Enabling max_attempts=3 strengthens verification loop on dev coding tasks.",
                    "hypothesis": "재시도 한도를 3으로 늘려 패치 검증 안정성을 높인다",
                    "files": {"agent.py": orig_agent_py + "\n# AI round 1: max_attempts=3\n"},
                    "param_updates": {"max_attempts": 3},
                }
            return {
                "analysis": "Raising max_attempts=4 preserves 1.00 dev resolve rate.",
                "hypothesis": "재시도 한도를 4로 유지해 안정성을 확인한다",
                "files": {"agent.py": orig_agent_py + "\n# AI round 2: max_attempts=4\n"},
                "param_updates": {"max_attempts": 4},
            }

        base_url = _mock_openai_server(self, swe_ai)
        old_env = {k: os.environ.get(k) for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "AUTOLAB_LLM_MODEL")}
        os.environ.update({"OPENAI_BASE_URL": base_url, "OPENAI_API_KEY": "test-key", "AUTOLAB_LLM_MODEL": "mock-swe"})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        agent.start_auto(
            lab, problem_id="swe-auto-demo",
            goal="개발 분할 패치 검증 루프 고도화", max_rounds=2, lang="ko", mode="openai",
        )
        deadline = time.monotonic() + 120
        sess = None
        while time.monotonic() < deadline:
            sess = agent.load_auto_session(lab.home)
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.4)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(sess["rounds"]), 2)
        r1, r2 = sess["rounds"]
        # On dev split @2 already achieves 1.0 -> delta==0.0 does NOT falsely pass as supported!
        self.assertEqual(r1["verdict"], "not_supported", r1)
        self.assertIsNone(r1["held_out_score"])
        self.assertIn("a/agent.py", r1["code_diff"])
        self.assertEqual(r2["verdict"], "not_supported", r2)
        self.assertIn("a/agent.py", r2["code_diff"])

        # Separate frozen-candidate external certification evaluates on isolated held_out split!
        cert_base = certification.certify_candidate(
            lab, "swe-auto-demo", pin="swe-auto-demo-swe-harness@2", granted_by="owner",
        )
        cert_cand = certification.certify_candidate(
            lab, "swe-auto-demo", pin=r1["new_pin"], baseline_pin="swe-auto-demo-swe-harness@2", granted_by="owner",
        )
        self.assertAlmostEqual(cert_base["candidate_score"], 0.6667, places=3)
        self.assertAlmostEqual(cert_cand["candidate_score"], 1.0, places=3)
        self.assertEqual(cert_cand["verdict"], "supported")

        ro = pipeline.PhysLab(lab.home, self.pool, read_only=True, allow_missing=True)
        _, _, prob_html, _, _ = ui.view_problem(
            ro, "swe-auto-demo", lang="ko", prop=True, agent_enabled=True,
            backend_info=agent.resolve_backend("openai"),
        )
        self.assertIn("swe-auto-demo", prob_html)

    def test_astra_robodojo_real_ai_auto_mode_and_claude_guard(self):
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

        _, lab = self.make_phys_lab("astra-auto", with_cache=False)
        setup_res = pipeline.setup_problem(
            lab, template_id="benchmarks/05-astra-robodojo-isaac-bench",
            problem_id="astra-robodojo-2r", run_baseline=True, lang="ko",
            source=ROOT / "tutorials",
        )
        self.assertEqual(setup_res["verdict"], "supported")
        self.assertIsNone(setup_res["held_out_score"])
        bm_before = next(s["digest"] for s in pipeline.specs(lab, "benchmark") if "robodojo-isaac-bench@1" in s["pin"])
        orig_astra = h_path.read_text(encoding="utf-8")

        def astra_ai(idx, body):
            self.assertNotIn("held_out_score", json.dumps(body, ensure_ascii=False))
            if idx == 0:
                return {
                    "analysis": "Enable replan_on_stall and clearance margin for smoother obstacle clearance.",
                    "hypothesis": "정체 감지 우회(replan_on_stall) 활성화로 장애물 여유를 확보한다",
                    "files": {"astra_harness.py": orig_astra + "\n# AI round 1: replan_on_stall\n"},
                    "param_updates": {"replan_on_stall": True, "contact_guard_margin": 0.14},
                }
            return {
                "analysis": "Enable subgoal_verify and wider contact_guard_margin=0.22 for grasp precision & clearance.",
                "hypothesis": "서브골 검증과 충돌 여유 거리 확대로 5대 역량 점수를 끌어올린다",
                "files": {"astra_harness.py": orig_astra + "\n# AI round 2: subgoal_verify\n"},
                "param_updates": {"replan_on_stall": True, "subgoal_verify": True, "contact_guard_margin": 0.22},
            }

        base_url = _mock_openai_server(self, astra_ai)
        old_env = {k: os.environ.get(k) for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "AUTOLAB_LLM_MODEL")}
        os.environ.update({"OPENAI_BASE_URL": base_url, "OPENAI_API_KEY": "test-key", "AUTOLAB_LLM_MODEL": "mock-astra"})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        agent.start_auto(
            lab, problem_id="astra-robodojo-2r",
            goal="RoboDojo 5역량 점수 개발 분할 자율 개선", max_rounds=2, lang="ko", mode="openai",
        )
        deadline = time.monotonic() + 180
        sess = None
        while time.monotonic() < deadline:
            sess = agent.load_auto_session(lab.home)
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.4)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(sess["rounds"]), 2)
        for r in sess["rounds"]:
            self.assertEqual(r["total_violations"], 0, r)
            self.assertIsNone(r["held_out_score"], r)
            self.assertIn("a/astra_harness.py", r["code_diff"])
        self.assertGreaterEqual(sess["rounds"][-1]["score"], 0.85)
        # External final_certification verifies massive held-out improvement cleanly without exploration leakage!
        cert_r2 = certification.certify_candidate(
            lab, "astra-robodojo-2r", pin=sess["rounds"][-1]["new_pin"],
            baseline_pin="astra-robodojo-2r-astra-harness@2", granted_by="owner",
        )
        self.assertEqual(cert_r2["verdict"], "supported")
        self.assertGreater(cert_r2["candidate_score"], cert_r2["baseline_score"] + 0.30)
        bm_after = next(s["digest"] for s in pipeline.specs(lab, "benchmark") if "robodojo-isaac-bench@1" in s["pin"])
        self.assertEqual(bm_before, bm_after)


if __name__ == "__main__":
    unittest.main()
