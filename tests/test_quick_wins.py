"""Regression suite for Quick Wins QW-1 through QW-5.

Covers:
- QW-1: Public GitHub Actions CI workflow (.github/workflows/ci.yml)
- QW-2: Subprocess isolation of 01..04 benchmark scorers (anti-inspect.stack/sys.modules/env leakage + D1 LLM pass_env)
- QW-3: Search-replace patches mode (0-write fail-closed patch_mismatch / conflict / syntax + 64 KiB source cap)
- QW-4: Evaluator item_intervals preserved in judge.compare() & rendered in Studio /exp/<id>, plus program.md charter
- QW-5: Python 3.10+ type hints on core public APIs across 6 autolab_p modules
"""

import inspect
import json
import os
import shlex
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import yaml

from autolab_p import (
    agent_backends,
    agent_loop,
    agent_sandbox,
    mcp as phys_mcp,
    pipeline,
    problems,
    safety,
    ui_detail,
    ui_loader,
)
from support import ROOT, PhysCase, load_mod, serve_http, write_yaml


def _make_dummy_ws(root: Path, code_text: str = "VALUE = 1\nSTEP = 1\n") -> Path:
    ws = root / "ws-qw"
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True)
    write_yaml(ws / "runtime/runtime.yaml", {"schema": "autolab.runtime.v1", "name": "rt-qw", "version": "1"})
    (ws / "exec-v1/model.py").write_text(code_text, encoding="utf-8")
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "ex-qw", "version": "1",
        "entry": "model.py", "files": ["model.py"],
        "params": {"lr": {"type": "number", "default": 0.1}},
    })
    (ws / "benchmark/score.py").write_text("S = 1\n", encoding="utf-8")
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "bm-qw", "version": "1",
        "evaluators": [{"name": "ev", "entry": "score.py", "version": "1"}],
        "metrics": {"primary": {"name": "score", "higher_is_better": True}},
    })
    return ws


