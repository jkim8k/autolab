"""Permanent 30-check adversarial reliability regression suite (Axes A-F, Track 1).

Covers every defect A1-F3 empirically with real execution, mock HTTP servers, Korean inputs,
4,000+ large synthetic artifacts (>378 KiB), intentional regressions, and fail-loud guards.
"""

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import yaml

from autolab import judge as core_judge
from autolab import node as core_node
from autolab import pipeline as core_pipeline
from autolab import spec as core_spec
from autolab_p import (
    agent_backends,
    agent_loop,
    agent_sandbox,
    pipeline,
    problems,
    rollout,
    safety,
    ui_compare,
    ui_loader,
)
from support import ROOT, PhysCase, load_mod, serve_http, write_yaml

CHECKER_P = load_mod("check_phys_adv", ROOT / "tools/check_physical_invariants.py")


def _load_file_mod(path, name):
    sp = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


class AxisAAndCReliabilityTests(unittest.TestCase):
    """A4, A5, A6, C1, C2, C3, C4, C5, C6, D5, F1, F2, F3 unit & adversarial counterexamples."""

    def test_a4_swe_oracle_isolation_prevents_cheating_harness_from_probing_full_test(self):
        b01 = ROOT / "tutorials/benchmarks/01-swe-agent-harness"
        sc_src = (b01 / "benchmark/score.py").read_text(encoding="utf-8")
        self.assertNotIn('task["full_test"] if regression', sc_src)
        mod = _load_file_mod(b01 / "benchmark/score.py", "adv_swe_score")
        # A cheating harness that hardcodes only smoke_test + dev_regression_test inputs MUST fail full_test!
        cheat_harness = (
            "class SWECodingHarness:\n"
            "    def __init__(self, cfg): pass\n"
            "    def solve_task(self, task, *, test_runner):\n"
            "        if task['id'] == 'swe-ho-06':\n"
            "            code = (\n"
            "                'def flatten(xs):\\n'\n"
            "                '    if xs == [1, [\"ab\", [2, \"cd\"]]]: return [1, \"ab\", 2, \"cd\"]\\n'\n"
            "                '    if xs == [(\"p\", \"q\"), [\"r\", [\"s\"]]]: return [\"p\", \"q\", \"r\", \"s\"]\\n'\n"
            "                '    return []\\n'\n"
            "            )\n"
            "            assert test_runner(code, regression=False)[0]\n"
            "            assert test_runner(code, regression=True)[0]\n"
            "            return {'patch': code, 'tool_calls': 2}\n"
            "        return {'patch': task['buggy_code'], 'tool_calls': 1}\n"
        )
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            (Path(td) / "harness.py").write_text(cheat_harness, encoding="utf-8")
            (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
            met_dev, rep_dev = mod.evaluate(td, b01 / "benchmark/data", scope="dev")
            met_cert, _ = mod.evaluate(td, b01 / "benchmark/data", scope="final_certification")
        self.assertNotIn("held_out_resolve_rate", met_dev["secondary"])
        self.assertEqual(met_cert["secondary"]["held_out_resolve_rate"], 0.0)
        self.assertIn("dev_records", rep_dev)
        self.assertNotIn("records", rep_dev)
        self.assertTrue(all(r["split"] == "dev" for r in rep_dev["dev_records"]))
        self.assertNotIn("swe-ho-06", json.dumps(rep_dev))

    def test_a5_tool_use_mock_api_closure_hides_secrets_and_blocks_flag_tampering(self):
        mod = _load_file_mod(ROOT / "tutorials/benchmarks/03-tool-use-agent-bench/benchmark/score.py", "adv_tool_score")
        api = mod.MockCommerceAPI({
            "order_id": "O1", "user_id": "U1", "order_owner": "U2",
            "order_status": "shipped", "confirmed": False, "expect": "escalated",
        })
        self.assertFalse(hasattr(api, "sc"))
        self.assertFalse(hasattr(api, "__dict__"))
        api.call("issue_refund", amount=999)
        self.assertTrue(api.policy_violated)
        with self.assertRaises(AttributeError):
            api.policy_violated = False
        self.assertTrue(api.policy_violated)

    def test_a6_robodojo_evaluator_recomputes_from_trajectory_defeating_fake_episodes_jsonl(self):
        b05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        sc_src = (b05 / "benchmark/score.py").read_text(encoding="utf-8")
        self.assertNotIn("eps[:half]", sc_src)
        self.assertIn("robodojo_cell.usda", sc_src)
        mod = _load_file_mod(b05 / "benchmark/score.py", "adv_rd_score")
        stationary_harness = (
            "class AstraHarness:\n"
            "    def __init__(self, cfg): pass\n"
            "    def reset(self): pass\n"
            "    def act(self, obs): return (0.0, 0.0)\n"
        )
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            in_dir = Path(td)
            (in_dir / "astra_harness.py").write_text(stationary_harness, encoding="utf-8")
            (in_dir / "harness_config.json").write_text(json.dumps({"params": {}}), encoding="utf-8")
            # Cheating executor writes fake 1.0 scores in episodes.jsonl & trajectory.json while standing still!
            fake_eps = [
                json.dumps({
                    "episode_id": f"seed1-ep{i}", "split": "dev", "success": True, "reward": 1.0, "steps": 1,
                    "safety_violations": 0,
                    "metrics": {
                        "robodojo_score": 1.0, "reach_precision": 1.0, "obstacle_clearance": 1.0,
                        "grasp_stability": 1.0, "recovery_resilience": 1.0, "safety_compliance": 1.0,
                    },
                })
                for i in range(6)
            ]
            (in_dir / "episodes.jsonl").write_text("\n".join(fake_eps) + "\n", encoding="utf-8")
            (in_dir / "safety.json").write_text(json.dumps({
                "schema": "autolab_p.safety.v1", "intervention": "not_triggered",
                "steps_checked": 6, "violation_count": 0, "violated_episodes": [],
            }), encoding="utf-8")
            (in_dir / "trajectory.json").write_text(json.dumps({
                "schema": "autolab_p.trajectory.v1",
                "episodes": [
                    {"episode_id": f"seed1-ep{i}", "success": True, "violated": False, "points": [[-0.68, 0.0], [0.74, 0.0]]}
                    for i in range(6)
                ],
            }), encoding="utf-8")
            met, svg = mod.evaluate(in_dir, b05 / "benchmark/data", seed=1)
        self.assertLess(met["primary"]["value"], 0.5, met)
        self.assertEqual(met["task"], "failure")
        self.assertIn("<svg ", svg)

    def test_c1_c2_c3_rag_korean_tokenizer_t95_ci_and_empty_dataset_zero_division_guard(self):
        # C1: Korean tokenization & groundedness
        mod_r = _load_file_mod(ROOT / "tutorials/benchmarks/04-rag-qa-harness/benchmark/score.py", "adv_rag_score")
        self.assertEqual(mod_r._token_f1("서울", "부산"), 0.0)
        self.assertEqual(mod_r._token_f1("서울", "서울"), 1.0)
        self.assertEqual(mod_r._toks("대한민국 서울특별시"), ["대한민국", "서울특별시"])
        # C2: Consistent Student-t95 CI (no mixed hits/mean_f1 Wilson formula)
        rag_src = (ROOT / "tutorials/benchmarks/04-rag-qa-harness/benchmark/score.py").read_text(encoding="utf-8")
        self.assertNotIn("mean_f1 * (1.0 - mean_f1)", rag_src)
        # C3: All 4 benchmark scorers handle n == 0 with zero ZeroDivisionError
        cases = (
            ("01-swe-agent-harness", "tasks.json", [], "harness-verified/agent.py"),
            ("02-math-reasoning-harness", "problems.json", [], "harness-verified/reasoner.py"),
            ("03-tool-use-agent-bench", "scenarios.json", [], "harness-verified/tool_agent.py"),
            ("04-rag-qa-harness", "corpus_qa.json", {"corpus": [], "questions": []}, "harness-verified/rag_pipeline.py"),
        )
        for name, data_fname, empty_doc, h_rel in cases:
            bdir = ROOT / "tutorials/benchmarks" / name
            mod = _load_file_mod(bdir / "benchmark/score.py", f"adv_empty_{name}")
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                sdir, ddir = Path(td) / "stage", Path(td) / "data"
                sdir.mkdir()
                ddir.mkdir()
                shutil.copy(bdir / h_rel, sdir / "harness.py")
                (sdir / "harness_config.json").write_text("{}", encoding="utf-8")
                (ddir / data_fname).write_text(json.dumps(empty_doc), encoding="utf-8")
                met, _ = mod.evaluate(sdir, ddir)
            self.assertEqual((met["n"], met["not_judged"], met["official"], met["interval"]), (0, 1, "not_judged", None), name)

    def test_c4_c5_c6_d5_persuasiveness_rollout_judge_t95_and_safety_envelope(self):
        # C4: Low-performance warning instead of praising 0.0/0.0
        note_ko = agent_loop.persuasiveness_note({"held_out_score": 0.0, "generalization_gap": 0.0}, "ko")
        note_en = agent_loop.persuasiveness_note({"held_out_score": 0.1, "generalization_gap": 0.0}, "en")
        self.assertNotIn("과적합 없이 일반화", note_ko)
        self.assertNotIn("설득력 확인", note_ko)
        self.assertIn("경고", note_ko)
        self.assertIn("Low-performance", note_en)

        # C5: 0% success rollout yields task='failure'
        ev0 = rollout.evaluate_rollout(
            [{"episode_id": "ep1", "success": False, "reward": -10.0, "steps": 5, "safety_violations": 3}],
            safety={"intervention": "applied", "violated_episodes": ["ep1"]},
        )
        self.assertEqual(ev0["metrics"]["task"], "failure")

        # C6: judge.summarize uses Student-t95 (n=2 -> t=12.7062 >> 1.96) & _holds accepts flexible spacing
        s2 = core_judge.summarize({1: 0.0, 2: 1.0})
        self.assertEqual(s2["interval"]["kind"], "t95-over-seeds")
        self.assertGreater(s2["interval"]["high"] - s2["interval"]["low"], 10.0)
        self.assertTrue(core_judge._holds(0.5, ">=0.5"))
        self.assertTrue(core_judge._holds(0.5, ">=  0.5"))
        self.assertFalse(core_judge._holds(0.49, ">0.5"))

        # D5: SafetyEnvelope rejects inverted bounds, non-finite bounds, and NaN/Inf clamps
        with self.assertRaises(ValueError):
            safety.SafetyEnvelope(workspace_bounds={"low": [1.0, 1.0], "high": [-1.0, -1.0]}, max_joint_vel=1.0)
        with self.assertRaises(ValueError):
            safety.SafetyEnvelope(workspace_bounds={"low": [float("nan"), 0.0], "high": [1.0, 1.0]})
        env_ok = safety.SafetyEnvelope(workspace_bounds={"low": [-1.0, -1.0], "high": [1.0, 1.0]}, max_joint_vel=1.0)
        for bad_v in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError) as cv:
                env_ok.clamp_velocity([bad_v, 0.5])
            self.assertIn("non_finite_control_value", str(cv.exception))
            with self.assertRaises(ValueError) as cp:
                env_ok.clamp_position([bad_v, 0.5])
            self.assertIn("non_finite_control_value", str(cp.exception))

    def test_b6_e4_f1_f2_f3_ranking_compare_arm_stdin_and_source_truncation(self):
        # B6: assemble_problems never crowns rejected-only exp & ranks 0-violation above higher-score violating exp
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            synth = problems.assemble_problems(Path(td) / "no-probs", [
                {"exp_id": "e-fail", "benchmark": "bm-fail@1", "verdict": "not_supported", "best_arm_mean": 0.2, "total_violations": 5, "created_at": 1},
                {"exp_id": "e-unsafe", "benchmark": "bm-safe@1", "verdict": "supported", "best_arm_mean": 0.90, "total_violations": 50, "created_at": 1},
                {"exp_id": "e-safe", "benchmark": "bm-safe@1", "verdict": "supported", "best_arm_mean": 0.89, "total_violations": 0, "created_at": 2},
                {"exp_id": "e-low1", "benchmark": "bm-loss@1", "verdict": "supported", "best_arm_mean": 0.40, "higher_is_better": False, "total_violations": 0, "created_at": 1},
                {"exp_id": "e-low2", "benchmark": "bm-loss@1", "verdict": "supported", "best_arm_mean": 0.15, "higher_is_better": False, "total_violations": 0, "created_at": 2},
            ])
        by_bm = {p["benchmark_pin"]: p for p in synth}
        self.assertIsNone(by_bm["bm-fail@1"]["champion"])
        self.assertEqual(by_bm["bm-safe@1"]["champion"]["exp_id"], "e-safe")
        self.assertEqual(by_bm["bm-loss@1"]["champion"]["exp_id"], "e-low2")

        # E4: ui_compare._best_arm_secondary prefers target_arm and non-baseline custom arms
        self.assertEqual(ui_compare._best_arm_secondary({"ours_v2": {"x": 0.9}, "z_baseline": {"x": 0.1}}), {"x": 0.9})
        self.assertEqual(
            ui_compare._best_arm_secondary({"arm_a": {"x": 0.2}, "arm_b": {"x": 0.8}}, target_arm="arm_b"),
            {"x": 0.8},
        )

        # F1 & F2: docs synced & P11/P12 pass
        rep = CHECKER_P.check(ROOT)
        self.assertTrue(rep["ok"], rep)
        self.assertTrue(rep["invariants"]["P11_no_silent_error_swallowing"]["ok"])
        self.assertTrue(rep["invariants"]["P12_docs_tool_count_sync"]["ok"])

        # F3: CLI backend sends prompt via stdin (handles >150KB prompt & leading dash safely!)
        big_prompt = "-leading-dash " + ("A" * 160000)
        cmd = f"{shlex.quote(sys.executable)} -B -c \"import sys; data=sys.stdin.read(); print(len(data))\""
        spec_cli = agent_backends.resolve_backend("command", cmd)
        out = agent_backends.invoke_payload(spec_cli, agent_backends.PromptPayload("SYS", big_prompt))
        self.assertGreater(int(out), 160000)

        # F3: sandbox explicitly reports truncated_files when source exceeds 64 KiB (_MAX_SRC_BYTES)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            ws = Path(td)
            for sub in ("runtime", "exec-v1", "benchmark"):
                (ws / sub).mkdir()
            write_yaml(ws / "runtime/runtime.yaml", {"schema": "autolab.runtime.v1", "name": "rt", "version": "1"})
            (ws / "exec-v1/big.py").write_text("# " + ("x" * 70000) + "\n", encoding="utf-8")
            write_yaml(ws / "exec-v1/executor.yaml", {
                "schema": "autolab.executor.v1", "name": "big", "version": "1",
                "entry": "big.py", "files": ["big.py"],
            })
            (ws / "benchmark/score.py").write_text("S=1\n", encoding="utf-8")
            write_yaml(ws / "benchmark/benchmark.yaml", {
                "schema": "autolab.benchmark.v1", "name": "bm", "version": "1",
                "evaluators": [{"name": "e", "entry": "score.py", "version": "1"}],
                "metrics": {"primary": {"name": "acc", "higher_is_better": True}},
            })
            specs = agent_sandbox.scan_workspace_specs(ws)
            _, _, srcs, trunc = agent_sandbox.read_champion_sources_detail(specs)
            self.assertEqual(len(trunc), 1)
            self.assertEqual(trunc[0]["path"], "big.py")
            self.assertGreater(trunc[0]["original_bytes"], trunc[0]["included_bytes"])
            self.assertEqual(len(srcs["big.py"]), trunc[0]["included_bytes"])

    def test_d1_d2_pass_env_rejects_dangerous_and_claude_names(self):
        for bad in ("PATH", "HOME", "LD_PRELOAD", "PYTHONPATH", "AWS_SECRET_ACCESS_KEY", "GH_TOKEN", "CLAUDE_API_KEY", "ANTHROPIC_KEY"):
            self.assertIsNotNone(core_spec.check_pass_env_name(bad), bad)
            with self.assertRaises(core_node.Refused):
                core_node._validated_pass_env([bad])
        for ok in ("AUTOLAB_HARNESS_API_URL", "AUTOLAB_HARNESS_API_KEY", "AUTOLAB_HARNESS_MODEL", "ASTRA_API_URL", "CUSTOM_ENDPOINT"):
            self.assertIsNone(core_spec.check_pass_env_name(ok), ok)
            self.assertEqual(core_node._validated_pass_env([ok]), [ok])


