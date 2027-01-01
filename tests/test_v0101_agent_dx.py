"""AutoLab v0.10.1 Wave DX1 & DX2 Agent-DX regression suite (DX-1..DX-5 & DX2-1..DX2-4)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autolab import pipeline as core_pipeline, rpc as core_rpc
from autolab.digest import digest_of
from autolab_chimera import brief as chimera_brief_mod, mcp as chimera_mcp
from autolab_p import agent, agent_backends, mcp as phys_mcp, pipeline
from support import ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml


class AgentDxWave1Tests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-dx1-", dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.pool = write_yaml(
            self.home / "pool.yaml", pool_doc("local", [local_node(self.tmp / "node", python=job_python())]),
        )
        self.lab = pipeline.PhysLab(self.home, self.pool)

    def test_dx1_installer_dual_mcp_registration_and_nonfatal_fallback(self) -> None:
        inst_txt = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("43 tools", inst_txt)
        self.assertIn("12 tools", inst_txt)
        m = re.search(r"register_agent_mcps\(\)\s*\{.*?\n\}", inst_txt, re.S)
        self.assertIsNotNone(m)
        assert m is not None

        shims = self.tmp / "shims"
        shims.mkdir()
        log_f = self.tmp / "calls.log"
        for tool in ("codex", "gemini"):
            p = shims / tool
            p.write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >> "{log_f}"\n', encoding="utf-8")
            p.chmod(0o755)

        script = (
            "set -euo pipefail\n"
            f'export PATH="{shims}:$PATH"\n'
            f'AUTOLAB_HOME="{self.tmp}/c-home"\n'
            'HOME_DIR="$AUTOLAB_HOME"\n'
            'MCP_BIN="/opt/bin/autolab-p-mcp"\n'
            'CHIMERA_MCP_BIN="/opt/bin/autolab-chimera-mcp"\n'
            'CALLER="owner"\n'
            'CODEX_STATUS="" GEMINI_STATUS="" CODEX_CHIMERA_STATUS="" GEMINI_CHIMERA_STATUS=""\n'
            + m.group(0)
            + '\nregister_agent_mcps\n'
            'echo "STATUS:$CODEX_STATUS:$CODEX_CHIMERA_STATUS:$GEMINI_STATUS:$GEMINI_CHIMERA_STATUS"\n'
        )
        res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("STATUS:registered:registered:registered:registered", res.stdout)
        calls = log_f.read_text(encoding="utf-8")
        self.assertIn(
            f"codex mcp add autolab-p -- /opt/bin/autolab-p-mcp --caller owner --home {self.tmp}/c-home", calls,
        )
        self.assertIn(
            f"codex mcp add autolab-chimera -- /opt/bin/autolab-chimera-mcp --caller owner --home {self.tmp}/c-home",
            calls,
        )
        self.assertIn(
            f"gemini mcp add autolab-chimera -- /opt/bin/autolab-chimera-mcp --caller owner --home {self.tmp}/c-home",
            calls,
        )

        # Non-fatal fallback when codex chimera registration fails
        (shims / "codex").write_text(
            '#!/usr/bin/env bash\nif [[ "$*" == *"add autolab-chimera"* ]]; then exit 1; fi\nexit 0\n',
            encoding="utf-8",
        )
        res2 = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertIn("STATUS:registered:failed:registered:registered", res2.stdout)
        self.assertIn("autolab-chimera", res2.stderr)

    def test_dx2_rpc_structured_errors_closest_tools_schema_and_domain_hints(self) -> None:
        self.assertEqual(core_rpc.MODULE_VERSION, "1.2")
        for key in (
            "no_pool", "unknown_experiment", "unknown_run", "plan_digest_mismatch",
            "unknown_spec", "spec_exists", "not_found",
        ):
            _, payload = core_rpc.error_payload(core_rpc.ToolError(key, "boom"))
            self.assertEqual(payload["error"], key)
            self.assertTrue(isinstance(payload.get("hint"), str) and payload["hint"].strip(), key)

        psrv = phys_mcp.Server(self.lab, "owner")
        # 1) unknown_tool -> closest_tools + hint
        is_err, body = mcp_call(psrv, "exp_statuz", {})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "unknown_tool")
        self.assertIn("exp_status", body["closest_tools"])
        self.assertIn("exp_status", body["hint"])

        # 2) bad_arguments -> missing + unknown + wrong_type + expected_schema + hint
        is_err, body = mcp_call(psrv, "exp_failures", {"max_cases": "fifty", "bogus": 1})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "bad_arguments")
        self.assertEqual(body["missing"], ["exp_id"])
        self.assertEqual(body["unknown"], ["bogus"])
        self.assertEqual(body["wrong_type"], ["max_cases"])
        self.assertIn("exp_id", body["expected_schema"]["required"])
        self.assertIn("max_cases", body["expected_schema"]["properties"])
        self.assertTrue(body["hint"])

        # 3) Domain hint_resolver on autolab-p-mcp
        is_err, body = mcp_call(psrv, "problem_observe", {"problem_id": "no-such-prob"})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "unknown_problem")
        self.assertIn("problem_list", body["hint"])

        # 4) Domain hint_resolver + closest_tools on autolab-chimera-mcp
        csrv = chimera_mcp.Server(self.home, "owner")
        is_err, body = mcp_call(csrv, "chimera_brif", {})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "unknown_tool")
        self.assertIn("chimera_brief", body["closest_tools"])

        is_err, body = mcp_call(csrv, "chimera_leaderboard", {"tournament_id": "missing-tour"})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "unknown_tournament")
        self.assertIn("chimera_brief", body["hint"])

    def test_dx3_mcp_param_descriptions_and_examples(self) -> None:
        psrv = phys_mcp.Server(self.lab, "owner")
        ptools = {
            t["name"]: t
            for t in psrv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        }
        self.assertEqual(len(ptools), 43)
        for tname, params in (
            ("candidate_stage", ("files", "patches", "param_updates")),
            ("candidate_run", ("cand_yaml", "exp_yaml", "request_id")),
            ("problem_observe", ("include_sources",)),
            ("setup_problem", ("template_id", "run_baseline")),
            ("exp_failures", ("exp_id", "baseline_exp_id", "max_cases")),
            ("replay_check", ("exp_id", "rerun", "max_drift_tol")),
            ("decision_draft", ("action", "reason")),
        ):
            props = ptools[tname]["inputSchema"]["properties"]
            for p in params:
                self.assertIn(p, props, (tname, p))
                self.assertTrue(props[p].get("description"), f"missing description on {tname}.{p}")

        csrv = chimera_mcp.Server(self.home, "owner")
        ctools = {
            t["name"]: t
            for t in csrv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        }
        self.assertEqual(len(ctools), 12)
        for tname, params in (
            ("chimera_collect", ("origin", "license", "inline_files")),
            ("chimera_decompose", ("slot", "entrypoint", "inline_files")),
            ("chimera_recombine", ("components", "harness_path")),
            ("chimera_compete", ("problem_id", "seeds", "strategy")),
        ):
            props = ctools[tname]["inputSchema"]["properties"]
            for p in params:
                self.assertIn(p, props, (tname, p))
                self.assertTrue(props[p].get("description"), f"missing description on {tname}.{p}")

    def test_dx4_exp_failures_replay_check_and_lightweight_observe(self) -> None:
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        swe = pipeline.setup_problem(
            self.lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="dx-swe", run_baseline=True, lang="en", source=ROOT / "tutorials",
        )
        base_eid = swe["baseline_exp_id"]
        psrv = phys_mcp.Server(self.lab, "owner")

        # 1) problem_observe(include_sources=False) omits file bodies and returns source_file_index
        is_err, full_obs = mcp_call(psrv, "problem_observe", {"problem_id": "dx-swe"})
        self.assertFalse(is_err, full_obs)
        self.assertTrue(full_obs["source_files"])
        self.assertFalse(full_obs.get("sources_omitted"))

        is_err, light_obs = mcp_call(psrv, "problem_observe", {"problem_id": "dx-swe", "include_sources": False})
        self.assertFalse(is_err, light_obs)
        self.assertEqual(light_obs["source_files"], {})
        self.assertTrue(light_obs["sources_omitted"])
        idx = light_obs["source_file_index"]
        self.assertEqual(set(idx), set(full_obs["source_files"]))
        for rel, meta in idx.items():
            self.assertGreater(meta["bytes"], 0, rel)
            self.assertGreater(meta["lines"], 0, rel)

        # 2) exp_failures (#42) on SWE benchmark (eval_report.json dev-only + intra-exp diff)
        is_err, fail_doc = mcp_call(psrv, "exp_failures", {"exp_id": base_eid, "max_cases": 20})
        self.assertFalse(is_err, fail_doc)
        self.assertEqual(fail_doc["schema"], "autolab_p.exp_failures.v1")
        self.assertEqual(fail_doc["exp_id"], base_eid)
        self.assertTrue(fail_doc["arms"])
        for arm_info in fail_doc["arms"].values():
            self.assertGreater(arm_info["total_cases"], 0)
            self.assertEqual(arm_info["total_cases"], arm_info["passed_count"] + arm_info["failed_count"])
            for fc in arm_info["failed_cases"]:
                self.assertEqual(fc.get("split"), "dev")
                self.assertNotIn("held_out", json.dumps(fc).lower())
        self.assertIn("counts", fail_doc["case_diff"])
        self.assertEqual(
            set(fail_doc["case_diff"]["counts"]), {"regressions", "improvements", "persistent_failures"},
        )

        # Cross-exp diff with baseline_exp_id
        is_err, diff_doc = mcp_call(psrv, "exp_failures", {"exp_id": base_eid, "baseline_exp_id": base_eid})
        self.assertFalse(is_err, diff_doc)
        self.assertEqual(diff_doc["case_diff"]["counts"]["regressions"], 0)
        self.assertEqual(diff_doc["case_diff"]["counts"]["improvements"], 0)

        # Physical starter episodes.jsonl fallback
        reach = pipeline.setup_problem(
            self.lab, template_id="starters/03-reach-safety-sim",
            problem_id="dx-reach", run_baseline=True, lang="en", source=ROOT / "tutorials",
        )
        is_err, rfail = mcp_call(psrv, "exp_failures", {"exp_id": reach["baseline_exp_id"]})
        self.assertFalse(is_err, rfail)
        self.assertEqual(rfail["schema"], "autolab_p.exp_failures.v1")

        # 3) replay_check (#43) digest check & exact same-seed rerun
        is_err, rc_dig = mcp_call(psrv, "replay_check", {"exp_id": base_eid})
        self.assertFalse(is_err, rc_dig)
        self.assertTrue(rc_dig["replay_consistent"])
        self.assertFalse(rc_dig["rerun"])

        is_err, rc_run = mcp_call(psrv, "replay_check", {"exp_id": base_eid, "rerun": True, "max_drift_tol": 1e-6})
        self.assertFalse(is_err, rc_run)
        self.assertTrue(rc_run["replay_consistent"])
        self.assertTrue(rc_run["rerun"])
        self.assertTrue(rc_run["verdict_match"])
        self.assertTrue(rc_run["replay_exp_id"])

        # 4) Certification experiments blocked on both exp_failures and replay_check
        cert_dir = self.home / "certifications"
        cert_dir.mkdir(parents=True, exist_ok=True)
        (cert_dir / "cert-secret-1.json").write_text(
            json.dumps({"schema": "autolab_p.certification.v1", "exp_id": "cert-secret-1"}),
            encoding="utf-8",
        )
        for tool_name, targs in (
            ("exp_failures", {"exp_id": "cert-secret-1"}),
            ("exp_failures", {"exp_id": base_eid, "baseline_exp_id": "cert-secret-1"}),
            ("replay_check", {"exp_id": "cert-secret-1"}),
        ):
            is_err, err_b = mcp_call(psrv, tool_name, targs)
            self.assertTrue(is_err, (tool_name, targs))
            self.assertEqual(err_b["error"], "private_split_forbidden")

    def test_dx5_agent_backend_auto_detect_and_16_studio_llm_tools(self) -> None:
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in (
                "AUTOLAB_AGENT_CMD", "AUTOLAB_AGENT_API_URL", "AUTOLAB_AGENT_API_KEY",
                "AUTOLAB_AGENT_MODEL", "AUTOLAB_LLM_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL",
            )
        }
        empty_bin = self.tmp / "empty_bin"
        codex_bin = self.tmp / "codex_bin"
        gemini_bin = self.tmp / "gemini_bin"
        both_bin = self.tmp / "both_bin"
        for d in (empty_bin, codex_bin, gemini_bin, both_bin):
            d.mkdir()
        for d, name in ((codex_bin, "codex"), (gemini_bin, "gemini"), (both_bin, "codex"), (both_bin, "gemini")):
            p = d / name
            p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            p.chmod(0o755)

        with mock.patch.dict(os.environ, {**clean_env, "PATH": str(empty_bin)}, clear=True):
            be0 = agent_backends.resolve_backend("auto")
            self.assertEqual((be0.kind, be0.connected), ("none", False))
        with mock.patch.dict(os.environ, {**clean_env, "PATH": str(codex_bin)}, clear=True):
            be = agent_backends.resolve_backend("auto")
            self.assertEqual((be.kind, be.connected, be.cmd), ("codex", True, "codex exec -"))
        with mock.patch.dict(os.environ, {**clean_env, "PATH": str(gemini_bin)}, clear=True):
            be = agent_backends.resolve_backend("auto")
            self.assertEqual((be.kind, be.connected, be.cmd), ("gemini", True, "gemini"))
        with mock.patch.dict(os.environ, {**clean_env, "PATH": str(both_bin)}, clear=True):
            # Prefers codex over gemini when both are present, while mode="none" stays disconnected
            self.assertEqual(agent_backends.resolve_backend("auto").kind, "codex")
            self.assertEqual(agent_backends.resolve_backend("none").connected, False)
            with self.assertRaises(agent_backends.AutoModeError) as cm:
                agent_backends.resolve_backend("claude")
            self.assertEqual(cm.exception.reason, "claude_code_prohibited")

        # Studio _LLM_TOOL_DEFS == 16 tools + _dispatch_llm_tool coverage + _ai_required_reply (43 + 12)
        names = [entry[0] for entry in agent._LLM_TOOL_DEFS]
        self.assertEqual(len(names), 16)
        self.assertTrue(
            {"setup_problem", "exp_review", "exp_failures", "decision_draft", "chimera_brief"} <= set(names),
        )

        # chimera_brief works read-only with zero SQLite on empty home
        empty_home = self.tmp / "empty-ch-home"
        empty_home.mkdir()
        ro_lab = pipeline.PhysLab(empty_home, read_only=True, allow_missing=True)
        res_ch, ok_ch = agent._dispatch_llm_tool(ro_lab, "chimera_brief", {}, "en")
        self.assertTrue(ok_ch, res_ch)
        self.assertEqual(res_ch["schema"], "autolab_chimera.brief.v1")
        self.assertFalse((empty_home / "autolab.sqlite").exists())

        # setup_problem -> exp_review -> exp_failures -> decision_draft via _dispatch_llm_tool
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        sp, ok_sp = agent._dispatch_llm_tool(
            self.lab, "setup_problem",
            {"template_id": "benchmarks/01-swe-agent-harness", "problem_id": "st-dx", "run_baseline": True},
            "en",
        )
        self.assertTrue(ok_sp, sp)
        eid = sp["baseline_exp_id"]
        rev, ok_rv = agent._dispatch_llm_tool(self.lab, "exp_review", {"exp_id": eid, "problem_id": "st-dx"}, "en")
        self.assertTrue(ok_rv, rev)
        self.assertEqual(rev["schema"], "autolab.review.v1")
        fl, ok_fl = agent._dispatch_llm_tool(self.lab, "exp_failures", {"exp_id": eid}, "en")
        self.assertTrue(ok_fl, fl)
        self.assertEqual(fl["schema"], "autolab_p.exp_failures.v1")
        dr, ok_dr = agent._dispatch_llm_tool(
            self.lab, "decision_draft",
            {"problem_id": "st-dx", "action": "hold", "exp_id": eid, "reason": "Need more dev runs"},
            "en",
        )
        self.assertTrue(ok_dr, dr)
        self.assertEqual(dr["action"], "hold")

        # Cert target blocked in Studio LLM tools
        cert_dir = self.home / "certifications"
        cert_dir.mkdir(parents=True, exist_ok=True)
        (cert_dir / "cert-st-1.json").write_text(
            json.dumps({"schema": "autolab_p.certification.v1", "exp_id": "cert-st-1"}),
            encoding="utf-8",
        )
        for tn, ta in (
            ("exp_review", {"exp_id": "cert-st-1"}),
            ("exp_failures", {"exp_id": "cert-st-1"}),
            ("decision_draft", {"problem_id": "st-dx", "action": "hold", "exp_id": "cert-st-1", "reason": "x"}),
        ):
            r_err, ok_err = agent._dispatch_llm_tool(self.lab, tn, ta, "en")
            self.assertFalse(ok_err, (tn, r_err))
            self.assertEqual(r_err["error"], "private_split_forbidden")

        for lang in ("en", "ko"):
            msg, _, _, _ = agent._ai_required_reply(lang)
            self.assertIn("43", msg)
            self.assertIn("12", msg)

    def test_dx2_1_exp_failures_multi_arm_separation_and_crash_excerpts(self) -> None:
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        swe = pipeline.setup_problem(
            self.lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="dx2-swe", run_baseline=True, lang="en", source=ROOT / "tutorials",
        )
        psrv = phys_mcp.Server(self.lab, "owner")

        # 1) Multi-arm A/B separation: baseline vs verified MUST NOT collapse into "default"
        is_err, fail_doc = mcp_call(psrv, "exp_failures", {"exp_id": swe["baseline_exp_id"], "max_cases": 20})
        self.assertFalse(is_err, fail_doc)
        self.assertEqual(set(fail_doc["arms"]), {"baseline", "verified"})
        self.assertGreater(fail_doc["arms"]["baseline"]["failed_count"], 0)
        self.assertGreater(
            fail_doc["arms"]["verified"]["passed_count"], fail_doc["arms"]["baseline"]["passed_count"],
        )
        self.assertEqual(fail_doc["case_diff"]["counts"]["improvements"], 4)
        self.assertEqual(fail_doc["case_diff"]["counts"]["regressions"], 0)
        for arm_info in fail_doc["arms"].values():
            self.assertNotIn("crash_excerpts", arm_info)

        # 2) Crash excerpts when an arm has 0 parsed dev cases + abnormal exit (truncated to 600 chars)
        def _run_crashing_exp(tag: str, err_body: str) -> str:
            w = self.tmp / f"crash-{tag}"
            w.mkdir()
            (w / "run.py").write_text(
                f"import sys\nsys.stderr.write({err_body!r})\nsys.exit(2)\n", encoding="utf-8",
            )
            (w / "eval.py").write_text(
                'import json, os\nfrom pathlib import Path\n'
                'Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text('
                'json.dumps({"schema": "autolab.metrics.v1", "primary": {"name": "acc", "value": 0.0}, "n": 1}))\n',
                encoding="utf-8",
            )
            (w / "req.lock").write_text("", encoding="utf-8")
            (w / "data").mkdir(parents=True, exist_ok=True)
            raw_d = b"[]"
            (w / "data" / "d.json").write_bytes(raw_d)
            d_dig = "sha256:" + digest_of({"data/d.json": hashlib.sha256(raw_d).hexdigest()})
            rt = write_yaml(w / "rt.yaml", {
                "schema": "autolab.runtime.v1", "name": f"rt-{tag}", "version": "1",
                "evidence_tier": "smoke", "provides": ["python3"],
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "req.lock", "python": "3.10"}],
            })
            ex = write_yaml(w / "ex.yaml", {
                "schema": "autolab.executor.v1", "name": f"ex-{tag}", "version": "1",
                "evidence_tier": "smoke", "entry": "run.py", "files": ["run.py"], "params": {},
                "outputs": [{"name": "model.json", "kind": "file", "required": True}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            })
            bm = write_yaml(w / "bm.yaml", {
                "schema": "autolab.benchmark.v1", "name": f"bm-{tag}", "version": "1",
                "evidence_tier": "smoke", "data": {"files": ["data/d.json"], "digest": d_dig},
                "evaluators": [{"name": "ev", "entry": "eval.py", "version": "1"}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "metrics": {"primary": {"name": "acc", "higher_is_better": True}, "secondary": []},
            })
            pipeline.register(self.lab, [rt, ex, bm])
            exp = write_yaml(w / "exp.yaml", {
                "schema": "autolab.exp.v1", "name": f"crash-exp-{tag}", "version": "1",
                "evidence_tier": "smoke", "hypothesis": "crash test",
                "runtime": f"rt-{tag}@1", "executor": f"ex-{tag}@1", "benchmark": f"bm-{tag}@1",
                "design": {"kind": "single"},
                "seeds": [1],
                "criteria": {"evaluator": "ev", "metric": "acc"},
                "compute": {"max_seconds_per_run": 15}, "limits": {"total_seconds": 60, "max_runs": 2},
            })
            pdoc = core_pipeline.plan(self.lab.core, exp)
            rdoc = core_pipeline.run_experiment(self.lab.core, exp, pdoc["plan_digest"], "owner")
            return rdoc["exp_id"]

        long_tb = ("X" * 700) + "\nFileNotFoundError: missing model.json in output\n"
        crash_eid = _run_crashing_exp("clean", long_tb)
        is_err, cdoc = mcp_call(psrv, "exp_failures", {"exp_id": crash_eid})
        self.assertFalse(is_err, cdoc)
        self.assertIn("run", cdoc["arms"])
        arm_c = cdoc["arms"]["run"]
        self.assertEqual(arm_c["total_cases"], 0)
        self.assertTrue(arm_c.get("crash_excerpts"))
        ex0 = arm_c["crash_excerpts"][0]
        self.assertEqual(ex0["stage"], "exec")
        self.assertLessEqual(len(ex0["log_tail"]), 600)
        self.assertIn("FileNotFoundError: missing model.json", ex0["log_tail"])

        # 3) Oracle / private markers in crashing run_log are blocked from crash_excerpts
        leak_eid = _run_crashing_exp("oracle", "RuntimeError: leaked gt_obstacle_center=42 on held_out\n")
        is_err, ldoc = mcp_call(psrv, "exp_failures", {"exp_id": leak_eid})
        self.assertFalse(is_err, ldoc)
        self.assertNotIn("gt_obstacle_center", json.dumps(ldoc).lower())
        self.assertNotIn("held_out", json.dumps(ldoc).lower())
        self.assertFalse(ldoc["arms"]["run"].get("crash_excerpts"))

    def test_dx2_2_chimera_brief_untried_preserves_slot_order(self) -> None:
        csrv = chimera_mcp.Server(self.home, "owner")
        is_err, s = mcp_call(csrv, "chimera_collect", {
            "source_id": "src-ord", "name": "Order Source", "origin": "inline://src-ord",
            "ref": "v1", "license": "MIT",
            "inline_files": {
                "prep_a.py": "def run(s):\n    return {**s, 'x': 1}\n",
                "prep_b.py": "def run(s):\n    return {**s, 'x': 2}\n",
                "est_a.py": "def run(s):\n    return {**s, 'y': s['x'] * 10}\n",
                "est_b.py": "def run(s):\n    return {**s, 'y': s['x'] * 20}\n",
            },
        })
        self.assertFalse(is_err, s)
        for sl, nm, fn in (
            ("preprocess", "raw", "prep_a.py"), ("preprocess", "clip", "prep_b.py"),
            ("estimator", "ols", "est_a.py"), ("estimator", "ridge", "est_b.py"),
        ):
            code = "def run(s):\n    return {**s, 'x': 1}\n" if sl == "preprocess" else (
                "def run(s):\n    return {**s, 'y': s['x'] * 10}\n"
            )
            is_err, d = mcp_call(csrv, "chimera_decompose", {
                "slot": sl, "name": nm, "version": 1, "source_id": "src-ord",
                "entrypoint": f"{fn}:run", "inline_files": {fn: code},
            })
            self.assertFalse(is_err, d)

        # Register first combo in execution order [preprocess, estimator] (reverse of alphabetical!)
        is_err, c1 = mcp_call(csrv, "chimera_recombine", {
            "combo_id": "ord-c1", "components": ["preprocess:raw@1", "estimator:ols@1"],
        })
        self.assertFalse(is_err, c1)
        self.assertEqual(c1["slot_order"], ["preprocess", "estimator"])

        is_err, br = mcp_call(csrv, "chimera_brief", {})
        self.assertFalse(is_err, br)
        self.assertEqual(br["slot_order"], ["preprocess", "estimator"])
        self.assertEqual(len(br["untried_combinations"]), 3)
        for item in br["untried_combinations"]:
            self.assertTrue(item["components"][0].startswith("preprocess:"), item)
            self.assertTrue(item["components"][1].startswith("estimator:"), item)
            self.assertEqual(set(item["slot_map"].keys()), {"preprocess", "estimator"})

        direct_br = chimera_brief_mod.chimera_brief(self.home)
        self.assertEqual(direct_br["slot_order"], ["preprocess", "estimator"])
        for item in direct_br["untried_combinations"]:
            self.assertEqual(list(item["slot_map"].keys()), ["preprocess", "estimator"])

        # Passing untried_combinations[0]["components"] directly to chimera_recombine preserves slot_order
        is_err, c2 = mcp_call(csrv, "chimera_recombine", {
            "combo_id": "ord-c2", "components": br["untried_combinations"][0]["components"],
        })
        self.assertFalse(is_err, c2)
        self.assertEqual(c2["slot_order"], ["preprocess", "estimator"])

    def test_dx2_3_and_dx2_4_default_harness_output_file_and_suggested_baseline(self) -> None:
        # Check SKILL.md & MCP schemas document default_harness contract + pin examples
        skill_txt = (ROOT / "skills" / "autolab-p" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("default_harness", skill_txt)
        self.assertIn("output_file", skill_txt)
        self.assertIn("pred.json", skill_txt)

        csrv = chimera_mcp.Server(self.home, "owner", pool=self.pool)
        ctools = {
            t["name"]: t
            for t in csrv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        }
        rec_tool = ctools["chimera_recombine"]
        self.assertIn("default_harness", rec_tool["description"])
        self.assertIn("output_file", rec_tool["inputSchema"]["properties"])
        self.assertIn("pred.json", rec_tool["inputSchema"]["properties"]["output_file"]["description"])
        comp_props = ctools["chimera_compete"]["inputSchema"]["properties"]
        for p in ("benchmark", "runtime", "baseline"):
            self.assertIn("without kind prefix", comp_props[p]["description"].lower(), p)

        # Bootstrap starters/01-linear-ab (benchmark/score.py reads $AUTOLAB_OUTPUT/model.json!)
        pipeline.install_templates(["starters/01-linear-ab"], source=ROOT / "tutorials", home=self.home)
        lin = pipeline.setup_problem(
            self.lab, template_id="starters/01-linear-ab",
            problem_id="dx2-lin", run_baseline=True, lang="en", source=ROOT / "tutorials",
        )
        self.assertTrue(lin["baseline_exp_id"])
        # Healthy starters/01-linear-ab (state="ended", exit_code=0, 0 eval_report cases) must NOT emit crash_excerpts
        psrv = phys_mcp.Server(self.lab, "owner")
        is_err, lin_fail = mcp_call(psrv, "exp_failures", {"exp_id": lin["baseline_exp_id"]})
        self.assertFalse(is_err, lin_fail)
        self.assertEqual(len(lin_fail["arms"]), 2)
        for a_info in lin_fail["arms"].values():
            self.assertNotIn("crash_excerpts", a_info)

        # Collect & decompose preprocess + estimator that emit linear model {"a": 2.0, "b": 1.0}
        prep_code = "def run(s):\n    return {**s, 'scale': 1.0}\n"
        est_code = "def run(s):\n    return {'a': 2.0 * s['scale'], 'b': 1.0}\n"
        is_err, _ = mcp_call(csrv, "chimera_collect", {
            "source_id": "src-lin", "name": "Linear", "origin": "inline://src-lin",
            "ref": "v1", "license": "MIT", "inline_files": {"prep.py": prep_code, "est.py": est_code},
        })
        self.assertFalse(is_err)
        for sl, nm, fn, code in (
            ("preprocess", "unit", "prep.py", prep_code),
            ("estimator", "exact", "est.py", est_code),
        ):
            is_err, d = mcp_call(csrv, "chimera_decompose", {
                "slot": sl, "name": nm, "version": 1, "source_id": "src-lin",
                "entrypoint": f"{fn}:run", "inline_files": {fn: code},
            })
            self.assertFalse(is_err, d)

        # Invalid output_file values rejected fail-closed with 0 combination written
        for bad in ("../evil.json", "sub/model.json", "/tmp/model.json", "", "a\\b.json"):
            is_err, err_b = mcp_call(csrv, "chimera_recombine", {
                "combo_id": "bad-out", "components": ["preprocess:unit@1", "estimator:exact@1"],
                "output_file": bad,
            })
            self.assertTrue(is_err, bad)
            self.assertEqual(err_b["error"], "invalid_output_file", (bad, err_b))

        # Recombine with default_harness + output_file="model.json"
        is_err, combo = mcp_call(csrv, "chimera_recombine", {
            "combo_id": "lin-hybrid", "components": ["preprocess:unit@1", "estimator:exact@1"],
            "output_file": "model.json",
        })
        self.assertFalse(is_err, combo)
        self.assertTrue(combo["default_harness"])
        self.assertEqual(combo["output_file"], "model.json")

        # [DX2-4] chimera_brief(problem_id=...) exposes suggested_baseline while approved_baseline stays None
        is_err, br = mcp_call(csrv, "chimera_brief", {"problem_id": "dx2-lin"})
        self.assertFalse(is_err, br)
        prob_info = br["problem"]
        self.assertIsNone(prob_info["approved_baseline"])
        sug = prob_info["suggested_baseline"]
        self.assertTrue(isinstance(sug, str) and "@" in sug, prob_info)

        # chimera_compete without baseline fails with missing_inherited_pin + suggested_baseline + actionable hint
        is_err, miss = mcp_call(csrv, "chimera_compete", {
            "tournament_id": "lin-tour-miss", "problem_id": "dx2-lin",
            "combinations": ["lin-hybrid"], "seeds": [1],
        })
        self.assertTrue(is_err, miss)
        self.assertEqual(miss["error"], "missing_inherited_pin")
        self.assertEqual(miss["missing"], ["baseline"])
        self.assertEqual(miss["suggested_baseline"], sug)
        self.assertIn(sug, miss["hint"])

        # 1-turn recovery: passing suggested baseline explicitly succeeds AND default_harness model.json scores!
        is_err, tour = mcp_call(csrv, "chimera_compete", {
            "tournament_id": "lin-tour-ok", "problem_id": "dx2-lin", "baseline": sug,
            "combinations": ["lin-hybrid"], "seeds": [1], "strategy": "grid",
        })
        self.assertFalse(is_err, tour)
        self.assertEqual(tour["winner"]["combo_id"], "lin-hybrid")
        self.assertGreater(tour["winner"]["primary_score"], 0.9)

        # Human approval boundary unchanged + code_parent fallback when exploration_leader is rejected
        prob_after = pipeline.get_problem(self.lab, "dx2-lin")
        self.assertIsNone(prob_after["approved_baseline"])
        pipeline.update_problem_roles(self.lab, "dx2-lin", code_parent="dx2-lin-linear-model@1")
        pipeline.record_decision(
            self.lab, "dx2-lin", action="reject", exp_id=lin["baseline_exp_id"],
            reason="reject exploration leader to test code_parent fallback",
            expected_baseline="none", actor="owner", target_pin=sug,
        )
        is_err, br2 = mcp_call(csrv, "chimera_brief", {"problem_id": "dx2-lin"})
        self.assertFalse(is_err, br2)
        self.assertEqual(br2["problem"]["suggested_baseline"], "dx2-lin-linear-model@1")


if __name__ == "__main__":
    unittest.main()
