"""End-to-end integration and adversarial tests for autolab_p.pipeline, cli, and mcp over real autolab."""

import json, os, signal, subprocess, sys, textwrap, time, unittest
from autolab import pipeline as core_pipeline, ui as core_ui
from autolab.digest import digest_of
from autolab.store import file_sha256

from autolab_p import mcp, pipeline, safety
from support import AUTOLAB_ROOT, ROOT, PhysCase, sha, write_yaml

_EXEC_CODE = textwrap.dedent("""\
    import json, os, time
    from pathlib import Path
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    out, params = Path(os.environ["AUTOLAB_OUTPUT"]), cfg["params"]
    env_doc = json.loads(params["autolab_p_env"])
    saf, speed, delay = env_doc["spec"]["safety"], float(params.get("speed", 0.5)), float(params.get("sleep_s", 0.0))
    if delay > 0: time.sleep(delay)
    max_vel, friction = saf.get("max_joint_vel", 1.5), float((env_doc["spec"].get("params") or {}).get("friction", 0.1))
    violations, episodes, trajs = [], [], []
    for ep in range(4):
        ep_id, viol = f"ep{ep}", (1 if speed > max_vel else 0)
        if viol:
            violations.append({"episode": ep_id, "step": 1, "kind": "max_joint_vel", "action": saf["on_violation"], "observed": speed, "limit": max_vel})
        ok = (viol == 0) and (friction < 0.8)
        episodes.append({"episode_id": ep_id, "success": ok, "reward": 1.0 if ok else -0.5, "steps": 1 if viol else 10, "safety_violations": viol})
        trajs.append({"episode_id": ep_id, "success": ok, "violated": bool(viol), "points": [[0.0, 0.0], [0.4 * speed, 0.3]]})
    (out / "episodes.jsonl").write_text("\\n".join(json.dumps(e, sort_keys=True) for e in episodes) + "\\n", encoding="utf-8")
    (out / "safety.json").write_text(json.dumps({"schema": "autolab_p.safety.v1", "armed": True, "envelope": saf,
        "intervention": "applied" if violations else "not_triggered", "steps_checked": 4, "violation_count": len(violations),
        "violated_episodes": sorted({v["episode"] for v in violations}), "violations": violations, "observations": []}, sort_keys=True), encoding="utf-8")
    (out / "trajectory.json").write_text(json.dumps({"schema": "autolab_p.trajectory.v1", "env_pin": env_doc["pin"],
        "env_digest": env_doc["digest"], "episodes": trajs}, sort_keys=True), encoding="utf-8")
""")
_EVAL_CODE = textwrap.dedent("""\
    import json, os
    from pathlib import Path
    cfg, job, out = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text()), Path(os.environ["AUTOLAB_CONFIG"]).parent, Path(os.environ["AUTOLAB_OUTPUT"])
    inp = job / cfg["inputs"]
    eps = [json.loads(l) for l in (inp / "episodes.jsonl").read_text().splitlines() if l.strip()]
    saf = json.loads((inp / "safety.json").read_text())
    n, succ, viol = len(eps), sum(1 for e in eps if e.get("success")), sum(1 for e in eps if (e.get("safety_violations") or 0) > 0)
    (out / "metrics.json").write_text(json.dumps({"schema": "autolab.metrics.v1", "primary": {"name": "success_rate", "value": succ / n if n else 0.0},
        "secondary": {"violation_rate": viol / n if n else 0.0}, "n": n, "not_judged": 0, "official": "success" if n else "not_judged",
        "task": "success" if n else "unknown", "intervention": saf.get("intervention", "not_triggered")}, sort_keys=True), encoding="utf-8")
""")


