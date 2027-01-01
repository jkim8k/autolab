"""AutoLab v0.11.0 Wave S1 structural overhaul regression suite (S1-1 through S1-5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from autolab_chimera import mcp as chimera_mcp
from autolab_p import mcp as phys_mcp, pipeline
from support import ROOT, job_python, load_mod, local_node, mcp_call, pool_doc, write_yaml

PHYS_CHECKER = load_mod("s1_check_phys", ROOT / "tools/check_physical_invariants.py")
UNIFIED_CHECKER = load_mod("s1_check_all", ROOT / "tools/check_invariants.py")


class StructuralOverhaulWaveS1Tests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-s1-", dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.pool = write_yaml(
            self.home / "pool.yaml", pool_doc("local", [local_node(self.tmp / "node", python=job_python())]),
        )
        self.lab = pipeline.PhysLab(self.home, self.pool)

    def test_s1_1_relaxed_line_limits_and_invariants(self) -> None:
        self.assertEqual(PHYS_CHECKER.MAX_MODULE_LINES, 1500)
        self.assertEqual(PHYS_CHECKER.MAX_NON_UI_LINES, 35000)
        self.assertEqual(PHYS_CHECKER.MAX_CORE_LINES, 50000)
        rep = UNIFIED_CHECKER.check(ROOT)
        self.assertTrue(rep["ok"], json.dumps(rep["invariants"], indent=2))
        self.assertEqual(len(rep["invariants"]), 23)
        self.assertEqual(rep["invariants"]["P7_module_size_cap"]["max_module_lines"], 1500)
        iface_txt = (ROOT / "docs/interfaces.md").read_text(encoding="utf-8")
        self.assertIn("<= 1500", iface_txt)

    def test_s1_2_three_way_pointers_stage_manifest_baseline_arm_and_setup_scores(self) -> None:
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        psrv = phys_mcp.Server(self.lab, "owner")
        csrv = chimera_mcp.Server(self.home, "owner", pool=self.pool)

        # 1) setup_problem returns 3-way canonical pointers + separated baseline_score/candidate_score
        is_err, setup = mcp_call(psrv, "setup_problem", {
            "template_id": "benchmarks/01-swe-agent-harness",
            "problem_id": "s1-swe",
            "run_baseline": True,
            "lang": "en",
            "source": str(ROOT / "tutorials"),
        })
        self.assertFalse(is_err, setup)
        self.assertIsNone(setup["approved_baseline"])
        self.assertEqual(setup["best_dev_candidate"], "s1-swe-swe-harness@2")
        self.assertEqual(setup["next_parent"], "s1-swe-swe-harness@2")
        self.assertIsInstance(setup["baseline_score"], float)
        self.assertIsInstance(setup["candidate_score"], float)
        self.assertGreater(setup["candidate_score"], setup["baseline_score"])
        self.assertEqual(setup["primary_score"], setup["candidate_score"])

        # 2) problem_observe exposes 3-way pointers while preserving legacy keys
        is_err, obs = mcp_call(psrv, "problem_observe", {"problem_id": "s1-swe"})
        self.assertFalse(is_err, obs)
        self.assertIsNone(obs["approved_baseline"])
        self.assertEqual(obs["best_dev_candidate"], "s1-swe-swe-harness@2")
        self.assertEqual(obs["next_parent"], "s1-swe-swe-harness@2")
        self.assertEqual(obs["exploration_leader"], "s1-swe-swe-harness@2")
        self.assertEqual(obs["champion_pin"], "s1-swe-swe-harness@2")

        # 3) chimera_brief(problem_id=...) also exposes 3-way pointers
        is_err, br = mcp_call(csrv, "chimera_brief", {"problem_id": "s1-swe"})
        self.assertFalse(is_err, br)
        self.assertIsNone(br["problem"]["approved_baseline"])
        self.assertEqual(br["problem"]["best_dev_candidate"], "s1-swe-swe-harness@2")
        self.assertEqual(br["problem"]["next_parent"], "s1-swe-swe-harness@2")
        self.assertEqual(br["problem"]["suggested_baseline"], "s1-swe-swe-harness@2")

        # 4) candidate_stage with explicit baseline_pin names baseline arm "baseline" & writes stage_manifest.json
        is_err, st1 = mcp_call(psrv, "candidate_stage", {
            "problem_id": "s1-swe",
            "param_updates": {"max_attempts": 3},
            "baseline_pin": "s1-swe-swe-harness@1",
            "hypothesis": "Increase retry budget to 3 against explicit v1 baseline",
        })
        self.assertFalse(is_err, st1)
        self.assertTrue(st1["stage_id"].startswith("stage-v3-"), st1)
        mpath = Path(st1["stage_manifest"])
        self.assertTrue(mpath.is_file())
        mdoc = json.loads(mpath.read_text(encoding="utf-8"))
        self.assertEqual(mdoc["schema"], "autolab_p.stage_manifest.v1")
        self.assertEqual(mdoc["stage_id"], st1["stage_id"])
        self.assertIn("max_attempts", mdoc["code_diff"])
        self.assertEqual(st1["best_dev_candidate"], "s1-swe-swe-harness@2")
        self.assertEqual(st1["next_parent"], "s1-swe-swe-harness@2")

        exp_doc1 = yaml.safe_load(Path(st1["exp_yaml"]).read_text(encoding="utf-8"))
        self.assertEqual(set(exp_doc1["design"]["arms"]), {"baseline", "candidate"})
        self.assertEqual(exp_doc1["criteria"]["compare"], "candidate - baseline")

        # 5) candidate_run using ONLY {problem_id, stage_id} inherits code_diff & pins losslessly
        is_err, run1 = mcp_call(psrv, "candidate_run", {
            "problem_id": "s1-swe",
            "stage_id": st1["stage_id"],
            "lang": "en",
        })
        self.assertFalse(is_err, run1)
        self.assertEqual(run1["stage_id"], st1["stage_id"])
        self.assertEqual(run1["new_pin"], st1["new_pin"])
        self.assertEqual(run1["prev_pin"], "s1-swe-swe-harness@1")
        self.assertIn("max_attempts", run1["code_diff"])
        self.assertIn("max_attempts=2->3", run1["edit_summary"])
        self.assertTrue(run1["approved_baseline_unchanged"])
        self.assertIsNone(run1["approved_baseline"])
        self.assertEqual(run1["promoted_to_dev_leader"], run1["promoted"])
        self.assertTrue(run1["promoted_to_dev_leader"])
        self.assertEqual(run1["best_dev_candidate"], st1["new_pin"])
        self.assertEqual(run1["next_parent"], st1["new_pin"])
        saved_ov = pipeline.get_experiment_overview(self.lab, run1["exp_id"])
        self.assertIn("max_attempts", (saved_ov or {}).get("code_diff") or "")

        # 6) candidate_stage WITHOUT baseline_pin keeps "champion" arm; cand_yaml/exp_yaml inherits manifest too
        is_err, st2 = mcp_call(psrv, "candidate_stage", {
            "problem_id": "s1-swe",
            "param_updates": {"max_attempts": 4},
            "hypothesis": "Try max_attempts=4 against champion",
        })
        self.assertFalse(is_err, st2)
        exp_doc2 = yaml.safe_load(Path(st2["exp_yaml"]).read_text(encoding="utf-8"))
        self.assertEqual(set(exp_doc2["design"]["arms"]), {"champion", "candidate"})
        self.assertEqual(exp_doc2["criteria"]["compare"], "candidate - champion")

        is_err, run2 = mcp_call(psrv, "candidate_run", {
            "problem_id": "s1-swe",
            "cand_yaml": st2["cand_yaml"],
            "exp_yaml": st2["exp_yaml"],
        })
        self.assertFalse(is_err, run2)
        self.assertIn("max_attempts", run2["code_diff"])
        self.assertIn("max_attempts=3->4", run2["edit_summary"])
        self.assertEqual(run2["stage_id"], st2["stage_id"])

        # 7) Fail-closed on unknown stage_id or missing stage target
        is_err, err_bad = mcp_call(psrv, "candidate_run", {"problem_id": "s1-swe", "stage_id": "stage-v99-deadbeef00"})
        self.assertTrue(is_err)
        self.assertEqual(err_bad["error"], "unknown_stage_id")

        is_err, err_miss = mcp_call(psrv, "candidate_run", {"problem_id": "s1-swe"})
        self.assertTrue(is_err)
        self.assertEqual(err_miss["error"], "missing_stage_target")

    def test_s1_3_mcp_profiles_observe_pin_and_review_secondary_deltas(self) -> None:
        # 1) MCP profiles: core=18 tools vs full=43 tools + invalid profile rejected
        full_srv = phys_mcp.Server(self.lab, "owner")
        core_srv = phys_mcp.Server(self.lab, "owner", profile="core")
        full_tools = {
            t["name"] for t in full_srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        }
        core_tools = {
            t["name"] for t in core_srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        }
        self.assertEqual(len(full_tools), 43)
        self.assertEqual(len(core_tools), 18)
        self.assertEqual(core_tools, set(phys_mcp.CORE_PROFILE_TOOLS))

        is_err, unk = mcp_call(core_srv, "sim_probe", {})
        self.assertTrue(is_err)
        self.assertEqual(unk["error"], "unknown_tool")

        with self.assertRaises(ValueError):
            phys_mcp.Server(self.lab, "owner", profile="minimal")

        # CLI --profile core over stdio JSON-RPC
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        req = (
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "autolab_p.mcp", "--home", str(self.home),
             "--pool", str(self.pool), "--caller", "owner", "--profile", "core"],
            input=req, capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        resps = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(resps[1]["result"]["tools"]), 18)

        # 2) problem_observe(pin=...) inspects non-leader pin without changing canonical pointers
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        is_err, setup = mcp_call(core_srv, "setup_problem", {
            "template_id": "benchmarks/01-swe-agent-harness",
            "problem_id": "s1-prof",
            "run_baseline": True,
            "source": str(ROOT / "tutorials"),
        })
        self.assertFalse(is_err, setup)

        is_err, obs_v2 = mcp_call(core_srv, "problem_observe", {"problem_id": "s1-prof"})
        self.assertFalse(is_err, obs_v2)
        is_err, obs_v1 = mcp_call(core_srv, "problem_observe", {
            "problem_id": "s1-prof", "pin": "s1-prof-swe-harness@1",
        })
        self.assertFalse(is_err, obs_v1)
        self.assertEqual(obs_v1["inspected_pin"], "s1-prof-swe-harness@1")
        self.assertEqual(obs_v1["champion_pin"], "s1-prof-swe-harness@1")
        self.assertEqual(obs_v1["next_parent"], "s1-prof-swe-harness@2")
        self.assertEqual(obs_v1["best_dev_candidate"], "s1-prof-swe-harness@2")
        self.assertNotEqual(obs_v1["declared_params"], obs_v2["declared_params"])
        # Stage a @3 code edit and verify observing @1 vs @3 returns distinct source_files
        is_err, st_v3 = mcp_call(core_srv, "candidate_stage", {
            "problem_id": "s1-prof",
            "files": {"agent.py": obs_v2["source_files"]["agent.py"] + "\n# s1-v3-marker\n"},
            "hypothesis": "Add marker comment to verify pin-specific source_files inspection",
        })
        self.assertFalse(is_err, st_v3)
        is_err, obs_v3 = mcp_call(core_srv, "problem_observe", {
            "problem_id": "s1-prof", "pin": st_v3["new_pin"],
        })
        self.assertFalse(is_err, obs_v3)
        self.assertIn("# s1-v3-marker", obs_v3["source_files"]["agent.py"])
        self.assertNotIn("# s1-v3-marker", obs_v1["source_files"]["agent.py"])

        is_err, obs_bad = mcp_call(core_srv, "problem_observe", {"problem_id": "s1-prof", "pin": "no-such@99"})
        self.assertTrue(is_err)
        self.assertEqual(obs_bad["error"], "unknown_executor_pin")

        # 3) exp_review includes secondary metric rows with primary=False + baseline/candidate/delta
        is_err, rev = mcp_call(core_srv, "exp_review", {
            "exp_id": setup["baseline_exp_id"], "problem_id": "s1-prof",
        })
        self.assertFalse(is_err, rev)
        self.assertEqual(rev["metrics"][0]["key"], "resolve_rate")
        self.assertTrue(rev["metrics"][0]["primary"])
        sec_rows = {row["key"]: row for row in rev["metrics"][1:]}
        self.assertIn("avg_tool_calls", sec_rows, rev["metrics"])
        for row in sec_rows.values():
            self.assertFalse(row["primary"])
            if row["baseline"] is not None and row["candidate"] is not None:
                self.assertAlmostEqual(row["delta"], row["candidate"] - row["baseline"], places=6)

    def test_s1_4_chimera_decompose_source_files_direct_snapshot_extraction(self) -> None:
        csrv = chimera_mcp.Server(self.home, "owner", pool=self.pool)
        prep_src = "def run(state):\n    return {**state, 'scaled': 2.0}\n"
        est_src = "def run(state):\n    return {'a': state['scaled'], 'b': 1.0}\n"

        is_err, src = mcp_call(csrv, "chimera_collect", {
            "source_id": "src-direct",
            "name": "Direct Snapshot Source",
            "origin": "inline://src-direct",
            "ref": "v1",
            "license": "MIT",
            "inline_files": {"preprocess.py": prep_src, "estimator.py": est_src},
        })
        self.assertFalse(is_err, src)

        # 1) MCP chimera_decompose(source_files=[...]) extracts directly from collected snapshot
        is_err, c_prep = mcp_call(csrv, "chimera_decompose", {
            "slot": "preprocess",
            "name": "scale2",
            "version": 1,
            "source_id": "src-direct",
            "entrypoint": "preprocess.py:run",
            "source_files": ["preprocess.py"],
        })
        self.assertFalse(is_err, c_prep)
        self.assertEqual(c_prep["pin"], "preprocess:scale2@1")
        self.assertEqual(list(c_prep["files"]), ["preprocess.py"])

        # 2) CLI autolab-chimera decompose --source-file extracts directly from collected snapshot
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "autolab_chimera.cli", "--home", str(self.home),
                "decompose", "--slot", "estimator", "--name", "lin", "--version", "1",
                "--source", "src-direct", "--entrypoint", "estimator.py:run",
                "--source-file", "estimator.py",
            ],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        c_est = json.loads(proc.stdout)
        self.assertEqual(c_est["pin"], "estimator:lin@1")

        # 3) Recombine + chimera_verify pass cleanly
        is_err, combo = mcp_call(csrv, "chimera_recombine", {
            "combo_id": "direct-c1",
            "components": ["preprocess:scale2@1", "estimator:lin@1"],
            "output_file": "model.json",
        })
        self.assertFalse(is_err, combo)
        is_err, ver = mcp_call(csrv, "chimera_verify", {})
        self.assertFalse(is_err, ver)
        self.assertTrue(ver["ok"], ver)

        # 4) Fail-closed checks: traversal, missing file, duplicate, conflict
        for bad_args, expected_err in (
            ({"source_files": ["../outside.py"]}, "invalid_rel_path"),
            ({"source_files": ["missing.py"]}, "missing_source_file"),
            ({"source_files": ["preprocess.py", "preprocess.py"]}, "duplicate_file"),
            ({"source_files": ["preprocess.py"], "inline_files": {"preprocess.py": prep_src}}, "invalid_files_conflict"),
        ):
            is_err, err_b = mcp_call(csrv, "chimera_decompose", {
                "slot": "preprocess",
                "name": "bad",
                "version": 2,
                "source_id": "src-direct",
                "entrypoint": "preprocess.py:run",
                **bad_args,
            })
            self.assertTrue(is_err, (bad_args, err_b))
            self.assertEqual(err_b["error"], expected_err, (bad_args, err_b))

    def test_s1_5_skill_docs_and_readability_gate(self) -> None:
        skill = (ROOT / "skills/autolab-p/SKILL.md").read_text(encoding="utf-8")
        for token in ("--profile core", "stage_manifest.json", "source_files", "best_dev_candidate", "next_parent"):
            self.assertIn(token, skill)


if __name__ == "__main__":
    unittest.main()
