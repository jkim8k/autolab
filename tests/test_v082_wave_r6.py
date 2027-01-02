"""Wave R6 targeted regression tests covering the final 5 3rd-red-team findings (R6-P0-1..2 & R6-P1-1..3)."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from autolab import spec as core_spec
from autolab_p import (
    agent,
    agent_loop,
    agent_sandbox,
    certification,
    env as env_module,
    mcp,
    pipeline,
    projects,
    robodojo_adapter,
    verifier,
)
from autolab_p.agent_backends import AutoModeError, BackendProposal, BackendSpec
from support import job_python, local_node, pool_doc, write_yaml
from test_v082_wave_r5 import _make_scope_workspace


class WaveR6RedTeamTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="autolab-r6-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.node_dir = self.tmp / "node"
        self.pool_p = write_yaml(
            self.home / "pool.yaml",
            pool_doc("r6-pool", [local_node(self.node_dir, python=job_python())]),
        )

    def lab(self) -> pipeline.PhysLab:
        return pipeline.PhysLab(self.home, self.pool_p)

    # ── R6-P0-1: Cert firewall on exp_status, exp_cancel, exp_set_overview (MCP & Studio agent) ──
    def test_r6_p0_1_cert_firewall_exp_status_cancel_and_set_overview(self):
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="certfw")
        pipeline.register(lab, specs)
        prob = pipeline.create_problem(lab, "Cert FW", "Test", problem_id="p-certfw", workspace_dir=ws)
        pid = prob["problem_id"]
        pl = pipeline.core_plan(lab, exp_p)
        d0 = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab, pid, d0["exp_id"])
        st = agent_sandbox.stage_candidate(ws, param_updates={"gain": 2.0}, hypothesis="v2")
        out = agent_loop.run_candidate(lab, st, pid, lang="en")
        cert = certification.certify_candidate(lab, pid, pin=out.new_pin, baseline_pin="certfw-exec@1")
        cert_eid = cert["exp_id"]
        cert_run_id = pipeline.trace(lab, cert_eid)["runs"][0]["run_id"]

        srv = mcp.Server(lab, "test-agent")
        for tname, targs in (
            ("exp_status", {"exp_id": cert_eid}),
            ("exp_cancel", {"target": cert_eid}),
            ("exp_cancel", {"target": cert_run_id}),
            ("exp_set_overview", {"exp_id": cert_eid, "summary": "probe"}),
        ):
            res = srv._tool(tname, targs)
            self.assertTrue(res["isError"], f"MCP {tname}({targs}) must fail closed on cert")
            self.assertIn("private_split_forbidden", res["content"][0]["text"])

        ov_res, ok = agent._dispatch_llm_tool(
            lab, "exp_set_overview", {"exp_id": cert_eid, "summary": "leak attempt"}, "en",
        )
        self.assertFalse(ok)
        self.assertEqual(ov_res["error"], "private_split_forbidden")
        self.assertIsNone(pipeline.get_experiment_overview(lab, cert_eid))

    # ── R6-P0-2: project_run & robodojo_adapter pin AUTOLAB_EVAL_SCOPE=dev ──
    def test_r6_p0_2_project_run_and_robodojo_adapter_pin_dev_eval_scope(self):
        lab = self.lab()
        # 1) project_run
        pdir = self.tmp / "proj-scope"
        pdir.mkdir()
        seen_proj = pdir / "seen_scope.txt"
        (pdir / "run_proj.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            f"Path({str(seen_proj)!r}).write_text(os.environ.get('AUTOLAB_EVAL_SCOPE', 'UNSET'), encoding='utf-8')\n"
            "Path('result.json').write_text(json.dumps({'metrics': {'acc': 0.9}, 'outcomes': {'success': 1}}))\n",
            encoding="utf-8",
        )
        pcfg = write_yaml(pdir / "project.yaml", {
            "schema": "autolab.project.v1",
            "project": "scope-proj",
            "runner": {
                "type": "command",
                "argv": [sys.executable, "-B", "run_proj.py"],
                "workdir": ".",
                "result": "result.json",
            },
            "metrics": [{"key": "acc", "direction": "max"}],
            "budget": {"wall_seconds": 30, "max_attempts_per_run": 1},
        })
        # 2) robodojo_adapter
        rdir = self.tmp / "rd-scope"
        rdir.mkdir()
        seen_rd = rdir / "seen_rd_scope.txt"
        (rdir / "rd_runner.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            f"Path({str(seen_rd)!r}).write_text(os.environ.get('AUTOLAB_EVAL_SCOPE', 'UNSET'), encoding='utf-8')\n"
            "out = Path(os.environ['AUTOLAB_ROBODOJO_OUTPUT'])\n"
            "out.write_text(json.dumps({'episode_id': os.environ['AUTOLAB_ROBODOJO_EPISODE_ID'], "
            "'category': os.environ['AUTOLAB_ROBODOJO_CATEGORY'], 'success': True, "
            "'partial_score': 1.0, 'weight': 1.0}))\n",
            encoding="utf-8",
        )
        (rdir / "agent.py").write_text("x = 1\n", encoding="utf-8")
        from autolab.store import file_sha256
        asset_sha = "sha256:" + file_sha256(rdir / "agent.py")
        rcfg = write_yaml(rdir / "robodojo.yaml", {
            "schema": "autolab_p.robodojo_adapter.v1",
            "adapter": "rd-scope-adp",
            "repo_rev": "a" * 40,
            "asset_digest": asset_sha,
            "policy_server": {"endpoint": "http://127.0.0.1:9999/act", "model_rev": "v1"},
            "eval_config": {
                "track": "development",
                "benchmark_suite": "scope-suite",
                "episodes": [{"episode_id": "ep-1", "category": "nav", "weight": 1.0}],
                "submission_frozen": False,
            },
            "agent_memory_isolation": "per_episode",
            "runner": {"argv": [sys.executable, "-B", "rd_runner.py"], "workdir": ".", "recovery_unit": "episode"},
            "budget": {"wall_seconds": 30, "max_attempts_per_episode": 1},
        })

        old_scope = os.environ.get("AUTOLAB_EVAL_SCOPE")
        os.environ["AUTOLAB_EVAL_SCOPE"] = "final_certification"
        try:
            projects.project_run(lab, pcfg, granted_by="owner", problem_id="p-proj-scope")
            robodojo_adapter.run_robodojo_episodes(
                lab, rcfg, eval_id="rd-scope-1", granted_by="owner", problem_id="p-rd-scope",
            )
        finally:
            if old_scope is None:
                os.environ.pop("AUTOLAB_EVAL_SCOPE", None)
            else:
                os.environ["AUTOLAB_EVAL_SCOPE"] = old_scope
        self.assertEqual(seen_proj.read_text(encoding="utf-8"), "dev")
        self.assertEqual(seen_rd.read_text(encoding="utf-8"), "dev")

    # ── R6-P1-1 & R6-P1-2: stop_auto LedgerError + pool_arg & _auto_worker rejected pin ──
    def test_r6_p1_1_and_p1_2_stop_auto_ledger_error_pool_arg_and_auto_worker_rejected_pin(self):
        # 1) R6-P1-1: stop_auto with active_exp_id not yet in ledger (LedgerError race) + custom pool_arg
        custom_home = self.tmp / "custom-pool-home"
        custom_home.mkdir()
        custom_pool_p = write_yaml(
            self.tmp / "external-pool.yaml",
            pool_doc("ext-pool", [local_node(self.tmp / "ext-node", python=job_python())]),
        )
        lab_ext = pipeline.PhysLab(custom_home, custom_pool_p)
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="autostop")
        pipeline.register(lab_ext, specs)
        pl = pipeline.core_plan(lab_ext, exp_p)
        d0 = pipeline.core_run(lab_ext, exp_p, pl["plan_digest"], "owner", detach=False)

        key = str(custom_home.resolve())
        ev_stop = threading.Event()
        dummy_thr = threading.Thread(target=ev_stop.wait, args=(5.0,), daemon=True)
        dummy_thr.start()
        try:
            # Case A: nonexistent exp_id race -> LedgerError(unknown_experiment) is caught cleanly (no HTTP 500)
            with agent_loop._AUTO_LOCK:
                agent_loop._ACTIVE_WORKERS[key] = {
                    "session_id": "auto-race", "thread": dummy_thr, "stop_event": ev_stop,
                    "lock_fd": None, "active_exp_id": "not-yet-locked-exp-123", "pool_arg": custom_pool_p,
                }
            res_race = agent_loop.stop_auto(custom_home)
            self.assertTrue(res_race["stop_requested"])

            # Case B: custom pool_arg is passed to PhysLab when calling pipeline.cancel
            seen_pool_paths: list = []
            orig_cancel = pipeline.cancel

            def _spy_cancel(wlab, target):
                seen_pool_paths.append(wlab.core._pool_path)
                return orig_cancel(wlab, target)

            ev_stop2 = threading.Event()
            dummy_thr2 = threading.Thread(target=ev_stop2.wait, args=(5.0,), daemon=True)
            dummy_thr2.start()
            try:
                with agent_loop._AUTO_LOCK:
                    agent_loop._ACTIVE_WORKERS[key] = {
                        "session_id": "auto-pool", "thread": dummy_thr2, "stop_event": ev_stop2,
                        "lock_fd": None, "active_exp_id": d0["exp_id"], "pool_arg": custom_pool_p,
                    }
                with mock.patch.object(pipeline, "cancel", side_effect=_spy_cancel):
                    agent_loop.stop_auto(custom_home)
                self.assertEqual(seen_pool_paths, [custom_pool_p])
            finally:
                ev_stop2.set()
                dummy_thr2.join(5)
                with agent_loop._AUTO_LOCK:
                    agent_loop._ACTIVE_WORKERS.pop(key, None)
        finally:
            ev_stop.set()
            dummy_thr.join(5)
            with agent_loop._AUTO_LOCK:
                agent_loop._ACTIVE_WORKERS.pop(key, None)

        # Case C: start_auto itself records pool_arg in _ACTIVE_WORKERS for custom --pool
        prob_ext = pipeline.create_problem(
            lab_ext, "Ext Pool Start", "Test", problem_id="p-extstart", workspace_dir=ws,
        )
        pipeline.attach_experiment_to_problem(lab_ext, prob_ext["problem_id"], d0["exp_id"])
        entered = threading.Event()
        release = threading.Event()

        def _hold_propose(backend, ctx, lang="ko"):
            entered.set()
            release.wait(5.0)
            raise AutoModeError("cancelled_in_test")

        fake_be = BackendSpec(kind="openai", label="mock-ai", connected=True)
        with (
            mock.patch.object(agent_loop, "resolve_backend", return_value=fake_be),
            mock.patch.object(agent_loop, "request_hypothesis_patch", side_effect=_hold_propose),
        ):
            agent_loop.start_auto(
                lab_ext, problem_id=prob_ext["problem_id"], goal="Check pool_arg", max_rounds=1, lang="en",
            )
            self.assertTrue(entered.wait(5.0))
            with agent_loop._AUTO_LOCK:
                recorded_pool = agent_loop._ACTIVE_WORKERS[key]["pool_arg"]
            self.assertEqual(recorded_pool, custom_pool_p)
            release.set()
            agent_loop.shutdown_auto_workers(custom_home, timeout=15)

        # 2) R6-P1-2: Human rejects round-1 winner before round 2 -> _auto_worker MUST NOT branch from rejected pin
        lab3 = self.lab()
        ws3, specs3, exp_p3 = _make_scope_workspace(self.tmp, name="autowork2")
        pipeline.register(lab3, specs3)
        prob3 = pipeline.create_problem(lab3, "Auto Reject 2", "Test", problem_id="p-autorej2", workspace_dir=ws3)
        pid3 = prob3["problem_id"]
        pl3 = pipeline.core_plan(lab3, exp_p3)
        b3 = pipeline.core_run(lab3, exp_p3, pl3["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab3, pid3, b3["exp_id"])
        round_calls = [0]

        def _fake_propose(backend, ctx, lang="ko"):
            round_calls[0] += 1
            if round_calls[0] == 1:
                return BackendProposal(analysis="r1", hypothesis="try gain 2", param_updates={"gain": 2.0})
            return BackendProposal(analysis="r2", hypothesis="try gain 3", param_updates={"gain": 3.0})

        orig_run_cand = agent_loop.run_candidate

        def _run_then_reject(wlab, staged, problem_id, **kw):
            out = orig_run_cand(wlab, staged, problem_id, **kw)
            if round_calls[0] == 1:
                pipeline.record_decision(
                    wlab, problem_id, action="reject", exp_id=out.exp_id,
                    target_pin=out.new_pin, reason="human rejected r1 candidate between rounds",
                )
            return out

        session_doc = {
            "schema": "autolab_p.auto_session.v1", "session_id": "auto-r6-sync", "status": "running",
            "backend": fake_be.label, "problem_id": pid3, "problem_title": prob3["title"], "domain": "non_physical",
            "template_id": None, "workspace_dir": str(ws3), "goal": "Improve gain", "max_rounds": 2,
            "current_round": 0, "approved_baseline": None, "exploration_leader": "autowork2-exec@1",
            "champion_pin": "autowork2-exec@1", "champion_exp_id": None, "stop_requested": False,
            "rounds": [], "started_at": 0.0, "finished_at": None, "error": None,
        }
        lock_fd = os.open(str(self.tmp / "dummy.lock"), os.O_CREAT | os.O_RDWR, 0o644)
        with (
            mock.patch.object(agent_loop, "request_hypothesis_patch", side_effect=_fake_propose),
            mock.patch.object(agent_loop, "run_candidate", side_effect=_run_then_reject),
        ):
            agent_loop._auto_worker(
                lab3.home, self.pool_p, session_doc, threading.Event(), "en", fake_be, lock_fd,
            )
        self.assertEqual(len(session_doc["rounds"]), 2)
        self.assertEqual(session_doc["rounds"][0]["status"], "done")
        self.assertEqual(session_doc["rounds"][1]["status"], "done")
        self.assertEqual(session_doc["rounds"][0]["new_pin"], "autowork2-exec@2")
        # Round 2 MUST branch from autowork2-exec@1, NOT rejected autowork2-exec@2!
        self.assertEqual(session_doc["rounds"][1]["code_parent"], "autowork2-exec@1")

    # ── R6-P1-3: _assert_replay_safe checks grid, compositions & resolve_env ──
    def test_r6_p1_3_replay_safe_checks_grid_compositions_and_resolve_env(self):
        lab = self.lab()
        ws, specs, _ = _make_scope_workspace(self.tmp, name="hilrep", with_env=True)
        pipeline.register(lab, specs)
        hil_env = write_yaml(self.tmp / "hil-replay-env.yaml", {
            "schema": "autolab_p.environment.v1", "name": "hil-replay", "version": "1",
            "evidence_tier": "smoke", "mode": "hardware_in_loop",
            "simulator": {"engine": "custom", "version": "1.0", "timestep_s": 0.01, "max_episode_steps": 10},
            "embodiment": {"kind": "arm", "dof": 2},
            "safety": {"on_violation": "e_stop", "require_clearance": True},
        })
        pipeline.register_env(lab, [hil_env])
        enc = env_module.encode_env_param(pipeline.resolve_env(lab, "hil-replay@1"), lab.home)

        # 1) Direct _assert_replay_safe on environment pin (via resolve_env)
        with self.assertRaises(AutoModeError) as cm_env:
            verifier._assert_replay_safe(lab, {"environment": "hil-replay@1", "design": {"kind": "single"}}, {})
        self.assertEqual(cm_env.exception.reason, "replay_hardware_forbidden")

        # 2) Direct _assert_replay_safe on compositions only
        with self.assertRaises(AutoModeError) as cm_comp:
            verifier._assert_replay_safe(
                lab, {"design": {"kind": "single"}}, {"compositions": {"c1": {"params": {"autolab_p_env": enc}}}},
            )
        self.assertEqual(cm_comp.exception.reason, "replay_hardware_forbidden")

        # 3) End-to-end replay_verify(..., rerun=True) on design.grid HIL experiment
        exp_grid = {
            "schema": "autolab.exp.v1", "name": "hil-grid-replay", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "HIL grid replay", "runtime": "hilrep-cpu@1", "executor": "hilrep-exec@1",
            "benchmark": "hilrep-bm@1",
            "design": {"kind": "grid", "grid": {"gain": [1.0, 2.0], "autolab_p_env": [enc]}}, "seeds": [1],
            "criteria": {"evaluator": "ev", "metric": "score", "compare": "g2 - g1", "supported_if": "> 0"},
        }
        pl_g = core_spec.plan(lab.core.ledger, exp_grid)
        eid_g = core_spec.exp_id_of(pl_g)
        lab.core.ledger.lock_experiment(eid_g, pl_g["plan_digest"], pl_g, "owner")
        with self.assertRaises(AutoModeError) as cm_grid:
            verifier.replay_verify(lab, eid_g, rerun=True)
        self.assertEqual(cm_grid.exception.reason, "replay_hardware_forbidden")


if __name__ == "__main__":
    unittest.main()
