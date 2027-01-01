"""Standalone per-module unit tests for the 4-stage linear autonomous pipeline (agent_backends -> agent_sandbox -> agent_loop -> agent)."""

import json
import os
import shlex
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from autolab_p import agent_backends, agent_sandbox
from autolab_p.agent_backends import (
    AutoModeError,
    BackendProposal,
    BackendSpec,
    PromptPayload,
    extract_json_object,
    invoke_payload,
    request_hypothesis_patch,
    resolve_backend,
)
from autolab_p.agent_sandbox import (
    StagedCandidate,
    WorkspaceSpecs,
    assert_sim_only_workspace,
    read_champion_sources,
    scan_workspace_specs,
    stage_candidate,
)
from support import ROOT, serve_http, sha, write_yaml


class Stage1AgentBackendsTests(unittest.TestCase):
    """Module 1: agent_backends.py — (BackendSpec, PromptPayload) -> BackendProposal (stdlib only)."""

    def test_backend_spec_resolution_claude_refusal_and_json_extraction(self):
        self.assertEqual(agent_backends.MODULE_VERSION, "1.4")
        spec_none = resolve_backend("none")
        self.assertIsInstance(spec_none, BackendSpec)
        self.assertEqual((spec_none.kind, spec_none.connected), ("none", False))
        with self.assertRaises(AutoModeError) as ctx_ai:
            invoke_payload(spec_none, PromptPayload("sys", "user"))
        self.assertEqual(ctx_ai.exception.reason, "ai_backend_required")

        for bad_mode, bad_cmd in (("claude", None), ("command", "claude -p"), ("auto", "npx @anthropic-ai/claude-code")):
            with self.assertRaises(AutoModeError) as ctx_c:
                resolve_backend(bad_mode, bad_cmd)
            self.assertEqual(ctx_c.exception.reason, "claude_code_prohibited")

        # JSON extraction handles raw JSON, fenced JSON, and prose-wrapped JSON
        self.assertEqual(extract_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(extract_json_object('Here:\n```json\n{"hypothesis":"h","files":{}}\n```'), {"hypothesis": "h", "files": {}})
        self.assertEqual(extract_json_object('Thinking... {"analysis":"x","param_updates":{"k":2}} done.'), {"analysis": "x", "param_updates": {"k": 2}})

    def test_openai_and_command_backends_return_frozen_backend_proposal(self):
        # 1. Mock OpenAI HTTP backend
        class MockLLM(BaseHTTPRequestHandler):
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
                reply = {"analysis": "ok", "hypothesis": "h1", "files": {"m.py": "X = 1\n"}, "param_updates": {"lr": 0.2}}
                body = json.dumps({"choices": [{"message": {"content": json.dumps(reply)}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                pass

        port = serve_http(self, MockLLM)
        spec = BackendSpec(kind="openai", connected=True, label="OpenAI (mock)", url=f"http://127.0.0.1:{port}/v1", key="k", model="m")
        prop = request_hypothesis_patch(spec, {"goal_or_hypothesis": "test"}, lang="en")
        self.assertIsInstance(prop, BackendProposal)
        self.assertEqual((prop.hypothesis, prop.files, prop.param_updates), ("h1", {"m.py": "X = 1\n"}, {"lr": 0.2}))

        # 2. Mock command backend (CLI subprocess)
        cmd = (
            f"{shlex.quote(sys.executable)} -B -c "
            "\"import json; print(json.dumps({'analysis':'cli','hypothesis':'h2','files':{},'param_updates':{'lr':0.5}}))\""
        )
        spec_cli = resolve_backend("command", cmd)
        self.assertTrue(spec_cli.connected)
        prop_cli = request_hypothesis_patch(spec_cli, {"goal_or_hypothesis": "cli"}, lang="ko")
        self.assertEqual((prop_cli.hypothesis, prop_cli.param_updates), ("h2", {"lr": 0.5}))


class Stage2AgentSandboxTests(unittest.TestCase):
    """Module 2: agent_sandbox.py — (WorkspacePath, BackendProposal) -> StagedCandidate (0 pipeline/ledger I/O)."""

    def _make_ws(self, root):
        ws = Path(root) / "ws"
        for sub in ("runtime", "exec-v1", "benchmark"):
            (ws / sub).mkdir(parents=True)
        write_yaml(ws / "runtime/runtime.yaml", {"schema": "autolab.runtime.v1", "name": "rt", "version": "1"})
        (ws / "exec-v1/model.py").write_text("VALUE = 1\n", encoding="utf-8")
        write_yaml(ws / "exec-v1/executor.yaml", {
            "schema": "autolab.executor.v1", "name": "algo", "version": "1",
            "entry": "model.py", "files": ["model.py"],
            "params": {"lr": {"type": "number", "default": 0.1}, "flag": {"type": "boolean", "default": False}},
        })
        (ws / "benchmark/score.py").write_text("SCORE = 1\n", encoding="utf-8")
        write_yaml(ws / "benchmark/benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": "bm", "version": "1",
            "evaluators": [{"name": "eval", "entry": "score.py", "version": "1"}],
            "metrics": {"primary": {"name": "acc", "higher_is_better": True}},
        })
        return ws

    def test_scan_stage_diff_and_zero_write_guards(self):
        self.assertEqual(agent_sandbox.MODULE_VERSION, "1.5")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            ws = self._make_ws(td)
            specs = scan_workspace_specs(ws)
            self.assertIsInstance(specs, WorkspaceSpecs)
            self.assertEqual((specs.runtime, specs.benchmark, specs.metric, specs.is_physical), ("rt@1", "bm@1", "acc", False))
            pin, declared, srcs = read_champion_sources(specs)
            self.assertEqual((pin, sorted(declared), srcs["model.py"]), ("algo@1", ["flag", "lr"], "VALUE = 1\n"))

            # Malicious / broken proposals MUST leave 0 files written on disk
            bm_sha = sha(ws / "benchmark/score.py")
            for bad_prop, reason in (
                (BackendProposal("a", "h", {"../benchmark/score.py": "X=0\n"}, {}), "sandbox_path_violation"),
                (BackendProposal("a", "h", {"executor.yaml": "hack: 1\n"}, {}), "sandbox_path_violation"),
                (BackendProposal("a", "h", {"model.py": "def bad(:\n"}, {}), "syntax_error"),
                (BackendProposal("a", "h", {}, {}), "empty_patch"),
            ):
                with self.assertRaises(AutoModeError) as ctx:
                    stage_candidate(ws, specs, proposal=bad_prop)
                self.assertEqual(ctx.exception.reason, reason)
                self.assertFalse((ws / "cand-v2").exists())
                self.assertEqual(sha(ws / "benchmark/score.py"), bm_sha)

            # Valid proposal stages cand-v2/, produces unified_diff and exp-v2.yaml
            good = BackendProposal("a", "Raise VALUE to 2", {"model.py": "VALUE = 2\n"}, {"lr": 0.25})
            staged = stage_candidate(ws, specs, proposal=good)
            self.assertIsInstance(staged, StagedCandidate)
            self.assertEqual((staged.prev_pin, staged.new_pin, staged.version), ("algo@1", "algo@2", 2))
            self.assertTrue(staged.cand_yaml.is_file() and staged.exp_yaml.is_file())
            self.assertIn("+VALUE = 2", staged.code_diff)
            self.assertIn("lr=0.1->0.25", staged.edit_summary)

            # Hardware workspace guard refuses real_robot fail-closed
            with self.assertRaises(AutoModeError) as ctx_hw:
                assert_sim_only_workspace(template_id="starters/04-mujoco-control", home=ROOT)
            self.assertEqual(ctx_hw.exception.reason, "auto_mode_hardware_forbidden")


class Stage3And4AtomicOpsMcpCliTests(unittest.TestCase):
    """Modules 3 & 4: agent_loop + agent + identical atomic ops via MCP (39 tools) & CLI."""

    def test_atomic_ops_direct_mcp_and_cli_share_single_implementation(self):
        import subprocess
        from autolab.digest import digest_of
        from autolab.store import file_sha256
        from autolab_p import agent, agent_loop, mcp as phys_mcp, pipeline
        from support import job_python, local_node, mcp_call, pool_doc

        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            ws = home / "workspaces/atomic-poly"
            for sub in ("runtime", "exec-v1", "benchmark"):
                (ws / sub).mkdir(parents=True)
            py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
            (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
            write_yaml(ws / "runtime/runtime.yaml", {
                "schema": "autolab.runtime.v1", "name": "at-cpu", "version": "1", "evidence_tier": "smoke",
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
                "provides": ["python3"],
            })
            exec_src = (
                "import json, os\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
                "k = float((cfg.get('params') or {}).get('k', 1.0))\n"
                "(out / 'out.json').write_text(json.dumps({'val': k}))\n"
            )
            (ws / "exec-v1/run.py").write_text(exec_src, encoding="utf-8")
            write_yaml(ws / "exec-v1/executor.yaml", {
                "schema": "autolab.executor.v1", "name": "at-exec", "version": "1", "evidence_tier": "smoke",
                "entry": "run.py", "files": ["run.py"],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "params": {"k": {"type": "number", "default": 1.0}},
                "outputs": [{"name": "out.json", "kind": "file", "required": True}],
            })
            (ws / "benchmark/t.json").write_text("1\n", encoding="utf-8")
            eval_src = (
                "import json, os\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
                "v = json.loads((inp / 'out.json').read_text())['val']\n"
                "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({"
                "'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': min(1.0, v / 4.0)},"
                "'secondary': {}, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': 'success'}))\n"
            )
            (ws / "benchmark/eval.py").write_text(eval_src, encoding="utf-8")
            write_yaml(ws / "benchmark/benchmark.yaml", {
                "schema": "autolab.benchmark.v1", "name": "at-bm", "version": "1", "evidence_tier": "smoke",
                "data": {"files": ["t.json"], "digest": "sha256:" + digest_of({"t.json": file_sha256(ws / "benchmark/t.json")})},
                "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "metrics": {"primary": {"name": "score", "higher_is_better": True}},
            })
            pipeline.create_problem(lab, "Atomic Op Study", "Reach score=1.0", problem_id="atomic-poly", workspace_dir=str(ws))

            # 1. MCP 41 tools: problem_observe -> candidate_stage -> candidate_run
            srv = phys_mcp.Server(lab, "owner")
            tools = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            self.assertEqual(len(tools), 41)
            self.assertTrue(
                {"problem_observe", "candidate_stage", "candidate_run", "decision_list", "decision_draft",
                 "research_resume", "results_import", "project_check"}.issubset({t["name"] for t in tools})
            )
            err1, obs = mcp_call(srv, "problem_observe", {"problem_id": "atomic-poly"})
            self.assertFalse(err1, obs)
            self.assertEqual(obs["champion_pin"], "at-exec@1")
            err2, stg = mcp_call(srv, "candidate_stage", {
                "problem_id": "atomic-poly", "param_updates": {"k": 2.0}, "hypothesis": "Double k via MCP",
            })
            self.assertFalse(err2, stg)
            self.assertEqual(stg["new_pin"], "at-exec@2")
            err3, out = mcp_call(srv, "candidate_run", {
                "problem_id": "atomic-poly", "cand_yaml": stg["cand_yaml"], "exp_yaml": stg["exp_yaml"],
                "prev_pin": stg["prev_pin"], "new_pin": stg["new_pin"],
                "edit_summary": stg["edit_summary"], "code_diff": stg["code_diff"],
            })
            self.assertFalse(err3, out)
            self.assertEqual((out["verdict"], out["score"]), ("supported", 0.5))

            # 2. CLI atomic commands: observe -> stage -> run-candidate
            env = {**os.environ, "PYTHONPATH": str(ROOT)}
            cli = [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool)]
            c_obs = json.loads(subprocess.check_output([*cli, "observe", "atomic-poly"], env=env, text=True))
            self.assertEqual(c_obs["champion_pin"], "at-exec@2")
            c_stg = json.loads(subprocess.check_output([
                *cli, "stage", "atomic-poly", "--hypothesis", "Set k=4 via CLI", "--params-json", '{"k": 4.0}',
            ], env=env, text=True))
            self.assertEqual(c_stg["new_pin"], "at-exec@3")
            c_run = json.loads(subprocess.check_output([
                *cli, "run-candidate", "atomic-poly",
                "--cand-yaml", c_stg["cand_yaml"], "--exp-yaml", c_stg["exp_yaml"],
                "--prev-pin", c_stg["prev_pin"], "--new-pin", c_stg["new_pin"],
                "--edit-summary", c_stg["edit_summary"], "--code-diff", c_stg["code_diff"],
            ], env=env, text=True))
            self.assertEqual((c_run["verdict"], c_run["score"]), ("supported", 1.0))

            # 3. Thin agent.py bridge shares exact same atomic functions
            self.assertIs(agent.observe_problem, agent_loop.observe_problem)
            self.assertIs(agent.stage_candidate, agent_sandbox.stage_candidate)
            self.assertIs(agent.run_candidate, agent_loop.run_candidate)

            # 4. Native OpenAI tool-calling directly invokes problem_observe -> candidate_stage -> candidate_run!
            step_n = {"i": 0}

            class ToolCallingOpenAI(BaseHTTPRequestHandler):
                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8"))
                    i = step_n["i"]
                    step_n["i"] += 1
                    if i == 0:
                        msg = {
                            "role": "assistant", "content": None,
                            "tool_calls": [{
                                "id": "tc1", "type": "function",
                                "function": {"name": "problem_observe", "arguments": json.dumps({"problem_id": "atomic-poly"})},
                            }],
                        }
                    elif i == 1:
                        msg = {
                            "role": "assistant", "content": None,
                            "tool_calls": [{
                                "id": "tc2", "type": "function",
                                "function": {
                                    "name": "candidate_stage",
                                    "arguments": json.dumps({"problem_id": "atomic-poly", "param_updates": {"k": 5.0}, "hypothesis": "Tool-called k=5"}),
                                },
                            }],
                        }
                    elif i == 2:
                        staged_res = json.loads(body["messages"][-1]["content"])
                        msg = {
                            "role": "assistant", "content": None,
                            "tool_calls": [{
                                "id": "tc3", "type": "function",
                                "function": {
                                    "name": "candidate_run",
                                    "arguments": json.dumps({"problem_id": "atomic-poly", **staged_res}),
                                },
                            }],
                        }
                    else:
                        run_res = json.loads(body["messages"][-1]["content"])
                        msg = {"role": "assistant", "content": f"TOOL_LOOP_OK score={run_res['score']} pin={run_res['new_pin']}"}
                    raw = json.dumps({"choices": [{"message": msg}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def log_message(self, fmt, *args):
                    pass

            port_tc = serve_http(self, ToolCallingOpenAI)
            old_env = {k: os.environ.get(k) for k in ("AUTOLAB_AGENT_API_URL", "AUTOLAB_AGENT_API_KEY", "AUTOLAB_AGENT_MODEL")}
            os.environ.update({
                "AUTOLAB_AGENT_API_URL": f"http://127.0.0.1:{port_tc}/v1",
                "AUTOLAB_AGENT_API_KEY": "k", "AUTOLAB_AGENT_MODEL": "m-tools",
            })
            try:
                rep = agent.chat(lab, "Please run a tool-called experiment on atomic-poly", lang="en", mode="openai")
            finally:
                for k, v in old_env.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            self.assertIn("TOOL_LOOP_OK score=1.0 pin=at-exec@4", rep["reply"])
            self.assertEqual([c["tool"] for c in rep["tool_calls"]], ["problem_observe", "candidate_stage", "candidate_run"])


if __name__ == "__main__":
    unittest.main()
