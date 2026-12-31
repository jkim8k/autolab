"""Wave 1 (A01-A05) verification suite: 5-role separation, human decision ledger, single-source review kernel
(7 Ch.8 rules), async detached SIGKILL survival + request_id idempotency, crash-safe research_resume, and isolation.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from autolab import pipeline as core_pipeline
from autolab import review as review_module
from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import agent_loop, agent_sandbox, decisions, mcp as phys_mcp, pipeline, resume as resume_module
from autolab_p.agent_backends import AutoModeError
from support import AUTOLAB_ROOT, ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml


def _make_role_workspace(ws: Path, *, initial_base: float = 0.50) -> None:
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "w1-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
        "provides": ["python3"],
    })
    (ws / "exec-v1/run.py").write_text(
        f"import json, os\nfrom pathlib import Path\n"
        f"BASE = {initial_base}\nEXTRA = 0.0\n"
        f"cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        f"bonus = float((cfg.get('params') or {{}}).get('bonus', 0.0))\n"
        f"out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
        f"(out / 'out.json').write_text(json.dumps({{'score': round(BASE + EXTRA + bonus, 4)}}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "w1-exec", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": {"bonus": {"type": "number", "default": 0.0}},
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/data.json").write_text('{"n": 1}\n', encoding="utf-8")
    (ws / "benchmark/eval.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
        "s = float(json.loads((inp / 'out.json').read_text())['score'])\n"
        "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
        "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'resolve_rate', 'value': s},\n"
        "  'secondary': {}, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': 'success'\n"
        "}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "w1-bm", "version": "1", "evidence_tier": "smoke",
        "data": {
            "files": ["data.json"],
            "digest": "sha256:" + digest_of({"data.json": file_sha256(ws / "benchmark/data.json")}),
        },
        "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "resolve_rate", "higher_is_better": True}},
    })


class TestWave1FiveRolesAndHumanDecisions(unittest.TestCase):
    """A01 & A02: 5 independent roles, human decision ledger, optimistic concurrency, MCP draft boundary."""

    def test_five_roles_independent_parent_baseline_and_human_decisions(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            ws = home / "workspaces/w1-roles"
            _make_role_workspace(ws, initial_base=0.50)
            prob0 = pipeline.create_problem(
                lab, "Wave 1 Roles", "Separate approved_baseline from code_parent and candidate",
                problem_id="w1-roles", workspace_dir=str(ws),
            )
            self.assertIsNone(prob0["approved_baseline"])

            # Stage & run @2 (0.70 vs @1 0.50) -> supported, approved_baseline MUST remain None!
            obs1 = agent_loop.observe_problem(lab, "w1-roles")
            self.assertIsNone(obs1.context["approved_baseline"])
            st2 = agent_sandbox.stage_candidate(
                obs1.workspace, obs1.specs,
                patches={"run.py": [{"old": "BASE = 0.5", "new": "BASE = 0.7"}]},
                hypothesis="Raise base to 0.70",
            )
            out2 = agent_loop.run_candidate(lab, st2, "w1-roles", lang="en")
            self.assertEqual(out2.verdict, "supported")
            self.assertAlmostEqual(out2.candidate_score, 0.7, places=6)
            self.assertAlmostEqual(out2.baseline_score, 0.5, places=6)
            self.assertEqual((out2.isolation, out2.isolation_unverified), ("unverified_host", True))
            self.assertIsNone(pipeline.get_problem(lab, "w1-roles")["approved_baseline"])

            # Stage & run @3 (0.80 vs @2 0.70) -> supported, approved_baseline STILL None!
            obs2 = agent_loop.observe_problem(lab, "w1-roles")
            st3 = agent_sandbox.stage_candidate(
                obs2.workspace, obs2.specs,
                patches={"run.py": [{"old": "BASE = 0.7", "new": "BASE = 0.8"}]},
                hypothesis="Raise base to 0.80",
            )
            out3 = agent_loop.run_candidate(lab, st3, "w1-roles", lang="en")
            self.assertEqual(out3.verdict, "supported")
            self.assertAlmostEqual(out3.candidate_score, 0.8, places=6)
            self.assertAlmostEqual(out3.baseline_score, 0.7, places=6)
            self.assertIsNone(pipeline.get_problem(lab, "w1-roles")["approved_baseline"])

            # MCP decision_draft proposes adopting @3 -> MUST NOT mutate approved_baseline!
            srv = phys_mcp.Server(lab, "owner")
            err, draft = mcp_call(srv, "decision_draft", {
                "problem_id": "w1-roles", "action": "adopt", "exp_id": out3.exp_id,
                "target_pin": "w1-exec@3", "reason": "Draft proposal to adopt @3",
            })
            self.assertFalse(err, draft)
            self.assertTrue(draft["approved_baseline_unchanged"])
            self.assertFalse(draft["applied"])
            self.assertIsNone(pipeline.get_problem(lab, "w1-roles")["approved_baseline"])

            # Human CLI `autolab-p decide` explicitly adopts @3 with optimistic expected_baseline=none
            env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}
            dec_out = subprocess.check_output([
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool),
                "decide", "w1-roles", "--action", "adopt", "--exp", out3.exp_id,
                "--pin", "w1-exec@3", "--expected-baseline", "none", "--reason", "Human approved @3",
            ], env=env, text=True)
            dec3 = json.loads(dec_out)
            self.assertEqual((dec3["previous_baseline"], dec3["new_baseline"]), (None, "w1-exec@3"))
            self.assertTrue(dec3["review_id"] and dec3["evidence_refs"])
            self.assertEqual(pipeline.get_problem(lab, "w1-roles")["approved_baseline"], "w1-exec@3")

            # Optimistic concurrency conflict: stale --expected-baseline none fails closed with 0 writes!
            log_path = decisions.decisions_dir(home) / "w1-roles.jsonl"
            before_bytes = log_path.read_bytes()
            conflict = subprocess.run([
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool),
                "decide", "w1-roles", "--action", "adopt", "--exp", out3.exp_id,
                "--pin", "w1-exec@2", "--expected-baseline", "none", "--reason", "Stale overwrite",
            ], env=env, capture_output=True, text=True)
            self.assertEqual(conflict.returncode, 1)
            err_doc = json.loads(conflict.stderr)
            self.assertEqual(err_doc["error"], "baseline_conflict")
            self.assertEqual((err_doc["expected_baseline"], err_doc["actual_baseline"]), (None, "w1-exec@3"))
            self.assertEqual(log_path.read_bytes(), before_bytes)
            self.assertEqual(pipeline.get_problem(lab, "w1-roles")["approved_baseline"], "w1-exec@3")

            # Stage & run @4 (intentional regression: BASE = 0.40 vs @3 0.80) -> candidate_score=0.4, baseline_score=0.8
            obs3 = agent_loop.observe_problem(lab, "w1-roles")
            st4 = agent_sandbox.stage_candidate(
                obs3.workspace, obs3.specs,
                patches={"run.py": [{"old": "BASE = 0.8", "new": "BASE = 0.4"}]},
                hypothesis="Experimental refactor @4 (initial regression)",
            )
            out4 = agent_loop.run_candidate(lab, st4, "w1-roles", lang="en")
            self.assertEqual(out4.verdict, "not_supported")
            self.assertAlmostEqual(out4.candidate_score, 0.4, places=6)
            self.assertAlmostEqual(out4.baseline_score, 0.8, places=6)
            self.assertAlmostEqual(out4.score, 0.4, places=6)  # NEVER max(0.4, 0.8) = 0.8!
            self.assertEqual(pipeline.get_problem(lab, "w1-roles")["approved_baseline"], "w1-exec@3")

            # Human records HOLD decision on @4 with conditions
            hold4 = pipeline.record_decision(
                lab, "w1-roles", action="hold", exp_id=out4.exp_id, target_pin="w1-exec@4",
                reason="Keep @4 refactor on hold until resolve_rate recovers",
                conditions=["resolve_rate >= 0.90", "verify memory footprint"],
                expected_baseline="w1-exec@3",
            )
            self.assertEqual((hold4["previous_baseline"], hold4["new_baseline"]), ("w1-exec@3", "w1-exec@3"))

            # Core Ch.3 test: Stage @5 from code_parent=@4 while comparing against approved_baseline=@3!
            obs4 = agent_loop.observe_problem(lab, "w1-roles")
            self.assertEqual(obs4.context["approved_baseline"], "w1-exec@3")
            self.assertEqual(len(obs4.context["prior_hold_conditions"]), 1)
            st5 = agent_sandbox.stage_candidate(
                obs4.workspace, obs4.specs,
                patches={"run.py": [{"old": "EXTRA = 0.0", "new": "EXTRA = 0.55"}]},
                hypothesis="Fix @4 refactor with +0.55 boost vs approved @3",
                parent_pin="w1-exec@4",
                baseline_pin="w1-exec@3",
            )
            self.assertEqual((st5.code_parent, st5.baseline_pin, st5.candidate_pin), ("w1-exec@4", "w1-exec@3", "w1-exec@5"))
            src5 = (st5.cand_dir / "run.py").read_text(encoding="utf-8")
            self.assertIn("BASE = 0.4", src5)     # Inherited @4 code, NOT @3!
            self.assertIn("EXTRA = 0.55", src5)   # Patched on top of @4!
            exp5_txt = st5.exp_yaml.read_text(encoding="utf-8")
            self.assertIn("w1-exec@3", exp5_txt)  # Compares against approved baseline @3!
            self.assertIn("w1-exec@5", exp5_txt)

            out5 = agent_loop.run_candidate(lab, st5, "w1-roles", lang="en")
            self.assertEqual(out5.verdict, "supported")
            self.assertAlmostEqual(out5.candidate_score, 0.95, places=6)
            self.assertAlmostEqual(out5.baseline_score, 0.8, places=6)
            self.assertEqual((out5.code_parent, out5.baseline_pin, out5.candidate_pin), ("w1-exec@4", "w1-exec@3", "w1-exec@5"))
            self.assertEqual(pipeline.get_problem(lab, "w1-roles")["approved_baseline"], "w1-exec@3")

            # Past ledger conclusions remain 100% untouched
            self.assertEqual(pipeline.compare(lab, out3.exp_id)["verdict"], "supported")
            self.assertEqual(pipeline.compare(lab, out4.exp_id)["verdict"], "not_supported")

            # MCP decision_list + CLI review + backup/verify include decisions ledger
            err_l, listed_d = mcp_call(srv, "decision_list", {"problem_id": "w1-roles", "include_drafts": True})
            self.assertFalse(err_l, listed_d)
            self.assertEqual(len(listed_d), 3)  # 2 human decisions + 1 draft
            rev_cli = json.loads(subprocess.check_output([
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool),
                "review", out5.exp_id, "--problem", "w1-roles",
            ], env=env, text=True))
            rev_core_cli = json.loads(subprocess.check_output([
                sys.executable, "-B", "-m", "autolab.cli", "--home", str(home), "--pool", str(pool),
                "review", out5.exp_id,
            ], env=env, text=True))
            self.assertEqual(rev_core_cli["schema"], "autolab.review.v1")
            self.assertEqual(rev_core_cli["primary"]["candidate"], rev_cli["primary"]["candidate"])
            self.assertEqual(rev_cli["schema"], "autolab.review.v1")
            self.assertEqual(rev_cli["review_id"], out5.review_id)
            self.assertEqual(len(rev_cli["prior_hold_conditions"]), 1)
            self.assertEqual(rev_cli["prior_hold_conditions"][0]["condition_checks"][0]["status"], "checkable_in_current_review")
            self.assertEqual(rev_cli["prior_hold_conditions"][0]["condition_checks"][1]["status"], "manual_check_required")
            res_cli = json.loads(subprocess.check_output([
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool),
                "resume", "w1-roles",
            ], env=env, text=True))
            self.assertEqual((res_cli["schema"], res_cli["state"], res_cli["approved_baseline"]), ("autolab.research_state.v1", "done", "w1-exec@3"))
            bkp = tmp / "backup"
            pipeline.backup(lab, bkp)
            ver = pipeline.verify(bkp)
            self.assertTrue(ver["decisions_ok"] and ver["decisions_files"] >= 1)


class TestWave1ReviewKernelSevenRules(unittest.TestCase):
    """A03 & A05: Chapter 8 all 7 comparison rules + isolation disclosure + zero secret/log leakage."""

    def test_all_seven_comparison_rules_and_honest_isolation(self):
        # Rule 1a: min direction (lower is better) & max direction (higher is better)
        r_min = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"latency_ms": 100.0}, "outcomes": {"success": 5}},
            candidate={"pin": "c@2", "metrics": {"latency_ms": 80.0}, "outcomes": {"success": 5}},
            metric_specs=[{"key": "latency_ms", "direction": "min", "primary": True}],
        )
        self.assertEqual((r_min["primary"]["outcome_label"], r_min["primary"]["symbol"], r_min["primary"]["delta"]), ("improved", "+", -20.0))
        self.assertEqual(r_min["verdict"], "improved")
        self.assertEqual((r_min["isolation"], r_min["isolation_unverified"]), ("unverified_host", True))

        # Rule 1b: evaluator/dataset mismatch -> inconclusive & comparable=False
        r_mis = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.5}, "evaluator": "ev@1", "dataset": "d1", "outcomes": {"success": 3}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.9}, "evaluator": "ev@2", "dataset": "d1", "outcomes": {"success": 3}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        self.assertFalse(r_mis["comparable"])
        self.assertEqual(r_mis["verdict"], "inconclusive")
        self.assertTrue(any("evaluator_mismatch" in x for x in r_mis["comparability_issues"]))

        # Rule 2a: baseline == 0 -> relative_delta=None + baseline_zero (never inf/NaN)
        r_zero = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.0}, "outcomes": {"success": 3}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.25}, "outcomes": {"success": 3}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        self.assertIsNone(r_zero["primary"]["relative_delta"])
        self.assertEqual(r_zero["primary"]["relative_delta_note"], "baseline_zero")
        self.assertEqual(r_zero["primary"]["outcome_label"], "improved")

        # Rule 2b: delta == 0 -> tied (=), NEVER improved
        r_tie = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.75}, "outcomes": {"success": 3}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.75}, "outcomes": {"success": 3}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        self.assertEqual((r_tie["primary"]["outcome_label"], r_tie["primary"]["symbol"], r_tie["verdict"]), ("tied", "=", "tied"))

        # Rule 3: sample_mismatch -> inconclusive + exploratory_intersection separated
        r_samp = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.6}, "sample_ids": ["s1", "s2", "s3"], "outcomes": {"success": 3}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.9}, "sample_ids": ["s1", "s2", "s4"], "outcomes": {"success": 3}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_samp["sample_mismatch"])
        self.assertFalse(r_samp["comparable"])
        self.assertEqual(r_samp["verdict"], "inconclusive")
        self.assertTrue(r_samp["exploratory_intersection"]["exploratory_only"])
        self.assertEqual(r_samp["exploratory_intersection"]["common_samples"], ["s1", "s2"])
        self.assertEqual(r_samp["exploratory_intersection"]["missing_in_candidate"], ["s3"])
        self.assertEqual(r_samp["exploratory_intersection"]["missing_in_baseline"], ["s4"])

        # Rule 4: multi-metric constraints -> BOTH primary improvement AND violation shown, auto_adopt_allowed=False
        r_con = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.70, "latency_ms": 90.0}, "outcomes": {"success": 5}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.85, "latency_ms": 145.0}, "outcomes": {"success": 5}},
            metric_specs=[
                {"key": "acc", "direction": "max", "primary": True},
                {"key": "latency_ms", "direction": "min", "maximum": 100.0},
            ],
        )
        self.assertEqual(r_con["primary"]["outcome_label"], "improved")
        self.assertEqual(r_con["verdict"], "constraint_violated")
        self.assertFalse(r_con["auto_adopt_allowed"])
        self.assertEqual(len(r_con["constraint_violations"]), 1)
        self.assertEqual(r_con["constraint_violations"][0]["metric"], "latency_ms")

        # Rule 5: infra_error vs task_failure separation + disclosed excluded denominator
        r_den = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.6}, "outcomes": {"success": 6, "task_failure": 4}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.75}, "outcomes": {"success": 6, "task_failure": 2, "infra_error": 2}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        cd = r_den["candidate"]["denominator"]
        self.assertEqual((cd["planned"], cd["valid_denominator"], cd["excluded_count"]), (10, 8, 2))
        self.assertEqual(cd["excluded_reasons"], {"infra_error": 2})
        self.assertTrue(cd["denominator_disclosed"] and cd["incomplete"])
        self.assertTrue(r_den["incomplete"])

        # Rule 6: reused_from excluded from independent seeds
        r_reuse = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.6}, "seed_count": 2, "outcomes": {"success": 2}},
            candidate={"pin": "c@2", "metrics": {"acc": 0.8}, "seed_count": 2, "reused_from": ["run-old-1"], "outcomes": {"success": 2}},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_reuse["candidate"]["reused"])
        self.assertEqual(r_reuse["candidate"]["reused_from"], ["run-old-1"])
        self.assertEqual(r_reuse["candidate"]["independent_seeds"], 1)

        # Rule 7: prior_hold_conditions classified + no secret/raw log leakage (A05)
        r_hold = review_module.compare_runs(
            baseline={"pin": "b@1", "metrics": {"acc": 0.6}, "outcomes": {"success": 2}, "log_tail": "SECRET_LOG"},
            candidate={"pin": "c@2", "metrics": {"acc": 0.85}, "outcomes": {"success": 2}, "api_key": "sk-secret"},
            metric_specs=[{"key": "acc", "direction": "max", "primary": True}],
            prior_holds=[{"decision_id": "dec-1", "reason": "hold", "conditions": ["acc >= 0.80", "manual audit"]}],
        )
        conds = r_hold["prior_hold_conditions"][0]["condition_checks"]
        self.assertEqual(conds[0]["status"], "checkable_in_current_review")
        self.assertEqual(conds[1]["status"], "manual_check_required")
        raw = json.dumps(r_hold)
        for leaked in ("SECRET_LOG", "sk-secret", "log_tail", "api_key"):
            self.assertNotIn(leaked, raw)


class TestWave1AsyncDetachIdempotencyAndResume(unittest.TestCase):
    """A04: events_all (>200), detached SIGKILL survival, request_id idempotency, crash-safe research_resume."""

    def test_events_all_no_200_cap(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            lab = core_pipeline.Lab(tmp / "home")
            for idx in range(230):
                lab.ledger.event("test", "ping", None, idx=idx)
            self.assertEqual(len(lab.ledger.events()), 200)
            all_evs = core_pipeline.events_all(lab)
            self.assertEqual(len(all_evs), 230)
            self.assertEqual(all_evs[0]["detail"]["idx"], 0)
            self.assertEqual(all_evs[-1]["detail"]["idx"], 229)

    def test_detached_survives_caller_sigkill_and_request_id_idempotency(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            ws = home / "workspaces/w1-detach"
            _make_role_workspace(ws, initial_base=0.50)
            pipeline.create_problem(lab, "Detach Survival", "Survive SIGKILL", problem_id="w1-detach", workspace_dir=str(ws))
            obs = agent_loop.observe_problem(lab, "w1-detach")
            # Add sleep in staged candidate so caller SIGKILL + live reattach happen while controller is actively running
            st = agent_sandbox.stage_candidate(
                obs.workspace, obs.specs,
                patches={"run.py": [{"old": "BASE = 0.5", "new": "import time; time.sleep(1.0)\nBASE = 0.85"}]},
                hypothesis="Slow detached candidate survives caller SIGKILL",
            )
            env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}
            caller_code = (
                "import json, sys, time\n"
                "from autolab_p import agent_loop, pipeline\n"
                f"lab = pipeline.PhysLab({str(home)!r}, {str(pool)!r})\n"
                f"staged = {{'cand_yaml': {str(st.cand_yaml)!r}, 'exp_yaml': {str(st.exp_yaml)!r}, "
                f"'prev_pin': {st.prev_pin!r}, 'new_pin': {st.new_pin!r}, 'code_parent': {st.code_parent!r}, "
                f"'baseline_pin': {st.baseline_pin!r}, 'candidate_pin': {st.candidate_pin!r}, "
                f"'edit_summary': 'sigkill test', 'code_diff': ''}}\n"
                "res = agent_loop.run_candidate(lab, staged, 'w1-detach', detach=True, request_id='req-sigkill-1')\n"
                "print(json.dumps(res, default=str), flush=True)\n"
                "time.sleep(60)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-B", "-c", caller_code], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                line = proc.stdout.readline()
                if not line:
                    self.fail(proc.stderr.read())
                launched = json.loads(line)
                self.assertTrue(launched["started"])
                self.assertFalse(launched["deduplicated"])
                self.assertTrue(launched["job_id"])
                # Verify caller process is STILL alive, then IMMEDIATELY SIGKILL it!
                self.assertIsNone(proc.poll())
                os.kill(proc.pid, signal.SIGKILL)
                rc = proc.wait(timeout=10)
                self.assertEqual(rc, -signal.SIGKILL)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

            # Live reattach check while detached setsid controller is actively running
            live_st = resume_module.research_resume(lab, "w1-detach", apply=True)
            self.assertIn(live_st["state"], ("running", "done"))
            if live_st["state"] == "running":
                self.assertTrue(live_st["reattached"])
                self.assertFalse(live_st["resumed"])
                self.assertEqual(live_st["next_action"], "wait_running")

            # Wait for detached setsid controller to complete on its own
            exp_id = launched["exp_id"]
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                if pipeline.status(lab, exp_id)["state"] == "done" and not pipeline.is_exp_active(lab, exp_id):
                    break
                time.sleep(0.1)
            self.assertEqual(pipeline.status(lab, exp_id)["state"], "done")
            self.assertEqual(pipeline.compare(lab, exp_id)["verdict"], "supported")
            fin_evs = pipeline.events_all(lab, exp_id=exp_id, kind="job_finished")
            self.assertEqual(len(fin_evs), 1)
            self.assertEqual(fin_evs[0]["detail"]["job_id"], launched["job_id"])
            runs_before = len(pipeline.trace(lab, exp_id)["runs"])

            # Repeat exact same request_id -> deduplicated=True, started=False, 0 new runs, still 1 job_finished!
            dup = agent_loop.run_candidate(lab, st, "w1-detach", detach=True, request_id="req-sigkill-1")
            self.assertTrue(dup["deduplicated"])
            self.assertFalse(dup["started"])
            self.assertEqual((dup["job_id"], dup["exp_id"]), (launched["job_id"], exp_id))
            self.assertEqual(len(pipeline.trace(lab, exp_id)["runs"]), runs_before)
            self.assertEqual(len(pipeline.events_all(lab, exp_id=exp_id, kind="job_finished")), 1)

    def test_crash_safe_research_resume_preserves_valid_slots_and_guards_stopped_and_budget(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            ws = home / "workspaces/w1-resume"
            for sub in ("runtime", "exec-v1", "benchmark"):
                (ws / sub).mkdir(parents=True)
            py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
            (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
            write_yaml(ws / "runtime/runtime.yaml", {
                "schema": "autolab.runtime.v1", "name": "res-cpu", "version": "1", "evidence_tier": "smoke",
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
                "provides": ["python3"],
            })
            marker = tmp / "seed3_crashed_once.flag"
            (ws / "exec-v1/run.py").write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "seed = int(cfg['seed'])\n"
                f"marker = Path({str(marker)!r})\n"
                "if seed == 3 and not marker.exists():\n"
                "    marker.write_text('crashed', encoding='utf-8')\n"
                "    sys.exit(2)\n"
                "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
                "(out / 'out.json').write_text(json.dumps({'seed': seed}))\n",
                encoding="utf-8",
            )
            write_yaml(ws / "exec-v1/executor.yaml", {
                "schema": "autolab.executor.v1", "name": "res-exec", "version": "1", "evidence_tier": "smoke",
                "entry": "run.py", "files": ["run.py"],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "outputs": [{"name": "out.json", "kind": "file", "required": True}],
            })
            (ws / "benchmark/d.json").write_text("1\n", encoding="utf-8")
            (ws / "benchmark/eval.py").write_text(
                "import json, os\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
                "seed = int(json.loads((inp / 'out.json').read_text())['seed'])\n"
                "is_task_fail = (seed == 2)\n"
                "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
                "  'schema': 'autolab.metrics.v1',\n"
                "  'primary': {'name': 'acc', 'value': 0.0 if is_task_fail else 1.0},\n"
                "  'secondary': {}, 'n': 1, 'not_judged': 0,\n"
                "  'official': 'failure' if is_task_fail else 'success',\n"
                "  'task': 'failure' if is_task_fail else 'success',\n"
                "}))\n",
                encoding="utf-8",
            )
            write_yaml(ws / "benchmark/benchmark.yaml", {
                "schema": "autolab.benchmark.v1", "name": "res-bm", "version": "1", "evidence_tier": "smoke",
                "data": {"files": ["d.json"], "digest": "sha256:" + digest_of({"d.json": file_sha256(ws / "benchmark/d.json")})},
                "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "metrics": {"primary": {"name": "acc", "higher_is_better": True}},
            })
            exp_yaml = write_yaml(ws / "exp.yaml", {
                "schema": "autolab.exp.v1", "name": "res-4seed", "version": "1", "evidence_tier": "smoke",
                "hypothesis": "4-slot crash recovery", "runtime": "res-cpu@1", "executor": "res-exec@1",
                "benchmark": "res-bm@1", "design": {"kind": "single"}, "seeds": [1, 2, 3, 4],
                "criteria": {"evaluator": "ev", "metric": "acc"},
                "compute": {"max_seconds_per_run": 30}, "limits": {"total_seconds": 300},
            })
            pipeline.create_problem(lab, "Resume Test", "Crash recovery", problem_id="w1-resume", workspace_dir=str(ws))
            agent_loop.register_workspace_base(lab, ws)

            # Simulate real mid-flight crash after slots 1 (success), 2 (task_failure), 3 (infra_error); slot 4 pending!
            planned = core_pipeline.spec.plan(lab.core.ledger, core_pipeline._document(lab.core, exp_yaml))
            exp_id = core_pipeline.spec.exp_id_of(planned)
            runtime = core_pipeline.spec.resolve(lab.core.ledger, "runtime", planned["exp"]["runtime"])
            lab.core.ledger.lock_experiment(exp_id, planned["plan_digest"], planned, "owner")
            pipeline.attach_experiment_to_problem(lab, "w1-resume", exp_id)
            ctx = {
                "lab": lab.core, "exp_id": exp_id, "planned": planned, "runtime": runtime,
                "target": None, "wait_interval": 1, "max_wait": 10, "retry_infra_errors": False,
            }
            for slot in planned["slots"][:3]:
                core_pipeline.run_slot(ctx, slot)

            # 1. Read-only research_resume via MCP (0 writes)
            srv = phys_mcp.Server(lab, "owner")
            err_ro, st_ro = mcp_call(srv, "research_resume", {"problem_id": "w1-resume", "apply": False})
            self.assertFalse(err_ro, st_ro)
            self.assertEqual(st_ro["schema"], "autolab.research_state.v1")
            self.assertEqual((st_ro["state"], st_ro["planned"], st_ro["eligible_to_resume"]), ("interrupted", 4, 2))
            self.assertEqual(st_ro["outcomes"], {"success": 1, "task_failure": 1, "infra_error": 1, "pending": 1})
            self.assertEqual(st_ro["next_action"], "review_resume_plan")
            self.assertEqual((st_ro["isolation"], st_ro["isolation_unverified"]), ("unverified_host", True))

            # 2. Apply crash-safe resume -> ONLY slots 3 (infra_error) and 4 (pending) execute!
            err_ap, st_ap = mcp_call(srv, "research_resume", {"problem_id": "w1-resume", "apply": True})
            self.assertFalse(err_ap, st_ap)
            self.assertTrue(st_ap["resumed"])
            self.assertEqual(st_ap["resumed_slots"], 2)
            self.assertEqual((st_ap["state"], st_ap["eligible_to_resume"]), ("done", 0))
            self.assertEqual(st_ap["outcomes"], {"success": 3, "task_failure": 1, "infra_error": 0, "pending": 0})
            self.assertEqual(st_ap["next_action"], "review_comparison")

            # Verify 0 duplicate re-runs on valid slots 1 (success) and 2 (task_failure)!
            runs = lab.core.ledger.runs_of(exp_id)
            by_slot_stage = {}
            for r in runs:
                by_slot_stage.setdefault((r["slot"], r["stage"]), []).append(r)
            self.assertEqual(len(by_slot_stage[("run/1", "exec")]), 1)
            self.assertEqual(len(by_slot_stage[("run/1", "eval")]), 1)
            self.assertEqual(len(by_slot_stage[("run/2", "exec")]), 1)
            self.assertEqual(len(by_slot_stage[("run/2", "eval")]), 1)
            self.assertEqual(by_slot_stage[("run/2", "eval")][0]["task"], "failure")
            self.assertEqual(len(by_slot_stage[("run/3", "exec")]), 2)  # crashed attempt 1 + resumed attempt 2
            self.assertEqual(len(by_slot_stage[("run/4", "exec")]), 1)

            # 3. Explicitly stopped experiment -> research_resume(apply=True) MUST refuse!
            exp_stop_yaml = write_yaml(ws / "exp-stop.yaml", {
                "schema": "autolab.exp.v1", "name": "res-stop", "version": "1", "evidence_tier": "smoke",
                "hypothesis": "Stopped refusal", "runtime": "res-cpu@1", "executor": "res-exec@1",
                "benchmark": "res-bm@1", "design": {"kind": "single"}, "seeds": [1, 4],
                "criteria": {"evaluator": "ev", "metric": "acc"},
            })
            p_stop = core_pipeline.spec.plan(lab.core.ledger, core_pipeline._document(lab.core, exp_stop_yaml))
            eid_stop = core_pipeline.spec.exp_id_of(p_stop)
            lab.core.ledger.lock_experiment(eid_stop, p_stop["plan_digest"], p_stop, "owner")
            pipeline.attach_experiment_to_problem(lab, "w1-resume", eid_stop)
            pipeline.cancel(lab, eid_stop)
            st_stop = resume_module.research_resume(lab, "w1-resume", apply=False)
            self.assertEqual((st_stop["state"], st_stop["eligible_to_resume"], st_stop["next_action"]), ("stopped", 0, "stopped_by_user"))
            with self.assertRaises(AutoModeError) as ctx_stop:
                resume_module.research_resume(lab, "w1-resume", apply=True)
            self.assertEqual(ctx_stop.exception.reason, "resume_refused_stopped")

            # 4. Budget-exhausted interrupted experiment -> research_resume refuses with budget_exceeded!
            exp_bud_yaml = write_yaml(ws / "exp-bud.yaml", {
                "schema": "autolab.exp.v1", "name": "res-budget", "version": "1", "evidence_tier": "smoke",
                "hypothesis": "Budget exhaustion", "runtime": "res-cpu@1", "executor": "res-exec@1",
                "benchmark": "res-bm@1", "design": {"kind": "single"}, "seeds": [1, 4],
                "criteria": {"evaluator": "ev", "metric": "acc"},
                "compute": {"max_seconds_per_run": 10}, "limits": {"total_seconds": 25},
            })
            p_bud = core_pipeline.spec.plan(lab.core.ledger, core_pipeline._document(lab.core, exp_bud_yaml))
            eid_bud = core_pipeline.spec.exp_id_of(p_bud)
            lab.core.ledger.lock_experiment(eid_bud, p_bud["plan_digest"], p_bud, "owner")
            pipeline.attach_experiment_to_problem(lab, "w1-resume", eid_bud)
            # Record an interrupted attempt that consumed 30s (> total_seconds=25)
            now = time.time()
            row_stub = {
                "slot": "run/1", "stage": "exec", "evaluator": "", "phase": "", "attempt": 1,
                "stage_key": "k1", "composition_digest": p_bud["slots"][0]["composition_digest"], "input_run": None,
            }
            lab.core.ledger.add_run("run-bud-1", eid_bud, row_stub, "running")
            with lab.core.ledger.tx() as con:
                con.execute(
                    "UPDATE runs SET started_at=?, ended_at=?, state='lost', launch='crashed', official='not_judged' "
                    "WHERE run_id='run-bud-1'",
                    (now - 30.0, now),
                )
            st_bud = resume_module.research_resume(lab, "w1-resume", apply=False)
            self.assertTrue(st_bud["budget"]["exhausted"])
            self.assertEqual((st_bud["state"], st_bud["eligible_to_resume"], st_bud["next_action"]), ("interrupted", 0, "budget_exhausted"))
            with self.assertRaises(AutoModeError) as ctx_bud:
                resume_module.research_resume(lab, "w1-resume", apply=True)
            self.assertEqual(ctx_bud.exception.reason, "budget_exceeded")


if __name__ == "__main__":
    unittest.main()
