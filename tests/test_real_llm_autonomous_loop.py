"""v0.7.0 Real Open-Ended AI Autonomous Loop, Zero-Write Sandbox, Honest PhysX UDS & Refresh-Safe UI Tests."""

import http.client
import json
import os
import socket
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import agent, pipeline, ui
from autolab_p.agent_backends import AutoModeError
from autolab_p.agent_loop import atomic_json, auto_dir
from autolab_p.agent_sandbox import sandbox_apply_patch, workspace_specs
from support import ROOT, PhysCase, serve_http, sha, write_yaml

_CUSTOM_EXEC_V1 = textwrap.dedent("""\
    import json, os
    from pathlib import Path

    def predict(x, scale=1.0):
        # Intentionally weak baseline on custom user problem
        return 0.0 * scale

    if __name__ == "__main__":
        cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
        out = Path(os.environ["AUTOLAB_OUTPUT"])
        scale = float((cfg.get("params") or {}).get("scale", 1.0))
        preds = [predict(x, scale=scale) for x in (1, 2, 3, 4)]
        (out / "preds.json").write_text(json.dumps({"preds": preds}), encoding="utf-8")
""")

_CUSTOM_EVAL = textwrap.dedent("""\
    import json, os
    from pathlib import Path

    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    inp = Path(os.environ["AUTOLAB_CONFIG"]).parent / cfg["inputs"]
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    targets = json.loads((Path(__file__).resolve().parent / "targets.json").read_text(encoding="utf-8"))
    preds = json.loads((inp / "preds.json").read_text(encoding="utf-8"))["preds"]
    err = sum(abs(p - t) for p, t in zip(preds, targets)) / len(targets)
    score = round(max(0.0, 1.0 - err / 10.0), 4)
    (out / "metrics.json").write_text(json.dumps({
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy_score", "value": score},
        "secondary": {"mae": round(err, 4)},
        "n": len(targets), "not_judged": 0, "official": "success", "task": "success",
    }, sort_keys=True), encoding="utf-8")
""")


def _build_custom_user_workspace(ws_dir):
    ws = Path(ws_dir)
    for sub in ("runtime", "solver-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "custom-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_ver}],
        "provides": ["python3"],
    })
    (ws / "solver-v1/solver.py").write_text(_CUSTOM_EXEC_V1, encoding="utf-8")
    write_yaml(ws / "solver-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "custom-poly", "version": "1", "evidence_tier": "smoke",
        "entry": "solver.py", "files": ["solver.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": {"scale": {"type": "number", "default": 1.0}},
        "outputs": [{"name": "preds.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/targets.json").write_text("[2.0, 4.0, 6.0, 8.0]\n", encoding="utf-8")
    (ws / "benchmark/score.py").write_text(_CUSTOM_EVAL, encoding="utf-8")
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "custom-poly-bench", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["targets.json"], "digest": "sha256:" + digest_of({"targets.json": file_sha256(ws / "benchmark/targets.json")})},
        "evaluators": [{"name": "eval", "version": "1", "entry": "score.py"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "accuracy_score", "higher_is_better": True}, "secondary": ["mae"]},
    })
    return ws


