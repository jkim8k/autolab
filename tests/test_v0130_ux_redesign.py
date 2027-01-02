"""AutoLab Wave UX1 Studio UI v5.0 user-centered UX overhaul regression suite (UX-1 through UX-8)."""

from __future__ import annotations

import json
import re
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from autolab_chimera import demo as chimera_demo, ui_view as chimera_ui
from autolab_p import pipeline, ui, ui_agent_view, ui_charts, ui_common, ui_detail, ui_v08, ui_views
from support import ROOT, job_python, local_node, pool_doc, write_yaml

_UNSAFE_HTML_RE = re.compile(r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:")


class StudioV50UxRedesignTests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-ux1-", dir="/var/tmp")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.pool = write_yaml(
            self.home / "pool.yaml",
            pool_doc("local", [local_node(self.tmp / "node", python=job_python())]),
        )
        self.lab = pipeline.PhysLab(self.home, self.pool)

    def _start_server(self, home: Path, pool: Path | None = None, *, manage: bool = False):
        ro_lab = pipeline.PhysLab(home, pool, read_only=True, allow_missing=True)
        srv = ui.server(ro_lab, "127.0.0.1", 0, manage_enabled=manage)
        thr = threading.Thread(target=srv.serve_forever, daemon=True)
        thr.start()

        def _cleanup() -> None:
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=5)

        self.addCleanup(_cleanup)
        return srv, srv.server_address[1]

    def _req(
        self, port: int, method: str, path: str, *, body: bytes = b"", headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, {k: v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def test_ux1_home_3sec_card_short_pin_latest_3_and_neutral_completed_budget(self) -> None:
        exps = [
            {
                "index": i, "exp_id": f"exp-long-name-{i:02d}-aabbccdd",
                "display_title": f"Round {i} tuning", "score": 0.7 + i * 0.05,
                "verdict": "supported", "is_champion": i == 5, "score_is_delta": False,
            }
            for i in range(1, 6)
        ]
        prob = {
            "problem_id": "p-home-ux1", "title": "Home Scan Problem", "goal": "Reach high score cleanly",
            "domain": "physical", "experiment_count": 5,
            "benchmark_pin": "very-long-benchmark-identifier-suite@1",
            "environment_pin": "hidden-world-env@1",
            "approved_baseline": "very-long-problem-prefix-executor-harness@3",
            "best_dev_candidate": "very-long-problem-prefix-executor-harness@5",
            "next_parent": "very-long-problem-prefix-executor-harness@3",
            "champion": {"index": 5, "score": 0.95, "score_is_delta": False, "executor": "p-exec@5"},
            "experiments": exps,
        }
        data = {
            "home": "/fake/home", "ledger_initialized": True, "pool_cfg": {"nodes": []},
            "all_problems": [prob], "problems": [prob],
            "resume_cards": [{
                "problem_id": "p-home-ux1", "state": "done",
                "budget": {"total_seconds": 3600, "remaining_seconds": 0, "exhausted": True},
            }],
            "attention_failures": [], "q": "", "domain": None,
        }
        _, html_en, _, _ = ui_views.render_problems(data, lang="en")
        self.assertIsNone(_UNSAFE_HTML_RE.search(html_en))
        # 2-col KPI strip (no Next Parent, no environment_pin on Home card)
        self.assertIn('class="prob-kpis prob-kpis-2 prob-pointers"', html_en)
        self.assertNotIn("Next Parent", html_en)
        self.assertNotIn("hidden-world-env@1", html_en)
        # Shortened pin with full pin in title attribute
        self.assertIn('class="pin-short"', html_en)
        self.assertIn('title="very-long-problem-prefix-executor-harness@3"', html_en)
        # Latest 3 experiments only (#3, #4, #5) + "+ 2 more experiments"
        self.assertIn("+ 2 more experiments", html_en)
        self.assertIn("#3", html_en)
        self.assertIn("#5", html_en)
        self.assertNotIn("exp-long-name-01-aabbccdd", html_en)
        self.assertNotIn("exp-long-name-02-aabbccdd", html_en)
        # Completed problem budget stays calm neutral gray, NOT red .b.bad
        self.assertIn('class="budget-muted"', html_en)
        self.assertNotIn('<span class="b bad">0/3600s</span>', html_en)

        # Active (non-completed) truly exhausted problem DOES render .b.bad
        bad_bgt = ui_v08.fmt_budget(
            {"total_seconds": 3600, "remaining_seconds": 0, "exhausted": True}, "en", completed=False,
        )
        self.assertIn('class="b bad"', bad_bgt)

    def test_ux2_problem_dedup_hypothesis_titles_auto_yaxis_and_unified_toolbar(self) -> None:
        # Auto y-axis tight scaling on subtle range [0.887, 0.891] -> 3-decimal ticks, NOT 0.00..1.00
        svg_tight = ui_charts.problem_trend_chart(
            {
                "metric": "composite_score",
                "experiments": [
                    {"index": 1, "exp_id": "e1", "score": 0.887, "verdict": "supported", "is_champion": False},
                    {"index": 2, "exp_id": "e2", "score": 0.891, "verdict": "supported", "is_champion": True},
                ],
            },
            lang="en",
        )
        self.assertIn('class="trend-svg"', svg_tight)
        self.assertNotIn(">0.00<", svg_tight)
        self.assertIn(">0.886<", svg_tight)
        self.assertIn(">0.889<", svg_tight)
        self.assertIn(">0.892<", svg_tight)

        # Single-point & equal-point safety (no ZeroDivisionError, valid SVG)
        svg_one = ui_charts.problem_trend_chart(
            {
                "metric": "success_rate",
                "experiments": [{"index": 1, "exp_id": "e1", "score": 1.0, "verdict": "measured", "is_champion": True}],
            },
            lang="ko",
        )
        self.assertIn('class="trend-svg"', svg_one)
        self.assertIn(">1.000<", svg_one)

        # Decisions tab has ZERO duplicate roles-grid; Overview tab uses hypothesis-first titles + 1-line .exp-toolbar
        prob = {
            "problem_id": "p-ux2", "title": "Problem UX2", "goal": "Goal", "domain": "non_physical",
            "metric": "score", "higher_is_better": True, "experiment_count": 2,
            "approved_baseline": "p-ux2-exec@2", "best_dev_candidate": "p-ux2-exec@3", "next_parent": "p-ux2-exec@2",
            "experiments": [
                {
                    "index": 1, "exp_id": "exp-ux2-11112222", "display_title": "Baseline evaluation",
                    "hypothesis": "Baseline evaluation", "score": 0.80, "verdict": "measured", "runs": 2,
                },
                {
                    "index": 2, "exp_id": "exp-ux2-33334444", "display_title": "Enable regression guard",
                    "hypothesis": "Enable regression guard", "score": 0.92, "verdict": "supported",
                    "is_champion": True, "runs": 2,
                },
            ],
        }
        _, ov_html, _, _ = ui_views.render_problem(
            {"problem": prob, "active_tab": "overview", "decisions": []}, lang="en",
        )
        self.assertIn('class="exp-toolbar"', ov_html)
        self.assertIn('class="exp-primary-title">Enable regression guard</b>', ov_html)
        self.assertIn('class="exp-id-badge" title="exp-ux2-33334444">#2 · 33334444</span>', ov_html)

        _, dec_html, _, _ = ui_views.render_problem(
            {"problem": prob, "active_tab": "decisions", "decisions": []}, lang="en",
        )
        self.assertIn('class="pointer-strip"', dec_html)
        self.assertNotIn('class="roles-grid"', dec_html)

    def test_ux3_exp_detail_decision_order_failure_collapse_and_human_h1(self) -> None:
        def _make_exp_data(fail_count: int) -> dict:
            fails = [
                {"slot": "cand/0", "id": f"case-{i}", "split": "dev", "detail": "mismatch", "run_id": "run-01"}
                for i in range(1, fail_count + 1)
            ]
            return {
                "exp_id": "exp-ux3-aabbccdd",
                "status": {"state": "done", "plan_digest": "abcd1234", "slots": [{"slot": "cand/0", "runs": []}]},
                "compare": {
                    "verdict": "supported", "tier": "smoke",
                    "criteria": {"metric": "composite_score", "compare": "cand - base"},
                    "delta": {"mean": 0.12, "n": 2, "interval": {"kind": "t", "low": 0.05, "high": 0.19}},
                    "arms": {
                        "base": {"mean": 0.70, "values": {"1": 0.69, "2": 0.71}, "tiers": ["smoke"]},
                        "cand": {"mean": 0.82, "values": {"1": 0.81, "2": 0.83}, "tiers": ["smoke"]},
                    },
                    "problems": [],
                },
                "review": {"verdict": "improved", "metrics": []},
                "trace": {"specs": {"runtime": "rt@1"}, "conclusion": {}, "reused": []},
                "physical": {
                    "environments": {"env@1": "deadbeef"}, "interventions": ["not_triggered"],
                    "total_episodes": 4, "total_violations": 0,
                    "runs": [{
                        "slot": "cand/0", "run_id": "run-01", "intervention": "not_triggered",
                        "safety": {"violation_count": 0, "steps_checked": 10},
                        "episodes": {"count": 4, "success_rate": 0.9, "mean_reward": 0.8},
                        "artifacts": ["trajectory.svg"],
                    }],
                },
                "rows": [{"slot": "cand/0", "run_id": "run-01", "stage": "eval", "state": "ended", "label": "ok"}],
                "overview": {"summary": "Subgoal verification improved obstacle clearance cleanly"},
                "problem": {"problem_id": "p1", "title": "P1", "exp_index": 3, "experiment_count": 4},
                "secondary_by_arm": {"base": {"latency_ms": 12.0}, "cand": {"latency_ms": 10.5}},
                "drilldown": {
                    "total_evaluated": 20, "total_failures": fail_count, "failures": fails,
                    "showing_start": 1, "showing_end": fail_count,
                },
                "case_diff": {"counts": {"improvements": 4, "regressions": 0, "persistent_failures": fail_count}},
                "failure_arms": {"base": {"total_cases": 20}, "cand": {"total_cases": 20}},
            }

        title_3, body_3, _, _ = ui_detail.render_exp(_make_exp_data(3), lang="en")
        self.assertIn("Subgoal verification improved obstacle clearance cleanly", title_3)
        self.assertIn("(#3 · aabbccdd)", title_3)
        # 1..5 failures -> <details open>
        fail_sec_3 = body_3.split('id="failures"', 1)[1].split("</section>", 1)[0]
        self.assertIn("<details open>", fail_sec_3)
        # Decision order: Overview -> Arms -> Secondary -> Failures -> Safety -> Trajectories -> Run History
        idx_ov = body_3.index('id="overview"')
        idx_arms = body_3.index("Arm Comparison:")
        idx_sec = body_3.index("Secondary Metrics")
        idx_fail = body_3.index('id="failures"')
        idx_phys = body_3.index("Simulation &amp; Safety Details")
        idx_traj = body_3.index("Trajectory Gallery (1)")
        idx_runs = body_3.index("Run History (1)")
        self.assertTrue(idx_ov < idx_arms < idx_sec < idx_fail < idx_phys < idx_traj < idx_runs)

        # >= 6 failures -> collapsed <details> (NOT open) while .diff-strip stays visible
        _, body_8, _, _ = ui_detail.render_exp(_make_exp_data(8), lang="en")
        fail_sec_8 = body_8.split('id="failures"', 1)[1].split("</section>", 1)[0]
        self.assertIn('class="diff-strip"', fail_sec_8)
        self.assertNotIn("<details open>", fail_sec_8)
        self.assertIn("<details><summary>", fail_sec_8)

    def test_ux4_compare_collapses_identical_cases(self) -> None:
        all_same = [
            {"case_id": f"c{i}", "baseline_passed": True, "candidate_passed": True, "candidate_detail": "ok"}
            for i in range(1, 5)
        ]
        html_same = ui_v08.render_compare_review_and_regressions(
            None, False, [], all_same, [], "p1", "ea", "eb", lang="en",
        )
        self.assertIn("All 4 cases identical · 0 regressions", html_same)
        self.assertIn('class="cases-fold"', html_same)
        self.assertIn("Expand all 4 cases", html_same)

        html_same_ko = ui_v08.render_compare_review_and_regressions(
            None, False, [], all_same, [], "p1", "ea", "eb", lang="ko",
        )
        self.assertIn("전체 4건 결과 동일 · 회귀 0건", html_same_ko)
        self.assertIn('class="cases-fold"', html_same_ko)

        # When a regression exists, keep cases expanded (no .cases-fold)
        with_reg = [
            {"case_id": "c1", "baseline_passed": True, "candidate_passed": False, "candidate_detail": "fail"},
        ]
        html_reg = ui_v08.render_compare_review_and_regressions(
            None, False, with_reg, with_reg, [], "p1", "ea", "eb", lang="en",
        )
        self.assertNotIn('class="cases-fold"', html_reg)

    def test_ux5_agent_top_composer_and_reverse_chronological_timeline(self) -> None:
        data = {
            "agent_enabled": True,
            "backend_info": {"connected": True, "label": "Codex CLI"},
            "csrf_token": "tok123",
            "workspace_problems": [{"problem_id": "p1", "title": "P1"}],
            "history": [
                {"role": "user", "text": "FIRST_OLD_MESSAGE", "ts": 1000},
                {"role": "assistant", "text": "SECOND_NEWEST_REPLY", "ts": 1005},
            ],
            "auto_session": {
                "status": "done", "problem_id": "p1", "problem_title": "P1",
                "current_round": 2, "max_rounds": 2,
                "rounds": [
                    {"round": 1, "status": "done", "analysis": "R1_ANALYSIS", "hypothesis": "R1_HYP"},
                    {"round": 2, "status": "done", "analysis": "R2_ANALYSIS", "hypothesis": "R2_HYP"},
                ],
            },
        }
        _, html_ag, _, _ = ui_agent_view.render_agent(data, lang="en")
        self.assertIsNone(_UNSAFE_HTML_RE.search(html_ag))
        # Composer & quick prompts appear ABOVE the chat thread
        self.assertLess(html_ag.index('class="chat-form"'), html_ag.index('class="chat-thread"'))
        self.assertLess(html_ag.index('class="quick-prompts"'), html_ag.index('class="chat-thread"'))
        # Reverse chronological chat messages (newest first with id="latest")
        self.assertLess(html_ag.index("SECOND_NEWEST_REPLY"), html_ag.index("FIRST_OLD_MESSAGE"))
        self.assertIn('class="msg assistant" id="latest"', html_ag)
        # Reverse chronological Auto Mode rounds (Round 2 before Round 1)
        self.assertLess(html_ag.index("R2_ANALYSIS"), html_ag.index("R1_ANALYSIS"))

    def test_ux6_templates_one_click_setup_csrf_origin_ro405_and_rec_badges(self) -> None:
        pipeline.install_templates(["default", "starters/01-linear-ab"], source=ROOT / "tutorials", home=self.home)

        # 1. Read-only mode: POST /templates/setup -> 405, HTML shows AI prompt & recommendation tags (no Start Now)
        _, ro_port = self._start_server(self.home, self.pool, manage=False)
        st_ro, _, body_ro = self._req(ro_port, "GET", "/templates")
        self.assertEqual(st_ro, 200)
        txt_ro = body_ro.decode("utf-8")
        self.assertIn("Tell your AI agent:", txt_ro)
        self.assertIn("Fastest · 2s", txt_ro)
        self.assertIn("Best for Agent Tuning", txt_ro)
        self.assertIn("Safety Control Starter", txt_ro)
        self.assertNotIn("/templates/setup", txt_ro)

        st_405, _, _ = self._req(
            ro_port, "POST", "/templates/setup",
            body=urlencode({"template_id": "starters/01-linear-ab"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_405, 405)

        # 2. Manage mode: shows Start Now button, enforces CSRF & Origin, rejects uninstalled, redirects 303 on valid
        srv, mg_port = self._start_server(self.home, self.pool, manage=True)
        st_mg, _, body_mg = self._req(mg_port, "GET", "/templates?lang=ko")
        self.assertEqual(st_mg, 200)
        txt_mg = body_mg.decode("utf-8")
        self.assertIn("지금 시작", txt_mg)
        self.assertIn("가장 빠름 · 2초", txt_mg)
        self.assertIn('action="/templates/setup?lang=ko"', txt_mg)

        # Bad CSRF -> 403
        st_csrf, _, _ = self._req(
            mg_port, "POST", "/templates/setup",
            body=urlencode({"template_id": "starters/01-linear-ab", "csrf_token": "wrong"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_csrf, 403)

        # Cross-origin -> 403
        st_orig, _, _ = self._req(
            mg_port, "POST", "/templates/setup",
            body=urlencode({"template_id": "starters/01-linear-ab", "csrf_token": srv.csrf_token}).encode(),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(st_orig, 403)

        # Uninstalled template -> 400 fail-closed
        st_uninst, _, raw_uninst = self._req(
            mg_port, "POST", "/templates/setup",
            body=urlencode({"template_id": "benchmarks/02-math-reasoning-harness", "csrf_token": srv.csrf_token}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_uninst, 400)
        self.assertIn(b"template_not_installed", raw_uninst)

        # Valid installed template -> 303 redirect to /problem/<id> and baseline experiment recorded!
        st_ok, hdrs_ok, _ = self._req(
            mg_port, "POST", "/templates/setup",
            body=urlencode({"template_id": "starters/01-linear-ab", "csrf_token": srv.csrf_token, "lang": "en"}).encode(),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": f"http://127.0.0.1:{mg_port}",
            },
        )
        self.assertEqual(st_ok, 303)
        loc = hdrs_ok.get("Location", "")
        self.assertTrue(loc.startswith("/problem/"), loc)
        st_prob, _, raw_prob = self._req(mg_port, "GET", f"/api/problems/{loc.split('/problem/', 1)[1]}")
        self.assertEqual(st_prob, 200)
        pdoc = json.loads(raw_prob.decode("utf-8"))["problem"]
        self.assertEqual(pdoc["experiment_count"], 1)

    def test_ux7_chimera_single_line_flow_short_pins_and_ux8_topbar_clarity(self) -> None:
        chimera_demo.run_demo(self.home, pool=self.pool)
        _, port = self._start_server(self.home, self.pool, manage=False)
        st_c, _, raw_c = self._req(port, "GET", "/chimera")
        self.assertEqual(st_c, 200)
        ch_html = raw_c.decode("utf-8")
        self.assertIn('class="pipe-flow"', ch_html)
        self.assertIn('class="pin-short"', ch_html)
        self.assertIsNone(_UNSAFE_HTML_RE.search(ch_html))
        self.assertEqual(chimera_ui.MODULE_VERSION, "1.3")

        # UX-8: Topbar shows calm mode indicator & explicit Auto-refresh label in EN & KO
        st_en, _, raw_en = self._req(port, "GET", "/")
        st_ko, _, raw_ko = self._req(port, "GET", "/?lang=ko")
        self.assertEqual((st_en, st_ko), (200, 200))
        hdr_en = raw_en.decode("utf-8").split("</header>", 1)[0]
        hdr_ko = raw_ko.decode("utf-8").split("</header>", 1)[0]
        self.assertIn('class="topbar-mode"', hdr_en)
        self.assertIn("Read-only", hdr_en)
        self.assertIn("Auto-refresh: Off", hdr_en)
        self.assertIn('class="topbar-mode"', hdr_ko)
        self.assertIn("읽기 전용", hdr_ko)
        self.assertIn("자동 갱신: 꺼짐", hdr_ko)

        # Manage mode topbar shows Manage / 관리 모드
        _, mg_port = self._start_server(self.home, self.pool, manage=True)
        hdr_mg_en = self._req(mg_port, "GET", "/")[2].decode("utf-8").split("</header>", 1)[0]
        hdr_mg_ko = self._req(mg_port, "GET", "/?lang=ko")[2].decode("utf-8").split("</header>", 1)[0]
        self.assertIn("Manage", hdr_mg_en)
        self.assertIn("관리 모드", hdr_mg_ko)

        # Studio v5.0 constants & CSS nowrap check
        self.assertEqual(ui_common.STUDIO_VERSION, "5.0")
        self.assertEqual(ui.MODULE_VERSION, "5.0")
        css = (ROOT / "autolab_p/ui_assets/style.css").read_text(encoding="utf-8")
        self.assertIn("flex-wrap: nowrap;", css)
        self.assertIn(".topbar-mode", css)
        self.assertIn(".pin-short", css)
        self.assertIn(".exp-toolbar", css)
        self.assertIn(".budget-muted", css)


if __name__ == "__main__":
    unittest.main()
