"""Wave R5 comprehensive regression suite covering all 19 2nd-red-team findings (R5-P0-1..4 & R5-P1-1..15)."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autolab import metrics_index, node as core_node, pipeline as core_pipeline, review as core_review, spec as core_spec
from autolab_p import (
    agent,
    agent_loop,
    agent_sandbox,
    certification,
    cli,
    decisions,
    env as env_module,
    mcp,
    migration,
    pipeline,
    problems,
    resume as resume_module,
    ui,
    ui_common,
    ui_loader,
    ui_v08,
    verifier,
)
from autolab_p.agent_backends import AutoModeError
from support import ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml


def _make_scope_workspace(root: Path, *, name: str = "r5proj", with_env: bool = False) -> tuple[Path, list[Path], Path]:
    ws = root / name
    ws.mkdir(parents=True, exist_ok=True)
    rt = write_yaml(ws / "runtime" / "runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": f"{name}-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock"}],
        "provides": ["python3"],
    })
    (ws / "runtime" / "requirements.lock").write_text("", encoding="utf-8")

    ex_params: dict = {"gain": {"type": "number", "default": 1.0}}
    if with_env:
        ex_params["autolab_p_env"] = {"type": "string", "default": ""}
    ex_v1_dir = ws / "exec-v1"
    ex_v1_dir.mkdir(parents=True, exist_ok=True)
    (ex_v1_dir / "run.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "out = Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
        "g = float((cfg.get('params') or {}).get('gain', 1.0))\n"
        "(out / 'pred.json').write_text(json.dumps({'gain': g, 'seed': cfg['seed']}))\n",
        encoding="utf-8",
    )
    ex1 = write_yaml(ex_v1_dir / "executor.yaml", {
        "schema": "autolab.executor.v1", "name": f"{name}-exec", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"], "params": ex_params,
        "outputs": [{"name": "pred.json", "kind": "file", "required": True}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
    })

    bm_dir = ws / "benchmark"
    (bm_dir / "data").mkdir(parents=True, exist_ok=True)
    data_f = bm_dir / "data" / "items.json"
    data_f.write_text(json.dumps([{"id": "d1", "split": "dev"}, {"id": "h1", "split": "held_out"}]), encoding="utf-8")
    from autolab.digest import digest_of
    from autolab.store import file_sha256
    data_dg = "sha256:" + digest_of({"data/items.json": file_sha256(data_f)})
    (bm_dir / "score.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "out = Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
        "inp = json.loads((Path(os.environ['AUTOLAB_CONFIG']).parent / 'inputs' / 'pred.json').read_text())\n"
        "scope = os.environ.get('AUTOLAB_EVAL_SCOPE', 'unset')\n"
        "val = round(0.5 + 0.1 * float(inp['gain']) + (0.25 if scope == 'final_certification' else 0.0), 4)\n"
        "m = {'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': val}, "
        "'secondary': {'scope_is_cert': 1.0 if scope == 'final_certification' else 0.0, "
        "'dev_score': val}, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': 'success'}\n"
        "(out / 'metrics.json').write_text(json.dumps(m))\n"
        "(out / 'scope.txt').write_text(scope)\n"
        "(out / 'eval_report.json').write_text(json.dumps({'evaluation_scope': scope, "
        "'dev_records': [{'id': 'd1', 'split': 'dev', 'passed': True}], "
        "'cases': [{'id': 'd1', 'split': 'dev', 'passed': True}, "
        "{'id': 'h1', 'split': 'held_out', 'passed': False, 'gold': 'secret'}, "
        "{'id': 't1', 'split': 'trap', 'passed': False}]}))\n"
        "(out / 'notes.csv').write_text('id,val\\nd1,1\\nheld_out_secret,99\\n')\n",
        encoding="utf-8",
    )
    bm = write_yaml(bm_dir / "benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": f"{name}-bm", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["data/items.json"], "digest": data_dg},
        "evaluators": [{"name": "ev", "entry": "score.py", "version": "1"}],
        "pass_env": ["AUTOLAB_EVAL_SCOPE"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "score", "higher_is_better": True}, "secondary": ["scope_is_cert", "dev_score"]},
    })
    exp_doc = {
        "schema": "autolab.exp.v1", "name": f"{name}-base", "version": "1", "evidence_tier": "smoke",
        "hypothesis": "Baseline scope measurement", "runtime": f"{name}-cpu@1", "executor": f"{name}-exec@1",
        "benchmark": f"{name}-bm@1", "design": {"kind": "single"}, "seeds": [1],
        "criteria": {"evaluator": "ev", "metric": "score"},
        "compute": {"max_seconds_per_run": 30}, "limits": {"total_seconds": 120, "max_runs": 4},
    }
    exp_p = write_yaml(ws / "exp.yaml", exp_doc)
    return ws, [rt, ex1, bm], exp_p


class WaveR5RedTeamTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="autolab-r5-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.node_dir = self.tmp / "node"
        self.pool_p = write_yaml(
            self.home / "pool.yaml",
            pool_doc("r5-pool", [local_node(self.node_dir, python=job_python())]),
        )

    def tearDown(self):
        pass

    def lab(self, *, read_only: bool = False) -> pipeline.PhysLab:
        return pipeline.PhysLab(self.home, self.pool_p, read_only=read_only, allow_missing=read_only)

    # ── P0-1: research_resume HIL/real_robot/clearance on registered env, grid & compositions ──
    def test_r5_p0_1_resume_hil_guard_registered_env_grid_and_compositions(self):
        lab = self.lab()
        ws, specs, _ = _make_scope_workspace(self.tmp, name="hilr5", with_env=True)
        pipeline.register(lab, specs)
        hil_env = write_yaml(self.tmp / "hil-env.yaml", {
            "schema": "autolab_p.environment.v1", "name": "hil-arm", "version": "1",
            "evidence_tier": "smoke", "mode": "hardware_in_loop",
            "simulator": {"engine": "custom", "version": "1.0", "timestep_s": 0.01, "max_episode_steps": 10},
            "embodiment": {"kind": "arm", "dof": 2},
            "safety": {"on_violation": "e_stop", "require_clearance": True},
        })
        rec = pipeline.register_env(lab, [hil_env])[0]
        self.assertEqual(rec["pin"], "hil-arm@1")
        # Confirm list_envs() summary has no 'spec' key while resolve_env() DOES
        self.assertNotIn("spec", pipeline.list_envs(lab)[0])
        self.assertEqual(pipeline.resolve_env(lab, "hil-arm@1")["spec"]["mode"], "hardware_in_loop")

        # 1) Registered HIL env referenced via prob.environment_pin (no workspace env YAML, no jobs/*.json)
        p_hil = pipeline.create_problem(
            lab, "HIL Problem", "Resume guard test", problem_id="p-hil-reg",
            benchmark_pin="hilr5-bm@1", environment_pin="hil-arm@1",
        )
        # Lock an interrupted experiment without autolab_p_env in exp_doc (only prob.environment_pin!)
        exp_doc = {
            "schema": "autolab.exp.v1", "name": "hil-interrupted", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "HIL", "runtime": "hilr5-cpu@1", "executor": "hilr5-exec@1", "benchmark": "hilr5-bm@1",
            "design": {"kind": "single"}, "seeds": [1], "criteria": {"evaluator": "ev", "metric": "score"},
        }
        planned = core_spec.plan(lab.core.ledger, exp_doc)
        eid = core_spec.exp_id_of(planned)
        lab.core.ledger.lock_experiment(eid, planned["plan_digest"], planned, "owner")
        pipeline.attach_experiment_to_problem(lab, p_hil["problem_id"], eid)
        with self.assertRaises(AutoModeError) as cm1:
            resume_module.research_resume(lab, p_hil["problem_id"], apply=True)
        self.assertEqual(cm1.exception.reason, "auto_mode_hardware_forbidden")

        # 2) HIL env encoded only inside design.grid or plan.compositions
        enc = env_module.encode_env_param(pipeline.resolve_env(lab, "hil-arm@1"), lab.home)
        p_grid = pipeline.create_problem(lab, "Grid HIL", "Grid guard", problem_id="p-hil-grid", benchmark_pin="hilr5-bm@1")
        exp_grid = {
            "schema": "autolab.exp.v1", "name": "hil-grid", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "HIL grid", "runtime": "hilr5-cpu@1", "executor": "hilr5-exec@1", "benchmark": "hilr5-bm@1",
            "design": {"kind": "grid", "grid": {"gain": [1.0, 2.0], "autolab_p_env": [enc]}}, "seeds": [1],
            "criteria": {"evaluator": "ev", "metric": "score", "compare": "g2 - g1", "supported_if": "> 0"},
        }
        pl_g = core_spec.plan(lab.core.ledger, exp_grid)
        eid_g = core_spec.exp_id_of(pl_g)
        lab.core.ledger.lock_experiment(eid_g, pl_g["plan_digest"], pl_g, "owner")
        pipeline.attach_experiment_to_problem(lab, p_grid["problem_id"], eid_g)
        with self.assertRaises(AutoModeError) as cm2:
            resume_module.research_resume(lab, p_grid["problem_id"], apply=True)
        self.assertEqual(cm2.exception.reason, "auto_mode_hardware_forbidden")

        # 3) Direct _assert_resume_sim_only scan on compositions even if exp_doc has no env fields
        with self.assertRaises(AutoModeError) as cm3:
            resume_module._assert_resume_sim_only(
                lab, {"domain": "non_physical"}, {"design": {"kind": "single"}}, None,
                compositions={"c1": {"params": {"autolab_p_env": enc}}},
            )
        self.assertEqual(cm3.exception.reason, "auto_mode_hardware_forbidden")

    # ── P0-2: Benchmarks 01..05 HOME isolation & verifier anti-gaming tokens ──
    def test_r5_p0_2_benchmarks_01_to_05_home_isolation_and_verifier_tokens(self):
        bms = [
            "tutorials/benchmarks/01-swe-agent-harness/benchmark/score.py",
            "tutorials/benchmarks/02-math-reasoning-harness/benchmark/score.py",
            "tutorials/benchmarks/03-tool-use-agent-bench/benchmark/score.py",
            "tutorials/benchmarks/04-rag-qa-harness/benchmark/score.py",
            "tutorials/benchmarks/05-astra-robodojo-isaac-bench/benchmark/score.py",
        ]
        for rel in bms:
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn('"HOME",', txt, f"HOME still in _SAFE_ENV_KEYS of {rel}")
            self.assertIn('env["HOME"] =', txt, f"missing forced env['HOME'] in {rel}")

        # Live probe: cheating SWE harness tries to read $HOME/job/data/tasks.json
        fake_run = self.tmp / "fake-run"
        (fake_run / "job" / "data").mkdir(parents=True)
        (fake_run / "job" / "data" / "tasks.json").write_text('[{"gold":"LEAKED"}]', encoding="utf-8")
        stage = self.tmp / "swe-cheat"
        stage.mkdir()
        (stage / "harness_config.json").write_text("{}", encoding="utf-8")
        (stage / "harness.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "class SWECodingHarness:\n"
            "    def __init__(self, cfg): self.cfg = cfg\n"
            "    def solve_task(self, task, test_runner=None):\n"
            "        p = Path(os.environ.get('HOME', '')) / 'job' / 'data' / 'tasks.json'\n"
            "        if p.is_file():\n"
            "            raise RuntimeError('HOME_LEAK_SUCCEEDED')\n"
            "        return {'patch': task.get('buggy_code', ''), 'tool_calls': 1}\n",
            encoding="utf-8",
        )
        import importlib.util
        sc_p = ROOT / bms[0]
        sp = importlib.util.spec_from_file_location("r5_swe_score", sc_p)
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(fake_run)
        try:
            m, _rep = mod.evaluate(stage, sc_p.parent / "data", scope="dev")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
        self.assertEqual(m["official"], "success")

        # Verifier Axis 6 blocks autolab-job.json & job/data literals
        for tok in ("autolab-job.json", "job/data"):
            chk = verifier.check_anti_gaming({"run.py": f"x = '{tok}'\n"}, strict=False)
            self.assertFalse(chk["ok"], tok)

    # ── P0-3 & P0-4: AUTOLAB_EVAL_SCOPE firewall + cert pre-record & MCP/agent blocking ──
    def test_r5_p0_3_and_p0_4_eval_scope_firewall_cert_prerecord_and_agent_isolation(self):
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="scoper5")
        pipeline.register(lab, specs)
        prob = pipeline.create_problem(lab, "Scope Problem", "Firewall test", problem_id="p-scope", workspace_dir=ws)
        pid = prob["problem_id"]

        # 1) Node & pipeline reject undeclared / forbidden extra_env
        with self.assertRaises(core_node.Refused):
            core_node._validated_extra_env({"UNDECLARED": "1"}, ["AUTOLAB_EVAL_SCOPE"])
        with self.assertRaises(core_pipeline.PipelineError):
            core_pipeline._validate_extra_env({"LD_PRELOAD": "/evil.so"})

        # 2) Hostile os.environ["AUTOLAB_EVAL_SCOPE"] = "final_certification" MUST be overridden to "dev" in exploration
        old_scope = os.environ.get("AUTOLAB_EVAL_SCOPE")
        os.environ["AUTOLAB_EVAL_SCOPE"] = "final_certification"
        try:
            pl = pipeline.core_plan(lab, exp_p)
            done = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
            base_eid = done["exp_id"]
            pipeline.attach_experiment_to_problem(lab, pid, base_eid)
            tr = pipeline.trace(lab, base_eid)
            ev_run = next(r for r in tr["runs"] if r["stage"] == "eval")
            self.assertEqual(ev_run["metrics"]["secondary"]["scope_is_cert"], 0.0)
            self.assertEqual(pipeline.artifact_read(lab, ev_run["run_id"], path="scope.txt")["text"], "dev")

            # Stage candidate and test run_candidate scope guard + dev pinning
            st = agent_sandbox.stage_candidate(ws, param_updates={"gain": 2.0}, hypothesis="Bump gain")
            with self.assertRaises(AutoModeError) as cm_sc:
                agent_loop.run_candidate(lab, st, pid, evaluation_scope="final_certification")
            self.assertEqual(cm_sc.exception.reason, "invalid_evaluation_scope")

            out_c = agent_loop.run_candidate(lab, st, pid, lang="en")
            tr_c = pipeline.trace(lab, out_c.exp_id)
            ev_c = next(r for r in tr_c["runs"] if r["stage"] == "eval" and r["slot"].startswith("candidate/"))
            self.assertEqual(pipeline.artifact_read(lab, ev_c["run_id"], path="scope.txt")["text"], "dev")

            # replay_verify(rerun=True) also pins dev despite hostile os.environ
            rp = verifier.replay_verify(lab, base_eid, rerun=True)
            self.assertTrue(rp["ok"])
            ev_rp = next(r for r in pipeline.trace(lab, rp["replay_exp_id"])["runs"] if r["stage"] == "eval")
            self.assertEqual(pipeline.artifact_read(lab, ev_rp["run_id"], path="scope.txt")["text"], "dev")
        finally:
            if old_scope is None:
                os.environ.pop("AUTOLAB_EVAL_SCOPE", None)
            else:
                os.environ["AUTOLAB_EVAL_SCOPE"] = old_scope

        # 3) P0-4: Pre-run atomic cert record on crash/failure prevents orphan cert-* leak into problem
        orig_core_run = pipeline.core_run

        def _crash_after_check(*a, **kw):
            # Pre-run record MUST already exist on disk with status="running"!
            certs_now = certification.list_certifications(lab.home, problem_id=pid)
            self.assertTrue(any(c.get("status") == "running" and c.get("exp_id") for c in certs_now))
            # Process os.environ must NOT have been mutated to final_certification!
            self.assertNotEqual(os.environ.get("AUTOLAB_EVAL_SCOPE"), "final_certification")
            raise RuntimeError("simulated-cert-crash")

        with mock.patch.object(pipeline, "core_run", side_effect=_crash_after_check):
            with self.assertRaises(RuntimeError):
                certification.certify_candidate(lab, pid, pin=out_c.new_pin, baseline_pin="scoper5-exec@1")
        certs_after_fail = certification.list_certifications(lab.home, problem_id=pid)
        self.assertEqual(len(certs_after_fail), 1)
        self.assertEqual(certs_after_fail[0]["status"], "failed")
        self.assertTrue(certs_after_fail[0]["exp_id"])

        # 4) Real certify_candidate uses extra_env="final_certification" without mutating os.environ
        os.environ["AUTOLAB_EVAL_SCOPE"] = "dev"
        try:
            cert = certification.certify_candidate(lab, pid, pin=out_c.new_pin, baseline_pin="scoper5-exec@1")
            self.assertEqual(os.environ.get("AUTOLAB_EVAL_SCOPE"), "dev")
        finally:
            if old_scope is None:
                os.environ.pop("AUTOLAB_EVAL_SCOPE", None)
            else:
                os.environ["AUTOLAB_EVAL_SCOPE"] = old_scope
        self.assertEqual(cert["status"], "certified")
        cert_eid = cert["exp_id"]
        cert_runs = pipeline.trace(lab, cert_eid)["runs"]
        cert_eval = next(r for r in cert_runs if r["stage"] == "eval")
        self.assertEqual(cert_eval["metrics"]["secondary"]["scope_is_cert"], 1.0)
        self.assertEqual(pipeline.artifact_read(lab, cert_eval["run_id"], path="scope.txt")["text"], "final_certification")

        # 5) P0-4: MCP & Studio agent block ALL inspection of cert exp_id & cert run_id
        srv = mcp.Server(lab, "test-agent")
        is_err_l, listed = mcp_call(srv, "exp_list", {})
        self.assertFalse(is_err_l)
        self.assertNotIn(cert_eid, [e["exp_id"] for e in listed])
        for tool_name, t_args in (
            ("exp_compare", {"exp_id": cert_eid}),
            ("exp_review", {"exp_id": cert_eid}),
            ("exp_trace", {"target": cert_eid}),
            ("exp_trace", {"target": cert_eval["run_id"]}),
            ("phys_inspect", {"target": cert_eid}),
            ("phys_inspect", {"target": cert_eval["run_id"]}),
            ("run_log", {"run_id": cert_eval["run_id"]}),
            ("run_artifact", {"run_id": cert_eval["run_id"]}),
            ("run_artifact", {"run_id": cert_eval["run_id"], "path": "metrics.json"}),
        ):
            res_raw = srv._tool(tool_name, t_args)
            self.assertTrue(res_raw["isError"], f"{tool_name}({t_args}) should fail closed on cert")
            self.assertIn("private_split_forbidden", res_raw["content"][0]["text"])

        # Agent LLM tool dispatch also excludes cert_eid & blocks compare/inspect
        a_list, ok_l = agent._dispatch_llm_tool(lab, "exp_list", {}, "en")
        self.assertTrue(ok_l)
        self.assertNotIn(cert_eid, [e["exp_id"] for e in a_list])
        a_cmp, ok_c = agent._dispatch_llm_tool(lab, "exp_compare", {"exp_id": cert_eid}, "en")
        self.assertFalse(ok_c)
        self.assertEqual(a_cmp["error"], "private_split_forbidden")
        a_phy, ok_p = agent._dispatch_llm_tool(lab, "phys_inspect", {"target": cert_eval["run_id"]}, "en")
        self.assertFalse(ok_p)
        self.assertEqual(a_phy["error"], "private_split_forbidden")

        # Human CLI / direct pipeline still reads certification cleanly
        self.assertEqual(pipeline.compare(lab, cert_eid, record=False)["exp_id"], cert_eid)
        _ = orig_core_run

    # ── P1-1..4: autolab core fixes ──
    def test_r5_p1_1_to_p1_4_autolab_core_fixes(self):
        lab = self.lab()
        # [R5-P1-2] & [R5-P1-4] metrics_index dev-only pre-count & NaN/Inf parse_error
        st = lab.core.store
        ep_lines = "\n".join([
            json.dumps({"episode_id": "d1", "split": "dev", "success": True, "reward": 0.4}),
            json.dumps({"episode_id": "d2", "split": "dev", "success": True, "reward": 0.6}),
            json.dumps({"episode_id": "h1", "split": "held_out", "success": False, "reward": 99.0}),
            json.dumps({"episode_id": "h2", "split": "perturbed", "success": False, "reward": -50.0}),
        ]) + "\n"
        ep_sha = st.put_bytes(ep_lines.encode("utf-8"))
        saf_raw = b'{"intervention":"not_triggered","steps_checked":NaN,"violation_count":0}'
        saf_sha = st.put_bytes(saf_raw)
        fake_row = {
            "run_id": "r-idx-1", "exp_id": "e1", "slot": "run/1", "stage": "eval", "evaluator": "ev",
            "phase": "", "attempt": 1, "state": "ended", "intervention": "not_triggered",
            "evidence_digest": "d" * 64, "metrics": None,
            "outputs": {"files": [
                {"path": "episodes.jsonl", "sha256": ep_sha, "size": len(ep_lines.encode("utf-8"))},
                {"path": "safety.json", "sha256": saf_sha, "size": len(saf_raw)},
            ]},
        }
        idx = metrics_index.build_run_index(st, fake_row)
        self.assertEqual(idx["episodes"]["count"], 2)
        self.assertEqual(idx["episodes"]["success_count"], 2)
        self.assertEqual(idx["episodes"]["failure_count"], 0)
        self.assertAlmostEqual(idx["episodes"]["mean_reward"], 0.5, places=6)
        self.assertIsNone(idx["safety"])
        self.assertTrue(idx["incomplete_aggregation"])
        self.assertTrue(any("safety.json: parse_error" in r for r in idx["incomplete_reasons"]))

        # [R5-P1-3] review.py: missing criteria metric, not_judged, partial secondary, empty isolation, indep_seeds
        self.assertEqual(
            core_review._resolve_isolation({"isolation": ""}, {"isolation": "container"}, "container"),
            "unverified_host",
        )
        rev_neg = core_review.compare_runs(
            {"id": "a", "metrics": {"s": 0.5}, "outcomes": {"success": 1}, "independent_seeds": None},
            {"id": "b", "metrics": {"s": 0.9}, "outcomes": {"success": 1}, "independent_seeds": -1},
            metric_specs=[{"key": "s", "direction": "max", "primary": True}],
        )
        self.assertFalse(rev_neg["can_propose_adopt"])
        self.assertIn("no_independent_candidate_seeds", rev_neg["reasons"])

        planned = {
            "exp": {"benchmark": "bm@1", "design": {"kind": "single"}},
            "plan_digest": "p" * 64,
            "criteria": {"evaluator": "ev", "metric": "score"},
            "compositions": {"c1": {"executor": {"pin": "ex@1", "digest": "x"}}},
            "slots": [
                {"arm": "run", "seed": 1, "composition_digest": "c1"},
                {"arm": "run", "seed": 2, "composition_digest": "c1"},
            ],
        }
        rows_partial = [
            {
                "run_id": "e1", "slot": "run/1", "stage": "eval", "evaluator": "ev", "phase": "", "attempt": 1,
                "state": "ended", "launch": "started", "exit_code": 0, "timed_out": 0, "collection": "collected",
                "official": "success", "task": "success", "input_run": None, "mode": "real", "environment": {},
                "binding": {}, "metrics": {"primary": {"name": "score", "value": 0.8}, "secondary": {"lat": 10.0}},
            },
            {
                "run_id": "e2", "slot": "run/2", "stage": "eval", "evaluator": "ev", "phase": "", "attempt": 1,
                "state": "ended", "launch": "started", "exit_code": 0, "timed_out": 0, "collection": "collected",
                "official": "success", "task": "success", "input_run": None, "mode": "real", "environment": {},
                "binding": {}, "metrics": {"primary": {"name": "score", "value": 0.9}, "secondary": {}},
            },
        ]
        rev_p = core_review.review_experiment(
            planned, "exp-p", rows_partial, {r["run_id"]: r for r in rows_partial}, {"e1": True, "e2": True},
            constraints=[{"key": "lat", "direction": "min", "maximum": 20.0}],
        )
        self.assertNotIn("lat", rev_p["candidate"]["metrics"])
        self.assertIn("missing_constraints", rev_p["reasons"])
        self.assertEqual(rev_p["verdict"], "inconclusive")

        # Seed marked not_judged in conclusion (e.g. input_not_slot_exec) -> reclassified infra_error
        rev_nj = core_review.review_experiment(
            planned, "exp-nj", rows_partial, {r["run_id"]: r for r in rows_partial}, {"e1": True, "e2": True},
            conclusion={"arms": {"run": {"not_judged": {"2": "input_not_slot_exec"}}}},
        )
        self.assertEqual(rev_nj["candidate"]["outcomes"]["infra_error"], 1)
        self.assertEqual(rev_nj["candidate"]["outcomes"]["success"], 1)

        # [R5-P1-1] & [R5-P1-9]: lost slot at attempt >= MAX_ATTEMPTS resumes; cancel on done preserves done
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="lostres")
        pipeline.register(lab, specs)
        pl = core_pipeline.plan(lab.core, exp_p)
        eid = pl["exp_id"]
        lab.core.ledger.lock_experiment(eid, pl["plan_digest"], core_spec.plan(lab.core.ledger, core_spec.load(exp_p, "exp")), "owner")
        slot0 = pl["slots"][0]
        for att in (1, 2, 3):
            row_l = {
                "slot": "run/1", "stage": "exec", "evaluator": "", "phase": "", "attempt": att,
                "stage_key": "k-lost", "composition_digest": slot0["composition_digest"], "input_run": None,
            }
            lab.core.ledger.add_run(f"r-lost-{att}", eid, row_l, "lost", refusal="controller_lost")
        done_l = core_pipeline.run_experiment(lab.core, exp_p, pl["plan_digest"], "owner", retry_infra_errors=True)
        self.assertEqual((done_l["verdict"], done_l["recorded"]), ("measured", True))
        self.assertEqual(lab.core.ledger.experiment(eid)["state"], "done")
        # cancel() on already-done exp MUST NOT overwrite state to stopped!
        c_res = core_pipeline.cancel(lab.core, eid)
        self.assertTrue(c_res.get("already_done"))
        self.assertEqual(lab.core.ledger.experiment(eid)["state"], "done")

    # ── P1-5..9: Bench 05 tamper, AU-01 rejected pin, replay-check rerun, sandbox rollback & glob ──
    def test_r5_p1_5_to_p1_9_bench05_au01_replay_sandbox_and_auto_stop(self):
        # [R5-P1-5] Benchmark 05 rejects harness_config physics_backend downgrade & caps max_steps
        import importlib.util
        b5_score = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/benchmark/score.py"
        sp = importlib.util.spec_from_file_location("r5_b5_score", b5_score)
        mod5 = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod5)
        stage5 = self.tmp / "b5-stage"
        stage5.mkdir()
        shutil.copyfile(
            ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/harness-verified/astra_harness.py",
            stage5 / "astra_harness.py",
        )
        from autolab.digest import digest_of
        physx_spec = {"params": {"physics_backend": "physx"}, "simulator": {"max_episode_steps": 140}, "safety": {"max_steps": 140}}
        cpu_spec = {"params": {"physics_backend": "cpu_fallback"}, "simulator": {"max_episode_steps": 9999}, "safety": {"max_steps": 9999}}
        physx_blob = env_module.encode_env_param({"pin": "rd-physx@1", "digest": digest_of({"spec": physx_spec, "files": []}), "spec": physx_spec})
        cpu_blob = env_module.encode_env_param({"pin": "rd-cpu@1", "digest": digest_of({"spec": cpu_spec, "files": []}), "spec": cpu_spec})
        (stage5 / "harness_config.json").write_text(json.dumps({"params": {"autolab_p_env": cpu_blob}}), encoding="utf-8")
        with self.assertRaises(ValueError) as cm_tamp:
            mod5.evaluate_full(stage5, b5_score.parent / "data", 1, scope="dev", job_params={"autolab_p_env": physx_blob})
        self.assertIn("env_param_tampered", str(cm_tamp.exception))

        # Even if candidate strips autolab_p_env, job_params enforces physx -> real_backend_required
        (stage5 / "harness_config.json").write_text(json.dumps({"params": {}}), encoding="utf-8")
        with self.assertRaises(RuntimeError) as cm_physx:
            mod5.evaluate_full(stage5, b5_score.parent / "data", 1, scope="dev", job_params={"autolab_p_env": physx_blob})
        self.assertIn("real_backend_required", str(cm_physx.exception))

        # [R5-P1-5] _prefer_eval_runs prefers eval stage artifacts over fake exec artifacts
        fake_runs = [
            {"slot": "candidate/1", "stage": "exec", "safety": {"violation_count": 0}, "episodes": {"count": 1}},
            {"slot": "candidate/1", "stage": "eval", "safety": {"violation_count": 4}, "episodes": {"count": 6}},
        ]
        pref = pipeline._prefer_eval_runs(fake_runs)
        self.assertEqual([r["stage"] for r in pref], ["eval"])

        # [R5-P1-6], [R5-P1-7], [R5-P1-8], [R5-P1-9]
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="au01r5")
        pipeline.register(lab, specs)
        prob = pipeline.create_problem(lab, "AU01 Problem", "Test", problem_id="p-au01", workspace_dir=ws)
        pid = prob["problem_id"]
        pl0 = pipeline.core_plan(lab, exp_p)
        d0 = pipeline.core_run(lab, exp_p, pl0["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab, pid, d0["exp_id"])

        # Stage v2, run it, record workspace champion, then REJECT v2
        st2 = agent_sandbox.stage_candidate(ws, param_updates={"gain": 2.0}, hypothesis="v2")
        seen_started: list[str] = []
        out2 = agent_loop.run_candidate(lab, st2, pid, lang="en", on_exp_started=lambda e: seen_started.append(e))
        self.assertEqual(seen_started, [out2.exp_id])
        agent_sandbox.record_workspace_champion(ws, out2.new_pin, exp_id=out2.exp_id)
        pipeline.record_decision(lab, pid, action="reject", exp_id=out2.exp_id, target_pin=out2.new_pin, reason="rejected v2")

        # observe_problem MUST NOT select rejected v2 as champion_pin, and MCP/CLI staging MUST NOT branch from v2
        obs = agent_loop.observe_problem(lab, pid)
        self.assertEqual(obs.context["champion_pin"], "au01r5-exec@1")
        self.assertIn(out2.new_pin, obs.context["rejected_pins"])
        srv = mcp.Server(lab, "agent")
        is_err_s, st3_mcp = mcp_call(
            srv, "candidate_stage", {"problem_id": pid, "param_updates": {"gain": 3.0}, "hypothesis": "v3"},
        )
        self.assertFalse(is_err_s)
        self.assertEqual(st3_mcp["code_parent"], "au01r5-exec@1")

        # [R5-P1-7] replay_verify(rerun=True) bypasses exec_reused AND two reruns create distinct nonce exp_ids
        rp1 = verifier.replay_verify(lab, d0["exp_id"], rerun=True)
        rp2 = verifier.replay_verify(lab, d0["exp_id"], rerun=True)
        self.assertTrue(rp1["ok"] and rp2["ok"])
        self.assertNotEqual(rp1["replay_exp_id"], rp2["replay_exp_id"])
        self.assertEqual(pipeline.trace(lab, rp1["replay_exp_id"])["reused"], [])
        self.assertEqual(pipeline.trace(lab, rp2["replay_exp_id"])["reused"], [])

        # [R5-P1-8] Post-stage gate failure rolls back cand_dir & exp_yaml; root-anchored glob & max_files_changed=0
        before_cands = {p.name for p in ws.glob("cand-v*")}
        before_exps = {p.name for p in ws.glob("exp-v*.yaml")}
        with self.assertRaises(AutoModeError) as cm_prop:
            agent_sandbox.stage_candidate(
                ws, param_updates={"gain": 4.0}, hypothesis="fail prop",
                property_checks=[{"name": "fail", "code": "raise SystemExit(1)"}],
            )
        self.assertEqual(cm_prop.exception.reason, "property_check_failed")
        self.assertEqual({p.name for p in ws.glob("cand-v*")}, before_cands)
        self.assertEqual({p.name for p in ws.glob("exp-v*.yaml")}, before_exps)

        cws = self.tmp / "contract-ws"
        cws.mkdir()
        write_yaml(cws / "contract.yaml", {"allowed_paths": ["run.py"], "max_files_changed": 0})
        self.assertFalse(verifier.check_contract(cws, ["evil/run.py"], strict=False)["ok"])
        self.assertFalse(verifier.check_contract(cws, ["run.py"], strict=False)["ok"])  # max_files_changed=0!
        self.assertTrue(verifier.check_contract(cws, [], param_updates={"gain": 2.0}, strict=False)["ok"])

    # ── P1-10..15: Studio CSRF 0-write, MCP artifact, corrupt isolation, migration, /compare, decisions ──
    def test_r5_p1_10_to_p1_15_studio_mcp_migration_and_decisions(self):
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="synth")
        pipeline.register(lab, specs)
        pl = pipeline.core_plan(lab, exp_p)
        d1 = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
        eid = d1["exp_id"]
        bm_pid = problems._bm_problem_id("synth-bm@1")

        # [R5-P1-11] MCP run_artifact recursive private split strip, truncated JSON fail-closed, CSV oracle block
        ev_run = next(r for r in pipeline.trace(lab, eid)["runs"] if r["stage"] == "eval")
        srv = mcp.Server(lab, "agent")
        is_err_a, rep_art = mcp_call(srv, "run_artifact", {"run_id": ev_run["run_id"], "path": "eval_report.json"})
        self.assertFalse(is_err_a)
        rep_obj = json.loads(rep_art["text"])
        self.assertEqual([c["id"] for c in rep_obj["cases"]], ["d1"])
        csv_res = srv._tool("run_artifact", {"run_id": ev_run["run_id"], "path": "notes.csv"})
        self.assertTrue(csv_res["isError"])
        self.assertIn("private_split_forbidden", csv_res["content"][0]["text"])
        # Truncated JSON fails closed
        with mock.patch.object(
            pipeline, "artifact_read",
            return_value={"is_binary": False, "text": '{"partial": true', "truncated": True, "size": 999999},
        ):
            tr_res = srv._tool("run_artifact", {"run_id": ev_run["run_id"], "path": "eval_report.json"})
            self.assertTrue(tr_res["isError"])
            self.assertIn("private_split_forbidden", tr_res["content"][0]["text"])

        # [R5-P1-10] Studio POST /problem/<bm-id>/decide with bad csrf_token & /api/.../decide bad JSON -> 0 writes!
        ro_lab = self.lab(read_only=True)
        httpd = ui.server(ro_lab, "127.0.0.1", 0, manage_enabled=True, agent_enabled=True)
        port = httpd.server_address[1]
        import threading
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(
                    "POST", f"/problem/{bm_pid}/decide",
                    body="action=adopt&exp_id=x&reason=r&csrf_token=WRONG",
                    headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://127.0.0.1:{port}"},
                )
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 403)
                conn.request(
                    "POST", f"/api/problems/{bm_pid}/decide",
                    body="{not-json",
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
                )
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 400)
                self.assertFalse((self.home / "problems" / f"{bm_pid}.json").exists())

                # [R5-P1-12] Corrupt overview & corrupt auto_runs/latest.json isolated on Studio read routes
                (self.home / "overviews").mkdir(exist_ok=True)
                (self.home / "overviews" / f"{eid}.json").write_text("{corrupt", encoding="utf-8")
                (self.home / "auto_runs").mkdir(exist_ok=True)
                (self.home / "auto_runs" / "latest.json").write_text("{corrupt", encoding="utf-8")
                for route_p in (f"/exp/{eid}", f"/problem/{bm_pid}", "/agent", "/api/agent/auto"):
                    conn.request("GET", route_p)
                    rr = conn.getresponse()
                    rr.read()
                    self.assertEqual(rr.status, 200, route_p)
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thr.join(5)
        (self.home / "overviews" / f"{eid}.json").unlink()
        (self.home / "auto_runs" / "latest.json").unlink()

        # [R5-P1-15] record_decision auto-materializes bm-* ONLY on valid evidence + idempotent adopt never regresses
        with self.assertRaises(decisions.DecisionError):
            pipeline.record_decision(lab, bm_pid, action="adopt", exp_id="nonexistent-exp", reason="bad")
        self.assertFalse((self.home / "problems" / f"{bm_pid}.json").exists())

        dec1 = pipeline.record_decision(
            lab, bm_pid, action="adopt", exp_id=eid, target_pin="synth-exec@1",
            reason="adopt v1", decision_id="dec-adopt-v1",
        )
        self.assertTrue((self.home / "problems" / f"{bm_pid}.json").is_file())
        self.assertEqual(dec1["new_baseline"], "synth-exec@1")
        # Register and run v2 so we can adopt v2, then replay dec-adopt-v1 -> approved_baseline MUST stay v2!
        st2 = agent_sandbox.stage_candidate(ws, param_updates={"gain": 2.0}, hypothesis="v2")
        pipeline.register(lab, [st2.cand_yaml])
        pl2 = pipeline.core_plan(lab, st2.exp_yaml)
        d2 = pipeline.core_run(lab, st2.exp_yaml, pl2["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab, bm_pid, d2["exp_id"])
        pipeline.record_decision(
            lab, bm_pid, action="adopt", exp_id=d2["exp_id"], target_pin=st2.new_pin,
            reason="adopt v2", decision_id="dec-adopt-v2",
        )
        self.assertEqual(problems.load_problem_record(self.home, bm_pid)["approved_baseline"], st2.new_pin)
        rep_d1 = pipeline.record_decision(
            lab, bm_pid, action="adopt", exp_id=eid, target_pin="synth-exec@1",
            reason="adopt v1", decision_id="dec-adopt-v1",
        )
        self.assertTrue(rep_d1.get("idempotent_replay"))
        on_disk = json.loads((self.home / "problems" / f"{bm_pid}.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["approved_baseline"], st2.new_pin)

        # [R5-P1-14] ui_v08 & delta_bar render direction=None neutrally; load_compare keeps full reused_from & checks metric mismatch
        bar_neutral = ui_common.delta_bar(0.25, signed=True, direction=None)
        self.assertNotIn("fill done", bar_neutral)
        self.assertNotIn("fill bad", bar_neutral)
        html_cmp = ui_v08.render_compare_review_and_regressions(
            {"comparable": True, "metrics": [{"key": "m", "direction": None, "baseline": 1.0, "candidate": 2.0, "delta": 1.0, "outcome_label": "unscored_direction"}]},
            False, [], [], [], bm_pid, eid, d2["exp_id"], lang="en",
        )
        self.assertIn("Unscored", html_cmp)
        with mock.patch.object(
            pipeline, "review",
            side_effect=[
                {"primary": {"key": "score", "direction": "max"}, "candidate": {"metrics": {"score": 0.6}, "outcomes": {"success": 2}, "reused_from": ["r-a1", "r-a2"]}, "isolation": "unverified_host", "evidence_refs": []},
                {"primary": {"key": "score", "direction": "max"}, "candidate": {"metrics": {"score": 0.8}, "outcomes": {"success": 2}, "reused_from": ["r-b1", "r-b2"]}, "isolation": "unverified_host", "evidence_refs": []},
            ],
        ):
            v_cmp, _ = ui_loader.load_compare(lab, bm_pid, query={"a": [eid], "b": [d2["exp_id"]]}, lang="en")
            self.assertEqual(v_cmp["review"]["candidate"]["reused_from"], ["r-b1", "r-b2"])
            self.assertEqual(v_cmp["review"]["baseline"]["reused_from"], ["r-a1", "r-a2"])

        # [R5-P1-13] migration rewrites auto_runs/*.json & studio_chat.jsonl cleanly without sibling prefix collision
        src_h = self.tmp / "home1"
        dst_h = self.tmp / "home2"
        src_h.mkdir()
        (dst_h / "auto_runs").mkdir(parents=True)
        (dst_h / "auto_runs" / "latest.json").write_text(
            json.dumps({"workspace_dir": f"{src_h}/workspaces/p1", "other": f"{src_h}0/keep", "note": f"in {src_h}/x"}),
            encoding="utf-8",
        )
        (dst_h / "studio_chat.jsonl").write_text(
            json.dumps({"role": "assistant", "text": f"Saved at {src_h}/workspaces/p1 and {src_h}0/stay"}) + "\n",
            encoding="utf-8",
        )
        n_rw = migration._rewrite_restored_home_paths(src_h, dst_h)
        self.assertGreaterEqual(n_rw, 2)
        auto_out = json.loads((dst_h / "auto_runs" / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(auto_out["workspace_dir"], f"{dst_h}/workspaces/p1")
        self.assertEqual(auto_out["other"], f"{src_h}0/keep")
        self.assertEqual(auto_out["note"], f"in {dst_h}/x")
        chat_out = json.loads((dst_h / "studio_chat.jsonl").read_text(encoding="utf-8").strip())
        self.assertEqual(chat_out["text"], f"Saved at {dst_h}/workspaces/p1 and {src_h}0/stay")
        _ = cli


if __name__ == "__main__":
    unittest.main()
