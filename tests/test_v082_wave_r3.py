"""Wave R3 reliability tests: envelope tracing, DC-01/DC-02, research_resume, migration, RV-01 projects & RoboDojo."""

from __future__ import annotations

import concurrent.futures
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from autolab import envelope as core_envelope
from autolab import ledger as core_ledger
from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import (
    agent_loop,
    agent_sandbox,
    certification,
    decisions,
    migration,
    pipeline,
    problems,
    projects,
    resume as resume_module,
    robodojo_adapter,
)
from autolab_p.agent_backends import AutoModeError
from support import AUTOLAB_ROOT, ROOT, PhysCase, job_python, local_node, pool_doc, wait_for, write_yaml


def _pid_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    stat_p = Path(f"/proc/{pid}/stat")
    if stat_p.is_file():
        try:
            rest = stat_p.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[-1].lstrip()
            if rest.startswith("Z"):
                return True
        except OSError:
            return True
    return False


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"
    return env


def _cli(home: Path | None, pool: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-B", "-m", "autolab_p.cli"]
    if home is not None:
        cmd += ["--home", str(home)]
    if pool is not None:
        cmd += ["--pool", str(pool)]
    cmd += list(args)
    return subprocess.run(cmd, env=_cli_env(), capture_output=True, text=True)


def _make_simple_ws(ws: Path, prefix: str = "r3", initial_val: float = 0.5, *, with_env_param: bool = False) -> None:
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": f"{prefix}-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
        "provides": ["python3"],
    })
    (ws / "exec-v1/run.py").write_text(
        f"import json, os\nfrom pathlib import Path\n"
        f"BASE = {initial_val}\n"
        f"cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        f"bonus = float((cfg.get('params') or {{}}).get('bonus', 0.0))\n"
        f"(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text(json.dumps({{'score': round(BASE + bonus, 6)}}))\n",
        encoding="utf-8",
    )
    params: dict = {"bonus": {"type": "number", "default": 0.0}}
    if with_env_param:
        params["autolab_p_env"] = {"type": "string", "default": ""}
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": f"{prefix}-exec", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": params,
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/d.json").write_text('{"n": 1}\n', encoding="utf-8")
    (ws / "benchmark/score.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
        "sc = float(json.loads((inp / 'out.json').read_text())['score'])\n"
        "scope = os.environ.get('AUTOLAB_EVAL_SCOPE', 'dev')\n"
        "sec = {'dev_score': sc}\n"
        "if scope == 'final_certification':\n"
        "    sec['held_out_score'] = sc\n"
        "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
        "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': sc},\n"
        "  'secondary': sec, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': 'success'\n"
        "}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": f"{prefix}-bm", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["d.json"], "digest": "sha256:" + digest_of({"d.json": file_sha256(ws / "benchmark/d.json")})},
        "evaluators": [{"name": "eval", "version": "1", "entry": "score.py"}],
        "pass_env": ["AUTOLAB_EVAL_SCOPE"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "score", "higher_is_better": True}, "secondary": ["dev_score"]},
    })
    write_yaml(ws / "exp.yaml", {
        "schema": "autolab.exp.v1", "name": f"{prefix}-base", "version": "1", "evidence_tier": "smoke",
        "hypothesis": "Baseline check", "runtime": f"{prefix}-cpu@1", "executor": f"{prefix}-exec@1",
        "benchmark": f"{prefix}-bm@1", "design": {"kind": "single"}, "seeds": [1],
        "criteria": {"evaluator": "eval", "metric": "score"},
    })


