"""AutoLab Chimera Phase 2 Wave C2 tests: LLM-First 5 upgrades & Studio UI v4.1 /chimera views."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

from autolab import pipeline as core_pipeline
from autolab_chimera import brief, cli as chimera_cli, collect, compete, components, demo, mcp as chimera_mcp
from autolab_chimera import ops, recombine
from autolab_p import pipeline as phys_pipeline, problems as phys_problems, ui as studio_ui
import support


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = chimera_cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _http_req(port: int, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, body
    finally:
        conn.close()


class ChimeraPhase2C2Tests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-chimera-c2-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"

    def _start_studio(self) -> int:
        lab = phys_pipeline.PhysLab(self.home, read_only=True, allow_missing=True)
        httpd = studio_ui.server(lab, host="127.0.0.1", port=0, verbose=False)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return int(httpd.server_address[1])

    def _setup_pool_and_specs(self) -> tuple[Path, str, str]:
        pool_p = demo._ensure_cpu_pool(self.home, None)
        lab = core_pipeline.Lab(self.home, pool=pool_p)
        stage = self.tmp / "specs"
        stage.mkdir(exist_ok=True)
        rt_pin, bm_pin = demo._ensure_demo_specs(lab, stage)
        return Path(pool_p), rt_pin, bm_pin

    def test_chimera_brief_mcp_12th_tool_untried_and_zero_sqlite(self) -> None:
        srv = chimera_mcp.Server(self.home, "owner")
        tlist = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert tlist is not None
        names = [t["name"] for t in tlist["result"]["tools"]]
        self.assertEqual(len(names), 12)
        self.assertIn("chimera_brief", names)

        # Empty home RO call -> zero sqlite
        is_err, empty_b = support.mcp_call(srv, "chimera_brief", {})
        self.assertFalse(is_err, empty_b)
        self.assertEqual(empty_b["schema"], brief.BRIEF_SCHEMA)
        self.assertEqual(empty_b["counts"]["tournaments"], 0)
        self.assertEqual(empty_b["untried_combinations"], [])
        self.assertFalse((self.home / "autolab.sqlite").exists())

        # Populate 2 slots x 2 components (4 cartesian combos), recombine ONLY 2, verify pure set-difference
        pool_p, rt_pin, bm_pin = self._setup_pool_and_specs()
        ret_a = "def retrieve(s):\n    return {**s, 'base': 0.52, 'ret_bonus': 0.0, 'latency_ms': 10.0}\n"
        ret_b = "def retrieve(s):\n    return {**s, 'base': 0.52, 'ret_bonus': 0.18, 'latency_ms': 13.0}\n"
        collect.collect_source(
            self.home, source_id="s1", name="S1", origin="inline://s1", ref="v1", license_spdx="MIT",
            inline_files={"r1.py": ret_a, "r2.py": ret_b},
        )
        collect.collect_source(
            self.home, source_id="s2", name="S2", origin="inline://s2", ref="v1", license_spdx="Apache-2.0",
            inline_files={"v1.py": demo._VERIFIER_LEN_PY, "v2.py": demo._VERIFIER_STRICT_PY},
        )
        components.decompose_component(
            self.home, slot="retriever", name="a", version=1, source_id="s1", entrypoint="r1.py:retrieve",
            inline_files={"r1.py": ret_a},
        )
        components.decompose_component(
            self.home, slot="retriever", name="b", version=1, source_id="s1", entrypoint="r2.py:retrieve",
            inline_files={"r2.py": ret_b},
        )
        components.decompose_component(
            self.home, slot="verifier", name="x", version=1, source_id="s2", entrypoint="v1.py:verify",
            inline_files={"v1.py": demo._VERIFIER_LEN_PY},
        )
        components.decompose_component(
            self.home, slot="verifier", name="y", version=1, source_id="s2", entrypoint="v2.py:verify",
            inline_files={"v2.py": demo._VERIFIER_STRICT_PY},
        )
        recombine.recombine_components(
            self.home, combo_id="c-ax", component_pins=["retriever:a@1", "verifier:x@1"], harness_path=None,
        )
        recombine.recombine_components(
            self.home, combo_id="c-by", component_pins=["retriever:b@1", "verifier:y@1"], harness_path=None,
        )
        # Re-check brief BEFORE compete via CLI + MCP
        rc, out, err = _run_cli(["--home", str(self.home), "brief", "--max-untried", "16"])
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["total_cartesian_size"], 4)
        self.assertEqual(len(doc["untried_combinations"]), 2)
        self.assertFalse(doc["untried_truncated"])
        untried_sets = {tuple(u["components"]) for u in doc["untried_combinations"]}
        self.assertEqual(untried_sets, {
            ("retriever:a@1", "verifier:y@1"),
            ("retriever:b@1", "verifier:x@1"),
        })

        # Truncation cap
        is_err, trunc = support.mcp_call(srv, "chimera_brief", {"max_untried": 1})
        self.assertFalse(is_err, trunc)
        self.assertEqual(len(trunc["untried_combinations"]), 1)
        self.assertTrue(trunc["untried_truncated"])

        # Add tournament & problem summary -> verify brief includes winner + ablation_ranking + problem
        compete.run_competition(
            self.home, tournament_id="br-t1", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="c-ax", combinations=["c-ax", "c-by"], seeds=[1], strategy="grid",
            granted_by="owner", pool=pool_p,
        )
        # Verify default_harness actually ran c-by cleanly and beat c-ax (0.92 vs 0.52)
        is_err, full_b = support.mcp_call(srv, "chimera_brief", {"tournament_id": "br-t1"})
        self.assertFalse(is_err, full_b)
        self.assertEqual(full_b["latest_tournament"]["winner"], "c-by")
        self.assertTrue(full_b["latest_tournament"]["can_propose_adopt"])
        self.assertIn("positive", full_b["ablation_ranking"])

    def test_default_harness_sequential_slot_order_e2e(self) -> None:
        pool_p, rt_pin, bm_pin = self._setup_pool_and_specs()
        step_a_code = (
            "def prep(state):\n"
            "    return {**state, 'base': 0.50, 'ret_bonus': 0.25, 'latency_ms': 9.0, 'trace': ['a']}\n"
        )
        step_b_code = (
            "def score(state):\n"
            "    assert state.get('trace') == ['a'], 'slot order violated'\n"
            "    return {'accuracy': round(state['base'] + state['ret_bonus'] + 0.15, 4), "
            "'latency_ms': state['latency_ms'] + 2.0}\n"
        )
        base_b_code = (
            "def score(state):\n"
            "    return {'accuracy': 0.50, 'latency_ms': 10.0}\n"
        )
        collect.collect_source(
            self.home, source_id="s-seq", name="Seq", origin="inline://seq", ref="v1", license_spdx="MIT",
            inline_files={"a.py": step_a_code, "b.py": step_b_code, "b0.py": base_b_code},
        )
        # Deliberately choose slot names where declared order (z_prep -> a_score) != alphabetical!
        components.decompose_component(
            self.home, slot="z_prep", name="p1", version=1, source_id="s-seq", entrypoint="a.py:prep",
            inline_files={"a.py": step_a_code},
        )
        components.decompose_component(
            self.home, slot="a_score", name="s1", version=1, source_id="s-seq", entrypoint="b.py:score",
            inline_files={"b.py": step_b_code},
        )
        components.decompose_component(
            self.home, slot="a_score", name="s0", version=1, source_id="s-seq", entrypoint="b0.py:score",
            inline_files={"b0.py": base_b_code},
        )
        # Recombine via MCP omitting harness_path AND CLI omitting --harness
        srv = chimera_mcp.Server(self.home, "owner", pool=pool_p)
        is_err, c_base = support.mcp_call(srv, "chimera_recombine", {
            "combo_id": "seq-base", "components": ["z_prep:p1@1", "a_score:s0@1"],
        })
        self.assertFalse(is_err, c_base)
        self.assertTrue(c_base["default_harness"])
        self.assertEqual(c_base["slot_order"], ["z_prep", "a_score"])

        rc, out, err = _run_cli([
            "--home", str(self.home), "recombine", "--id", "seq-cand",
            "--components", "z_prep:p1@1", "a_score:s1@1",
        ])
        self.assertEqual(rc, 0, err)
        c_cand = json.loads(out)
        self.assertTrue(c_cand["default_harness"])
        self.assertEqual(c_cand["slot_order"], ["z_prep", "a_score"])

        tour = compete.run_competition(
            self.home, tournament_id="seq-t", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="seq-base", combinations=["seq-base", "seq-cand"], seeds=[1],
            strategy="grid", granted_by="owner", pool=pool_p,
        )
        self.assertEqual(tour["winner"]["combo_id"], "seq-cand")
        self.assertAlmostEqual(tour["winner"]["primary_score"], 0.90, places=4)
        self.assertTrue(tour["winner"]["can_propose_adopt"])

    def test_inline_files_success_and_security_gates(self) -> None:
        srv = chimera_mcp.Server(self.home, "owner")
        # Clean inline collect + decompose via MCP
        is_err, srec = support.mcp_call(srv, "chimera_collect", {
            "source_id": "inl-ok", "name": "Inline OK", "origin": "inline://ok",
            "ref": "v1", "license": "MIT",
            "inline_files": {"mod.py": "def run(x):\n    return {'v': x}\n"},
        })
        self.assertFalse(is_err, srec)
        is_err, crec = support.mcp_call(srv, "chimera_decompose", {
            "slot": "proc", "name": "p1", "version": 1, "source_id": "inl-ok",
            "entrypoint": "mod.py:run",
            "inline_files": {"mod.py": "def run(x):\n    return {'v': x}\n"},
        })
        self.assertFalse(is_err, crec)
        self.assertTrue(ops.verify_chimera_home(self.home)["ok"])

        # CLI --inline-json parity
        rc, out, err = _run_cli([
            "--home", str(self.home), "collect", "--id", "inl-cli", "--name", "CLI",
            "--origin", "inline://cli", "--ref", "v1", "--license", "Apache-2.0",
            "--inline-json", json.dumps({"f.py": "def f(x):\n    return x\n"}),
        ])
        self.assertEqual(rc, 0, err)
        self.assertIn("f.py", json.loads(out)["files"])

        # Adversarial inline_files rejections
        bad_cases = [
            ({"../escape.py": "x = 1\n"}, "invalid_rel_path"),
            ({".env": "API_KEY=abc\n"}, "secret_file_forbidden"),
            ({"m.py": "# powered by claude\ndef f(x): return x\n"}, "claude_prohibited"),
            ({"m.py": "def f(x):\n    return eval('1+1')\n"}, "anti_gaming_violation"),
            ({"m.py": "import os\ndef f(x):\n    return os.environ.get('AUTOLAB_EVAL_SCOPE')\n"},
             "anti_gaming_violation"),
        ]
        for idx, (inl, want_err) in enumerate(bad_cases):
            is_err, body = support.mcp_call(srv, "chimera_decompose", {
                "slot": "bad", "name": f"b{idx}", "version": 1, "source_id": "inl-ok",
                "entrypoint": "m.py:f", "inline_files": inl,
            })
            self.assertTrue(is_err, (idx, body))
            self.assertEqual(body["error"], want_err, (idx, body))

        # Conflict: both files and inline_files
        dummy = self.tmp / "d.py"
        dummy.write_text("def f(x): return x\n", encoding="utf-8")
        is_err, body = support.mcp_call(srv, "chimera_decompose", {
            "slot": "bad", "name": "both", "version": 1, "source_id": "inl-ok",
            "entrypoint": "d.py:f", "files": [str(dummy)], "inline_files": {"d.py": "def f(x): return x\n"},
        })
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "invalid_files_conflict")

    def test_compete_problem_id_pin_inheritance_and_fail_closed(self) -> None:
        pool_p, rt_pin, bm_pin = self._setup_pool_and_specs()
        # Create a workspace with runtime.yaml + benchmark.yaml + register a baseline executor
        ws = self.tmp / "ws_inh"
        (ws / "rt").mkdir(parents=True)
        (ws / "bm").mkdir(parents=True)
        (ws / "rt/runtime.yaml").write_text(
            yaml.safe_dump({"schema": "autolab.runtime.v1", "name": "chimera-demo-rt", "version": "1"}),
            encoding="utf-8",
        )
        (ws / "bm/benchmark.yaml").write_text(
            yaml.safe_dump({"schema": "autolab.benchmark.v1", "name": "chimera-demo-bm", "version": "1"}),
            encoding="utf-8",
        )
        # Prepare two combinations via inline_files + default_harness
        ret_a = "def retrieve(s):\n    return {**s, 'base': 0.52, 'ret_bonus': 0.0, 'latency_ms': 10.0}\n"
        ret_b = "def retrieve(s):\n    return {**s, 'base': 0.52, 'ret_bonus': 0.18, 'latency_ms': 13.0}\n"
        src_code = {
            "r1.py": ret_a, "r2.py": ret_b,
            "v1.py": demo._VERIFIER_LEN_PY, "v2.py": demo._VERIFIER_STRICT_PY,
        }
        collect.collect_source(
            self.home, source_id="s-i", name="Inh", origin="inline://inh", ref="v1", license_spdx="MIT",
            inline_files=src_code,
        )
        for sl, nm, fn, sym in (
            ("retriever", "r1", "r1.py", "retrieve"), ("retriever", "r2", "r2.py", "retrieve"),
            ("verifier", "v1", "v1.py", "verify"), ("verifier", "v2", "v2.py", "verify"),
        ):
            components.decompose_component(
                self.home, slot=sl, name=nm, version=1, source_id="s-i", entrypoint=f"{fn}:{sym}",
                inline_files={fn: src_code[fn]},
            )
        base_c = recombine.recombine_components(
            self.home, combo_id="inh-base", component_pins=["retriever:r1@1", "verifier:v1@1"], harness_path=None,
        )
        recombine.recombine_components(
            self.home, combo_id="inh-best", component_pins=["retriever:r2@1", "verifier:v2@1"], harness_path=None,
        )
        # Register base_c executor in ledger so approved_baseline executor@1 resolves
        lab = core_pipeline.Lab(self.home, pool=pool_p)
        core_pipeline.register(lab, [Path(base_c["executor_yaml"])])

        # Create Problem with workspace + set approved_baseline
        phys_problems.create_problem(
            self.home, title="Inherited Pin Test", problem_id="prob-inh",
            workspace_dir=str(ws), benchmark_pin=bm_pin,
        )
        phys_problems.set_approved_baseline(self.home, "prob-inh", base_c["executor_pin"])

        # Compete via MCP omitting benchmark, runtime, and baseline!
        srv = chimera_mcp.Server(self.home, "owner", pool=pool_p)
        is_err, tour = support.mcp_call(srv, "chimera_compete", {
            "tournament_id": "inh-t1", "problem_id": "prob-inh",
            "combinations": ["inh-base", "inh-best"], "seeds": [1], "granted_by": "owner",
        })
        self.assertFalse(is_err, tour)
        self.assertEqual(tour["benchmark_pin"], bm_pin)
        self.assertEqual(tour["runtime_pin"], rt_pin)
        self.assertEqual(tour["baseline_pin"], base_c["executor_pin"])
        self.assertIn("autolab-p certify prob-inh --pin ", tour["next_certify_command"])

        # Brief with problem_id returns reconciled baseline summary
        is_err, br = support.mcp_call(srv, "chimera_brief", {"problem_id": "prob-inh", "tournament_id": "inh-t1"})
        self.assertFalse(is_err, br)
        self.assertEqual(br["problem"]["approved_baseline"], base_c["executor_pin"])
        self.assertEqual(br["problem"]["runtime_pin"], rt_pin)

        # Problem WITHOUT approved_baseline must fail closed with missing_inherited_pin
        phys_problems.create_problem(
            self.home, title="No Baseline", problem_id="prob-nobase", workspace_dir=str(ws), benchmark_pin=bm_pin,
        )
        is_err, fail_doc = support.mcp_call(srv, "chimera_compete", {
            "tournament_id": "inh-fail", "problem_id": "prob-nobase",
            "combinations": ["inh-best"], "seeds": [1], "granted_by": "owner",
        })
        self.assertTrue(is_err)
        self.assertEqual(fail_doc["error"], "missing_inherited_pin")

    def test_studio_chimera_views_en_ko_csp_reports_corrupt_and_zero_sqlite(self) -> None:
        port = self._start_studio()

        # 1. Empty home: /chimera (EN & KO) & /api/chimera return 200 with ZERO SQLite created
        for path, needle in (
            ("/chimera", "No Chimera Lineage Recorded Yet"),
            ("/chimera?lang=ko", "아직 등록된 키메라 계보가 없습니다"),
        ):
            st, hdrs, raw = _http_req(port, "GET", path)
            self.assertEqual(st, 200, path)
            self.assertIn("default-src 'none'", hdrs.get("content-security-policy", ""))
            html_txt = raw.decode("utf-8")
            self.assertIn(needle, html_txt)
            self.assertIn("autolab-chimera demo", html_txt)
            self.assertIn("/chimera", html_txt)
            self.assertNotIn("<script", html_txt.lower())
            self.assertNotIn('style="', html_txt.lower())
        st, _, raw = _http_req(port, "GET", "/api/chimera")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["counts"]["tournaments"], 0)
        self.assertFalse((self.home / "autolab.sqlite").exists())

        # 404 on unknown tournament, 405 on POST
        st404, _, _ = _http_req(port, "GET", "/chimera/no-such-tour")
        self.assertEqual(st404, 404)
        st405, _, _ = _http_req(port, "POST", "/chimera")
        self.assertEqual(st405, 405)

        # 2. Populate via offline demo + plant 1 corrupt JSON to verify corrupt isolation
        demo.run_demo(self.home, tournament_id="ui-demo")
        (self.home / "chimera/sources/broken.json").write_text("{corrupt", encoding="utf-8")

        for path, nav_lbl, warn_lbl in (
            ("/chimera", "Chimera", "broken.json"),
            ("/chimera?lang=ko", "키메라", "broken.json"),
        ):
            st, hdrs, raw = _http_req(port, "GET", path)
            self.assertEqual(st, 200, path)
            txt = raw.decode("utf-8")
            self.assertIn(nav_lbl, txt)
            self.assertIn("ui-demo", txt)
            self.assertIn("combo-hybrid-strict", txt)
            self.assertIn(warn_lbl, txt)
            self.assertNotIn("<script", txt.lower())
            self.assertNotIn('style="', txt.lower())

        st, _, raw = _http_req(port, "GET", "/api/chimera")
        self.assertEqual(st, 200)
        api_ov = json.loads(raw)
        self.assertEqual(api_ov["counts"]["tournaments"], 1)
        self.assertTrue(api_ov["corrupt_warnings"])

        # 3. Tournament detail EN & KO: leaderboard, ablation deltas, no raw snake_case leaks
        for path, heading in (
            ("/chimera/ui-demo", "Component Marginal Contribution"),
            ("/chimera/ui-demo?lang=ko", "부품별 한계 기여도 분석"),
        ):
            st, hdrs, raw = _http_req(port, "GET", path)
            self.assertEqual(st, 200, path)
            self.assertIn("default-src 'none'", hdrs.get("content-security-policy", ""))
            txt = raw.decode("utf-8")
            self.assertIn(heading, txt)
            self.assertIn("combo-hybrid-strict", txt)
            self.assertIn("retriever:bm25_hybrid@1", txt)
            self.assertIn("verifier:strict_grounding@1", txt)
            self.assertIn("autolab-p certify", txt)
            self.assertNotIn("<script", txt.lower())
            self.assertNotIn('style="', txt.lower())
            self.assertNotIn("insufficient_pairs", txt)
            self.assertNotIn("can_propose_adopt", txt)

        st, _, raw = _http_req(port, "GET", "/api/chimera/ui-demo")
        self.assertEqual(st, 200)
        api_dt = json.loads(raw)
        self.assertTrue(api_dt["trace_verification"]["ok"])

        # 4. Report endpoints: HTML (CSP-safe, external CSS), CSV (attachment), JSON, invalid format -> 400
        st_h, hdrs_h, raw_h = _http_req(port, "GET", "/chimera/ui-demo/report?format=html&lang=ko")
        self.assertEqual(st_h, 200)
        self.assertIn("text/html", hdrs_h["content-type"])
        h_txt = raw_h.decode("utf-8")
        self.assertIn('/static/style.css', h_txt)
        self.assertNotIn("<style", h_txt.lower())
        self.assertNotIn("<script", h_txt.lower())
        self.assertNotIn('style="', h_txt.lower())

        st_c, hdrs_c, raw_c = _http_req(port, "GET", "/chimera/ui-demo/report?format=csv")
        self.assertEqual(st_c, 200)
        self.assertIn("text/csv", hdrs_c["content-type"])
        self.assertIn("attachment", hdrs_c.get("content-disposition", ""))
        self.assertIn("combo-hybrid-strict", raw_c.decode("utf-8"))

        st_j, hdrs_j, raw_j = _http_req(port, "GET", "/chimera/ui-demo/report?format=json")
        self.assertEqual(st_j, 200)
        self.assertEqual(json.loads(raw_j)["schema"], ops.REPORT_SCHEMA)

        st_bad, _, _ = _http_req(port, "GET", "/chimera/ui-demo/report?format=xml")
        self.assertEqual(st_bad, 400)


if __name__ == "__main__":
    unittest.main()