class RealLLMAutonomousLoopTests(PhysCase):
    use_job_python = True

    def _start_openai_mock(self, responder):
        idx = {"n": 0}
        seen_prompts = []

        class MockOpenAI(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8"))
                seen_prompts.append(body)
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

        port = serve_http(self, MockOpenAI)
        return f"http://127.0.0.1:{port}/v1", seen_prompts

    def test_open_ended_real_llm_auto_mode_on_arbitrary_custom_user_project(self):
        # 1. Create a brand-new arbitrary custom workspace NOT present in tutorials/
        ws = _build_custom_user_workspace(self.home / "workspaces/my-custom-poly")
        bm_sha_before = sha(ws / "benchmark/score.py")
        prob = pipeline.create_problem(
            self.lab, "Custom Linear Target Solver", "Maximize accuracy_score on arbitrary custom project",
            problem_id="my-custom-poly", workspace_dir=str(ws), benchmark_pin="custom-poly-bench@1",
        )
        self.assertEqual(prob["problem_id"], "my-custom-poly")

        # 2. Local OpenAI-compatible mock LLM synthesizes genuine Python code across 2 rounds
        def custom_llm(idx, body):
            user_ctx = body["messages"][-1]["content"]
            self.assertIn("solver.py", user_ctx)
            self.assertIn("custom-poly-bench@1", user_ctx)
            if idx == 0:
                code = _CUSTOM_EXEC_V1.replace("return 0.0 * scale", "return 1.5 * x * scale")
                return {
                    "analysis": "Baseline outputs constant 0.0; try linear slope 1.5 * x.",
                    "hypothesis": "Predict linear slope 1.5*x to cut prediction error",
                    "files": {"solver.py": code},
                    "param_updates": {"scale": 1.0},
                }
            code = _CUSTOM_EXEC_V1.replace("return 0.0 * scale", "return 2.0 * x * scale")
            return {
                "analysis": "Slope 1.5*x improved accuracy; exact slope 2.0*x reaches 1.00.",
                "hypothesis": "Refine slope to 2.0*x to reach accuracy_score = 1.0",
                "files": {"solver.py": code},
                "param_updates": {"scale": 1.0},
            }

        base_url, seen = self._start_openai_mock(custom_llm)
        old_env = {k: os.environ.get(k) for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "AUTOLAB_LLM_MODEL")}
        os.environ.update({"OPENAI_BASE_URL": base_url, "OPENAI_API_KEY": "test-key", "AUTOLAB_LLM_MODEL": "mock-llm"})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        agent.start_auto(
            self.lab, problem_id="my-custom-poly",
            goal="Synthesize solver.py to maximize accuracy_score", max_rounds=2, lang="en", mode="openai",
        )
        deadline = time.monotonic() + 180
        sess = None
        while time.monotonic() < deadline:
            sess = agent.load_auto_session(self.lab.home)
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.3)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(seen), 2)
        self.assertEqual(len(sess["rounds"]), 2)
        r1, r2 = sess["rounds"]
        self.assertAlmostEqual(r1["score"], 0.875, places=3)
        self.assertAlmostEqual(r2["score"], 1.0, places=3)
        self.assertIn("+    return 1.5 * x * scale", r1["code_diff"])
        self.assertIn("+    return 2.0 * x * scale", r2["code_diff"])
        self.assertEqual(sha(ws / "benchmark/score.py"), bm_sha_before)
        self.assertEqual(pipeline.get_experiment_overview(self.lab, r2["exp_id"])["author"], "ai:openai")

    def test_sandbox_blocks_traversal_yaml_overwrite_and_syntax_error_with_zero_writes(self):
        ws = _build_custom_user_workspace(self.tmp / "sandbox-ws")
        info = workspace_specs(ws)
        bm_sha = sha(ws / "benchmark/score.py")
        for bad_files, expected_reason in (
            ({"../benchmark/score.py": "print('pwned')\n"}, "sandbox_path_violation"),
            ({"/etc/passwd": "nope"}, "sandbox_path_violation"),
            ({"executor.yaml": "schema: hacked\n"}, "sandbox_path_violation"),
            ({"sub/config.yml": "a: 1\n"}, "sandbox_path_violation"),
            ({"solver.py": "def broken(:\n"}, "syntax_error"),
        ):
            with self.assertRaises(AutoModeError) as ctx:
                sandbox_apply_patch(ws, info, files=bad_files, hypothesis="malicious test")
            self.assertEqual(ctx.exception.reason, expected_reason, bad_files)
            self.assertFalse((ws / "cand-v2").exists(), f"zero-write guarantee violated for {bad_files}")
            self.assertEqual(sha(ws / "benchmark/score.py"), bm_sha)

    def test_disconnected_mode_refuses_auto_mode_and_nl_chat_honestly_without_keyword_router(self):
        ws = _build_custom_user_workspace(self.home / "workspaces/disc-poly")
        pipeline.create_problem(
            self.lab, "Disconnected Test", "Check honest AI-disconnected behavior",
            problem_id="disc-poly", workspace_dir=str(ws), benchmark_pin="custom-poly-bench@1",
        )
        # 1. Auto Mode fails closed with ai_backend_required
        with self.assertRaises(AutoModeError) as ctx:
            agent.start_auto(self.lab, problem_id="disc-poly", max_rounds=2, mode="none")
        self.assertEqual(ctx.exception.reason, "ai_backend_required")

        # 2. Both explicit hypothesis action AND free-form chat honestly report ai_backend_required (no NL keyword hack!)
        res_hyp = agent.chat(
            self.lab, "Rewrite the solver algorithm to fit cubic polynomials",
            lang="en", mode="none", action="implement_hypothesis", action_args={"problem_id": "disc-poly"},
        )
        self.assertIn("ai_backend_required", res_hyp["reply"])
        self.assertFalse(res_hyp["connected"])
        self.assertFalse((ws / "cand-v2").exists())

        res_nl = agent.chat(self.lab, "Summarize everything and run a test", lang="en", mode="none")
        self.assertIn("ai_backend_required", res_nl["reply"])
        self.assertFalse(res_nl["connected"])

    def test_benchmarks_05_physx_fails_closed_without_uds_and_runs_over_live_unix_socket(self):
        b05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        pipeline.register_env(self.lab, b05 / "environment/env_isaac.yaml")
        pipeline.register(
            self.lab,
            [b05 / "runtime/runtime.yaml", b05 / "harness-verified/executor.yaml", b05 / "benchmark/benchmark.yaml"],
        )
        # 1. Without AUTOLAB_ISAAC_UDS -> execution MUST fail closed with real_backend_required (no 2D fallback!)
        exp_doc = {
            "schema": "autolab.exp.v1", "name": "physx-fail-closed", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "Verify physx fails closed without AUTOLAB_ISAAC_UDS",
            "runtime": "robodojo-bench-cpu@1", "executor": "astra-harness@2",
            "benchmark": "robodojo-isaac-bench@1", "environment": "robodojo-isaac-physx@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "robodojo_eval", "metric": "robodojo_score"},
            "compute": {"max_seconds_per_run": 30},
        }
        old_uds = os.environ.pop("AUTOLAB_ISAAC_UDS", None)
        self.addCleanup(lambda: os.environ.__setitem__("AUTOLAB_ISAAC_UDS", old_uds) if old_uds is not None else None)
        pl = pipeline.plan_physical(self.lab, exp_doc)
        done_fail = pipeline.run_physical(self.lab, exp_doc, pl["plan_digest"], "owner", detach=False)
        tr_fail = pipeline.trace(self.lab, done_fail["exp_id"])
        exec_run = next(r for r in tr_fail["runs"] if r["stage"] == "exec")
        log_doc = pipeline.run_log(self.lab, exec_run["run_id"])
        self.assertNotEqual(log_doc["exit_code"], 0)
        self.assertIn("real_backend_required", log_doc["log_tail"])

        # 2. With a real local AF_UNIX JSON-line mock Isaac Sim server -> completes genuine RPC stepping!
        rpc_counts = {"reset": 0, "step": 0, "close": 0}
        with tempfile.TemporaryDirectory(prefix="isaac-uds-", dir="/var/tmp") as sdir:
            sock_path = str(Path(sdir) / "isaac.sock")
            srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv_sock.bind(sock_path)
            srv_sock.listen(4)
            stop_srv = threading.Event()

            def _serve_uds():
                srv_sock.settimeout(0.5)
                while not stop_srv.is_set():
                    try:
                        conn, _ = srv_sock.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    with conn:
                        with conn.makefile("r", encoding="utf-8") as r_f, conn.makefile("w", encoding="utf-8") as w_f:
                            for line in r_f:
                                msg = json.loads(line)
                                op = msg.get("op")
                                rpc_counts[op] = rpc_counts.get(op, 0) + 1
                                if op == "reset":
                                    resp = {
                                        "pose_2d": [-0.68, 0.0],
                                        "obs": {"pose_2d": [-0.68, 0.0], "target_2d": [0.74, 0.0], "carrying": True, "lidar_min_dist": 0.4, "obstacle_bearing": 0.0, "dist_to_target": 1.42},
                                    }
                                elif op == "step":
                                    resp = {
                                        "pose_2d": [0.74, 0.0], "carrying": True, "grasp_quality": 0.95,
                                        "collision_steps": 0, "stall_steps": 0, "min_obs_clearance": 0.35,
                                        "final_dist": 0.01, "pickup_dist": 0.01, "reached": True,
                                        "obs": {"pose_2d": [0.74, 0.0], "target_2d": [0.74, 0.0], "carrying": True, "lidar_min_dist": 0.35, "obstacle_bearing": 0.0, "dist_to_target": 0.01},
                                    }
                                else:
                                    resp = {"ok": True}
                                w_f.write(json.dumps(resp) + "\n")
                                w_f.flush()
                                if op == "close":
                                    break

            thr = threading.Thread(target=_serve_uds, daemon=True)
            thr.start()
            try:
                # 2a. Executor stages astra_harness.py + harness_config.json after passing PhysX UDS gate
                import subprocess
                run_out = Path(sdir) / "run_out"
                run_out.mkdir()
                env_rec = pipeline.resolve_env(self.lab, "robodojo-isaac-physx@1")
                from autolab_p import env as env_mod
                cfg_path = Path(sdir) / "cfg.json"
                cfg_path.write_text(json.dumps({
                    "params": {"autolab_p_env": env_mod.encode_env_param(env_rec, self.home)},
                }), encoding="utf-8")
                sub_env = {
                    **os.environ,
                    "PYTHONPATH": str(ROOT),
                    "AUTOLAB_CONFIG": str(cfg_path),
                    "AUTOLAB_OUTPUT": str(run_out),
                    "AUTOLAB_SEED": "1",
                    "AUTOLAB_ISAAC_UDS": sock_path,
                }
                proc_uds = subprocess.run(
                    [sys.executable, "-B", str(b05 / "harness-verified/run.py")],
                    env=sub_env, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(proc_uds.returncode, 0, proc_uds.stderr)
                self.assertTrue((run_out / "astra_harness.py").is_file())
                self.assertTrue((run_out / "harness_config.json").is_file())
                # 2b. Authoritative benchmark/score.py executes live PhysX UDS stepping and writes episodes/safety!
                import shutil as _sh
                eval_job = Path(sdir) / "eval_job"
                eval_out = Path(sdir) / "eval_out"
                _sh.copytree(run_out, eval_job / "inputs")
                _sh.copytree(b05 / "benchmark/data", eval_job / "data")
                eval_out.mkdir()
                eval_cfg = eval_job / "config.json"
                eval_cfg.write_text(json.dumps({"inputs": "inputs", "seed": 1}), encoding="utf-8")
                proc_sc = subprocess.run(
                    [sys.executable, "-B", str(b05 / "benchmark/score.py")],
                    env={**sub_env, "AUTOLAB_CONFIG": str(eval_cfg), "AUTOLAB_OUTPUT": str(eval_out)},
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(proc_sc.returncode, 0, proc_sc.stderr)
                self.assertTrue((eval_out / "episodes.jsonl").is_file())
                self.assertTrue((eval_out / "safety.json").is_file())
                self.assertGreaterEqual(rpc_counts["reset"], 6)
                self.assertGreaterEqual(rpc_counts["step"], 6)
                self.assertGreaterEqual(rpc_counts["close"], 1)
            finally:
                stop_srv.set()
                srv_sock.close()
                thr.join(5)

    def test_studio_ui_locks_input_forms_during_3s_refresh_auto_mode(self):
        ws = _build_custom_user_workspace(self.home / "workspaces/lock-ui-prob")
        pipeline.create_problem(
            self.lab, "Refresh Lock Check", "Ensure typing is not lost during 3s refresh",
            problem_id="lock-ui-prob", workspace_dir=str(ws), benchmark_pin="custom-poly-bench@1",
        )
        atomic_json(auto_dir(self.home) / "latest.json", {
            "session_id": "auto-running-test", "status": "running", "problem_id": "lock-ui-prob",
            "problem_title": "Refresh Lock Check", "current_round": 1, "max_rounds": 3, "rounds": [],
        })
        lab_ro = pipeline.PhysLab(self.home, self.pool, read_only=True, allow_missing=True)
        httpd = ui.server(lab_ro, "127.0.0.1", 0, lang="ko", agent_enabled=True, agent_mode="none")
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        port = httpd.server_address[1]

        for path, need_notice in (
            ("/problem/lock-ui-prob?lang=ko", False),
            ("/problem/lock-ui-prob?tab=agent&lang=ko", True),
            ("/agent?lang=ko", True),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            try:
                conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                ans = conn.getresponse()
                html_txt = ans.read().decode("utf-8")
            finally:
                conn.close()
            self.assertEqual(ans.status, 200)
            self.assertIn('<meta http-equiv="refresh" content="3">', html_txt)
            if need_notice:
                self.assertIn("일시 잠겼습니다", html_txt, path)
            self.assertNotIn("<textarea", html_txt, path)
            self.assertNotIn('type="text"', html_txt, path)

    def test_fail_loud_zero_silent_swallowing_on_corrupt_state_and_bad_args(self):
        # 1. Corrupt problem record fails loud (never silently hidden as absent)
        prob_path = self.home / "problems" / "corrupt-p.json"
        prob_path.parent.mkdir(parents=True, exist_ok=True)
        prob_path.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(Exception) as ctx1:
            pipeline.list_problems(self.lab)
        self.assertEqual(getattr(ctx1.exception, "reason", None), "corrupt_problem_record")
        prob_path.unlink()

        # 2. Corrupt experiment overview fails loud
        ov_path = self.home / "overviews" / "exp-corrupt-1.json"
        ov_path.parent.mkdir(parents=True, exist_ok=True)
        ov_path.write_text("{bad overview", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ctx2:
            pipeline.get_experiment_overview(self.lab, "exp-corrupt-1")
        self.assertEqual(ctx2.exception.reason, "corrupt_overview")
        ov_path.unlink()

        # 3. Corrupt auto session file fails loud
        sess_path = auto_dir(self.home) / "latest.json"
        sess_path.parent.mkdir(parents=True, exist_ok=True)
        sess_path.write_text("{bad session", encoding="utf-8")
        with self.assertRaises(agent.AutoModeError) as ctx3:
            agent.load_auto_session(self.home)
        self.assertEqual(ctx3.exception.reason, "corrupt_auto_session")
        sess_path.unlink()

        # 4. Corrupt chat history fails loud
        chat_p = self.home / "studio_chat.jsonl"
        chat_p.write_text("not-valid-json\n", encoding="utf-8")
        with self.assertRaises(agent.AutoModeError) as ctx4:
            agent.load_history(self.home)
        self.assertEqual(ctx4.exception.reason, "corrupt_chat_history")
        chat_p.unlink()

        # 5. Corrupt workspace YAML fails loud during safety/spec scan
        bad_ws = self.home / "workspaces" / "bad-yaml-ws"
        bad_ws.mkdir(parents=True, exist_ok=True)
        (bad_ws / "broken.yaml").write_text("schema: [unclosed\n", encoding="utf-8")
        with self.assertRaises(agent.AutoModeError) as ctx5:
            agent.assert_sim_only_workspace(ws=bad_ws)
        self.assertEqual(ctx5.exception.reason, "invalid_workspace_spec")

        # 6. Invalid max_rounds fails loud (no silent fallback to 3)
        with self.assertRaises(agent.AutoModeError) as ctx6:
            agent.start_auto(
                self.lab, problem_id="missing", max_rounds="not-a-number",
                mode="command", cmd="echo '{}'",
            )
        self.assertEqual(ctx6.exception.reason, "invalid_max_rounds")


if __name__ == "__main__":
    unittest.main()