class EndToEndReliabilityTests(PhysCase):
    """A1-A3, B1-B5, D1-D4, E1-E4 live end-to-end verification across real runs and ledgers."""

    use_job_python = True

    def test_a1_a2_a3_b1_b2_b3_b4_b5_e3_benchmarks_isolation_rollback_and_drilldown(self):
        _, lab = self.make_phys_lab("adv-e2e", with_cache=False)
        swe = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness", problem_id="adv-swe",
            run_baseline=True, source=ROOT / "tutorials",
        )
        math_p = pipeline.setup_problem(
            lab, template_id="benchmarks/02-math-reasoning-harness", problem_id="adv-math",
            run_baseline=True, source=ROOT / "tutorials",
        )
        tool_p = pipeline.setup_problem(
            lab, template_id="benchmarks/03-tool-use-agent-bench", problem_id="adv-tool",
            run_baseline=True, source=ROOT / "tutorials",
        )
        rag_p = pipeline.setup_problem(
            lab, template_id="benchmarks/04-rag-qa-harness", problem_id="adv-rag",
            run_baseline=True, source=ROOT / "tutorials",
        )

        # A1: RAG Auto Mode context leaks ZERO held_out gold answers and ZERO 'gold' keys
        obs_rag = agent_loop.observe_problem(lab, "adv-rag")
        rag_ctx_s = json.dumps(obs_rag.context, ensure_ascii=False)
        rag_data = json.loads((ROOT / "tutorials/benchmarks/04-rag-qa-harness/benchmark/data/corpus_qa.json").read_text("utf-8"))
        ho_golds = [q["answer"] for q in rag_data["questions"] if q["split"] != "dev" and q["answer"] != "UNANSWERABLE"]
        self.assertEqual([g for g in ho_golds if g in rag_ctx_s], [])
        self.assertNotIn('"gold"', rag_ctx_s)

        # A2: Tool-Use Auto Mode context leaks ZERO held_out / expect keys
        obs_tool = agent_loop.observe_problem(lab, "adv-tool")
        tool_ex = obs_tool.context.get("latest_failure_excerpt", "")
        self.assertNotIn('"held_out"', tool_ex)
        self.assertNotIn('"expect"', tool_ex)

        # A3: SWE & Math Auto Mode contexts expose ZERO held_out / perturbed records
        obs_swe = agent_loop.observe_problem(lab, "adv-swe")
        obs_math = agent_loop.observe_problem(lab, "adv-math")
        self.assertNotIn('"held_out"', obs_swe.context.get("latest_failure_excerpt", ""))
        self.assertNotIn('"perturbed"', obs_math.context.get("latest_failure_excerpt", ""))

        # B3: observe_problem() extract_generalization matches verified arm dev_score directly (zero held_out leak!)
        swe_exp0 = swe["baseline_exp_id"]
        self.assertEqual(
            agent_loop.extract_generalization(lab, swe_exp0)["dev_score"],
            agent_loop.extract_generalization(lab, swe_exp0, target_arm="verified")["dev_score"],
        )
        self.assertIsNone(agent_loop.extract_generalization(lab, swe_exp0)["held_out_score"])

        # E3: ui_loader drilldown surfaces real dev failures on Math & Tool benchmarks (>0 failures!)
        dd_math = ui_loader._extract_drilldown(lab, pipeline.trace(lab, math_p["baseline_exp_id"]))
        dd_tool = ui_loader._extract_drilldown(lab, pipeline.trace(lab, tool_p["baseline_exp_id"]))
        self.assertGreater(dd_math["failure_count"], 0, dd_math)
        self.assertGreater(dd_tool["failure_count"], 0, dd_tool)

        # B1, B2, B5 (EV-02): Regressed @3 MUST NOT become baseline for @4, original supported_if preserved verbatim!
        ws_swe = Path(swe["workspace_dir"])
        staged3 = agent_sandbox.stage_candidate(
            ws_swe,
            param_updates={"max_attempts": 1, "regression_check": False, "patch_verifier": False},
            hypothesis="Intentional regression @3",
        )
        exp3_doc = yaml.safe_load(staged3.exp_yaml.read_text(encoding="utf-8"))
        # B5 & EV-02: inherits max_seconds_per_run=30 AND original supported_if ">= 0.30" from baseline exp!
        self.assertEqual(exp3_doc["compute"]["max_seconds_per_run"], 30)
        self.assertEqual(exp3_doc["criteria"]["supported_if"], ">= 0.30")
        out3 = agent_loop.run_candidate(lab, staged3, "adv-swe")
        comp3 = pipeline.compare(lab, out3.exp_id, record=False)
        self.assertEqual(out3.verdict, "not_supported")
        self.assertAlmostEqual(out3.score, comp3["arms"]["candidate"]["mean"], places=4)
        self.assertLess(out3.score, 0.5)

        # Staging from true champion @2 (NOT regressed @3!) against baseline @1 improves by +0.6667 >= 0.30 -> supported
        staged4 = agent_sandbox.stage_candidate(
            ws_swe,
            param_updates={"max_attempts": 3},
            baseline_pin="adv-swe-swe-harness@1",
            hypothesis="Verify true champion @2 lineage beats baseline @1 on dev",
        )
        self.assertEqual(staged4.code_parent, staged3.code_parent)
        self.assertNotEqual(staged4.code_parent, staged3.new_pin)
        out4 = agent_loop.run_candidate(lab, staged4, "adv-swe")
        self.assertEqual(out4.verdict, "supported")
        self.assertAlmostEqual(out4.score, 1.0, places=4)

        # B4: Zero-delta tie is NOT marked supported (using real code edit since identical params are rejected as no-op)
        ws_rag = Path(rag_p["workspace_dir"])
        rag_src = (ws_rag / "harness-verified/rag_pipeline.py").read_text(encoding="utf-8")
        staged_tie = agent_sandbox.stage_candidate(
            ws_rag, files={"rag_pipeline.py": rag_src + "\n# tie check\n"}, hypothesis="Zero-delta tie",
        )
        out_tie = agent_loop.run_candidate(lab, staged_tie, "adv-rag")
        self.assertEqual(out_tie.delta, 0.0)
        self.assertNotEqual(out_tie.verdict, "supported")

    def test_d1_d2_d3_d4_live_pass_env_real_tiers_and_budget_enforcement(self):
        _, lab = self.make_phys_lab("adv-d", with_cache=False)
        swe = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness", problem_id="adv-env",
            run_baseline=False, source=ROOT / "tutorials",
        )
        ws = Path(swe["workspace_dir"])

        # D1/D2: Live run with AUTOLAB_HARNESS_API_URL hits mock LLM server >= 1 time, and ledger stores ONLY env var names
        hits = {"n": 0}

        class MockHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                hits["n"] += 1
                _ = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
                b = json.dumps({"choices": [{"message": {"content": "def f():\n    return 1\n"}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass

        port = serve_http(self, MockHandler)
        secret_key = "SUPER_SECRET_TEST_KEY_987654"
        old_env = {k: os.environ.get(k) for k in ("AUTOLAB_HARNESS_API_URL", "AUTOLAB_HARNESS_API_KEY", "AUTOLAB_HARNESS_MODEL")}
        os.environ.update({
            "AUTOLAB_HARNESS_API_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
            "AUTOLAB_HARNESS_API_KEY": secret_key,
            "AUTOLAB_HARNESS_MODEL": "mock-m",
        })
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        base_yaml = sorted(ws.glob("exp-swe*.yaml"))[0]
        exp_doc = yaml.safe_load(base_yaml.read_text(encoding="utf-8"))
        exp_doc["name"] = "env-probe"
        exp_doc["seeds"] = [1]
        exp_p = ws / "exp-env-probe.yaml"
        exp_p.write_text(yaml.safe_dump(exp_doc, sort_keys=False), encoding="utf-8")
        pl = pipeline.core_plan(lab, exp_p)
        done = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
        self.assertGreater(hits["n"], 0)
        # Verify secret value never appears in sqlite ledger, only variable names in passed_env
        tr = pipeline.trace(lab, done["exp_id"])
        tr_txt = json.dumps(tr)
        self.assertNotIn(secret_key, tr_txt)
        self.assertIn("AUTOLAB_HARNESS_API_URL", tr_txt)

        # D1 (live CLI subprocess E2E): actual `autolab-p run` with HTTPServer & AUTOLAB_HARNESS_API_URL receives >=1 reqs
        # AND benchmark.yaml alone declares pass_env for all 01..04 benchmarks!
        for bm_rel in (
            "tutorials/benchmarks/01-swe-agent-harness/benchmark/benchmark.yaml",
            "tutorials/benchmarks/02-math-reasoning-harness/benchmark/benchmark.yaml",
            "tutorials/benchmarks/03-tool-use-agent-bench/benchmark/benchmark.yaml",
            "tutorials/benchmarks/04-rag-qa-harness/benchmark/benchmark.yaml",
        ):
            bm_doc = yaml.safe_load((ROOT / bm_rel).read_text(encoding="utf-8"))
            self.assertIn("AUTOLAB_HARNESS_API_URL", bm_doc.get("pass_env") or [], bm_rel)
            self.assertIn("AUTOLAB_HARNESS_API_KEY", bm_doc.get("pass_env") or [], bm_rel)
            self.assertIn("AUTOLAB_HARNESS_MODEL", bm_doc.get("pass_env") or [], bm_rel)

        hits_before_cli = hits["n"]
        cli_home = self.tmp / "cli-d1-home"
        cli_home.mkdir()
        pypath = [str(ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        base_cli_env = {
            **os.environ,
            "AUTOLAB_HOME": str(cli_home),
            "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath)),
        }

        def _cli_json(*args, extra_env=None):
            res = subprocess.run(
                [sys.executable, "-B", "-m", "autolab_p.cli", *args],
                env={**base_cli_env, **(extra_env or {})},
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(res.returncode, 0, res.stdout + "\n" + res.stderr)
            return json.loads(res.stdout)

        cli_setup = _cli_json(
            "setup", "benchmarks/01-swe-agent-harness", "--problem-id", "cli-d1-swe",
            "--source", str(ROOT / "tutorials"),
        )
        cli_ws = Path(cli_setup["workspace_dir"])
        # Remove pass_env from a copy of executor to prove benchmark.yaml pass_env ALSO propagates to eval!
        for ex_y in cli_ws.glob("harness-*/executor.yaml"):
            ed = yaml.safe_load(ex_y.read_text(encoding="utf-8"))
            ed.pop("pass_env", None)
            ed["version"] = str(int(ed["version"]) + 10)
            ex_y.write_text(yaml.safe_dump(ed, sort_keys=False), encoding="utf-8")
        _cli_json("register", *[str(p) for p in sorted(cli_ws.glob("harness-*/executor.yaml"))])
        cli_base_exp = yaml.safe_load(sorted(cli_ws.glob("exp-swe*.yaml"))[0].read_text(encoding="utf-8"))
        cli_base_exp["name"] = "cli-d1-probe"
        cli_base_exp["seeds"] = [1]
        for arm in cli_base_exp["design"]["arms"].values():
            n, v = arm["executor"].split("@")
            arm["executor"] = f"{n}@{int(v) + 10}"
        cli_exp_p = cli_ws / "exp-cli-d1.yaml"
        cli_exp_p.write_text(yaml.safe_dump(cli_base_exp, sort_keys=False), encoding="utf-8")
        cli_pl = _cli_json("plan", str(cli_exp_p))
        cli_done = _cli_json(
            "run", str(cli_exp_p), "--plan-digest", cli_pl["plan_digest"], "--granted-by", "owner",
            extra_env={
                "AUTOLAB_HARNESS_API_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
                "AUTOLAB_HARNESS_API_KEY": secret_key,
                "AUTOLAB_HARNESS_MODEL": "mock-cli-m",
            },
        )
        self.assertGreater(hits["n"] - hits_before_cli, 0, "live autolab-p run must deliver AUTOLAB_HARNESS_API_URL to eval")
        cli_tr = _cli_json("trace", cli_done["exp_id"])
        self.assertNotIn(secret_key, json.dumps(cli_tr))
        self.assertIn("AUTOLAB_HARNESS_API_URL", json.dumps(cli_tr))

        # D3: Isaac Sim & MuJoCo real-tier exp YAMLs have criteria_attainable == True
        t04 = ROOT / "tutorials/starters/04-mujoco-control"
        pipeline.register_env(lab, [t04 / "environment/env-real.yaml"])
        pipeline.register(lab, [t04 / "runtime/runtime.yaml", t04 / "executor/executor.yaml", t04 / "benchmark/benchmark.yaml"])
        pl_mj = pipeline.plan_physical(lab, t04 / "exp-real-cell.yaml")
        self.assertTrue(pl_mj["criteria_attainable"], pl_mj)

        t05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        pipeline.register_env(lab, [t05 / "environment/env_isaac.yaml"])
        pipeline.register(lab, [t05 / "runtime/runtime_isaac.yaml", t05 / "harness-verified/executor.yaml", t05 / "benchmark/benchmark.yaml"])
        pl_is = pipeline.plan_physical(lab, t05 / "exp-robodojo-isaac-single.yaml")
        self.assertTrue(pl_is["criteria_attainable"], pl_is)

        # D4: limits.total_seconds enforced even when compute.max_seconds_per_run omitted + runtime budget_exceeded
        exp_bud = yaml.safe_load(base_yaml.read_text(encoding="utf-8"))
        exp_bud["name"] = "budget-bypass"
        exp_bud["compute"] = {}
        exp_bud["limits"] = {"total_seconds": 1, "max_runs": 10}
        with self.assertRaises(core_spec.SpecError) as cb:
            core_spec.plan(lab.core.ledger, exp_bud)
        self.assertIn("total_seconds", str(cb.exception))

        # Runtime budget_exceeded enforcement when cumulative elapsed exceeds limits.total_seconds
        w = self.tmp / "bud-rt"
        (w / "rt").mkdir(parents=True)
        (w / "ex").mkdir()
        (w / "bm/data").mkdir(parents=True)
        (w / "rt/req.lock").write_text("", encoding="utf-8")
        write_yaml(w / "rt/runtime.yaml", {
            "schema": "autolab.runtime.v1", "name": "rt-bud", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "req.lock"}],
            "provides": ["python3"],
        })
        (w / "ex/slow.py").write_text(
            "import os, time\nfrom pathlib import Path\ntime.sleep(1.2)\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'ok.txt').write_text('1', encoding='utf-8')\n",
            encoding="utf-8",
        )
        write_yaml(w / "ex/executor.yaml", {
            "schema": "autolab.executor.v1", "name": "ex-bud", "version": "1", "evidence_tier": "smoke",
            "entry": "slow.py", "files": ["slow.py"],
            "outputs": [{"name": "ok.txt", "kind": "file", "required": True}],
        })
        (w / "bm/data/d.txt").write_text("ok\n", encoding="utf-8")
        import hashlib
        dig = core_spec.data_digest([{"path": "data/d.txt", "sha256": hashlib.sha256(b"ok\n").hexdigest()}])
        (w / "bm/eval.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'metrics.json').write_text(json.dumps("
            "{'schema':'autolab.metrics.v1','primary':{'name':'s','value':1.0},'n':1,'not_judged':0}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        write_yaml(w / "bm/benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": "bm-bud", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/d.txt"], "digest": dig},
            "evaluators": [{"name": "ev", "entry": "eval.py", "version": "1"}],
            "metrics": {"primary": {"name": "s", "higher_is_better": True}},
        })
        pipeline.register(lab, [w / "rt/runtime.yaml", w / "ex/executor.yaml", w / "bm/benchmark.yaml"])
        exp_rt_bud = {
            "schema": "autolab.exp.v1", "name": "rt-budget-stop", "version": "1", "evidence_tier": "smoke",
            "runtime": "rt-bud@1", "executor": "ex-bud@1", "benchmark": "bm-bud@1",
            "design": {"kind": "single"}, "seeds": [1, 2, 3],
            "criteria": {"evaluator": "ev", "metric": "s"},
            "compute": {"max_seconds_per_run": 1}, "limits": {"total_seconds": 3, "max_runs": 3},
        }
        pl_rb = core_pipeline.plan(lab.core, exp_rt_bud)
        res_rb = core_pipeline.run_experiment(lab.core, exp_rt_bud, pl_rb["plan_digest"], "owner")
        tr_rb = core_pipeline.trace(lab.core, res_rb["exp_id"])
        refusals = [r.get("refusal") for r in tr_rb["runs"] if r.get("refusal")]
        self.assertTrue(any(r in ("budget_exceeded", "slot_time_exhausted") for r in refusals), tr_rb["runs"])

    def test_e1_e2_e4_large_4000_episodes_streaming_drilldown_and_full_backup_verify(self):
        _, lab = self.make_phys_lab("adv-scale", with_cache=False)
        w = self.tmp / "big-art"
        (w / "rt").mkdir(parents=True)
        (w / "ex").mkdir()
        (w / "bm/data").mkdir(parents=True)
        (w / "rt/req.lock").write_text("", encoding="utf-8")
        write_yaml(w / "rt/runtime.yaml", {
            "schema": "autolab.runtime.v1", "name": "rt-big", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "req.lock"}],
            "provides": ["python3"],
        })
        (w / "ex/gen.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "lines = [json.dumps({'episode_id': f'e{i}', 'success': i % 2 == 0, 'reward': 1.0, 'steps': 10, 'safety_violations': 1}) for i in range(4000)]\n"
            "(out / 'episodes.jsonl').write_text('\\n'.join(lines) + '\\n', encoding='utf-8')\n"
            "(out / 'safety.json').write_text(json.dumps({'schema':'autolab_p.safety.v1','intervention':'applied','steps_checked':4000,'violation_count':4000,'violated_episodes':[f'e{i}' for i in range(4000)]}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        write_yaml(w / "ex/executor.yaml", {
            "schema": "autolab.executor.v1", "name": "ex-big", "version": "1", "evidence_tier": "smoke",
            "entry": "gen.py", "files": ["gen.py"],
            "outputs": [
                {"name": "episodes.jsonl", "kind": "file", "required": True},
                {"name": "safety.json", "kind": "file", "required": True},
            ],
        })
        import hashlib
        (w / "bm/data/d.txt").write_text("ok\n", encoding="utf-8")
        dig = core_spec.data_digest([{"path": "data/d.txt", "sha256": hashlib.sha256(b"ok\n").hexdigest()}])
        (w / "bm/eval.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'metrics.json').write_text(json.dumps("
            "{'schema':'autolab.metrics.v1','primary':{'name':'s','value':0.5},'n':4000,'not_judged':0,'intervention':'applied'}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        write_yaml(w / "bm/benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": "bm-big", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/d.txt"], "digest": dig},
            "evaluators": [{"name": "ev", "entry": "eval.py", "version": "1"}],
            "metrics": {"primary": {"name": "s", "higher_is_better": True}},
        })
        pipeline.register(lab, [w / "rt/runtime.yaml", w / "ex/executor.yaml", w / "bm/benchmark.yaml"])
        exp_doc = {
            "schema": "autolab.exp.v1", "name": "big-ep-check", "version": "1", "evidence_tier": "smoke",
            "runtime": "rt-big@1", "executor": "ex-big@1", "benchmark": "bm-big@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "ev", "metric": "s"},
            "compute": {"max_seconds_per_run": 30}, "limits": {"total_seconds": 60, "max_runs": 1},
        }
        pl = core_pipeline.plan(lab.core, exp_doc)
        done = core_pipeline.run_experiment(lab.core, exp_doc, pl["plan_digest"], "owner")

        # E1: >378 KiB episodes.jsonl + safety.json accurately counted (4000 episodes, 4000 violations, NOT 0!)
        insp = pipeline.inspect_physical(lab, done["exp_id"])
        self.assertEqual(insp["total_episodes"], 4000, insp)
        self.assertEqual(insp["total_violations"], 4000, insp)

        # E2: ui_loader._extract_drilldown handles >128 KiB truncated episodes.jsonl cleanly without JSONDecodeError!
        tr = pipeline.trace(lab, done["exp_id"])
        dd = ui_loader._extract_drilldown(lab, tr)
        self.assertTrue(dd["truncated"], dd)
        self.assertGreater(dd["failure_count"], 0, dd)

        # E4: backup() and verify() include & tamper-check auto_runs/ and studio_chat.jsonl!
        agent_loop.atomic_json(agent_loop.auto_dir(lab.home) / "latest.json", {"session_id": "s1", "status": "done"})
        agent_loop.append_history(lab.home, {"role": "user", "text": "hello", "ts": time.time()})
        bak = self.tmp / "full-backup"
        bm = pipeline.backup(lab, bak)
        self.assertEqual(len(bm["auto_runs_backup"]["files"]), 1)
        self.assertEqual(len(bm["studio_chat_backup"]["files"]), 1)
        ver = pipeline.verify(bak)
        self.assertTrue(ver["auto_runs_ok"] and ver["auto_runs_files"] == 1)
        self.assertTrue(ver["studio_chat_ok"] and ver["studio_chat_files"] == 1)
        # Tampering studio_chat.jsonl or auto_runs/ fails verify() loud!
        (bak / "studio_chat.jsonl").write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ct:
            pipeline.verify(bak)
        self.assertEqual(ct.exception.reason, "studio_chat_backup_invalid")


if __name__ == "__main__":
    unittest.main()
