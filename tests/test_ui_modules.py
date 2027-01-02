"""Standalone pure unit tests for the 4-stage Studio UI linear pipeline (ui_common -> ui_charts -> pure ui_views -> ui_loader/ui)."""

import ast
import unittest

from autolab_p import ui_charts, ui_common
from support import ROOT


class Stage1And2PureUiPrimitivesTests(unittest.TestCase):
    """Modules 1 & 2: ui_common & ui_charts are 100% pure (zero pipeline/agent/HTTP/SQLite I/O)."""

    def test_ui_common_and_ui_charts_have_zero_pipeline_or_io_imports(self):
        for rel in ("autolab_p/ui_common.py", "autolab_p/ui_charts.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            mods = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        mods.add(node.module.split(".")[0])
                    else:
                        mods.update(a.name for a in node.names)
            for forbidden in ("pipeline", "agent", "agent_backends", "agent_sandbox", "agent_loop", "sqlite3", "http", "socket", "subprocess"):
                self.assertNotIn(forbidden, mods, (rel, mods))

    def test_ui_common_i18n_badges_csp_and_honest_ai_pill(self):
        self.assertEqual(ui_common.MODULE_VERSION, "2.2")
        self.assertEqual(ui_common.STUDIO_VERSION, "5.0")
        self.assertEqual(ui_common.tr("ko", "b_supported"), "가설 통과")
        self.assertEqual(ui_common.tr("ko", "b_measured"), "결과 기록")
        self.assertEqual(ui_common.detect_lang("ko-KR,ko;q=0.9,en;q=0.8"), "ko")
        self.assertIn("default-src 'none'", ui_common.CSP)

        html_disc = ui_common.page(
            "테스트", "<p>ok</p>", lang="ko", agent_enabled=True,
            backend_info={"connected": False, "label": "none"},
        )
        self.assertIn("AI 미연결", html_disc)
        html_conn = ui_common.page(
            "테스트", "<p>ok</p>", lang="ko", agent_enabled=True,
            backend_info={"connected": True, "label": "Codex CLI"},
        )
        self.assertIn("AI: Codex CLI", html_conn)

    def test_ui_charts_pure_svg_rendering(self):
        self.assertEqual(ui_charts.MODULE_VERSION, "1.0")
        svg_arm = ui_charts.arm_chart(
            {"base": {"mean": 0.4, "values": {"1": 0.35, "2": 0.45}}, "cand": {"mean": 0.9, "values": {"1": 0.88, "2": 0.92}}},
            "resolve_rate",
        )
        self.assertTrue(svg_arm.startswith("<svg ") and 'class="ci"' in svg_arm)
        svg_trend = ui_charts.problem_trend_chart(
            {
                "metric": "success_rate",
                "experiments": [
                    {"index": 1, "exp_id": "e1", "score": 0.5, "verdict": "supported", "is_champion": False},
                    {"index": 2, "exp_id": "e2", "score": 0.95, "verdict": "supported", "is_champion": True},
                ],
            },
            lang="ko",
        )
        self.assertIn('class="trend-svg"', svg_trend)
        self.assertIn(">0.40<", svg_trend)
        self.assertIn(">0.70<", svg_trend)
        self.assertIn(">1.00<", svg_trend)


class Stage3PureViewRenderersTests(unittest.TestCase):
    """Module 3: ui_views / ui_detail / ui_agent_view are 100% pure (ViewData) -> HTML with ZERO I/O."""

    def test_all_view_modules_have_zero_pipeline_agent_or_io_imports(self):
        for rel in (
            "autolab_p/ui_common.py", "autolab_p/ui_charts.py", "autolab_p/ui_compare.py",
            "autolab_p/ui_detail.py", "autolab_p/ui_agent_view.py", "autolab_p/ui_views.py",
        ):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            mods = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        mods.add(node.module.split(".")[0])
                    else:
                        mods.update(a.name for a in node.names)
            for forbidden in ("pipeline", "agent", "agent_backends", "agent_sandbox", "agent_loop", "sqlite3", "http", "socket", "subprocess"):
                self.assertNotIn(forbidden, mods, (rel, mods))

    def test_pure_render_functions_work_from_plain_dicts_without_lab_or_disk(self):
        from autolab_p import ui_views

        # 1. render_problems (pure dict -> HTML, zero lab/disk!)
        title, html_p, _, tab = ui_views.render_problems({
            "home": "/fake/home", "ledger_initialized": True, "pool_cfg": {"name": "demo", "nodes": []},
            "all_problems": [{
                "problem_id": "p1", "title": "Pure Problem", "goal": "Maximize score",
                "domain": "non_physical", "experiment_count": 1, "benchmark_pin": "bm@1",
                "champion": {"index": 1, "score": 0.9, "score_is_delta": False},
                "latest": {"index": 1, "score": 0.9, "verdict": "supported", "score_is_delta": False},
                "experiments": [{"index": 1, "exp_id": "exp-1", "score": 0.9, "verdict": "supported", "is_champion": True}],
            }],
            "problems": [{
                "problem_id": "p1", "title": "Pure Problem", "goal": "Maximize score",
                "domain": "non_physical", "experiment_count": 1, "benchmark_pin": "bm@1",
                "champion": {"index": 1, "score": 0.9, "score_is_delta": False},
                "latest": {"index": 1, "score": 0.9, "verdict": "supported", "score_is_delta": False},
                "experiments": [{"index": 1, "exp_id": "exp-1", "score": 0.9, "verdict": "supported", "is_champion": True}],
            }],
            "q": "", "domain": None, "agent_enabled": True,
        }, lang="ko", prop=True)
        self.assertEqual(tab, "experiments")
        self.assertIn("Pure Problem", html_p)
        self.assertIn("가설 통과", html_p)

        # 2. render_agent with running Auto Mode locks composer (pure dict -> HTML!)
        _, html_ag, _, _ = ui_views.render_agent({
            "agent_enabled": True,
            "backend_info": {"connected": True, "label": "Codex CLI"},
            "history": [],
            "auto_session": {"status": "running", "current_round": 2, "max_rounds": 3, "problem_id": "p1", "rounds": []},
            "workspace_problems": [],
            "prefill": "",
        }, lang="ko", prop=True)
        self.assertIn("AI: Codex CLI", html_ag)
        self.assertIn("일시 잠겼습니다", html_ag)
        self.assertNotIn('type="text"', html_ag)


        # 3. render_agent with disconnected backend hides dead quick prompts & chat form (P0-1)
        _, html_disc, _, _ = ui_views.render_agent({
            "agent_enabled": True,
            "backend_info": {"connected": False, "label": "none"},
            "history": [], "auto_session": None, "workspace_problems": [], "prefill": "",
        }, lang="ko", prop=True)
        self.assertNotIn("quick-prompts", html_disc)
        self.assertNotIn('class="chat-form"', html_disc)
        self.assertNotIn("kp=3.5", html_disc)
        self.assertIn("connect-card", html_disc)
        self.assertNotIn('value="clear"', html_disc)
        _, html_disc_hist, _, _ = ui_views.render_agent({
            "agent_enabled": True,
            "backend_info": {"connected": False, "label": "none"},
            "history": [{"role": "assistant", "text": "ai_backend_required"}],
            "auto_session": None, "workspace_problems": [], "prefill": "",
        }, lang="ko", prop=True)
        self.assertIn("ai_backend_required", html_disc_hist)
        self.assertIn('value="clear"', html_disc_hist)

        # 4. render_compare (pure dict -> HTML, zero lab/disk!)
        title_cmp, html_cmp, _, _ = ui_views.render_compare({
            "problem": {
                "problem_id": "p1", "title": "Pure Compare", "metric": "robodojo_score",
                "experiments": [
                    {"index": 1, "exp_id": "exp-a", "display_title": "Base"},
                    {"index": 2, "exp_id": "exp-b", "display_title": "Cand"},
                ],
            },
            "exp_a": {
                "index": 1, "exp_id": "exp-a", "score": 0.60, "verdict": "supported",
                "total_violations": 2, "tier": "smoke", "specs": {"executor": "ex@1"},
                "secondary_by_arm": {"verified": {"held_out_score": 0.40, "reach_precision": 0.55}},
                "overview": {"summary": "Baseline run"}, "saved_overview": {},
            },
            "exp_b": {
                "index": 2, "exp_id": "exp-b", "score": 0.92, "verdict": "supported",
                "total_violations": 0, "tier": "smoke", "specs": {"executor": "ex@2"},
                "secondary_by_arm": {"verified": {"held_out_score": 0.90, "reach_precision": 0.95}},
                "overview": {"summary": "Candidate run"}, "saved_overview": {"code_diff": "--- a/x.py\n+++ b/x.py\n"},
            },
            "review": {
                "verdict": "improved",
                "primary": {"key": "robodojo_score", "baseline": 0.60, "candidate": 0.92, "delta": 0.32, "direction": "max", "outcome_label": "improved"},
                "metrics": [
                    {"key": "robodojo_score", "primary": True, "baseline": 0.60, "candidate": 0.92, "delta": 0.32, "direction": "max", "outcome_label": "improved"},
                    {"key": "reach_precision", "baseline": 0.55, "candidate": 0.95, "delta": 0.40, "direction": "max", "outcome_label": "improved"},
                    {"key": "safety_violations", "baseline": 2.0, "candidate": 0.0, "delta": -2.0, "direction": "min", "outcome_label": "improved"},
                ],
                "failure_deltas": {"regressions": [], "fixed": [], "regression_count": 0, "fixed_count": 0},
                "violations": [], "warnings": [], "summary": "Improved +0.3200",
            },
        }, lang="ko", prop=True)
        self.assertIn("실험 비교", title_cmp)
        self.assertIn("나란히 비교", html_cmp)
        self.assertIn("도달 정밀도", html_cmp)
        self.assertIn("+0.3200", html_cmp)
        self.assertIn("-2.0000", html_cmp)


if __name__ == "__main__":
    unittest.main()
