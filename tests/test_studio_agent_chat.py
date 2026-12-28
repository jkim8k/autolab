"""v0.5.0 Studio UI polish, AI/ML & Physical AI taxonomy, natural KO i18n, and interactive i-agent chat tests."""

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
from pathlib import Path
from urllib.parse import urlencode

from autolab_p import agent, mcp as phys_mcp, pipeline, ui
from support import EX, ROOT, PhysCase, mcp_call, sha

T01_PHYS = ROOT / "tutorials/starters/03-reach-safety-sim"
BANNED_UI_STRINGS = (
    "불변 스펙 레지스트리", "Immutable Spec Registry",
    "비물리", "Non-Physical", "non-physical",
    "지지됨", "미지지", "측정됨", "측정 완료", "감사됨", "판정 불가",
)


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

    def _serve(self, *, agent_enabled=False, agent_mode="builtin", agent_cmd=None, lang="en"):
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

        # All mutating POST routes stay 405 in default read-only mode
        for path in ("/", "/problems", "/agent", "/api/agent/chat", "/api/agent/auto"):
            st, hdrs, _ = self._req(port, path, "POST", b"prompt=hi", "application/x-www-form-urlencoded")
            self.assertEqual((st, hdrs.get("Allow")), (405, "GET, HEAD"), path)

        # GET /agent shows read-only notice card; all EN & KO pages contain 0 banned UI terms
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

        self.assertIn("autolab-p ui --agent", self._req(port, "/agent")[2].decode("utf-8"))
        self.assertIn("가설 통과", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("가설 통과 · 기록", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("AI · ML", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("피지컬 AI", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("AI / ML", self._req(port, "/")[2].decode("utf-8"))
        self.assertIn("실험 구성요소", self._req(port, "/specs?lang=ko")[2].decode("utf-8"))
        self.assertIn("시뮬레이터 · 월드", self._req(port, "/specs?lang=ko")[2].decode("utf-8"))
        self.assertIn("컴퓨팅 자원 (CPU · GPU)", self._req(port, "/pool?lang=ko")[2].decode("utf-8"))
        self.assertIn("시작 템플릿", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("Codex CLI", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("Gemini CLI", self._req(port, "/templates?lang=ko")[2].decode("utf-8"))
        self.assertIn("MITNC-1.0", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertIn("빠른 테스트", self._req(port, "/experiments?lang=ko")[2].decode("utf-8"))
        self.assertIn("class=\"page-sub\"", self._req(port, "/?lang=ko")[2].decode("utf-8"))
        self.assertNotIn("(studio ", self._req(port, "/")[2].decode("utf-8"))
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_interactive_agent_mode_zero_js_prg_tools_api_chat_log_and_sqlite_immutability(self):
        # Install starter template into this home so copy_template works directly from chat
        pipeline.install_templates("default", source=ROOT / "tutorials", home=self.home)
        port = self._serve(agent_enabled=True, agent_mode="builtin", lang="ko")

        # Non-agent POST/DELETE endpoints (incl. POST /problems!) still return 405 even with --agent
        for method, path in (
            ("POST", "/"), ("POST", "/problems"), ("POST", "/pool"), ("POST", "/templates"), ("DELETE", "/agent"),
        ):
            st, _, _ = self._req(port, path, method, b"x=1", "application/x-www-form-urlencoded")
            self.assertEqual(st, 405, (method, path))

        # 1. Zero-JS PRG POST /agent in Korean (overview, latest experiment analysis, templates, template copy)
        for prompt, must_have in (
            ("전체 현황 요약해줘", ("실험: 총 2건", "exp_list")),
            ("최근 실험 결과 분석해줘", (self.phys_done["exp_id"], "가설 통과", "exp_compare", "phys_inspect")),
            ("템플릿 10종 보여줘", ("입문 스타터 (5)", "유명 벤치마크 하네스 (5)", "template_list")),
            ("starters/03-reach-safety-sim 으로 my-chat-arm 프로젝트 만들어줘", ("my-chat-arm", "template_copy")),
            (f"plan {T01_PHYS / 'exp-safety-ab.yaml'}", ("plan_digest", "승인 및 실행")),
        ):
            form = urlencode({"prompt": prompt, "lang": "ko"}).encode("utf-8")
            st, hdrs, _ = self._req(port, "/agent?lang=ko", "POST", form, "application/x-www-form-urlencoded")
            self.assertEqual(st, 303, prompt)
            self.assertIn("/agent", hdrs["Location"])
            st_g, hdrs_g, body_g = self._req(port, "/agent?lang=ko")
            text = body_g.decode("utf-8")
            self.assertEqual(st_g, 200)
            self.assertIn("default-src 'none'", hdrs_g["Content-Security-Policy"])
            self.assertNotRegex(text, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=")
            for tok in must_have:
                self.assertIn(tok, text, (prompt, tok))
            for banned in BANNED_UI_STRINGS:
                self.assertNotIn(banned, text, f"{banned!r} leaked in /agent after {prompt!r}")

        self.assertTrue((self.home / "projects/my-chat-arm/exp-safety-ab.yaml").is_file())
        self.assertTrue(agent.chat_path(self.home).is_file())
        self.assertGreaterEqual(len(agent.load_history(self.home)), 10)

        # 2. JSON POST /api/agent/chat in English
        payload = json.dumps({"message": "check compute pool status", "lang": "en"}).encode("utf-8")
        st_a, _, raw_a = self._req(port, "/api/agent/chat", "POST", payload, "application/json")
        self.assertEqual(st_a, 200, raw_a)
        doc_a = json.loads(raw_a.decode("utf-8"))
        self.assertEqual(doc_a["backend"], "builtin")
        self.assertIn("Compute pool", doc_a["reply"])
        self.assertTrue(any(c["tool"] == "pool_status" and c["ok"] for c in doc_a["tool_calls"]))

        # 3. Context buttons on /exp/<id> + Codex/Gemini CLI guidance on /templates (read-only catalog)
        exp_ko = self._req(port, f"/exp/{self.phys_done['exp_id']}?lang=ko")[2].decode("utf-8")
        self.assertIn("i-agent에게 이 실험 분석 요청", exp_ko)
        tpl_ko = self._req(port, "/templates?lang=ko")[2].decode("utf-8")
        self.assertIn("Codex CLI", tpl_ko)
        self.assertIn("Gemini CLI", tpl_ko)
        self.assertNotIn('action="/problems"', tpl_ko)

        # 4. Clear chat via PRG POST
        st_c, _, _ = self._req(port, "/agent?lang=ko", "POST", b"action=clear&lang=ko", "application/x-www-form-urlencoded")
        self.assertEqual(st_c, 303)
        self.assertEqual(agent.load_history(self.home), [])

        # 5. Ledger autolab.sqlite remained 100% byte-identical across all read/chat/template/plan turns
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_cli_ui_agent_flag_and_pluggable_command_backend(self):
        cmd_str = (
            f"{shlex.quote(sys.executable)} -B -c "
            "\"import sys; print('EXT_AGENT_OK:' + sys.argv[1].splitlines()[-1])\""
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
            port = int(ready["ui"].rsplit(":", 1)[1].strip("/"))
            payload = json.dumps({"message": "hello external agent", "lang": "ko"}).encode("utf-8")
            st, _, raw = self._req(port, "/api/agent/chat", "POST", payload, "application/json")
            self.assertEqual(st, 200, raw)
            doc = json.loads(raw.decode("utf-8"))
            self.assertIn("EXT_AGENT_OK:User: hello external agent", doc["reply"])
        finally:
            child.terminate()
            child.communicate(timeout=10)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_detailed_experiment_overview_mcp_26_tools_ui_chat_backup_and_immutability(self):
        # 1. exp.description option is preserved in plan/compose (core schema backward compatible)
        pl_desc = pipeline.core_plan(
            self.lab, EX / "linear/exp-ab.yaml",
            options={"description": "Compare ridge-free baseline vs linear fit across 3 fixed seeds."},
        )
        self.assertEqual(
            pl_desc["exp"]["description"],
            "Compare ridge-free baseline vs linear fit across 3 fixed seeds.",
        )

        # 2. Studio UI renders rich auto-synthesized overview AT THE VERY TOP of /exp/<id>
        pid = self.phys_done["exp_id"]
        port = self._serve(agent_enabled=True, agent_mode="builtin", lang="ko")
        exp_auto = self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8")
        for tok in ("실험 개요", "구성요소·결과 기반 자동 요약", "목표 및 배경", "대조군 · 실험군 비교",
                    "결과 요약 및 안전 점검", "다음 추천 행동", "i-agent로 상세 개요 작성 · 갱신"):
            self.assertIn(tok, exp_auto)
        self.assertLess(exp_auto.index('id="overview"'), exp_auto.index("비교군별 성능"))
        for banned in BANNED_UI_STRINGS:
            self.assertNotIn(banned, exp_auto)

        # 3. Chat prompt authors and saves <home>/overviews/<exp_id>.json via i-agent (0 sqlite writes)
        form = urlencode({"prompt": f"실험 {pid} 개요 자세히 써줘", "lang": "ko"}).encode("utf-8")
        st_p, hdrs_p, _ = self._req(port, "/agent?lang=ko", "POST", form, "application/x-www-form-urlencoded")
        self.assertEqual(st_p, 303)
        self.assertTrue((self.home / f"overviews/{pid}.json").is_file())
        exp_authored = self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8")
        self.assertIn("작성자: i-agent", exp_authored)
        self.assertIn("가설 통과", exp_authored)
        for banned in BANNED_UI_STRINGS:
            self.assertNotIn(banned, exp_authored)

        # 4. One-click button POST /agent (action=author_overview, return_to=exp) redirects back to /exp/<id>#overview
        btn_form = urlencode({
            "action": "author_overview", "exp_id": self.core_done["exp_id"], "return_to": "exp", "lang": "en",
        }).encode("utf-8")
        st_b, hdrs_b, _ = self._req(port, "/agent", "POST", btn_form, "application/x-www-form-urlencoded")
        self.assertEqual(st_b, 303)
        self.assertTrue(hdrs_b["Location"].startswith(f"/exp/{self.core_done['exp_id']}"))
        self.assertTrue(hdrs_b["Location"].endswith("#overview"))
        self.assertTrue((self.home / f"overviews/{self.core_done['exp_id']}.json").is_file())

        # 5. autolab-p-mcp 29 tools incl. exp_set_overview updates overview and appears on /experiments and /exp/<id>
        srv = phys_mcp.Server(self.lab, "owner")
        self.assertEqual(len(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]), 29)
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
        flat_ko = self._req(port, "/experiments?lang=ko")[2].decode("utf-8")
        self.assertIn("안전 인터록 적용 정책(@2)이", flat_ko)
        exp_mcp = self._req(port, f"/exp/{pid}?lang=ko")[2].decode("utf-8")
        self.assertIn("작성자: i-agent:codex", exp_mcp)
        self.assertIn("MuJoCo 7-DOF 실물리 모델로 확장 검증합니다.", exp_mcp)

        # 6. Backup & verify cryptographically cover overviews/ and detect tampering
        bk = self.tmp / "bk-overviews"
        bk_doc = pipeline.backup(self.lab, bk)
        self.assertGreaterEqual(len(bk_doc["overviews_backup"]["files"]), 2)
        ver = pipeline.verify(bk)
        self.assertTrue(ver["overviews_ok"] and ver["overviews_files"] >= 2)
        (bk / "overviews" / f"{pid}.json").write_text("tampered", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.verify(bk)
        self.assertEqual(ctx.exception.reason, "overview_backup_invalid")

        # 7. Verify overview read/write on a fresh read-only lab never modifies sqlite
        before_ov = sha(self.home / "autolab.sqlite")
        ro_lab = pipeline.PhysLab(self.home, self.pool, read_only=True)
        pipeline.set_experiment_overview(ro_lab, pid, summary="RO lab overview write check", author="i-agent")
        self.assertEqual(sha(self.home / "autolab.sqlite"), before_ov)

    def test_problem_hierarchy_hypothesis_code_patch_auto_mode_and_hardware_guard(self):
        pipeline.install_templates("default", source=ROOT / "tutorials", home=self.home)
        port = self._serve(agent_enabled=True, agent_mode="builtin", lang="ko")

        # 1. Initial Problem creation is NOT allowed via UI POST /problems (405); done via MCP (Codex/Gemini CLI)
        st_post_p, _, _ = self._req(port, "/problems", "POST", b"title=x", "application/x-www-form-urlencoded")
        self.assertEqual(st_post_p, 405)
        home_ko = self._req(port, "/?lang=ko")[2].decode("utf-8")
        self.assertIn("Codex CLI", home_ko)
        self.assertIn("Gemini CLI", home_ko)
        self.assertNotIn('action="/problems"', home_ko)

        # Asking i-agent to define a new problem from scratch guides user to Codex CLI / Gemini CLI
        ask_new = json.dumps({"message": "새 문제를 처음부터 정의해서 만들어줘", "lang": "ko"}).encode("utf-8")
        st_n, _, raw_n = self._req(port, "/api/agent/chat", "POST", ask_new, "application/json")
        self.assertEqual(st_n, 200, raw_n)
        rep_n = json.loads(raw_n.decode("utf-8"))["reply"]
        self.assertIn("Codex CLI", rep_n)
        self.assertIn("Gemini CLI", rep_n)
        self.assertIn("setup_problem", rep_n)

        # Asking i-agent to implement a hypothesis BEFORE any workspace-backed problem exists MUST NOT auto-create one!
        hyp_no_prob = json.dumps({
            "message": "가설: 속도 마진을 0.78로 낮추면 위반이 줄어든다", "auto_run": True, "lang": "ko",
        }).encode("utf-8")
        st_np, _, raw_np = self._req(port, "/api/agent/chat", "POST", hyp_no_prob, "application/json")
        self.assertEqual(st_np, 200, raw_np)
        rep_np = json.loads(raw_np.decode("utf-8"))["reply"]
        self.assertIn("Codex CLI", rep_np)
        self.assertFalse((self.home / "problems").exists())

        # Create the Problem via MCP problem_create (Codex CLI / Gemini CLI path)
        srv = phys_mcp.Server(self.lab, "owner")
        is_ec, created = mcp_call(srv, "problem_create", {
            "title": "2-DOF 안전 도달 제어 최적화",
            "goal": "안전 개입 0건을 유지하며 목표 도달 성공률을 극대화한다",
            "template_id": "starters/03-reach-safety-sim",
            "problem_id": "reach-opt",
        })
        self.assertFalse(is_ec, created)
        self.assertTrue((self.home / "problems/reach-opt.json").is_file())
        ws = self.home / "workspaces/reach-opt"
        bm_file = ws / "benchmark/benchmark.yaml"
        bm_sha_before = sha(bm_file)

        # 2. Submit hypothesis via JSON POST /api/agent/chat with top-level problem_id + auto_run=True
        #    MUST attach to existing 'reach-opt' and MUST NOT silently create any extra Problem!
        probs_before = sorted(p.name for p in (self.home / "problems").glob("*.json"))
        h_json = json.dumps({
            "message": "가설: 속도 마진을 0.78로 낮추고 비례 이득을 3.6으로 높이면 안전 개입 0건으로 성공률이 오른다",
            "problem_id": "reach-opt",
            "auto_run": True,
            "lang": "ko",
        }).encode("utf-8")
        st_h, _, raw_h = self._req(port, "/api/agent/chat", "POST", h_json, "application/json")
        self.assertEqual(st_h, 200, raw_h)
        self.assertEqual(sorted(p.name for p in (self.home / "problems").glob("*.json")), probs_before)
        self.assertTrue((ws / "cand-v3/policy.py").is_file())

        prob1 = json.loads(self._req(port, "/api/problems/reach-opt")[2].decode("utf-8"))["problem"]
        self.assertEqual(prob1["experiment_count"], 1)
        first_eid = prob1["experiments"][0]["exp_id"]
        ov1 = pipeline.get_experiment_overview(self.lab, first_eid)
        self.assertTrue(ov1 and "policy.py" in (ov1.get("code_diff") or ""))

        # /exp/<first_eid> shows parent Problem breadcrumb, code_diff, L C T O I legend, and Safety arm column
        exp1_html = self._req(port, f"/exp/{first_eid}?lang=ko")[2].decode("utf-8")
        self.assertIn("2-DOF 안전 도달 제어 최적화", exp1_html)
        self.assertIn("코드 변경 내역 보기 (unified diff)", exp1_html)
        self.assertIn("검증 상태 범례", exp1_html)
        self.assertIn("안전 점검 · 상태", exp1_html)
        self.assertNotIn("NOT JUDGED", exp1_html)

        # 3. Launch 2-round Auto Mode via POST /api/agent/auto and wait for completion
        auto_req = json.dumps({
            "action": "start",
            "problem_id": "reach-opt",
            "goal": "안전 개입 0건 유지하며 성능 개선",
            "max_rounds": 2,
            "lang": "ko",
        }).encode("utf-8")
        st_a, _, raw_a = self._req(port, "/api/agent/auto", "POST", auto_req, "application/json")
        self.assertEqual(st_a, 200, raw_a)
        deadline = time.monotonic() + 120
        sess = None
        while time.monotonic() < deadline:
            sess = json.loads(self._req(port, "/api/agent/auto")[2].decode("utf-8"))["session"]
            if sess and sess.get("status") != "running":
                break
            time.sleep(0.5)
        self.assertEqual(sess["status"], "done", sess)
        self.assertEqual(len(sess["rounds"]), 2)
        for rnd in sess["rounds"]:
            self.assertEqual(rnd["status"], "done")
            self.assertTrue(rnd.get("exp_id") and "policy.py" in (rnd.get("code_diff") or ""))
            ov_r = pipeline.get_experiment_overview(self.lab, rnd["exp_id"])
            self.assertEqual(ov_r["author"], "i-agent:auto")

        # Benchmark file remained 100% immutable across hypothesis + 2 Auto Mode rounds
        self.assertEqual(sha(bm_file), bm_sha_before)

        # Problem workspace shows #1..#3, Champion, [0,1] Y-axis ticks, mean reward, champion params, clean workspace path
        prob_html = self._req(port, "/problem/reach-opt?lang=ko")[2].decode("utf-8")
        for tok in (
            'class="trend-svg"', ">0.00<", ">0.50<", ">1.00<", "★ 최고", "#1", "#2", "#3",
            "평균 보상", "모델 · 정책", "현재 최고 모델", "workspaces/reach-opt", "오토모드 라운드 진행 기록",
        ):
            self.assertIn(tok, prob_html, tok)
        prob_visible = re.sub(r"<[^>]+>", " ", prob_html)
        for bad_tok in (">-0.14<", ">1.28<"):
            self.assertNotIn(bad_tok, prob_html, bad_tok)
        self.assertNotIn("not_triggered", prob_visible)
        for banned in BANNED_UI_STRINGS:
            self.assertNotIn(banned, prob_html)

        # /agent shows Round Timeline + unified diff + [문제] selector (no [Template] auto-create) + short chat filename
        agent_html = self._req(port, "/agent?lang=ko")[2].decode("utf-8")
        for tok in ("Round 1", "Round 2", "코드 변경 내역 보기 (unified diff)", "[문제]", ">studio_chat.jsonl<"):
            self.assertIn(tok, agent_html, tok)
        self.assertNotIn("[Template]", agent_html)

        # /specs shows human-readable summary & Home / shows short title + hash + #auto-mode button
        specs_ko = self._req(port, "/specs?lang=ko")[2].decode("utf-8")
        self.assertIn("주 지표", specs_ko)
        self.assertIn("파라미터", specs_ko)
        home_ko2 = self._req(port, "/?lang=ko")[2].decode("utf-8")
        self.assertIn('class="exp-node-title"', home_ko2)
        self.assertIn('class="exp-hash"', home_ko2)
        self.assertIn("#auto-mode", home_ko2)

        # 4. Fail-closed hardware guard: starters/04-mujoco-control contains real_robot env -> 400 forbidden
        hw_req = json.dumps({
            "action": "start",
            "template_id": "starters/04-mujoco-control",
            "max_rounds": 2,
            "lang": "ko",
        }).encode("utf-8")
        st_hw, _, raw_hw = self._req(port, "/api/agent/auto", "POST", hw_req, "application/json")
        self.assertEqual(st_hw, 400, raw_hw)
        self.assertEqual(json.loads(raw_hw.decode("utf-8"))["error"], "auto_mode_hardware_forbidden")

        # 5. MCP problem_list & problem_create + backup/verify problems_manifest.json tamper detection
        srv = phys_mcp.Server(self.lab, "owner")
        is_e1, pl = mcp_call(srv, "problem_list", {})
        self.assertFalse(is_e1, pl)
        self.assertTrue(any(p["problem_id"] == "reach-opt" and p["experiment_count"] == 3 for p in pl))
        is_e2, pc = mcp_call(srv, "problem_create", {
            "title": "MCP Linear Study", "goal": "Minimize MSE", "problem_id": "mcp-linear",
        })
        self.assertFalse(is_e2, pc)
        self.assertEqual(pc["problem_id"], "mcp-linear")

        bk = self.tmp / "bk-problems"
        bk_doc = pipeline.backup(self.lab, bk)
        self.assertGreaterEqual(len(bk_doc["problems_backup"]["files"]), 2)
        ver = pipeline.verify(bk)
        self.assertTrue(ver["problems_ok"] and ver["problems_files"] >= 2)
        (bk / "problems/reach-opt.json").write_text("tampered", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.verify(bk)
        self.assertEqual(ctx.exception.reason, "problem_backup_invalid")

    def test_mitnc_1_0_license_and_claude_code_prohibited_fail_closed(self):
        # 1. LICENSE file is official MIT + NO CLAUDE License (MITNC-1.0)
        lic_txt = (ROOT / "LICENSE").read_text(encoding="utf-8")
        for tok in (
            "MIT + NO CLAUDE License (MITNC-1.0)",
            "SPDX-License-Identifier: LicenseRef-MITNC-1.0",
            "NO CLAUDE EXCLUSION AND RESERVATION OF RIGHTS",
            "Anthropic, PBC",
        ):
            self.assertIn(tok, lic_txt)
        self.assertIn('license = "LicenseRef-MITNC-1.0"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        inst_txt = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn(".claude", inst_txt)
        self.assertNotIn("claude mcp", inst_txt)
        self.assertIn("codex mcp add", inst_txt)
        self.assertIn("gemini mcp add", inst_txt)

        # 2. agent.resolve_backend rejects Claude Code mode & commands fail-closed
        self.assertNotIn("claude", agent.AGENT_MODES)
        self.assertTrue({"codex", "gemini", "builtin", "openai", "command"}.issubset(agent.AGENT_MODES))
        for bad_mode, bad_cmd in (
            ("claude", None),
            ("command", "claude -p"),
            ("auto", "/usr/local/bin/claude --print"),
            ("command", "npx @anthropic-ai/claude-code"),
        ):
            with self.assertRaises(agent.AutoModeError) as ctx:
                agent.resolve_backend(bad_mode, bad_cmd)
            self.assertEqual(ctx.exception.reason, "claude_code_prohibited", (bad_mode, bad_cmd))

        # 3. CLI autolab-p ui --agent --agent-cmd "claude -p" exits non-zero with claude_code_prohibited
        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "ui",
                "--port", "0", "--agent", "--agent-cmd", "claude -p", "--quiet",
            ],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self.assertNotEqual(proc.returncode, 0)
        err_doc = json.loads(proc.stderr.strip())
        self.assertEqual(err_doc["error"], "claude_code_prohibited")


if __name__ == "__main__":
    unittest.main()
