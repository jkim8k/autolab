"""v0.7.1 P0 + P1 Audit Verification Tests:
- P0-1: backend==none UI has 0 dead quick-prompt buttons, 0 dead forms, 0 false kp=3.5 claim
- P0-2: tutorials/ starters have 0 Claude Code recommendations (enforced by P10)
- P0-3: AstraHarness openai_http/codex/gemini Fail-Loud & live mock HTTP call (privileged keys stripped)
- P0-4: benchmarks/01 zero style hint & benchmarks/04 zero hardcoded regexes + AUTOLAB_HARNESS_API_URL opt-in hooks
- P1-5: /exp/<id> secondary metrics, RoboDojo 5 capabilities, and failed task/episode drilldown
- P1-6: /problem/<id>/compare?a=...&b=... side-by-side comparison
- P1-7: /pool live nvidia-smi telemetry (live, static_only, query_failed Fail-Loud)
- P1-8: /experiments & /problem/<id> sorting (?sort=best|violations) and pagination (?page=1..N)
- P1-9: /run/<id>?lang=ko pure-Korean labels
"""

import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from autolab_p import pipeline, ui, ui_loader
from support import ROOT, PhysCase, serve_http


def _load_mod(path, name):
    sp = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


def _mock_http_chat(case, responder):
    captured = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
            body = json.loads(raw.decode("utf-8"))
            captured.append(body)
            reply = responder(body)
            out = json.dumps({"choices": [{"message": {"content": reply}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, fmt, *args):
            pass

    port = serve_http(case, Handler)
    return f"http://127.0.0.1:{port}/v1", captured


class V071BenchmarkFairnessAndBackendsTests(unittest.TestCase):
    def test_p0_3_astra_harness_fail_loud_and_live_openai_http_strips_privileged_keys(self):
        h_path = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/harness-verified/astra_harness.py"
        mod = _load_mod(h_path, "astra_v071")

        # 1. Fail-Loud on claude, unknown, unconfigured openai_http, missing codex/gemini CLI
        with self.assertRaises(ValueError) as c_cl:
            mod.AstraHarness({"brain_backend": "claude-sonnet"})
        self.assertIn("claude_code_prohibited", str(c_cl.exception))

        with self.assertRaises(ValueError) as c_unk:
            mod.AstraHarness({"brain_backend": "magic_fake"})
        self.assertIn("unknown_brain_backend", str(c_unk.exception))

        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("ASTRA_API_URL", "AUTOLAB_HARNESS_API_URL"):
                os.environ.pop(k, None)
            with self.assertRaises(RuntimeError) as c_nc:
                mod.AstraHarness({"brain_backend": "openai_http"})
            self.assertIn("astra_backend_not_configured", str(c_nc.exception))

        with mock.patch.object(shutil, "which", return_value=None):
            for cli_name in ("codex", "gemini"):
                with self.assertRaises(RuntimeError) as c_cli:
                    mod.AstraHarness({"brain_backend": cli_name})
                self.assertIn("astra_backend_unavailable", str(c_cli.exception))

        # 2. Live mock OpenAI HTTP backend executes real HTTP call & strips privileged keys before sending
        url, captured = _mock_http_chat(self, lambda _b: json.dumps({"vx": 0.42, "vy": -0.18}))
        h = mod.AstraHarness({"brain_backend": "openai_http", "api_url": url, "max_vel": 1.5})
        vx, vy = h.act({
            "pose_2d": (0.0, 0.0), "target_2d": (0.6, -0.2),
            "gt_split": "held_out", "gt_obstacle_center": (0.3, 0.0),
            "privileged_state": {"slip": 0.1}, "sim_handle": "secret",
        })
        self.assertAlmostEqual(vx, 0.42, places=3)
        self.assertAlmostEqual(vy, -0.18, places=3)
        self.assertEqual(h.stripped_privileged_count, 4)
        self.assertEqual(len(captured), 1)
        sent = json.dumps(captured[0])
        for secret in ("gt_split", "gt_obstacle_center", "privileged_state", "sim_handle"):
            self.assertNotIn(secret, sent)

        # 3. Malformed HTTP response fails loud (no silent heuristic fallback)
        bad_url, _ = _mock_http_chat(self, lambda _b: "not json at all")
        h_bad = mod.AstraHarness({"brain_backend": "openai_http", "api_url": bad_url})
        with self.assertRaises(RuntimeError) as c_err:
            h_bad.act({"pose_2d": (0.0, 0.0), "target_2d": (0.5, 0.0)})
        self.assertIn("astra_backend_error", str(c_err.exception))

    def test_p0_4_swe_zero_style_hint_rag_zero_hardcoded_regexes_and_optin_llm_hooks(self):
        # 1. benchmarks/01: zero 'style' hint in agent.py AND score.py strips 'style' before solve_task
        b01 = ROOT / "tutorials/benchmarks/01-swe-agent-harness"
        for sub in ("harness-baseline/agent.py", "harness-verified/agent.py"):
            src = (b01 / sub).read_text(encoding="utf-8")
            self.assertNotIn('"style"', src, sub)
            self.assertNotIn("'style'", src, sub)
            self.assertNotIn("replace('/b/..'", src, sub)
        sc01_src = (b01 / "benchmark/score.py").read_text(encoding="utf-8")
        self.assertIn('"id": f"{task[\'id\']}-cand-', sc01_src)

        # Opt-in AUTOLAB_HARNESS_API_URL on SWE harness (live mock + Fail-Loud)
        swe_mod = _load_mod(b01 / "harness-verified/agent.py", "swe_v071")
        url_swe, _ = _mock_http_chat(self, lambda _b: "```python\ndef f(x):\n    return x + 1\n```")
        swe_h = swe_mod.SWECodingHarness({"api_url": url_swe, "patch_verifier": True})
        out = swe_h.solve_task(
            {"issue": "off by one", "buggy_code": "def f(x):\n    return x\n", "candidates": []},
            test_runner=lambda code, regression=False: ("x + 1" in code, None),
        )
        self.assertIn("return x + 1", out["patch"])
        swe_fail = swe_mod.SWECodingHarness({"api_url": "http://127.0.0.1:1/v1"})
        with self.assertRaises(RuntimeError) as c_swe:
            swe_fail.solve_task({"issue": "x", "buggy_code": "def f(): pass", "candidates": []}, test_runner=lambda *_: (True, None))
        self.assertIn("harness_llm_error", str(c_swe.exception))

        # 2. benchmarks/04: zero _FACT_PATTERNS hardcoded corpus regexes + generic high F1 + opt-in LLM hook
        b04 = ROOT / "tutorials/benchmarks/04-rag-qa-harness"
        for sub in ("harness-baseline/rag_pipeline.py", "harness-verified/rag_pipeline.py"):
            src = (b04 / sub).read_text(encoding="utf-8")
            self.assertNotIn("_FACT_PATTERNS", src, sub)
            self.assertNotIn("RFC-[0-9]", src, sub)
            self.assertNotIn("vector registers", src, sub)
        sc04 = _load_mod(b04 / "benchmark/score.py", "sc04_v071")
        with tempfile.TemporaryDirectory() as td:
            shutil.copy(b04 / "harness-verified/rag_pipeline.py", Path(td) / "harness.py")
            (Path(td) / "harness_config.json").write_text(json.dumps({
                "query_decompose": True, "top_k": 3, "rerank": True, "grounding_check": True, "abstain_threshold": 0.2,
            }), encoding="utf-8")
            metrics, _ = sc04.evaluate(td, b04 / "benchmark/data")
        self.assertGreaterEqual(metrics["primary"]["value"], 0.90, metrics)
        self.assertGreaterEqual(metrics["secondary"]["groundedness"], 0.90, metrics)

        rag_mod = _load_mod(b04 / "harness-verified/rag_pipeline.py", "rag_v071")
        url_rag, _ = _mock_http_chat(self, lambda _b: json.dumps({"answer": "Bergen", "citations": ["d2"]}))
        rag_h = rag_mod.MultiHopRAGHarness({"api_url": url_rag}, [{"doc_id": "d2", "title": "Lab", "text": "in Bergen"}])
        self.assertEqual(rag_h.answer("Where is Lab?")["answer"], "Bergen")


class V071StudioUiPersonaUpgradesTests(PhysCase):
    use_job_python = True

    def _serve(self, lab_ro, **kw):
        httpd = ui.server(lab_ro, "127.0.0.1", 0, **kw)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return httpd.server_address[1]

    def _get(self, port, path):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            ans = conn.getresponse()
            return ans.status, ans.read().decode("utf-8", "replace")
        finally:
            conn.close()

    def test_p0_1_and_p1_all_studio_ui_upgrades_e2e(self):
        _, lab = self.make_phys_lab("v071-ui", with_cache=False)
        # Seed SWE-bench (has 2 real failed held-out tasks: swe-ho-05, swe-ho-06) + RoboDojo Astra (5 capabilities)
        swe1 = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="swe-v071", run_baseline=True, lang="ko", source=ROOT / "tutorials",
        )
        # Run a second experiment on swe-v071 (with max_attempts=3) so we have 2 experiments for Side-by-Side Compare!
        ws = Path(swe1["workspace_dir"])
        exp2_path = ws / "exp-swe-r2.yaml"
        exp_orig = (ws / "exp-swe-ab.yaml").read_text(encoding="utf-8")
        exp2_path.write_text(
            exp_orig.replace("name: swe-v071-swe-agent-harness-ab", "name: swe-v071-swe-r2")
            .replace("verified: {executor: swe-v071-swe-harness@2}", "verified: {executor: swe-v071-swe-harness@2, params: {max_attempts: 3}}"),
            encoding="utf-8",
        )
        pl2 = pipeline.core_plan(lab, exp2_path)
        done2 = pipeline.core_run(lab, exp2_path, pl2["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab, "swe-v071", done2["exp_id"])

        astra = pipeline.setup_problem(
            lab, template_id="benchmarks/05-astra-robodojo-isaac-bench",
            problem_id="astra-v071", run_baseline=True, lang="ko", source=ROOT / "tutorials",
        )

        ro = pipeline.PhysLab(lab.home, self.pool, read_only=True, allow_missing=True)
        port = self._serve(ro, lang="ko", agent_enabled=True, agent_mode="none")

        # 1. P0-1: backend==none on /agent and /problem/<id>?tab=agent has 0 dead quick-prompt buttons, 0 dead forms, 0 kp=3.5
        for p, has_connect in (
            ("/agent?lang=ko", True),
            ("/agent?lang=en", True),
            ("/problem/swe-v071?lang=ko", False),
            ("/problem/swe-v071?tab=agent&lang=ko", True),
        ):
            st, body = self._get(port, p)
            self.assertEqual(st, 200, p)
            self.assertNotIn("quick-prompts", body, p)
            self.assertNotIn('class="chat-form"', body, p)
            self.assertNotIn("<textarea", body, p)
            self.assertNotIn("kp=3.5", body, p)
            if has_connect:
                self.assertIn("connect-card", body, p)

        # 2. P1-5: /exp/<id> renders RoboDojo 5 capabilities + dev score (EV-01: NO held_out/gap leak!) + drilldown
        st_a, astra_html = self._get(port, f"/exp/{astra['baseline_exp_id']}?lang=ko")
        self.assertEqual(st_a, 200)
        for tok in (
            "reach_precision", "obstacle_clearance", "grasp_stability", "recovery_resilience", "safety_compliance",
            "도달 정밀도", "장애물 회피 여유", "파지 안정성", "복구 탄력성", "안전 준수율",
            "개발 평가 점수", "실패 사례 · 안전 위반",
        ):
            self.assertIn(tok, astra_html, tok)
        self.assertNotIn("held_out_score", astra_html)
        self.assertNotIn("generalization_gap", astra_html)

        # SWE-bench /exp/<id> renders dev failed tasks (never leaking held_out task IDs swe-ho-05/06!)
        st_s, swe_html = self._get(port, f"/exp/{swe1['baseline_exp_id']}?lang=ko")
        self.assertEqual(st_s, 200)
        self.assertIn("swe-dev-02", swe_html)
        self.assertIn("swe-dev-03", swe_html)
        self.assertNotIn("swe-ho-05", swe_html)
        self.assertNotIn("swe-ho-06", swe_html)

        # 3. P1-6: /problem/<id>/compare?a=...&b=... Side-by-Side Comparison + JSON API
        cmp_url = f"/problem/swe-v071/compare?a={swe1['baseline_exp_id']}&b={done2['exp_id']}&lang=ko"
        st_c, cmp_html = self._get(port, cmp_url)
        self.assertEqual(st_c, 200)
        self.assertIn("실험 비교", cmp_html)
        self.assertIn("나란히 비교", cmp_html)
        self.assertIn(swe1["baseline_exp_id"], cmp_html)
        self.assertIn(done2["exp_id"], cmp_html)
        st_ca, cmp_api = self._get(port, f"/api/problem/swe-v071/compare?a={swe1['baseline_exp_id']}&b={done2['exp_id']}")
        self.assertEqual(st_ca, 200)
        cdoc = json.loads(cmp_api)
        self.assertEqual((cdoc["exp_a"]["exp_id"], cdoc["exp_b"]["exp_id"]), (swe1["baseline_exp_id"], done2["exp_id"]))

        # 4. P1-8: /experiments & /problem/<id> sorting + pagination
        for sort_k in ("newest", "best", "violations"):
            st_e, ex_html = self._get(port, f"/experiments?sort={sort_k}&page=1&lang=ko")
            self.assertEqual(st_e, 200, sort_k)
            st_pe, p_html = self._get(port, f"/problem/swe-v071?sort={sort_k}&page=1&lang=ko")
            self.assertEqual(st_pe, 200, sort_k)
            self.assertIn("나란히 비교", p_html)
        st_api_s, raw_s = self._get(port, "/api/experiments?sort=best&page=1")
        self.assertEqual(st_api_s, 200)
        self.assertEqual(json.loads(raw_s)["pagination"]["sort"], "best")

        # 5. P1-7: /pool live GPU telemetry (mocked live nvidia-smi, static_only, and Fail-Loud query_failed)
        fake_ok = subprocess.CompletedProcess(
            ["nvidia-smi"], 0, "GPU-11111111-1111-1111-1111-111111111111, 22, 24564, 0, 38\n", ""
        )
        fake_apps = subprocess.CompletedProcess(["nvidia-smi"], 0, "", "")
        with mock.patch.object(shutil, "which", return_value="/usr/bin/nvidia-smi"), \
             mock.patch.object(subprocess, "run", side_effect=[fake_ok, fake_apps]):
            lg = ui_loader._query_live_gpus()
        self.assertEqual((lg["status"], lg["gpus"]["GPU-11111111-1111-1111-1111-111111111111"]["mem_used_mib"]), ("live", 22))
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertEqual(ui_loader._query_live_gpus()["status"], "static_only")
        with mock.patch.object(shutil, "which", return_value="/usr/bin/nvidia-smi"), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(["nvidia-smi"], 1, "", "NVML failed")):
            lg_fail = ui_loader._query_live_gpus()
        self.assertEqual(lg_fail["status"], "query_failed")
        self.assertIn("NVML failed", lg_fail["error"])

        # 6. P1-9: /run/<id>?lang=ko pure-Korean localization (no raw developer tokens)
        tr_a = pipeline.trace(ro, astra["baseline_exp_id"])
        rid = tr_a["runs"][0]["run_id"]
        st_r, run_html = self._get(port, f"/run/{rid}?lang=ko")
        self.assertEqual(st_r, 200)
        for ko_tok in ("검증 라벨", "평가 단계", "종료 코드", "실행 시작", "결과 수집", "태스크 수행", "공식 채점", "안전 개입", "시뮬레이터 환경"):
            self.assertIn(ko_tok, run_html, ko_tok)
        self.assertNotIn("environment@v", run_html)


if __name__ == "__main__":
    unittest.main()