class TestWaveR3EnvelopeAndDecisions(PhysCase):
    use_job_python = True

    def test_envelope_causal_chain_and_cli_trace_messages(self):
        pool, lab = self.make_phys_lab("env-chain", with_cache=False)
        home = lab.home
        ws = home / "workspaces/p-env"
        _make_simple_ws(ws, prefix="envp", initial_val=0.4)
        pipeline.create_problem(lab, "Envelope Chain", "Verify full causal message trace", problem_id="p-env", workspace_dir=str(ws))
        agent_loop.register_workspace_base(lab, ws)

        # 1. observe -> stage -> run -> review -> certify -> decide
        obs = agent_loop.observe_problem(lab, "p-env")
        self.assertTrue(obs.msg_id and obs.msg_id.startswith("msg-"))
        self.assertEqual(obs.trace_id, "trc-p-env")

        st2 = agent_sandbox.stage_candidate(obs.workspace, obs.specs, param_updates={"bonus": 0.35}, hypothesis="Boost bonus")
        st_env = agent_loop.record_stage_message(lab, "p-env", st2, parent_msg_id=obs.msg_id)
        out2 = agent_loop.run_candidate(lab, st2, "p-env", lang="en", parent_msg_id=st_env["msg_id"])
        self.assertTrue(out2.msg_id and out2.review_msg_id)

        cert = certification.certify_candidate(
            lab, "p-env", pin="envp-exec@2", baseline_pin="envp-exec@1",
            granted_by="owner", parent_msg_id=out2.review_msg_id,
        )
        self.assertEqual(cert["parent_msg_id"], out2.review_msg_id)
        self.assertTrue(cert["msg_id"].startswith("msg-"))

        dec = pipeline.record_decision(
            lab, "p-env", action="adopt", exp_id=cert["exp_id"], target_pin="envp-exec@2",
            expected_baseline=None, reason="Adopt certified @2", parent_msg_id=cert["msg_id"],
        )
        self.assertEqual(dec["parent_msg_id"], cert["msg_id"])
        self.assertTrue(dec["msg_id"].startswith("msg-"))

        # Full causal chain verification
        chain = core_envelope.verify_chain(home, "p-env")
        self.assertTrue(chain["ok"], chain)
        kinds = [m["kind"] for m in chain["messages"]]
        for req_k in ("observation", "stage", "plan", "run", "review", "certification", "decision"):
            self.assertIn(req_k, kinds)

        # Raw log file must NEVER contain secrets or held_out values
        raw_log = (core_envelope.messages_dir(home) / "trc-p-env.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("held_out", raw_log)
        self.assertNotIn("api_key", raw_log)

        # find_message + CLI trace-messages (both problem_id and msg_id, read-only)
        found = core_envelope.find_message(home, dec["msg_id"])
        self.assertIsNotNone(found)
        self.assertEqual(found["subject_id"], dec["decision_id"])

        cli_tr = _cli(home, pool, "trace-messages", "p-env")
        self.assertEqual(cli_tr.returncode, 0, cli_tr.stderr)
        tr_doc = json.loads(cli_tr.stdout)
        self.assertTrue(tr_doc["ok"])
        self.assertEqual(tr_doc["count"], chain["count"])

        cli_msg = _cli(home, pool, "trace-messages", dec["msg_id"])
        self.assertEqual(cli_msg.returncode, 0, cli_msg.stderr)
        msg_doc = json.loads(cli_msg.stdout)
        self.assertEqual(msg_doc["message"]["msg_id"], dec["msg_id"])
        self.assertTrue(msg_doc["trace"]["ok"])

        # Cross-trace parent_msg_id MUST fail closed (0 writes!)
        other_env = core_envelope.emit_message(
            home, trace_id="trc-other-prob", producer="test", kind="observation", subject_id="other-prob",
        )
        before_decs = (decisions.decisions_dir(home) / "p-env.jsonl").read_bytes()
        with self.assertRaises(decisions.DecisionError) as cm_x:
            pipeline.record_decision(
                lab, "p-env", action="hold", exp_id=out2.exp_id, target_pin="envp-exec@2",
                reason="Cross-trace spoof", parent_msg_id=other_env["msg_id"],
            )
        self.assertEqual(cm_x.exception.reason, "invalid_parent_msg_id")
        self.assertEqual((decisions.decisions_dir(home) / "p-env.jsonl").read_bytes(), before_decs)

        # Tampered message log (dangling parent) caught by verify_chain
        bad_line = json.dumps({
            "schema": core_envelope.MESSAGE_SCHEMA, "msg_id": "msg-" + "f" * 16,
            "parent_msg_id": "msg-" + "0" * 16, "trace_id": "trc-p-env",
            "producer": "tamper", "kind": "decision", "subject_id": "x",
            "payload_digest": "sha256:" + "a" * 64, "ts": time.time(),
        }) + "\n"
        with (core_envelope.messages_dir(home) / "trc-p-env.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(bad_line)
        bad_chain = core_envelope.verify_chain(home, "p-env")
        self.assertFalse(bad_chain["ok"])
        self.assertTrue(any("dangling" in p for p in bad_chain["problems"]))

    def test_dc01_strict_evidence_verification_and_manual_override(self):
        _, lab = self.make_phys_lab("dc01-verify", with_cache=False)
        home = lab.home
        ws_a, ws_b = home / "workspaces/prob-a", home / "workspaces/prob-b"
        _make_simple_ws(ws_a, prefix="pa", initial_val=0.4)
        _make_simple_ws(ws_b, prefix="pb", initial_val=0.5)
        pipeline.create_problem(lab, "Prob A", "Goal A", problem_id="prob-a", workspace_dir=str(ws_a))
        pipeline.create_problem(lab, "Prob B", "Goal B", problem_id="prob-b", workspace_dir=str(ws_b))
        agent_loop.register_workspace_base(lab, ws_a)
        agent_loop.register_workspace_base(lab, ws_b)

        st_a = agent_sandbox.stage_candidate(ws_a, param_updates={"bonus": 0.3}, hypothesis="A@2")
        out_a = agent_loop.run_candidate(lab, st_a, "prob-a", lang="en")
        st_b = agent_sandbox.stage_candidate(ws_b, param_updates={"bonus": 0.2}, hypothesis="B@2")
        out_b = agent_loop.run_candidate(lab, st_b, "prob-b", lang="en")

        dec_file = decisions.decisions_dir(home) / "prob-a.jsonl"

        # 1. Non-existent exp_id -> unknown_experiment (0 writes)
        with self.assertRaises(decisions.DecisionError) as c1:
            pipeline.record_decision(lab, "prob-a", action="adopt", exp_id="exp-ghost-999", target_pin="pa-exec@2", reason="ghost")
        self.assertEqual(c1.exception.reason, "unknown_experiment")
        self.assertFalse(dec_file.exists())

        # 2. Cross-problem exp_id -> experiment_problem_mismatch (0 writes)
        with self.assertRaises(decisions.DecisionError) as c2:
            pipeline.record_decision(lab, "prob-a", action="adopt", exp_id=out_b.exp_id, target_pin="pb-exec@2", reason="cross")
        self.assertEqual(c2.exception.reason, "experiment_problem_mismatch")
        self.assertFalse(dec_file.exists())

        # 3. Non-existent / mismatched target_pin -> invalid_target_pin (0 writes)
        with self.assertRaises(decisions.DecisionError) as c3:
            pipeline.record_decision(lab, "prob-a", action="adopt", exp_id=out_a.exp_id, target_pin="pa-exec@99", reason="fake pin")
        self.assertEqual(c3.exception.reason, "invalid_target_pin")
        self.assertFalse(dec_file.exists())

        # 4. Stale/spoofed review_id -> stale_review_id (0 writes)
        with self.assertRaises(decisions.DecisionError) as c4:
            pipeline.record_decision(
                lab, "prob-a", action="adopt", exp_id=out_a.exp_id, target_pin="pa-exec@2",
                review_id="rev-0000000000000000", reason="stale rev",
            )
        self.assertEqual(c4.exception.reason, "stale_review_id")
        self.assertFalse(dec_file.exists())

        # 5. Path traversal problem_id -> invalid_problem_id
        for bad_pid in ("../escape", "bad/slash", "prob\nnewline"):
            with self.assertRaises(decisions.DecisionError) as c_bad:
                pipeline.record_decision(lab, bad_pid, action="hold", exp_id=out_a.exp_id, reason="escape")
            self.assertEqual(c_bad.exception.reason, "invalid_problem_id")

        # 6. Direct decisions.record_decision without server verification or manual_override fails closed
        with self.assertRaises(decisions.DecisionError) as c_dir:
            decisions.record_decision(home, "prob-a", action="adopt", exp_id="fake", target_pin="x@1", reason="bypass")
        self.assertEqual(c_dir.exception.reason, "unverified_decision_evidence")

        # 7. review_id=None (setdefault bug) + spoofed evidence_refs -> server reconstructs both!
        dec_ok = pipeline.record_decision(
            lab, "prob-a", action="adopt", exp_id=out_a.exp_id, target_pin="pa-exec@2",
            review_id=None, evidence_refs=["spoofed-ref-999"], expected_baseline=None, reason="Verified adopt",
        )
        self.assertEqual(dec_ok["review_id"], out_a.review_id)
        self.assertIn(out_a.review_id, dec_ok["evidence_refs"])
        self.assertNotIn("spoofed-ref-999", dec_ok["evidence_refs"])

        # 8. manual_override requires non-empty evidence_refs
        with self.assertRaises(decisions.DecisionError) as c_mo:
            pipeline.record_decision(
                lab, "prob-a", action="hold", exp_id="external-manual-1", reason="Manual review",
                manual_override=True,
            )
        self.assertEqual(c_mo.exception.reason, "manual_override_requires_evidence")
        dec_mo = pipeline.record_decision(
            lab, "prob-a", action="hold", exp_id="external-manual-1", reason="External lab audit signoff",
            manual_override=True, evidence_refs=["audit:report-2026-12-31"],
        )
        self.assertTrue(dec_mo["manual_override"])

        # 9. External stores (imports + project_runs + robodojo_evals) validated with problem ownership!
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tp = Path(td)
            fb, fc = tp / "b.json", tp / "c.json"
            fb.write_text(json.dumps({"latency_ms": 100.0, "outcomes": {"success": 2}, "evaluator": "ev", "dataset": "ds"}), encoding="utf-8")
            fc.write_text(json.dumps({"latency_ms": 80.0, "outcomes": {"success": 2}, "evaluator": "ev", "dataset": "ds"}), encoding="utf-8")
            imp = projects.import_results(
                lab, problem_id="prob-a", baseline_path=fb, candidate_path=fc, metrics=["latency_ms:min:ms"],
            )
            dec_imp = pipeline.record_decision(
                lab, "prob-a", action="hold", exp_id=imp["import_id"], target_pin=imp["candidate_label"],
                reason="Hold imported result",
            )
            self.assertEqual(dec_imp["review_id"], imp["review"]["review_id"])
            with self.assertRaises(decisions.DecisionError) as c_imp_x:
                pipeline.record_decision(lab, "prob-b", action="hold", exp_id=imp["import_id"], reason="wrong prob")
            self.assertEqual(c_imp_x.exception.reason, "experiment_problem_mismatch")

    def test_dc02_split_brain_reconciliation_idempotency_and_unified_lock(self):
        _, lab = self.make_phys_lab("dc02-atom", with_cache=False)
        home = lab.home
        ws = home / "workspaces/dc02-p"
        _make_simple_ws(ws, prefix="dc2", initial_val=0.4)
        pipeline.create_problem(lab, "DC02 Atomicity", "No split brain", problem_id="dc02-p", workspace_dir=str(ws))
        agent_loop.register_workspace_base(lab, ws)
        st2 = agent_sandbox.stage_candidate(ws, param_updates={"bonus": 0.25}, hypothesis="@2")
        out2 = agent_loop.run_candidate(lab, st2, "dc02-p", lang="en")

        # 1. Inject OSError when updating problems/dc02-p.json right after decision ledger append!
        real_replace = os.replace

        def _fail_prob_replace(src, dst):
            if str(dst).endswith("problems/dc02-p.json"):
                raise OSError("simulated power loss writing problem record")
            return real_replace(src, dst)

        with mock.patch("os.replace", side_effect=_fail_prob_replace):
            with self.assertRaises(OSError):
                pipeline.record_decision(
                    lab, "dc02-p", action="adopt", exp_id=out2.exp_id, target_pin="dc2-exec@2",
                    expected_baseline=None, reason="Adopt under crash", decision_id="dec-crash-01",
                )

        # Single source of truth: reload reconciles approved_baseline from committed decision ledger -> 0 split-brain!
        reloaded = problems.load_problem_record(home, "dc02-p")
        self.assertEqual(reloaded["approved_baseline"], "dc2-exec@2")
        self.assertEqual(pipeline.get_problem(lab, "dc02-p")["approved_baseline"], "dc2-exec@2")

        # Idempotent replay with same decision_id: 0 duplicate lines, self-heals problems JSON on disk!
        log_path = decisions.decisions_dir(home) / "dc02-p.jsonl"
        before_bytes = log_path.read_bytes()
        replay = pipeline.record_decision(
            lab, "dc02-p", action="adopt", exp_id=out2.exp_id, target_pin="dc2-exec@2",
            expected_baseline=None, reason="Adopt under crash", decision_id="dec-crash-01",
        )
        self.assertTrue(replay.get("idempotent_replay"))
        self.assertEqual(log_path.read_bytes(), before_bytes)
        on_disk = json.loads((problems.problems_dir(home) / "dc02-p.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["approved_baseline"], "dc2-exec@2")

        # Conflicting decision_id rejected
        with self.assertRaises(decisions.DecisionError) as c_conf:
            pipeline.record_decision(
                lab, "dc02-p", action="reject", exp_id=out2.exp_id, target_pin="dc2-exec@2",
                reason="Conflict", decision_id="dec-crash-01",
            )
        self.assertEqual(c_conf.exception.reason, "decision_id_conflict")

        # Unified lock file: locks/problem-dc02-p.lock exists, NO decision-dc02-p.lock!
        self.assertTrue((home / "locks" / "problem-dc02-p.lock").is_file())
        self.assertFalse((home / "locks" / "decision-dc02-p.lock").exists())

        # 10 concurrent adopts with expected_baseline="dc2-exec@2" -> exactly 1 wins, 9 get baseline_conflict!
        def _race(i: int) -> str:
            try:
                pipeline.record_decision(
                    lab, "dc02-p", action="adopt", exp_id=out2.exp_id, target_pin="dc2-exec@1",
                    expected_baseline="dc2-exec@2", reason=f"race-{i}",
                )
                return "ok"
            except decisions.DecisionError as err:
                return err.reason

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            results = list(ex.map(_race, range(10)))
        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(results.count("baseline_conflict"), 9, results)


class TestWaveR3ResumeMigrationProjectsRobodojo(PhysCase):
    use_job_python = True

    def test_research_resume_hil_without_jobs_stopped_priority_and_writable_lab(self):
        _, lab = self.make_phys_lab("res-hil", with_cache=False)
        home = lab.home
        ws = home / "workspaces/hil-p"
        _make_simple_ws(ws, prefix="hil", initial_val=0.5, with_env_param=True)
        env_yaml = write_yaml(ws / "env_hil.yaml", {
            "schema": "autolab_p.environment.v1", "name": "hil-cell", "version": "1",
            "evidence_tier": "smoke", "mode": "hardware_in_loop",
            "simulator": {"engine": "isaacsim", "version": "6.0", "timestep_s": 0.01},
            "embodiment": {"kind": "arm", "dof": 6},
            "safety": {"require_clearance": True, "on_violation": "stop", "max_joint_vel": 1.0, "max_force_n": 10.0},
        })
        pipeline.register_env(lab, [env_yaml])
        pipeline.register(lab, [ws / "runtime/runtime.yaml", ws / "exec-v1/executor.yaml", ws / "benchmark/benchmark.yaml"])
        exp_hil = write_yaml(ws / "exp-hil.yaml", {
            "schema": "autolab.exp.v1", "name": "hil-exp", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "HIL interrupted", "runtime": "hil-cpu@1", "executor": "hil-exec@1",
            "benchmark": "hil-bm@1", "environment": "hil-cell@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "eval", "metric": "score"},
        })
        pl = pipeline.plan_physical(lab, exp_hil)
        eid = pl["exp_id"]
        # Seed interrupted HIL experiment in ledger WITHOUT any jobs/*.json and WITHOUT workspace_dir on problem!
        lab.core.ledger.lock_experiment(eid, pl["plan_digest"], {**pl, "compositions": {}}, "owner")
        # Rebuild full planned plan with compositions via core spec.plan
        from autolab import spec as core_spec
        clean_exp, merged_opts, _ = pipeline._prepare_launch(lab, exp_hil)
        full_pl = core_spec.plan(lab.core.ledger, core_spec.compose(lab.core.ledger, clean_exp, None, merged_opts))
        with lab.core.ledger.tx() as db:
            db.execute("UPDATE experiments SET plan = ? WHERE exp_id = ?", (json.dumps(full_pl), eid))
        pipeline.create_problem(
            lab, "HIL Prob", "Goal", problem_id="hil-p", domain="physical",
            benchmark_pin="hil-bm@1", environment_pin="hil-cell@1",
        )
        pipeline.attach_experiment_to_problem(lab, "hil-p", eid)
        self.assertFalse((home / "jobs").exists())

        # Even with 0 jobs/*.json and workspace_dir=None, research_resume(apply=True) MUST block HIL!
        with self.assertRaises(AutoModeError) as cm_hil:
            resume_module.research_resume(lab, "hil-p", apply=True, granted_by="owner")
        self.assertEqual(cm_hil.exception.reason, "auto_mode_hardware_forbidden")

        # Stopped priority over alive + atomic lock_experiment(refuse_if_stopped=True)
        lab.core.ledger.set_experiment(eid, "stopped")
        with self.assertRaises(core_ledger.LedgerError) as cm_lock:
            lab.core.ledger.lock_experiment(eid, full_pl["plan_digest"], full_pl, "owner", refuse_if_stopped=True)
        self.assertEqual(cm_lock.exception.reason, "experiment_stopped")

        exp_lock = lab.core.ledger.exp_lock(eid)
        try:
            self.assertTrue(pipeline.is_exp_active(lab, eid))
            st_doc = resume_module.research_resume(lab, "hil-p", apply=False)
            self.assertEqual(st_doc["state"], "stopped")
            with self.assertRaises(AutoModeError) as cm_st:
                resume_module.research_resume(lab, "hil-p", apply=True, granted_by="owner")
            self.assertEqual(cm_st.exception.reason, "resume_refused_stopped")
        finally:
            exp_lock.release()

        # Ghost job pointing to unknown exp_id does not shadow real valid exp_id
        jobs_d = agent_loop.jobs_dir(home)
        jobs_d.mkdir(parents=True, exist_ok=True)
        (jobs_d / "job-ghost.json").write_text(json.dumps({
            "schema": "autolab_p.job.v1", "job_id": "job-ghost", "problem_id": "hil-p",
            "exp_id": "exp-nonexistent-999", "created_at": time.time() + 9999,
        }), encoding="utf-8")
        st_valid = resume_module.research_resume(lab, "hil-p", apply=False)
        self.assertEqual(st_valid["exp_id"], eid)

        # writable_lab preserves custom artifacts dir AND _pool_static dict
        custom_art = home.parent / "custom-artifacts"
        static_pool = pool_doc("static", [local_node(home.parent / "snode", python=job_python())])
        ro_lab = pipeline.PhysLab(home, static_pool, custom_art, read_only=True)
        w_lab = agent_loop.writable_lab(ro_lab)
        self.assertEqual(w_lab.core.store.root.resolve(), custom_art.resolve())
        self.assertEqual(w_lab.core._pool_static, static_pool)

        # eligible_to_resume excludes slots that already exhausted 3 attempts (MAX_ATTEMPTS + 1)
        lab.core.ledger.set_experiment(eid, "running")
        slot = full_pl["slots"][0]
        sname = f"{slot['arm']}/{slot['seed']}"
        for att in (1, 2, 3):
            lab.core.ledger.add_run(
                f"run-exh-{att}", eid,
                {"slot": sname, "stage": "exec", "evaluator": "", "phase": "", "attempt": att,
                 "stage_key": "k", "composition_digest": slot["composition_digest"], "input_run": None},
                "ended", exit_code=1, timed_out=0, launch="started", collection="pending",
                task="unknown", official="not_judged", intervention="not_triggered",
            )
        self.assertEqual(pipeline.eligible_resume_slots(lab, eid, retry_infra_errors=True), 0)
        st_exh = resume_module.research_resume(lab, "hil-p", apply=False)
        self.assertEqual(st_exh["eligible_to_resume"], 0)

    def test_migration_path_rewrite_wal_immutability_locks_and_strict_manifests(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            src_home = tmp / "src_home"
            pool_p = write_yaml(src_home / "pool.yaml", pool_doc("local", [local_node(src_home / "nodes/local", python=job_python())]))
            lab = pipeline.PhysLab(src_home, pool_p)
            ws = src_home / "workspaces/mig-p"
            _make_simple_ws(ws, prefix="mig", initial_val=0.4)
            pipeline.create_problem(lab, "Mig Test", "Verify migration", problem_id="mig-p", workspace_dir=str(ws))
            agent_loop.register_workspace_base(lab, ws)
            st2 = agent_sandbox.stage_candidate(ws, param_updates={"bonus": 0.3}, hypothesis="@2")
            out2 = agent_loop.run_candidate(lab, st2, "mig-p", lang="en")
            certification.certify_candidate(lab, "mig-p", pin="mig-exec@2", baseline_pin="mig-exec@1", granted_by="owner")
            pipeline.record_decision(lab, "mig-p", action="adopt", exp_id=out2.exp_id, target_pin="mig-exec@2", reason="Adopt")

            # Create an uncheckpointed WAL file in src_home by copying an active WAL transaction!
            wal_db = sqlite3.connect(src_home / "autolab.sqlite")
            wal_db.execute("PRAGMA wal_autocheckpoint = 0")
            wal_db.execute(
                "INSERT INTO events (at, actor, kind, exp_id, run_id, detail) VALUES (?, 'test', 'wal_marker', ?, NULL, '{}')",
                (time.time(), out2.exp_id),
            )
            wal_db.commit()
            wal_bytes = (src_home / "autolab.sqlite-wal").read_bytes()
            db_bytes = (src_home / "autolab.sqlite").read_bytes()
            wal_db.close()
            # Restore uncheckpointed db+wal pair so source has real pending WAL frames!
            (src_home / "autolab.sqlite").write_bytes(db_bytes)
            (src_home / "autolab.sqlite-wal").write_bytes(wal_bytes)
            (src_home / "autolab.sqlite-shm").unlink(missing_ok=True)
            triad_before = {
                n: file_sha256(src_home / n) if (src_home / n).is_file() else None
                for n in ("autolab.sqlite", "autolab.sqlite-wal", "autolab.sqlite-shm")
            }

            # robodojo runner.lock active MUST block migration!
            rd_lock = src_home / "robodojo_evals" / "ev1" / "runner.lock"
            rd_lock.parent.mkdir(parents=True, exist_ok=True)
            lfd = os.open(str(rd_lock), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(migration.MigrationError) as cm_lck:
                    migration.migrate_and_verify(src_home, tmp / "dst_blocked")
                self.assertEqual(cm_lck.exception.reason, "source_active_writes")
            finally:
                fcntl.flock(lfd, fcntl.LOCK_UN)
                os.close(lfd)
            rd_lock.unlink()

            # Nested dest / nested backup_dir / non-dir dest rejected!
            with self.assertRaises(migration.MigrationError) as cm_nest:
                migration.migrate_and_verify(src_home, src_home / "nested_dst")
            self.assertEqual(cm_nest.exception.reason, "nested_path")
            bad_file = tmp / "not_a_dir"
            bad_file.write_text("x", encoding="utf-8")
            with self.assertRaises(migration.MigrationError) as cm_nd:
                migration.migrate_and_verify(src_home, bad_file)
            self.assertEqual(cm_nd.exception.reason, "invalid_dest_path")

            dst_home = tmp / "dst_home"
            bdir = tmp / "bdir"
            rep = migration.migrate_and_verify(src_home, dst_home, backup_dir=bdir)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["source_unmodified"])
            triad_after = {
                n: file_sha256(src_home / n) if (src_home / n).is_file() else None
                for n in ("autolab.sqlite", "autolab.sqlite-wal", "autolab.sqlite-shm")
            }
            self.assertEqual(triad_before, triad_after)
            # Pending WAL event survived into dest_home!
            dst_lab = pipeline.PhysLab(dst_home, dst_home / "pool.yaml")
            self.assertTrue(any(e["kind"] == "wal_marker" for e in pipeline.events_all(dst_lab, exp_id=out2.exp_id)))
            # jobs, messages, certifications restored!
            self.assertGreaterEqual(rep["restored_files"]["jobs"], 1)
            self.assertGreaterEqual(rep["restored_files"]["messages"], 1)
            self.assertGreaterEqual(rep["restored_files"]["certifications"], 1)
            # Path prefixes rewritten cleanly (0 references to src_home!)
            src_str = str(src_home.resolve())
            self.assertNotIn(src_str, (dst_home / "pool.yaml").read_text(encoding="utf-8"))
            self.assertNotIn(src_str, (dst_home / "problems/mig-p.json").read_text(encoding="utf-8"))
            for jf in (dst_home / "jobs").glob("*.json"):
                self.assertNotIn(src_str, jf.read_text(encoding="utf-8"))

            # Strict backup manifest verification: missing manifest, unregistered file, and .. traversal all fail!
            self.assertTrue(pipeline.verify(bdir)["ok"])
            (bdir / "decisions" / "rogue.jsonl").write_text("{}\n", encoding="utf-8")
            with self.assertRaises(pipeline.PhysError):
                pipeline.verify(bdir)
            (bdir / "decisions" / "rogue.jsonl").unlink()
            self.assertTrue(pipeline.verify(bdir)["ok"])
            (bdir / "decisions_manifest.json").unlink()
            with self.assertRaises(pipeline.PhysError):
                pipeline.verify(bdir)

    def test_rv01_import_results_and_project_run_hardening(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)

            # 1. import-results without --metric: latency_ms 120 -> 80 NEVER assumes max!
            b1, c1 = tmp / "b1.json", tmp / "c1.json"
            b1.write_text(json.dumps({
                "evaluator": "ev@1", "dataset": "ds@1",
                "metrics": {"latency_ms": {"value": 120.0, "unit": "ms"}},
                "cases": {"c1": {"passed": "true"}, "c2": {"passed": "true"}},
            }), encoding="utf-8")
            c1.write_text(json.dumps({
                "evaluator": "ev@1", "dataset": "ds@1",
                "metrics": {"latency_ms": {"value": 80.0, "unit": "ms"}},
                "cases": {"c1": {"passed": "false"}, "c2": {"passed": "true"}},
            }), encoding="utf-8")
            imp_nodir = projects.import_results(lab, problem_id="rv01-imp", baseline_path=b1, candidate_path=c1)
            self.assertTrue(imp_nodir["summary_only_exploratory"])
            self.assertEqual(imp_nodir["review"]["primary"]["delta"], -40.0)
            self.assertEqual(imp_nodir["review"]["primary"]["unit"], "ms")
            self.assertEqual(imp_nodir["review"]["verdict"], "inconclusive")
            self.assertFalse(imp_nodir["review"]["can_propose_adopt"])
            self.assertEqual(imp_nodir["review"]["candidate"]["denominator"]["valid_denominator"], 0)
            # bool("false") fixed -> c1 detected as regression!
            self.assertEqual([r["case_id"] for r in imp_nodir["regressions"]], ["c1"])

            # 2. import-results WITH --metric latency_ms:min:ms but NO outcomes -> still summary_only_exploratory!
            cli_m = _cli(
                home, pool, "import-results", "--problem", "rv01-imp",
                "--baseline", str(b1), "--candidate", str(c1), "--metric", "latency_ms:min:ms",
            )
            self.assertEqual(cli_m.returncode, 0, cli_m.stderr)
            doc_m = json.loads(cli_m.stdout)
            self.assertIn("summary_only_exploratory", doc_m["review"]["comparability_issues"])
            self.assertFalse(doc_m["review"]["can_propose_adopt"])

            # 3. With real outcomes + --metric latency_ms:min:ms -> improved & can_propose_adopt=True!
            b2, c2 = tmp / "b2.json", tmp / "c2.json"
            b2.write_text(json.dumps({
                "evaluator": "ev@1", "dataset": "ds@1", "outcomes": {"success": 5},
                "metrics": {"latency_ms": {"value": 120.0, "unit": "ms"}},
            }), encoding="utf-8")
            c2.write_text(json.dumps({
                "evaluator": "ev@1", "dataset": "ds@1", "outcomes": {"success": 5},
                "metrics": {"latency_ms": {"value": 80.0, "unit": "ms"}},
            }), encoding="utf-8")
            imp_ok = projects.import_results(
                lab, problem_id="rv01-imp", baseline_path=b2, candidate_path=c2, metrics=["latency_ms:min:ms"],
            )
            self.assertFalse(imp_ok["summary_only_exploratory"])
            self.assertEqual(imp_ok["review"]["verdict"], "improved")
            self.assertEqual(imp_ok["review"]["primary"]["outcome_label"], "improved")
            self.assertTrue(imp_ok["review"]["can_propose_adopt"])
            self.assertEqual(imp_ok["review"]["primary"]["unit"], "ms")

            # 4. Unit mismatch fails loud!
            c_sec = tmp / "c_sec.json"
            c_sec.write_text(json.dumps({
                "evaluator": "ev@1", "dataset": "ds@1", "outcomes": {"success": 5},
                "metrics": {"latency_ms": {"value": 0.08, "unit": "s"}},
            }), encoding="utf-8")
            with self.assertRaises(projects.ProjectError) as cm_u:
                projects.import_results(lab, problem_id="rv01-imp", baseline_path=b2, candidate_path=c_sec)
            self.assertEqual(cm_u.exception.reason, "metric_unit_mismatch")

            # 5. Duplicate media basenames preserved separately (no silent overwrite!)
            m1_d, m2_d = tmp / "m1", tmp / "m2"
            m1_d.mkdir(); m2_d.mkdir()
            (m1_d / "clip.mp4").write_bytes(b"CLIP_ONE")
            (m2_d / "clip.mp4").write_bytes(b"CLIP_TWO_LONGER")
            imp_med = projects.import_results(
                lab, problem_id="rv01-imp", baseline_path=b2, candidate_path=c2,
                media_candidate=[str(m1_d / "clip.mp4"), str(m2_d / "clip.mp4")],
            )
            self.assertEqual(len(imp_med["media"]["candidate"]), 2)
            self.assertNotEqual(imp_med["media"]["candidate"][0]["name"], imp_med["media"]["candidate"][1]["name"])
            self.assertNotEqual(imp_med["media"]["candidate"][0]["sha256"], imp_med["media"]["candidate"][1]["sha256"])

            # 6. project_run: stale result deletion, retry loop, killpg child cleanup, strict unit, bool budget, 64-char id
            pdir = tmp / "proj"
            pdir.mkdir()
            (pdir / "runner.py").write_text(
                "import json, os, subprocess, sys, time\nfrom pathlib import Path\n"
                "mode = sys.argv[1]\n"
                "Path('ran.flag').write_text(mode)\n"
                "if mode == 'fail':\n"
                "    sys.exit(2)\n"
                "if mode == 'flaky':\n"
                "    c = Path('count.txt')\n"
                "    n = int(c.read_text()) + 1 if c.exists() else 1\n"
                "    c.write_text(str(n))\n"
                "    if n == 1:\n"
                "        sys.exit(1)\n"
                "    Path('res.json').write_text(json.dumps({\n"
                "        'evaluator': 'pe@1', 'dataset': 'pd@1', 'cases': {'t1': {'passed': True}},\n"
                "        'metrics': {'lat': {'value': 42.0, 'unit': 'ms'}},\n"
                "    }))\n"
                "elif mode == 'no_unit':\n"
                "    Path('res.json').write_text(json.dumps({'metrics': {'lat': 42.0}}))\n"
                "elif mode == 'spawn_child':\n"
                "    import os\n"
                "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "    Path('child.pid.tmp').write_text(str(child.pid))\n"
                "    os.replace('child.pid.tmp', 'child.pid')\n"
                "    child.wait()\n",
                encoding="utf-8",
            )

            def _mk_p(fname: str, mode: str, **extra) -> Path:
                return write_yaml(pdir / fname, {
                    "schema": "autolab.project.v1", "project": "p" * 60,
                    "runner": {"type": "command", "argv": [sys.executable, "runner.py", mode], "workdir": ".", "result": "res.json"},
                    "metrics": [{"key": "lat", "direction": "min", "unit": "ms"}],
                    "budget": {"wall_seconds": extra.get("wall", 10.0), "max_attempts_per_run": extra.get("att", 1)},
                })

            # Stale result.json MUST be removed before command runs!
            (pdir / "res.json").write_text(json.dumps({"metrics": {"lat": {"value": 1.0, "unit": "ms"}}}), encoding="utf-8")
            with self.assertRaises(projects.ProjectError) as cm_fail:
                projects.project_run(lab, _mk_p("p_fail.yaml", "fail"), granted_by="owner")
            self.assertEqual(cm_fail.exception.reason, "project_command_failed")
            self.assertFalse((pdir / "res.json").exists())

            # Invalid problem_id rejected BEFORE executing runner!
            (pdir / "ran.flag").unlink(missing_ok=True)
            with self.assertRaises(projects.ProjectError) as cm_pid:
                projects.project_run(lab, _mk_p("p_badpid.yaml", "flaky"), granted_by="owner", problem_id="../bad")
            self.assertEqual(cm_pid.exception.reason, "invalid_problem_id")
            self.assertFalse((pdir / "ran.flag").exists())

            # Bool budget rejected!
            bad_bud = write_yaml(pdir / "p_bool.yaml", {
                "schema": "autolab.project.v1", "project": "bool-bud",
                "runner": {"type": "command", "argv": [sys.executable, "runner.py", "flaky"], "workdir": ".", "result": "res.json"},
                "metrics": [{"key": "lat", "direction": "min", "unit": "ms"}],
                "budget": {"wall_seconds": True, "max_attempts_per_run": 1},
            })
            with self.assertRaises(projects.ProjectError) as cm_b:
                projects.project_check(bad_bud)
            self.assertEqual(cm_b.exception.reason, "invalid_project_spec")

            # Missing declared unit rejected!
            with self.assertRaises(projects.ProjectError) as cm_nu:
                projects.project_run(lab, _mk_p("p_nounit.yaml", "no_unit"), granted_by="owner")
            self.assertEqual(cm_nu.exception.reason, "metric_unit_mismatch")

            # Retry loop (att=2) succeeds on 2nd attempt + 60-char project/problem_id works!
            rec_ok = projects.project_run(lab, _mk_p("p_flaky.yaml", "flaky", att=2), granted_by="owner")
            self.assertEqual(rec_ok["attempts"], 2)
            self.assertEqual(rec_ok["evaluator"], "pe@1")
            self.assertIn("t1", rec_ok["cases"])

            # Timeout kills entire process group including spawned child!
            with self.assertRaises(projects.ProjectError) as cm_to:
                projects.project_run(lab, _mk_p("p_child.yaml", "spawn_child", wall=0.6), granted_by="owner")
            self.assertEqual(cm_to.exception.reason, "budget_exceeded")
            if (pdir / "child.pid").is_file():
                cpid = int((pdir / "child.pid").read_text(encoding="utf-8").strip())
                self.assertTrue(wait_for(lambda: _pid_gone(cpid), 10), f"child pid {cpid} survived")

    def test_robodojo_eval_exists_qdoc_freeze_spec_mismatch_elapsed_and_one_third_parity(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            rd_dir = tmp / "rd"
            rd_dir.mkdir()
            (rd_dir / "ep.py").write_text(
                "import json, os, subprocess, sys, time\nfrom pathlib import Path\n"
                "eid = os.environ['AUTOLAB_ROBODOJO_EPISODE_ID']\n"
                "out = Path(os.environ['AUTOLAB_ROBODOJO_OUTPUT'])\n"
                "mode = sys.argv[1]\n"
                "if mode == 'bad_id':\n"
                "    out.write_text(json.dumps({'episode_id': 'wrong-ep', 'success': True, 'partial_score': 1.0}))\n"
                "elif mode == 'nan':\n"
                "    out.write_text('{\"episode_id\": \"' + eid + '\", \"success\": true, \"partial_score\": NaN}')\n"
                "elif mode == 'sleep':\n"
                "    c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "    Path('rd_child.pid.tmp').write_text(str(c.pid))\n"
                "    os.replace('rd_child.pid.tmp', 'rd_child.pid')\n"
                "    c.wait()\n"
                "else:\n"
                "    out.write_text(json.dumps({'episode_id': eid, 'success': True, 'partial_score': 0.9}))\n",
                encoding="utf-8",
            )

            def _mk_rd(fname: str, mode: str, *, track: str = "development", frozen: bool | None = None, wall: float = 10.0) -> Path:
                ev_cfg = {
                    "track": track, "benchmark_suite": "rd-test",
                    "episodes": [{"episode_id": "ep-1", "category": "nav", "weight": 1.0}],
                }
                if frozen is not None:
                    ev_cfg["submission_frozen"] = frozen
                return write_yaml(rd_dir / fname, {
                    "schema": "autolab_p.robodojo_adapter.v1", "adapter": "rd-hard",
                    "repo_rev": "abc1234", "asset_digest": "sha256:" + "c" * 64,
                    "policy_server": {"endpoint": "local", "model_rev": "m1"},
                    "eval_config": ev_cfg,
                    "runner": {"argv": [sys.executable, "ep.py", mode], "workdir": ".", "recovery_unit": "episode"},
                    "agent_memory_isolation": "per_episode",
                    "budget": {"wall_seconds": wall, "max_attempts_per_episode": 2},
                })

            # 1. resume=False on existing eval_id -> eval_id_exists!
            cfg_ok = _mk_rd("ok.yaml", "ok")
            robodojo_adapter.run_robodojo_episodes(lab, cfg_ok, eval_id="ev-dup", granted_by="owner")
            with self.assertRaises(robodojo_adapter.RobodojoError) as cm_dup:
                robodojo_adapter.run_robodojo_episodes(lab, cfg_ok, eval_id="ev-dup", granted_by="owner", resume=False)
            self.assertEqual(cm_dup.exception.reason, "eval_id_exists")

            # 2. Spec mismatch on resume blocked!
            cfg_mod = _mk_rd("mod.yaml", "bad_id")
            with self.assertRaises(robodojo_adapter.RobodojoError) as cm_sp:
                robodojo_adapter.run_robodojo_episodes(lab, cfg_mod, eval_id="ev-dup", granted_by="owner", resume=True)
            self.assertEqual(cm_sp.exception.reason, "spec_mismatch")

            # 3. qdoc submission_frozen cannot be bypassed by passing a development YAML!
            cfg_frz = _mk_rd("frz.yaml", "ok", track="official_frozen", frozen=True)
            robodojo_adapter.run_robodojo_episodes(lab, cfg_frz, eval_id="ev-frz", granted_by="owner")
            with self.assertRaises(robodojo_adapter.RobodojoError) as cm_frz:
                robodojo_adapter.run_robodojo_episodes(lab, cfg_ok, eval_id="ev-frz", granted_by="owner", resume=True)
            self.assertEqual(cm_frz.exception.reason, "official_submission_frozen")

            # 4. Invalid episode_id / NaN partial_score marked infra_error (not completed!)
            s_bad = robodojo_adapter.run_robodojo_episodes(lab, _mk_rd("bi.yaml", "bad_id"), eval_id="ev-bi", granted_by="owner")
            self.assertEqual(s_bad["episode_counts"]["infra_error"], 1)
            s_nan = robodojo_adapter.run_robodojo_episodes(lab, _mk_rd("nan.yaml", "nan"), eval_id="ev-nan", granted_by="owner")
            self.assertEqual(s_nan["episode_counts"]["infra_error"], 1)

            # 5. Timeout kills child process group AND persists cumulative elapsed_seconds across resume!
            cfg_slp = _mk_rd("slp.yaml", "sleep", wall=0.45)
            s_slp1 = robodojo_adapter.run_robodojo_episodes(lab, cfg_slp, eval_id="ev-slp", granted_by="owner")
            self.assertGreaterEqual(s_slp1["elapsed_seconds"], 0.4)
            if (rd_dir / "rd_child.pid").is_file():
                cpid = int((rd_dir / "rd_child.pid").read_text(encoding="utf-8").strip())
                self.assertTrue(wait_for(lambda: _pid_gone(cpid), 10), f"rd child pid {cpid} survived")
            # Resuming ev-slp sees budget already consumed (0 episodes executed!)
            s_slp2 = robodojo_adapter.run_robodojo_episodes(lab, cfg_slp, eval_id="ev-slp", granted_by="owner", resume=True)
            self.assertEqual(s_slp2["executed_this_call"], [])

            # 6. compare_robodojo_parity: exact 1/3 parity, NaN rejection, category/weight mismatch detection!
            eps_third = [
                {"episode_id": "e1", "category": "a", "weight": 1.0, "success": True, "partial_score": 1.0},
                {"episode_id": "e2", "category": "a", "weight": 1.0, "success": False, "partial_score": 0.0},
                {"episode_id": "e3", "category": "a", "weight": 1.0, "success": False, "partial_score": 0.0},
            ]
            p_third = robodojo_adapter.compare_robodojo_parity(
                {"episodes": eps_third, "raw_episode_mean": 1.0 / 3.0, "benchmark_weighted_mean": 1.0 / 3.0},
                {"episodes": eps_third, "raw_episode_mean": 1.0 / 3.0, "benchmark_weighted_mean": 1.0 / 3.0},
            )
            self.assertTrue(p_third["parity_ok"], p_third)

            p_nan = robodojo_adapter.compare_robodojo_parity(
                {"episodes": eps_third, "raw_episode_mean": float("nan")},
                {"episodes": eps_third},
            )
            self.assertFalse(p_nan["parity_ok"])

            eps_cat = [dict(eps_third[0], category="other"), eps_third[1], eps_third[2]]
            p_cat = robodojo_adapter.compare_robodojo_parity({"episodes": eps_third}, {"episodes": eps_cat})
            self.assertFalse(p_cat["parity_ok"])
            self.assertTrue(any(m["kind"] == "category_mismatch" for m in p_cat["mismatches"]))

            eps_wt = [dict(eps_third[0], weight=2.0), eps_third[1], eps_third[2]]
            p_wt = robodojo_adapter.compare_robodojo_parity({"episodes": eps_third}, {"episodes": eps_wt})
            self.assertFalse(p_wt["parity_ok"])
            self.assertTrue(any(m["kind"] == "weight_mismatch" for m in p_wt["mismatches"]))

    def test_kill_process_group_always_sigkills_sigterm_ignoring_grandchild(self):
        parent_code = (
            "import os, signal, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "gc = subprocess.Popen([sys.executable, '-c', "
            "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])\n"
            "p = Path(sys.argv[1]); t = p.with_suffix('.tmp')\n"
            "t.write_text(str(gc.pid)); os.replace(t, p)\n"
            "signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))\n"
            "time.sleep(30)\n"
        )
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            for name, kill_fn in (
                ("projects", projects._kill_process_group),
                ("robodojo", robodojo_adapter._kill_process_group),
            ):
                pid_file = Path(td) / f"{name}_gc.pid"
                proc = subprocess.Popen([sys.executable, "-c", parent_code, str(pid_file)], start_new_session=True)
                self.assertTrue(wait_for(pid_file.is_file, 15), f"{name} grandchild pid file missing")
                gcpid = int(pid_file.read_text(encoding="utf-8").strip())
                kill_fn(proc)
                self.assertTrue(wait_for(lambda p=gcpid: _pid_gone(p), 10), f"{name} grandchild {gcpid} survived")


if __name__ == "__main__":
    unittest.main()