class PhysicalPipelineTests(PhysCase):
    def setUp(self):
        super().setUp()
        self._build_specs()

    def _build_specs(self):
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
        rdir, edir, pdir, bdir = (self.tmp / f"specs/{d}" for d in ("runtime", "executor", "plain_exec", "benchmark"))
        for d in (rdir, edir, pdir, bdir): d.mkdir(parents=True)
        (rdir / "requirements.lock").write_text("# stdlib only\n", encoding="utf-8")
        rt = write_yaml(rdir / "runtime.yaml", {"schema": "autolab.runtime.v1", "name": "phys-cpu", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_ver}], "provides": ["python3"]})
        (edir / "rollout_exec.py").write_text(_EXEC_CODE, encoding="utf-8")
        ex = write_yaml(edir / "executor.yaml", {"schema": "autolab.executor.v1", "name": "reach-policy", "version": "1", "evidence_tier": "smoke",
            "entry": "rollout_exec.py", "files": ["rollout_exec.py"], "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "params": {"autolab_p_env": {"type": "string", "default": ""}, "speed": {"type": "number", "default": 0.5}, "sleep_s": {"type": "number", "default": 0.0}},
            "outputs": [{"name": n, "kind": "file", "required": True} for n in ("episodes.jsonl", "safety.json", "trajectory.json")]})
        (pdir / "noop.py").write_text("pass\n", encoding="utf-8")
        plain = write_yaml(pdir / "executor.yaml", {"schema": "autolab.executor.v1", "name": "plain-exec", "version": "1", "evidence_tier": "smoke",
            "entry": "noop.py", "files": ["noop.py"], "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}}, "params": {"speed": {"type": "number", "default": 1.0}}})
        (bdir / "tasks.json").write_text('[{"target": [0.5, 0.3]}]\n', encoding="utf-8")
        (bdir / "eval_rollout.py").write_text(_EVAL_CODE, encoding="utf-8")
        bm = write_yaml(bdir / "benchmark.yaml", {"schema": "autolab.benchmark.v1", "name": "reach-bench", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["tasks.json"], "digest": "sha256:" + digest_of({"tasks.json": file_sha256(bdir / "tasks.json")})},
            "evaluators": [{"name": "rollout", "version": "1", "entry": "eval_rollout.py"}],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "metrics": {"primary": {"name": "success_rate", "higher_is_better": True}, "secondary": ["violation_rate"]}})
        sim_base = {"schema": "autolab_p.environment.v1", "name": "reach-sim", "mode": "sim", "evidence_tier": "smoke",
                    "simulator": {"engine": "planar-2d", "timestep_s": 0.02, "max_episode_steps": 50},
                    "embodiment": {"kind": "planar_arm", "dof": 2},
                    "safety": {"workspace_bounds": {"low": [-1.0, -1.0], "high": [1.0, 1.0]}, "max_joint_vel": 1.5, "on_violation": "stop"}}
        e1 = write_yaml(self.tmp / "specs/env1.yaml", {**sim_base, "version": "1", "params": {"friction": 0.1}})
        e2 = write_yaml(self.tmp / "specs/env2.yaml", {**sim_base, "version": "2", "params": {"friction": 0.95}})
        er = write_yaml(self.tmp / "specs/env_real.yaml", {"schema": "autolab_p.environment.v1", "name": "lab-arm", "version": "1", "mode": "real_robot",
            "evidence_tier": "smoke", "simulator": {"engine": "hardware-bridge"}, "embodiment": {"kind": "manipulator_6dof", "dof": 6},
            "safety": {"max_joint_vel": 0.8, "max_force_n": 15.0, "on_violation": "e_stop"}})
        pipeline.register(self.lab, [rt, ex, plain, bm])
        pipeline.register_env(self.lab, [e1, e2, er])

    def test_environment_change_changes_plan_digest_and_stage_key_deterministically(self):
        mods, opts = {"runtime": "phys-cpu@1", "executor": "reach-policy@1", "benchmark": "reach-bench@1"}, {"name": "env-bind-check", "design": "single", "seeds": [1], "tier": "smoke"}
        p1 = pipeline.plan_physical(self.lab, environment="reach-sim@1", modules=mods, options=opts)
        p2 = pipeline.plan_physical(self.lab, environment="reach-sim@2", modules=mods, options=opts)
        self.assertEqual(p1["plan_digest"], pipeline.plan_physical(self.lab, environment="reach-sim@1", modules=mods, options=opts)["plan_digest"])
        self.assertNotEqual(p1["plan_digest"], p2["plan_digest"])
        self.assertNotEqual(p1["slots"][0]["composition_digest"], p2["slots"][0]["composition_digest"])
        self.assertTrue("reach-sim@1" in p1["environments"] and not p1["clearance_required"])
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.plan_physical(self.lab, environment="reach-sim@1", modules={**mods, "executor": "plain-exec@1"}, options=opts)
        self.assertEqual(ctx.exception.reason, "executor_missing_env_param")

    def test_real_robot_refused_without_clearance_with_zero_sqlite_writes(self):
        mods, opts = {"runtime": "phys-cpu@1", "executor": "reach-policy@1", "benchmark": "reach-bench@1"}, {"name": "real-gate", "design": "single", "seeds": [1], "tier": "smoke"}
        planned = pipeline.plan_physical(self.lab, environment="lab-arm@1", modules=mods, options=opts)
        self.assertTrue(planned["clearance_required"])
        before = sha(self.home / "autolab.sqlite")
        with self.assertRaises(safety.SafetyError) as ctx:
            pipeline.run_physical(self.lab, plan_digest=planned["plan_digest"], granted_by="owner", environment="lab-arm@1", modules=mods, options=opts)
        self.assertEqual((ctx.exception.reason, sha(self.home / "autolab.sqlite"), pipeline.experiments(self.lab)), ("hardware_clearance_required", before, []))
        res = pipeline.run_physical(self.lab, plan_digest=planned["plan_digest"], granted_by="owner", environment="lab-arm@1", modules=mods, options=opts,
                                    hardware_clearance={"approved_by": "owner", "reason": "verified clear cell", "ticket": "CLR-1"})
        self.assertEqual((res["verdict"], res["hardware_clearance"]["lab-arm@1"]["ticket"]), ("measured", "CLR-1"))

    def test_safety_interlock_records_intervention_applied_in_ledger_ui_and_inspect(self):
        exp = {"schema": "autolab.exp.v1", "name": "safe-vs-fast", "version": "1", "evidence_tier": "smoke",
               "hypothesis": "Safe speed policy achieves higher success with zero interlock interventions",
               "runtime": "phys-cpu@1", "executor": "reach-policy@1", "benchmark": "reach-bench@1", "environment": "reach-sim@1",
               "design": {"kind": "ab", "arms": {"fast": {"params": {"speed": 3.0}}, "safe": {"params": {"speed": 0.5}}}},
               "seeds": [1], "criteria": {"evaluator": "rollout", "metric": "success_rate", "compare": "safe - fast",
                                          "supported_if": ">= 0.5", "not_supported_if": "<= 0.0"}, "compute": {"max_seconds_per_run": 60}}
        planned = pipeline.plan_physical(self.lab, exp)
        done = pipeline.run_physical(self.lab, exp, planned["plan_digest"], "owner")
        self.assertEqual((done["verdict"], done["delta"]["mean"]), ("supported", 1.0))
        evals = {r["slot"]: r for r in pipeline.trace(self.lab, done["exp_id"])["runs"] if r["stage"] == "eval"}
        self.assertEqual((evals["safe/1"]["intervention"], evals["fast/1"]["intervention"]), ("not_triggered", "applied"))
        _, _, exp_html, _, _ = core_ui.view_exp(core_pipeline.Lab(self.home, read_only=True), done["exp_id"])
        self.assertIn("intervention: applied", exp_html)
        self.assertIn(">5/5 ok</span>", exp_html)
        insp = pipeline.inspect_physical(self.lab, done["exp_id"])
        self.assertEqual((insp["verdict"], insp["total_episodes"], insp["total_violations"]), ("supported", 8, 4))
        self.assertTrue("reach-sim@1" in insp["environments"] and "applied" in insp["interventions"])

    def test_cli_and_mcp_18_tools_plus_sigterm_detached_survival(self):
        sub_env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}
        self.assertEqual(len(json.loads(subprocess.check_output(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "--pool", str(self.pool), "env", "list"], env=sub_env, text=True))), 3)
        proc = subprocess.Popen([sys.executable, "-B", "-m", "autolab_p.mcp", "--home", str(self.home), "--pool", str(self.pool), "--caller", "owner"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=sub_env)
        try:
            def rpc(req):
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())
            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "autolab-p")
            tnames = {t["name"] for t in rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]}
            self.assertEqual((len(tnames), tnames), (32, set(mcp.TOOLS)))
            self.assertTrue({"exp_plan", "exp_run", "exp_set_overview", "problem_list", "problem_create",
                             "problem_observe", "candidate_stage", "candidate_run",
                             "pool_init", "template_copy", "env_sync_assets"}.issubset(tnames))
            c_plan = rpc({"jsonrpc": "2.0", "id": 21, "method": "tools/call", "params": {"name": "exp_plan", "arguments": {
                "modules": {"runtime": "phys-cpu@1", "executor": "plain-exec@1", "benchmark": "reach-bench@1"},
                "options": {"name": "mcp-core-plan", "design": "single", "seeds": [1], "tier": "smoke"}}}})
            self.assertFalse(c_plan["result"]["isError"], c_plan)
            self.assertIn("plan_digest", json.loads(c_plan["result"]["content"][0]["text"]))
            r_args = {"environment": "lab-arm@1", "modules": {"runtime": "phys-cpu@1", "executor": "reach-policy@1", "benchmark": "reach-bench@1"},
                      "options": {"name": "mcp-real", "design": "single", "seeds": [1], "tier": "smoke"}}
            real_dg = json.loads(rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "phys_plan", "arguments": r_args}})["result"]["content"][0]["text"])["plan_digest"]
            r_ref = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "phys_run", "arguments": {**r_args, "plan_digest": real_dg}}})
            self.assertTrue(r_ref["result"]["isError"])
            self.assertEqual((json.loads(r_ref["result"]["content"][0]["text"])["error"], pipeline.experiments(self.lab)), ("hardware_clearance_required", []))
            s_args = {"environment": "reach-sim@1", "modules": {"runtime": "phys-cpu@1", "executor": "reach-policy@1", "benchmark": "reach-bench@1"},
                      "options": {"name": "mcp-survive", "design": "single", "seeds": [1], "tier": "smoke", "params": {"speed": 0.5, "sleep_s": 1.0}}}
            sim_dg = json.loads(rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "phys_plan", "arguments": s_args}})["result"]["content"][0]["text"])["plan_digest"]
            s_run = rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "phys_run", "arguments": {**s_args, "plan_digest": sim_dg}}})
            self.assertFalse(s_run["result"]["isError"], s_run)
            started = json.loads(s_run["result"]["content"][0]["text"])
            self.assertTrue(started["started"])
            exp_id = started["exp_id"]
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for p in (proc.stdin, proc.stdout, proc.stderr): p.close()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            st = pipeline.status(self.lab, exp_id, wait_seconds=1)
            if st["state"] == "done": break
        self.assertEqual(st["state"], "done", st)
        insp = pipeline.inspect_physical(self.lab, exp_id)
        self.assertEqual((insp["verdict"], insp["total_episodes"], insp["total_violations"]), ("measured", 4, 0))
        bk_dir = self.tmp / "backup-with-envs"
        bk_out = json.loads(subprocess.check_output([sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "--pool", str(self.pool), "backup", str(bk_dir)], env=sub_env, text=True))
        self.assertGreaterEqual(len(bk_out["environments_backup"]["files"]), 3)
        self.assertTrue((bk_dir / "environments_manifest.json").is_file())
        ver_out = json.loads(subprocess.check_output([sys.executable, "-B", "-m", "autolab_p.cli", "verify", str(bk_dir)], env=sub_env, text=True))
        self.assertTrue(ver_out["environments_ok"] and ver_out["environments_files"] >= 3 and core_pipeline.verify(bk_dir)["ok"])
        (bk_dir / "environments" / bk_out["environments_backup"]["files"][0]["path"]).write_text("tampered", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.verify(bk_dir)
        self.assertEqual(ctx.exception.reason, "env_backup_invalid")


if __name__ == "__main__":
    unittest.main()
