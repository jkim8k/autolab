"""v0.7.0 Studio UI polish, pure-Korean i18n, honest AI status, AI-backed Auto Mode & MITNC-1.0 tests."""

import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlencode

from autolab_p import agent, mcp as phys_mcp, pipeline, ui
from support import EX, ROOT, PhysCase, mcp_call, serve_http, sha

T01_PHYS = ROOT / "tutorials/starters/03-reach-safety-sim"
BANNED_UI_STRINGS = (
    "불변 스펙 레지스트리", "Immutable Spec Registry",
    "비물리", "Non-Physical", "non-physical",
    "지지됨", "미지지", "측정됨", "측정 완료", "감사됨", "판정 불가",
)
BANNED_ENGLISH_IN_KO = ("Auto Mode", "Champion", "held-out", "오토모드")


def _start_mock_openai(case, round_responses):
    idx = {"n": 0}

    class MockOpenAI(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            i = min(idx["n"], len(round_responses) - 1)
            idx["n"] += 1
            resp_obj = round_responses[i](body) if callable(round_responses[i]) else round_responses[i]
            content = json.dumps(resp_obj, ensure_ascii=False) if isinstance(resp_obj, dict) else str(resp_obj)
            out = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, fmt, *args):
            pass

    port = serve_http(case, MockOpenAI)
    return f"http://127.0.0.1:{port}/v1"