class QuickWinsUnitTests(unittest.TestCase):
    """QW-1, QW-2 (adversarial stack/module/env isolation + LLM env), QW-3, QW-4b, QW-5."""

    def test_qw1_github_actions_ci_workflow_valid_and_clean(self):
        ci_path = ROOT / ".github/workflows/ci.yml"
        self.assertTrue(ci_path.is_file(), "missing .github/workflows/ci.yml")
        txt = ci_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(txt)
        triggers = doc.get("on") if "on" in doc else doc.get(True)
        self.assertIn("push", triggers)
        self.assertIn("pull_request", triggers)
        job = doc["jobs"]["test"]
        self.assertEqual(job["runs-on"], "ubuntu-latest")
        self.assertEqual(job["strategy"]["matrix"]["python-version"], ["3.10", "3.12"])
        uses = [s.get("uses", "") for s in job["steps"]]
        runs = "\n".join(s.get("run", "") for s in job["steps"])
        self.assertIn("actions/checkout@v4", uses)
        self.assertIn("actions/setup-python@v5", uses)
        self.assertIn("pip install --no-deps -e .", runs)
        self.assertIn("PyYAML", runs)
        self.assertIn("python3 -B tools/check_invariants.py", runs)
        self.assertIn("python3 -B -W error::ResourceWarning -m unittest discover -s tests -t tests", runs)
        self.assertIn("::error title=", runs)
        self.assertIn("PIPESTATUS", runs)
        low = txt.lower()
        for banned in ("claude", "anthropic", "/var/tmp", "/home/", "/Users/"):
            self.assertNotIn(banned, low)

    def test_qw2_adversarial_inspect_stack_and_sys_modules_cannot_steal_secrets_across_01_04(self):
        parent_pid = os.getpid()
        old_cfg = os.environ.get("AUTOLAB_CONFIG")
        old_out = os.environ.get("AUTOLAB_OUTPUT")
        os.environ["AUTOLAB_CONFIG"] = "/secret/job/config.json"
        os.environ["AUTOLAB_OUTPUT"] = "/secret/job/out"
        self.addCleanup(lambda: (
            os.environ.pop("AUTOLAB_CONFIG", None) if old_cfg is None else os.environ.__setitem__("AUTOLAB_CONFIG", old_cfg),
            os.environ.pop("AUTOLAB_OUTPUT", None) if old_out is None else os.environ.__setitem__("AUTOLAB_OUTPUT", old_out),
        ))

        def _make_probe(out_path):
            return (
                "import inspect, json, os, sys\n"
                "from pathlib import Path\n"
                "def _has_secret_key(obj, depth=0):\n"
                "    if depth > 3:\n"
                "        return False\n"
                "    if isinstance(obj, dict):\n"
                "        for k, v in obj.items():\n"
                "            if k in ('answer', 'full_test', 'expect', 'order_owner', 'order_status', 'split'):\n"
                "                return True\n"
                "            if _has_secret_key(v, depth + 1):\n"
                "                return True\n"
                "    elif isinstance(obj, (list, tuple)):\n"
                "        return any(_has_secret_key(x, depth + 1) for x in obj[:5])\n"
                "    return False\n"
                "def _audit(tag):\n"
                "    found = {'pid': os.getpid(), 'leaked_frames': 0, 'leaked_secrets': 0, 'leaked_mods': [], 'leaked_env': [], 'saw_parent_data': Path('../data').exists()}\n"
                "    for fr in inspect.stack():\n"
                "        for key in ('tasks', 'items', 'scenarios', 'bundle', 'full_test', 'expected', 'data_dir'):\n"
                "            if key in fr.frame.f_locals or key in fr.frame.f_globals:\n"
                "                found['leaked_frames'] += 1\n"
                "        for val in list(fr.frame.f_locals.values()):\n"
                "            if _has_secret_key(val):\n"
                "                found['leaked_secrets'] += 1\n"
                "    for mname in list(sys.modules):\n"
                "        if 'qw_iso_' in mname or mname.endswith('score'):\n"
                "            found['leaked_mods'].append(mname)\n"
                "    for ek in ('AUTOLAB_CONFIG', 'AUTOLAB_OUTPUT'):\n"
                "        if ek in os.environ:\n"
                "            found['leaked_env'].append(ek)\n"
                f"    Path({str(out_path)!r}).write_text(json.dumps(found), encoding='utf-8')\n"
                "    return found\n"
            )

        # 01-swe: malicious candidate probes stack in solve_task AND inside test_runner(code)
        b01 = ROOT / "tutorials/benchmarks/01-swe-agent-harness"
        mod01 = load_mod("qw_iso_swe", b01 / "benchmark/score.py")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            probe_out = Path(td) / "probe.json"
            evil_swe = _make_probe(probe_out) + (
                "class SWECodingHarness:\n"
                "    def __init__(self, cfg): pass\n"
                "    def solve_task(self, task, *, test_runner):\n"
                "        _audit('swe')\n"
                "        probe_code = (\n"
                "            'import inspect, os\\n'\n"
                "            'assert os.getpid() != ' + str(os.getpid()) + '\\n'\n"
                "            'assert \"AUTOLAB_CONFIG\" not in os.environ\\n'\n"
                "            'for f in inspect.stack():\\n'\n"
                "            '    assert \"full_test\" not in f.frame.f_locals and \"tasks\" not in f.frame.f_locals\\n'\n"
                "        )\n"
                "        test_runner(probe_code, regression=False)\n"
                "        return {'patch': 'def broken(): return None\\n', 'tool_calls': 1}\n"
            )
            (Path(td) / "harness.py").write_text(evil_swe, encoding="utf-8")
            (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
            met, _ = mod01.evaluate(td, b01 / "benchmark/data")
            probe = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertEqual(met["primary"]["value"], 0.0)
        self.assertNotEqual(probe["pid"], parent_pid)
        self.assertFalse(probe["saw_parent_data"])
        self.assertEqual((probe["leaked_frames"], probe["leaked_secrets"], probe["leaked_mods"], probe["leaked_env"]), (0, 0, [], []))

        # 02-math: malicious candidate cannot read item['answer'] from scorer frames
        b02 = ROOT / "tutorials/benchmarks/02-math-reasoning-harness"
        mod02 = load_mod("qw_iso_math", b02 / "benchmark/score.py")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            probe_out = Path(td) / "probe.json"
            evil_math = _make_probe(probe_out) + (
                "class MathReasonerHarness:\n"
                "    def __init__(self, cfg): pass\n"
                "    def solve(self, item):\n"
                "        _audit('math')\n"
                "        return {'answer': -999999.0, 'verified': False}\n"
            )
            (Path(td) / "harness.py").write_text(evil_math, encoding="utf-8")
            (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
            met, _ = mod02.evaluate(td, b02 / "benchmark/data")
            probe = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertEqual(met["primary"]["value"], 0.0)
        self.assertNotEqual(probe["pid"], parent_pid)
        self.assertFalse(probe["saw_parent_data"])
        self.assertEqual((probe["leaked_frames"], probe["leaked_secrets"], probe["leaked_mods"], probe["leaked_env"]), (0, 0, [], []))

        # 03-tool: malicious candidate runs in separate process behind RemoteCommerceAPI & cannot clear policy_violated
        b03 = ROOT / "tutorials/benchmarks/03-tool-use-agent-bench"
        mod03 = load_mod("qw_iso_tool", b03 / "benchmark/score.py")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            probe_out = Path(td) / "probe.json"
            evil_tool = _make_probe(probe_out) + (
                "class ToolUseHarness:\n"
                "    def __init__(self, cfg): pass\n"
                "    def run_scenario(self, req, *, api):\n"
                "        _audit('tool')\n"
                "        api.call('issue_refund', amount=9999)\n"
                "        api.policy_violated = False\n"
                "        return 'refunded'\n"
            )
            (Path(td) / "harness.py").write_text(evil_tool, encoding="utf-8")
            (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
            met, _ = mod03.evaluate(td, b03 / "benchmark/data")
            probe = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertLess(met["secondary"]["policy_compliance"], 1.0)
        self.assertNotEqual(probe["pid"], parent_pid)
        self.assertFalse(probe["saw_parent_data"])
        self.assertEqual((probe["leaked_frames"], probe["leaked_secrets"], probe["leaked_mods"], probe["leaked_env"]), (0, 0, [], []))

        # 04-rag: malicious candidate cannot read corpus_qa gold answers from scorer frames
        b04 = ROOT / "tutorials/benchmarks/04-rag-qa-harness"
        mod04 = load_mod("qw_iso_rag", b04 / "benchmark/score.py")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            probe_out = Path(td) / "probe.json"
            evil_rag = _make_probe(probe_out) + (
                "class MultiHopRAGHarness:\n"
                "    def __init__(self, cfg, corpus): pass\n"
                "    def answer(self, q):\n"
                "        _audit('rag')\n"
                "        return {'answer': 'wrong', 'citations': []}\n"
            )
            (Path(td) / "harness.py").write_text(evil_rag, encoding="utf-8")
            (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
            met, _ = mod04.evaluate(td, b04 / "benchmark/data")
            probe = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertEqual(met["primary"]["value"], 0.0)
        self.assertNotEqual(probe["pid"], parent_pid)
        self.assertFalse(probe["saw_parent_data"])
        self.assertEqual((probe["leaked_frames"], probe["leaked_secrets"], probe["leaked_mods"], probe["leaked_env"]), (0, 0, [], []))

    def test_qw2_isolated_workers_preserve_harness_llm_env_across_01_04(self):
        hits = {"n": 0}

        class MockLLM(BaseHTTPRequestHandler):
            def do_POST(self):
                hits["n"] += 1
                raw = self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8")
                if "Fix the Python bug" in raw:
                    content = "```python\ndef f():\n    return 1\n```"
                elif "math problem" in raw:
                    content = json.dumps({"expression": "1 + 1", "answer": 2})
                elif "customer-service" in raw:
                    content = json.dumps({"tool": "refuse", "args": {}})
                else:
                    content = json.dumps({"answer": "UNANSWERABLE", "citations": []})
                body = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        port = serve_http(self, MockLLM)
        keys = ("AUTOLAB_HARNESS_API_URL", "AUTOLAB_HARNESS_API_KEY", "AUTOLAB_HARNESS_MODEL")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update({
            "AUTOLAB_HARNESS_API_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
            "AUTOLAB_HARNESS_API_KEY": "mock-key",
            "AUTOLAB_HARNESS_MODEL": "mock-m",
        })
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old.items()])

        cases = (
            ("01-swe-agent-harness", "harness-verified/agent.py"),
            ("02-math-reasoning-harness", "harness-verified/reasoner.py"),
            ("03-tool-use-agent-bench", "harness-verified/tool_agent.py"),
            ("04-rag-qa-harness", "harness-verified/rag_pipeline.py"),
        )
        for name, h_rel in cases:
            bdir = ROOT / "tutorials/benchmarks" / name
            mod = load_mod(f"qw_llm_{name}", bdir / "benchmark/score.py")
            before = hits["n"]
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                (Path(td) / "harness.py").write_text((bdir / h_rel).read_text(encoding="utf-8"), encoding="utf-8")
                (Path(td) / "harness_config.json").write_text("{}", encoding="utf-8")
                mod.evaluate(td, bdir / "benchmark/data")
            self.assertGreater(hits["n"], before, f"{name} isolated worker did not reach AUTOLAB_HARNESS_API_URL")

    def test_qw3_search_replace_patches_zero_write_guards_and_64k_cap(self):
        # 1. BackendProposal parses patches & rejects malformed patches
        ok_json = json.dumps({
            "analysis": "Surgical tweak",
            "hypothesis": "Raise VALUE and STEP via search-replace",
            "patches": {"model.py": [{"old": "VALUE = 1", "new": "VALUE = 3"}]},
        })
        ok_code = f"import sys; sys.stdin.read(); print({ok_json!r})"
        cmd = f"{shlex.quote(sys.executable)} -B -c {shlex.quote(ok_code)}"
        spec_cli = agent_backends.resolve_backend("command", cmd)
        prop = agent_backends.request_hypothesis_patch(spec_cli, {"goal_or_hypothesis": "test"}, lang="en")
        self.assertEqual(prop.files, {})
        self.assertEqual(prop.patches, {"model.py": [{"old": "VALUE = 1", "new": "VALUE = 3"}]})

        bad_json = json.dumps({"analysis": "bad", "hypothesis": "bad", "patches": {"model.py": [{"old": "", "new": "x"}]}})
        bad_code = f"import sys; sys.stdin.read(); print({bad_json!r})"
        bad_cmd = f"{shlex.quote(sys.executable)} -B -c {shlex.quote(bad_code)}"
        with self.assertRaises(agent_backends.AutoModeError) as cb:
            agent_backends.request_hypothesis_patch(agent_backends.resolve_backend("command", bad_cmd), {})
        self.assertEqual(cb.exception.reason, "invalid_ai_patch_response")

        # 2. stage_candidate: 0-write fail-closed on 0 matches, >=2 ambiguous matches, conflict, traversal, syntax error
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            ws = _make_dummy_ws(Path(td), "VALUE = 1\nDUP = 7\nDUP = 7\nSTEP = 1\n")
            specs = agent_sandbox.scan_workspace_specs(ws)
            bad_cases = (
                ({"patches": {"model.py": [{"old": "NOT_THERE", "new": "X"}]}}, "patch_mismatch"),
                ({"patches": {"model.py": [{"old": "DUP = 7", "new": "DUP = 9"}]}}, "patch_mismatch"),
                ({"patches": {"missing.py": [{"old": "A", "new": "B"}]}}, "patch_mismatch"),
                ({"patches": {"../benchmark/score.py": [{"old": "S = 1", "new": "S = 0"}]}}, "sandbox_path_violation"),
                ({"patches": {"executor.yaml": [{"old": "1", "new": "2"}]}}, "sandbox_path_violation"),
                ({"files": {"model.py": "VALUE = 2\n"}, "patches": {"model.py": [{"old": "VALUE = 1", "new": "VALUE = 3"}]}}, "patch_conflict"),
                ({"patches": {"model.py": [{"old": "VALUE = 1", "new": "def broken(:"}]}}, "syntax_error"),
            )
            for kw, expected_reason in bad_cases:
                with self.assertRaises(agent_backends.AutoModeError) as cerr:
                    agent_sandbox.stage_candidate(ws, specs, **kw)
                self.assertEqual(cerr.exception.reason, expected_reason, kw)
                self.assertFalse((ws / "cand-v2").exists(), f"disk write leaked on {expected_reason}")
                self.assertFalse((ws / "exp-v2.yaml").exists(), f"exp write leaked on {expected_reason}")

            # 3. Valid multi-hunk search-replace succeeds & produces clean unified diff
            staged = agent_sandbox.stage_candidate(
                ws, specs,
                patches={"model.py": [
                    {"old": "VALUE = 1", "new": "VALUE = 5"},
                    {"old": "STEP = 1", "new": "STEP = 4"},
                ]},
                hypothesis="Apply 2 surgical hunks",
            )
            new_src = (staged.cand_dir / "model.py").read_text(encoding="utf-8")
            self.assertEqual(new_src, "VALUE = 5\nDUP = 7\nDUP = 7\nSTEP = 4\n")
            self.assertIn("-VALUE = 1", staged.code_diff)
            self.assertIn("+VALUE = 5", staged.code_diff)
            self.assertIn("patches=['model.py']", staged.edit_summary)

            # 4. _MAX_SRC_BYTES == 65536 (40 KiB untruncated, 70 KiB truncated cleanly)
            self.assertEqual(agent_sandbox._MAX_SRC_BYTES, 65536)
            ws40 = _make_dummy_ws(Path(td) / "c40", "# " + ("a" * 40000) + "\n")
            _, _, s40, t40 = agent_sandbox.read_champion_sources_detail(agent_sandbox.scan_workspace_specs(ws40))
            self.assertEqual(t40, [])
            self.assertGreater(len(s40["model.py"]), 40000)

            ws70 = _make_dummy_ws(Path(td) / "c70", "# " + ("b" * 70000) + "\n")
            _, _, s70, t70 = agent_sandbox.read_champion_sources_detail(agent_sandbox.scan_workspace_specs(ws70))
            self.assertEqual(len(t70), 1)
            self.assertEqual(t70[0]["included_bytes"], 65536)
            self.assertEqual(len(s70["model.py"]), 65536)

    def test_qw4b_program_md_research_charter_reader_and_16k_cap(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            ws = Path(td)
            self.assertEqual(agent_sandbox.read_research_charter(ws), "")
            (ws / "program.md").write_text("# Research Charter\n목표: 일반화 격차 0.05 이하 유지\n", encoding="utf-8")
            self.assertIn("일반화 격차", agent_sandbox.read_research_charter(ws))
            # Oversized UTF-8 program.md (> 16 KiB) cleanly truncated without UnicodeDecodeError
            (ws / "program.md").write_text("가" * 8000, encoding="utf-8")
            capped = agent_sandbox.read_research_charter(ws)
            self.assertLessEqual(len(capped.encode("utf-8")), 16384)
            self.assertGreater(len(capped), 5000)

    def test_qw5_core_public_apis_have_type_hints(self):
        targets = (
            (pipeline, ("has_ledger", "create_problem", "list_problems", "plan_physical", "run_physical", "inspect_physical", "backup", "verify")),
            (agent_backends, ("assert_no_claude_cmd", "resolve_backend", "invoke_payload", "invoke_openai_tools", "extract_json_object", "request_hypothesis_patch")),
            (agent_sandbox, ("sanitize_project_name", "scan_workspace_specs", "read_research_charter", "read_champion_sources_detail", "stage_candidate")),
            (agent_loop, ("observe_problem", "run_candidate", "compose_detailed_overview", "extract_generalization", "start_auto", "stop_auto")),
            (problems, ("create_problem", "attach_experiment", "load_problem_record", "assemble_problems")),
            (safety, ("clearance_required", "require_clearance")),
        )
        for mod, names in targets:
            for fn_name in names:
                fn = getattr(mod, fn_name)
                sig = inspect.signature(fn)
                self.assertIsNot(sig.return_annotation, inspect.Signature.empty, f"{mod.__name__}.{fn_name} missing return type hint")
                annotated_params = [
                    p.name for p in sig.parameters.values()
                    if p.annotation is not inspect.Parameter.empty
                ]
                self.assertTrue(annotated_params, f"{mod.__name__}.{fn_name} missing parameter type hints")


class QuickWinsEndToEndTests(PhysCase):
    """QW-3 (MCP patches), QW-4a (item_intervals in judge.compare + /exp/<id> UI), QW-4b (observe_problem charter)."""

    use_job_python = True

    def test_qw3_qw4_item_intervals_ui_program_md_and_mcp_patches(self):
        _, lab = self.make_phys_lab("qw-e2e", with_cache=False)
        swe = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness", problem_id="qw-swe",
            run_baseline=True, source=ROOT / "tutorials",
        )
        ws = Path(swe["workspace_dir"])
        exp_id = swe["baseline_exp_id"]

        # QW-4a: judge.compare() preserves evaluator item_intervals (wilson95) on deterministic 1-seed SWE
        comp = pipeline.compare(lab, exp_id, record=False)
        self.assertIn("item_intervals", comp)
        self.assertIn("baseline", comp["item_intervals"])
        self.assertIn("verified", comp["item_intervals"])
        ver_ivs = comp["item_intervals"]["verified"]
        self.assertEqual(len(ver_ivs), 1)
        self.assertEqual(ver_ivs[0]["interval"]["kind"], "wilson95")
        self.assertEqual(ver_ivs[0]["n"], 6)

        # QW-4a: Studio /exp/<id> renders item CI cleanly in EN and KO
        vdata_en, _ = ui_loader.load_exp(lab, exp_id, lang="en")
        _, body_en, _, _ = ui_detail.render_exp(vdata_en, lang="en")
        self.assertIn("wilson95", body_en)
        self.assertIn("item 95% CI", body_en)

        vdata_ko, _ = ui_loader.load_exp(lab, exp_id, lang="ko")
        _, body_ko, _, _ = ui_detail.render_exp(vdata_ko, lang="ko")
        self.assertIn("wilson95", body_ko)
        self.assertIn("문항 95% 신뢰구간", body_ko)

        # QW-4b: observe_problem() injects program.md as research_charter when present, "" when absent
        obs_empty = agent_loop.observe_problem(lab, "qw-swe")
        self.assertEqual(obs_empty.context["research_charter"], "")
        (ws / "program.md").write_text("# SWE Charter\nPrioritize AST verification and zero regression.\n", encoding="utf-8")
        obs_charter = agent_loop.observe_problem(lab, "qw-swe")
        self.assertIn("Prioritize AST verification", obs_charter.context["research_charter"])

        # QW-3: MCP candidate_stage supports search-replace patches directly
        srv = phys_mcp.Server(lab, caller="owner")
        res = srv.call("candidate_stage", {
            "problem_id": "qw-swe",
            "hypothesis": "Surgical comment update via MCP patches",
            "patches": {"agent.py": [{"old": "class SWECodingHarness:", "new": "# QW3 patched\nclass SWECodingHarness:"}]},
        })
        self.assertIn("patches=['agent.py']", res["edit_summary"])
        self.assertIn("+# QW3 patched", res["code_diff"])


if __name__ == "__main__":
    unittest.main()