class StudioAgentChatTests(PhysCase):
    use_job_python = True

    def setUp(self):
        super().setUp()
        pipeline.register(
            self.lab,
            [EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml", EX / "linear/benchmark/benchmark.yaml"],
        )
        cp = pipeline.core_plan(self.lab, EX / "linear/exp-ab.yaml")
        self.core_done = pipeline.core_run(self.lab, EX / "linear/exp-ab.yaml", cp["plan_digest"], "owner", detach=False)
        pipeline.register_env(self.lab, T01_PHYS / "environment/env.yaml")
        pipeline.register(
            self.lab,
            [
                T01_PHYS / "runtime/runtime.yaml",
                T01_PHYS / "policy-unsafe/executor.yaml",
                T01_PHYS / "policy-safe/executor.yaml",
                T01_PHYS / "benchmark/benchmark.yaml",
            ],
        )
        pp = pipeline.plan_physical(self.lab, T01_PHYS / "exp-safety-ab.yaml")
        self.phys_done = pipeline.run_physical(
            self.lab, T01_PHYS / "exp-safety-ab.yaml", pp["plan_digest"], "owner", detach=False
        )
        self.before = sha(self.home / "autolab.sqlite")

    def _serve(self, *, agent_enabled=False, agent_mode="none", agent_cmd=None, lang="en"):
        lab = pipeline.PhysLab(self.home, self.pool, read_only=True, allow_missing=True)
        httpd = ui.server(
            lab, "127.0.0.1", 0, lang=lang,
            agent_enabled=agent_enabled, agent_mode=agent_mode, agent_cmd=agent_cmd,
        )
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return httpd.server_address[1]

    def _req(self, port, path, method="GET", body=None, ctype=None):
        hdrs = {"Host": f"127.0.0.1:{port}"}
        if ctype:
            hdrs["Content-Type"] = ctype
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request(method, path, body=body, headers=hdrs)
            ans = conn.getresponse()
            return ans.status, dict(ans.getheaders()), ans.read()
        finally:
            conn.close()

    def test_default_readonly_mode_rejects_post_agent_and_ui_has_zero_banned_terms(self):
        port = self._serve(agent_enabled=False)
        pid = self.phys_done["exp_id"]

        for path in ("/", "/problems", "/agent", "/api/agent/chat", "/api/agent/auto"):
            st, hdrs, _ = self._req(port, path, "POST", b"prompt=hi", "application/x-www-form-urlencoded")
            self.assertEqual((st, hdrs.get("Allow")), (405, "GET, HEAD"), path)

        probs = pipeline.list_problems(self.lab)
        prob_id = probs[0]["problem_id"]
        for path in (
            "/", "/?lang=ko", "/experiments", "/experiments?lang=ko",
            f"/problem/{prob_id}", f"/problem/{prob_id}?lang=ko",
            "/agent", "/agent?lang=ko", "/templates", "/templates?lang=ko",
            f"/exp/{pid}", f"/exp/{pid}?lang=ko", "/pool?lang=ko", "/specs?lang=ko",
        ):
            st, hdrs, raw = self._req(port, path)
            text = raw.decode("utf-8")
            self.assertEqual(st, 200, path)
            self.assertIn("default-src 'none'", hdrs["Content-Security-Policy"])
            self.assertNotRegex(text, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=")
            for banned in BANNED_UI_STRINGS:
                self.assertNotIn(banned, text, f"{banned!r} leaked in {path}")
            if "lang=ko" in path and not path.startswith("/templates"):
                visible = re.sub(r"<[^>]+>", " ", text)
                for eng in BANNED_ENGLISH_IN_KO:
                    self.assertNotIn(eng, visible, f"English leftover {eng!r} in Korean page {path}")

        self.assertIn("autolab-p ui --agent", self._req(port, "/agent")[2].decode("utf-8"))
        self.assertIn("가설 통과", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("가설 통과 · 기록", self._req(port, "/experiments?lang=ko")[2].decode("utf-8"))
        self.assertIn("AI · ML", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("피지컬 AI", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("AI / ML", self._req(port, "/")[2].decode("utf-8"))
        self.assertIn("구성요소", self._req(port, "/specs?lang=ko")[2].decode("utf-8"))
        self.assertIn("시뮬레이터 · 월드", self._req(port, "/specs?lang=ko")[2].decode("utf-8"))
        self.assertIn("컴퓨팅 자원", self._req(port, "/pool?lang=ko")[2].decode("utf-8"))
        self.assertIn("시작 템플릿", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("Codex CLI", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("Gemini CLI", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("MITNC-1.0", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("빠른 테스트", self._req(port, "/experiments?lang=ko")[2].decode("utf-8"))
        self.assertIn('class="page-sub"', self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_interactive_agent_mode_disconnected_honesty_and_frontier_llm_tool_calling(self):
        pipeline.install_templates("default", source=ROOT / "tutorials", home=self.home)
        port_disc = self._serve(agent_enabled=True, agent_mode="none", lang="ko")

        for method, path in (
            ("POST", "/"), ("POST", "/problems"), ("POST", "/pool"), ("POST", "/templates"), ("DELETE", "/agent"),
        ):
            st, _, _ = self._req(port_disc, path, method, b"x=1", "application/x-www-form-urlencoded")
            self.assertEqual(st, 405, (method, path))

        # 1. Disconnected mode honestly shows AI 미연결, refuses Auto Mode, and returns ai_backend_required on NL chat
        agent_ko = self._req(port_disc, "/agent?lang=ko")[2].decode("utf-8")
        self.assertIn("AI 미연결", agent_ko)
        st_auto, _, raw_auto = self._req(
            port_disc, "/api/agent/auto", "POST", json.dumps({"action": "start", "max_rounds": 2}).encode(), "application/json",
        )
        self.assertEqual((st_auto, json.loads(raw_auto)["error"]), (400, "ai_backend_required"))

        exp_html = self._req(port_disc, f"/exp/{self.phys_done['exp_id']}?lang=ko")[2].decode("utf-8")
        csrf_disc = re.search(r'name="csrf_token" value="([^"]+)"', exp_html).group(1)
        form = urlencode({"prompt": "전체 현황 요약해줘", "lang": "ko", "csrf_token": csrf_disc}).encode("utf-8")
        st_p, hdrs_p, _ = self._req(port_disc, "/agent?lang=ko", "POST", form, "application/x-www-form-urlencoded")
        self.assertEqual(st_p, 303)
        self.assertIn("/agent", hdrs_p["Location"])
        body_g = self._req(port_disc, "/agent?lang=ko")[2].decode("utf-8")
        self.assertIn("ai_backend_required", body_g)
        self.assertIn("Codex CLI", body_g)
        clr_form = urlencode({"action": "clear", "lang": "ko", "csrf_token": csrf_disc}).encode("utf-8")
        self.assertEqual(self._req(port_disc, "/agent?lang=ko", "POST", clr_form, "application/x-www-form-urlencoded")[0], 303)
        self.assertEqual(agent.load_history(self.home), [])

        # 2. Connected frontier LLM (OpenAI tool-calling) chooses tools itself — ZERO Python NL if-router!
        turn = {"n": 0}

        class ToolLLM(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8"))
                i = turn["n"]
                turn["n"] += 1
                if i == 0:
                    msg = {
                        "role": "assistant", "content": None,
                        "tool_calls": [
                            {"id": "t1", "type": "function", "function": {"name": "exp_list", "arguments": "{}"}},
                            {"id": "t2", "type": "function", "function": {"name": "pool_status", "arguments": "{}"}},
                        ],
                    }
                else:
                    exps_cnt = len(json.loads(body["messages"][-2]["content"]))
                    msg = {"role": "assistant", "content": f"프론티어 LLM 요약: 누적 실험 {exps_cnt}건 확인 완료."}
                raw = json.dumps({"choices": [{"message": msg}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                pass

        port_llm = serve_http(self, ToolLLM)
        old_env = {k: os.environ.get(k) for k in ("AUTOLAB_AGENT_API_URL", "AUTOLAB_AGENT_API_KEY", "AUTOLAB_AGENT_MODEL")}
        os.environ.update({
            "AUTOLAB_AGENT_API_URL": f"http://127.0.0.1:{port_llm}/v1",
            "AUTOLAB_AGENT_API_KEY": "k", "AUTOLAB_AGENT_MODEL": "mock-frontier",
        })
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])
        port_ai = self._serve(agent_enabled=True, agent_mode="openai", lang="ko")
        payload = json.dumps({"message": "check experiments and pool status", "lang": "ko"}).encode("utf-8")
        st_a, _, raw_a = self._req(port_ai, "/api/agent/chat", "POST", payload, "application/json")
        self.assertEqual(st_a, 200, raw_a)
        doc_a = json.loads(raw_a.decode("utf-8"))
        self.assertTrue(doc_a["connected"])
        self.assertIn("누적 실험 2건 확인 완료", doc_a["reply"])
        self.assertEqual([c["tool"] for c in doc_a["tool_calls"]], ["exp_list", "pool_status"])
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_cli_ui_agent_flag_and_pluggable_command_backend(self):
        cmd_str = (
            f"{shlex.quote(sys.executable)} -B -c "
            "\"import sys; print('EXT_AGENT_OK:' + sys.stdin.read().splitlines()[-1])\""
        )
        child = subprocess.Popen(
            [
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "ui",
                "--port", "0", "--agent", "--agent-mode", "command", "--agent-cmd", cmd_str, "--lang", "ko", "--quiet",
            ],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        try:
            ready = json.loads(child.stdout.readline())
            self.assertFalse(ready["read_only"])
            self.assertTrue(ready["agent_enabled"])
            self.assertTrue(ready["ai_connected"])
            port = int(ready["ui"].rsplit(":", 1)[1].strip("/"))
            payload = json.dumps({"message": "hello external agent", "lang": "ko"}).encode("utf-8")
            st, _, raw = self._req(port, "/api/agent/chat", "POST", payload, "application/json")
            self.assertEqual(st, 200, raw)
            doc = json.loads(raw.decode("utf-8"))
            self.assertIn("EXT_AGENT_OK:hello external agent", doc["reply"])
        finally:
            child.terminate()
            child.communicate(timeout=10)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_detailed_experiment_overview_mcp_29_tools_ui_chat_backup_and_immutability(self):
        pl_desc = pipeline.core_plan(
            self.lab, EX / "linear/exp-ab.yaml",
            options={"description": "Compare ridge-free baseline vs linear fit across 3 fixed seeds."},
        )
        self.assertEqual(
            pl_desc["exp"]["description"],
            "Compare ridge-free baseline vs linear fit across 3 fixed seeds.",
        )
        pid = self.phys_done["exp_id"]
        port = self._serve(agent_enabled=True, agent_mode="none", lang="ko")
        exp_auto = self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8")
        for tok in ("실험 개요", "구성요소·결과 기반 자동 요약", "목표 및 배경", "대조군 · 실험군 비교",
                    "결과 요약 및 안전 점검", "다음 추천 행동", "실험 개요 작성 · 갱신"):
            self.assertIn(tok, exp_auto)
        self.assertLess(exp_auto.index('id="overview"'), exp_auto.index("비교군별 성능"))

        csrf_ov = re.search(r'name="csrf_token" value="([^"]+)"', exp_auto).group(1)
        form = urlencode({"action": "author_overview", "exp_id": pid, "lang": "ko", "csrf_token": csrf_ov}).encode("utf-8")
        self.assertEqual(self._req(port, "/agent?lang=ko", "POST", form, "application/x-www-form-urlencoded")[0], 303)
        self.assertTrue((self.home / f"overviews/{pid}.json").is_file())
        self.assertIn("작성자: i-agent", self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8"))

        btn_form = urlencode({
            "action": "author_overview", "exp_id": self.core_done["exp_id"],
            "return_to": "exp", "lang": "en", "csrf_token": csrf_ov,
        }).encode("utf-8")
        st_b, hdrs_b, _ = self._req(port, "/agent", "POST", btn_form, "application/x-www-form-urlencoded")
        self.assertEqual(st_b, 303)
        self.assertTrue(hdrs_b["Location"].endswith("#overview"))
        self.assertTrue((self.home / f"overviews/{self.core_done['exp_id']}.json").is_file())

        srv = phys_mcp.Server(self.lab, "owner")
        self.assertEqual(len(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]), 41)
        is_err, res = mcp_call(srv, "exp_set_overview", {
            "exp_id": pid,
            "summary": "안전 인터록 적용 정책(@2)이 미적용 정책(@1) 대비 성공률 +1.00 향상을 입증했습니다.",
            "background": "2-DOF 팔 도달 제어에서 속도·작업공간 제한 준수 여부를 검증합니다.",
            "comparison": "대조군 reach-policy@1(무제한) vs 실험군 reach-policy@2(안전 경계 인식).",
            "findings": "가설 통과(+1.00), @2 위반 0건, @1 안전 개입 발동.",
            "next_steps": "MuJoCo 7-DOF 실물리 모델로 확장 검증합니다.",
            "author": "i-agent:codex",
        })
        self.assertFalse(is_err, res)
        self.assertIn("작성자: i-agent:codex", self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8"))

        bk = self.tmp / "bk-overviews"
        bk_doc = pipeline.backup(self.lab, bk)
        self.assertGreaterEqual(len(bk_doc["overviews_backup"]["files"]), 2)
        self.assertTrue(pipeline.verify(bk)["overviews_ok"])
        (bk / "overviews" / f"{pid}.json").write_text("tampered", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.verify(bk)
        self.assertEqual(ctx.exception.reason, "overview_backup_invalid")

        before_ov = sha(self.home / "autolab.sqlite")
        ro_lab = pipeline.PhysLab(self.home, self.pool, read_only=True)
        pipeline.set_experiment_overview(ro_lab, pid, summary="RO lab overview write check", author="i-agent")
        self.assertEqual(sha(self.home / "autolab.sqlite"), before_ov)

    def test_problem_hierarchy_real_ai_code_patch_auto_mode_and_hardware_guard(self):
        pipeline.install_templates("default", source=ROOT / "tutorials", home=self.home)
        base_policy = (T01_PHYS / "policy-safe/policy.py").read_text(encoding="utf-8")

        def make_patch(label, kp, margin):
            patched = base_policy + f"\n# ai-synthesized candidate: {label}\n"
            return {
                "analysis": f"Adjusting proportional gain kp={kp} and velocity margin={margin} keeps safety interlocks at 0.",
                "hypothesis": f"{label}: kp={kp}, vel_margin={margin} preserves zero safety violations",
                "files": {"policy.py": patched},
                "param_updates": {"kp": kp, "vel_margin": margin},
            }

        base_url = _start_mock_openai(self, [
            make_patch("manual-hyp-v3", 3.6, 0.78),
            make_patch("auto-round-1", 3.9, 0.80),
            make_patch("auto-round-2", 4.1, 0.82),
        ])
        old_env = {k: os.environ.get(k) for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "AUTOLAB_LLM_MODEL")}
        os.environ.update({"OPENAI_BASE_URL": base_url, "OPENAI_API_KEY": "test-key", "AUTOLAB_LLM_MODEL": "mock-gpt"})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        port = self._serve(agent_enabled=True, agent_mode="openai", lang="ko")
        self.assertEqual(self._req(port, "/problems", "POST", b"title=x", "application/x-www-form-urlencoded")[0], 405)

        srv = phys_mcp.Server(self.lab, "owner")
        is_ec, created = mcp_call(srv, "problem_create", {
            "title": "2-DOF 안전 도달 제어 최적화",
            "goal": "안전 개입 0건을 유지하며 목표 도달 성공률을 극대화한다",
            "template_id": "starters/03-reach-safety-sim",
            "problem_id": "reach-opt",
        })
        self.assertFalse(is_ec, created)
        ws = self.home / "workspaces/reach-opt"
        bm_sha_before = sha(ws / "benchmark/benchmark.yaml")

        # 1. AI-backed hypothesis implementation & run
        h_json = json.dumps({
            "action": "implement_hypothesis",
            "message": "가설: 속도 마진 0.78과 비례 이득 3.6으로 안전 도달 성능을 높여줘",
            "problem_id": "reach-opt", "auto_run": True, "lang": "ko",
        }).encode("utf-8")
        st_h, _, raw_h = self._req(port, "/api/agent/chat", "POST", h_json, "application/json")
        self.assertEqual(st_h, 200, raw_h)
        self.assertTrue((ws / "cand-v3/policy.py").is_file())
        self.assertIn("manual-hyp-v3", (ws / "cand-v3/policy.py").read_text(encoding="utf-8"))

        # 2. Launch 2-round real AI Auto Mode
        auto_req = json.dumps({
            "action": "start", "problem_id": "reach-opt",
            "goal": "안전 개입 0건 유지하며 성능 개선", "max_rounds": 2, "lang": "ko",
        }).encode("utf-8")
        self.assertEqual(self._req(port, "/api/agent/auto", "POST", auto_req, "application/json")[0], 200)
        deadline = time.monotonic() + 120
        sess = None
        while time.monotonic() < deadline:
            sess = json.loads(self._req(port, "/api/agent/auto")[2].decode("utf-8"))["session"]
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.4)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(sess["rounds"]), 2)
        for rnd in sess["rounds"]:
            self.assertEqual(rnd["status"], "done")
            self.assertIn("policy.py", rnd.get("code_diff") or "")
            self.assertEqual(pipeline.get_experiment_overview(self.lab, rnd["exp_id"])["author"], "ai:openai")
        self.assertEqual(sha(ws / "benchmark/benchmark.yaml"), bm_sha_before)

        # Pure Korean UI verification (0 English leftovers!)
        prob_html = self._req(port, "/problem/reach-opt?lang=ko")[2].decode("utf-8")
        prob_visible = re.sub(r"<[^>]+>", " ", prob_html)
        for tok in ("AI: OpenAI", "최고 관측 성적", "성공률", "workspaces/reach-opt"):
            self.assertIn(tok, prob_html, tok)
        for eng in BANNED_ENGLISH_IN_KO:
            self.assertNotIn(eng, prob_visible, eng)
        prob_ag_html = self._req(port, "/problem/reach-opt?tab=agent&lang=ko")[2].decode("utf-8")
        prob_ag_visible = re.sub(r"<[^>]+>", " ", prob_ag_html)
        for tok in ("AI: OpenAI", "자율 실험 진행 기록", "평균 보상"):
            self.assertIn(tok, prob_ag_html, tok)
        for eng in BANNED_ENGLISH_IN_KO:
            self.assertNotIn(eng, prob_ag_visible, eng)

        # 3. Hardware guard still fails closed
        hw_req = json.dumps({"action": "start", "template_id": "starters/04-mujoco-control", "max_rounds": 2}).encode()
        st_hw, _, raw_hw = self._req(port, "/api/agent/auto", "POST", hw_req, "application/json")
        self.assertEqual((st_hw, json.loads(raw_hw)["error"]), (400, "auto_mode_hardware_forbidden"))

    def test_mitnc_1_0_license_and_claude_code_prohibited_fail_closed(self):
        lic_txt = (ROOT / "LICENSE").read_text(encoding="utf-8")
        for tok in ("MIT + NO CLAUDE License (MITNC-1.0)", "SPDX-License-Identifier: LicenseRef-MITNC-1.0", "Anthropic, PBC"):
            self.assertIn(tok, lic_txt)
        self.assertIn('license = "LicenseRef-MITNC-1.0"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertNotIn("claude", agent.AGENT_MODES)
        self.assertNotIn("builtin", agent.AGENT_MODES)
        self.assertTrue({"auto", "codex", "gemini", "openai", "command", "none"}.issubset(agent.AGENT_MODES))
        for bad_mode, bad_cmd in (
            ("claude", None), ("command", "claude -p"),
            ("auto", "/usr/local/bin/claude --print"), ("command", "npx @anthropic-ai/claude-code"),
        ):
            with self.assertRaises(agent.AutoModeError) as ctx:
                agent.resolve_backend(bad_mode, bad_cmd)
            self.assertEqual(ctx.exception.reason, "claude_code_prohibited", (bad_mode, bad_cmd))

        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "ui",
                "--port", "0", "--agent", "--agent-cmd", "claude -p", "--quiet",
            ],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stderr.strip())["error"], "claude_code_prohibited")


if __name__ == "__main__":
    unittest.main()
