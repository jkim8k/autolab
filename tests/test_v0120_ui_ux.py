"""AutoLab v0.12.0 Wave D2 Studio UI v4.2 UX overhaul regression suite (UI-1 through UI-4)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

from autolab_chimera import components as chimera_components, demo as chimera_demo, ui_view as chimera_ui
from autolab_p import agent, pipeline, ui, ui_common, ui_detail
from support import ROOT, job_python, local_node, pool_doc, write_yaml

_UNSAFE_HTML_RE = re.compile(r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:")


class StudioV42WaveD2Tests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-d2-", dir="/var/tmp")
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
        return srv.server_address[1]

    def _get(self, port: int, path: str) -> tuple[int, dict[str, str], bytes]:
        conn = HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            hdrs = {k: v for k, v in resp.getheaders()}
            return resp.status, hdrs, resp.read()
        finally:
            conn.close()

    def _assert_csp_clean(self, port: int, path: str) -> str:
        st, hdrs, raw = self._get(port, path)
        self.assertEqual(st, 200, path)
        csp = hdrs.get("Content-Security-Policy", "")
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("unsafe-inline", csp)
        text = raw.decode("utf-8")
        self.assertIsNone(_UNSAFE_HTML_RE.search(text), f"Unsafe inline HTML/JS/style in {path}")
        return text

    def test_ui1_three_way_pointers_and_ui2_secondary_deltas_and_case_diff(self) -> None:
        pipeline.install_templates(["default"], source=ROOT / "tutorials", home=self.home)
        setup = pipeline.setup_problem(
            self.lab,
            template_id="benchmarks/01-swe-agent-harness",
            problem_id="d2-swe",
            run_baseline=True,
            lang="en",
            source=ROOT / "tutorials",
        )
        exp_id = setup["baseline_exp_id"]
        port = self._start_server(self.home, self.pool)

        # UI-1 / UX-1: Home shows 2-item strip (Approved Baseline + Best Score); Problem header keeps full 3-way pointers
        home_en = self._assert_csp_clean(port, "/")
        home_ko = self._assert_csp_clean(port, "/?lang=ko")
        prob_en = self._assert_csp_clean(port, "/problem/d2-swe")
        prob_ko = self._assert_csp_clean(port, "/problem/d2-swe?lang=ko")

        for body in (home_en, prob_en):
            self.assertIn("Approved Baseline", body)
            self.assertIn("d2-swe-swe-harness@2", body)
        self.assertIn("Best Score", home_en)
        self.assertIn("Best Dev Candidate", prob_en)
        self.assertIn("Next Parent", prob_en)
        for body in (home_ko, prob_ko):
            self.assertIn("승인 기준선", body)
        self.assertIn("최고 성적", home_ko)
        self.assertIn("최고 탐색 후보", prob_ko)
        self.assertIn("다음 분기 부모", prob_ko)
        self.assertIn('class="prob-kpis prob-kpis-2 prob-pointers"', home_en)
        self.assertIn('class="pointer-strip"', prob_en)
        self.assertNotIn("ptr-approved assigned", prob_en)
        self.assertIn("?tab=decisions", prob_en)

        # API exposes canonical 3-way pointer fields
        st_api, _, raw_api = self._get(port, "/api/problems/d2-swe")
        self.assertEqual(st_api, 200)
        pdoc = json.loads(raw_api.decode("utf-8"))["problem"]
        self.assertIsNone(pdoc["approved_baseline"])
        self.assertEqual(pdoc["best_dev_candidate"], "d2-swe-swe-harness@2")
        self.assertEqual(pdoc["next_parent"], "d2-swe-swe-harness@2")

        # UI-2: Experiment detail shows secondary metric Delta column & #failures 3-counter diff strip
        exp_en = self._assert_csp_clean(port, f"/exp/{exp_id}")
        exp_ko = self._assert_csp_clean(port, f"/exp/{exp_id}?lang=ko")
        self.assertIn("Delta (Δ)", exp_en)
        self.assertIn("변화량 (Δ)", exp_ko)
        self.assertIn('class="num-delta', exp_en)
        self.assertIn('class="diff-strip"', exp_en)
        self.assertIn("Improvements", exp_en)
        self.assertIn("Regressions", exp_en)
        self.assertIn("Persistent Failures", exp_en)
        self.assertIn("개선", exp_ko)
        self.assertIn("회귀", exp_ko)
        self.assertIn("지속 실패", exp_ko)

        # Stage & run a 2nd experiment so /compare tests genuine 2-experiment secondary metric deltas
        staged = agent.stage_candidate(
            setup["workspace_dir"], param_updates={"max_attempts": 3}, hypothesis="Increase attempts to 3",
        )
        run2 = agent.run_candidate(self.lab, staged, "d2-swe", lang="en")
        cmp_en = self._assert_csp_clean(port, f"/problem/d2-swe/compare?a={exp_id}&b={run2.exp_id}")
        self.assertIn('class="dbar-cell"', cmp_en)
        self.assertIn("Avg Tool Calls", cmp_en)

        # After human Adopt decision, Approved Baseline transitions to assigned state
        pipeline.record_decision(
            self.lab, "d2-swe", action="adopt", exp_id=exp_id,
            target_pin="d2-swe-swe-harness@2", reason="Verified dev candidate",
        )
        prob_adopted = self._assert_csp_clean(port, "/problem/d2-swe")
        self.assertIn("ptr-approved assigned", prob_adopted)

    def test_ui2_unrunnable_inconclusive_zero_completed_callout(self) -> None:
        base_data = {
            "exp_id": "exp-unrunnable-01",
            "status": {"state": "done", "plan_digest": "abcd1234", "slots": [{"slot": "s/0", "runs": []}]},
            "compare": {
                "verdict": "inconclusive", "tier": "smoke",
                "criteria": {"metric": "success_rate", "compare": "cand - base"},
                "delta": {"mean": None, "n": 0}, "arms": {}, "problems": [],
            },
            "review": {"verdict": "inconclusive", "metrics": []},
            "trace": {"specs": {"runtime": "mj@1"}, "conclusion": None, "reused": []},
            "physical": {"runs": [], "environments": {}},
            "rows": [
                {
                    "slot": "cand/0", "run_id": "r-001", "stage": "exec",
                    "state": "refused", "refusal": "no_matching_accelerator: nvidia required",
                },
            ],
            "overview": {"summary": "Pending simulator setup"},
        }
        _, body_en, _, _ = ui_detail.render_exp(base_data, lang="en")
        _, body_ko, _, _ = ui_detail.render_exp(base_data, lang="ko")
        for body in (body_en, body_ko):
            self.assertIn('class="callout-info"', body)
            self.assertIn("autolab-p sim probe", body)
            self.assertIn("autolab-p pool status", body)
            self.assertIsNone(_UNSAFE_HTML_RE.search(body))
        self.assertIn("no_matching_accelerator", body_en)

    def test_ui3_chimera_pipe_flow_untried_fold_ablation_svg_and_zero_sqlite(self) -> None:
        chimera_home = self.tmp / "chimera-only"
        chimera_home.mkdir(parents=True, exist_ok=True)
        chimera_pool = write_yaml(
            chimera_home / "pool.yaml",
            pool_doc("local", [local_node(self.tmp / "cnode", python=job_python())]),
        )
        chimera_demo.run_demo(chimera_home, pool=chimera_pool)
        # Add 1 extra retriever component so untried_combinations is populated while preserving slot_order
        chimera_components.decompose_component(
            chimera_home,
            source_id="src-lexical-mit",
            slot="retriever",
            name="bm25-plus",
            version=2,
            entrypoint="run.py:retrieve",
            inline_files={"run.py": "def retrieve(q, docs):\n    return docs[:2]\n"},
        )

        # Copy pure chimera tree (no autolab.sqlite, no symlinks) into an isolated RO home to verify 0-SQLite reads
        ro_home = self.tmp / "chimera-ro"
        ro_home.mkdir(parents=True, exist_ok=True)
        shutil.copytree(chimera_home / "chimera", ro_home / "chimera")
        port = self._start_server(ro_home, None)

        ov_en = self._assert_csp_clean(port, "/chimera")
        ov_ko = self._assert_csp_clean(port, "/chimera?lang=ko")
        det_en = self._assert_csp_clean(port, "/chimera/chimera-demo")
        det_ko = self._assert_csp_clean(port, "/chimera/chimera-demo?lang=ko")

        for body in (ov_en, ov_ko, det_en, det_ko):
            self.assertIn('class="pipe-flow"', body)
            self.assertIn('class="pipe-node"', body)
            self.assertIn('class="pipe-out"', body)
            self.assertIn("pred.json", body)
            self.assertIn('class="untried-fold"', body)
        self.assertIn("Untried Combinations", ov_en)
        self.assertIn("미시도 조합", ov_ko)
        self.assertIn('class="ab-bar"', det_en)
        self.assertIn('class="ab-bar"', det_ko)
        self.assertTrue('class="ab-pos"' in det_en or 'class="ab-neg"' in det_en)

        # Check API & HTML expose untried_combinations preserving slot_order (retriever before verifier)
        self.assertIn("retriever:bm25-plus@2", ov_en)
        self.assertIn("retriever:bm25-plus@2", det_ko)
        st_a, _, raw_a = self._get(port, "/api/chimera")
        self.assertEqual(st_a, 200)
        adoc = json.loads(raw_a.decode("utf-8"))
        self.assertGreaterEqual(len(adoc["untried_combinations"]), 1)
        first_untried = adoc["untried_combinations"][0]["components"]
        self.assertTrue(first_untried[0].startswith("retriever:"), first_untried)
        self.assertTrue(first_untried[1].startswith("verifier:"), first_untried)
        # Zero SQLite created on pure Chimera RO home
        self.assertEqual(list(ro_home.rglob("*.sqlite*")), [])

    def test_ui4_guide_empty_home_zero_sqlite_i18n_symmetry_and_css_polish(self) -> None:
        empty_home = self.tmp / "empty-home"
        empty_home.mkdir(parents=True, exist_ok=True)
        port = self._start_server(empty_home, None)

        g_en = self._assert_csp_clean(port, "/guide")
        g_ko = self._assert_csp_clean(port, "/guide?lang=ko")
        st_api, _, raw_api = self._get(port, "/api/guide")
        self.assertEqual(st_api, 200)
        api_doc = json.loads(raw_api.decode("utf-8"))
        self.assertEqual(api_doc["schema"], "autolab_p.studio_guide.v1")
        self.assertEqual(api_doc["studio_version"], "5.0")
        self.assertEqual(api_doc["mcp_tools"]["full"], 43)
        self.assertEqual(api_doc["mcp_tools"]["core"], 18)
        self.assertEqual(api_doc["mcp_tools"]["chimera"], 12)
        self.assertFalse(api_doc["ledger_initialized"])

        # Live env strip, 5-step inline SVG diagram, Codex/Gemini MCP setup, CLI cheatsheet & quick links
        for body in (g_en, g_ko):
            self.assertIn('class="metric-strip"', body)
            self.assertIn("43 / 18 / 12", body)
            self.assertIn('class="loop-svg"', body)
            self.assertIn("codex mcp add autolab-p --", body)
            self.assertIn("gemini mcp add autolab-p --", body)
            self.assertIn("--profile core", body)
            self.assertIn("autolab-chimera demo", body)
            self.assertIn('class="guide-grid"', body)
            self.assertIn('class="guide-links-grid"', body)
            self.assertIn('href="/guide', body)
            self.assertNotIn("claude mcp", body.lower())
        self.assertIn("Standard 5-Step Research Loop", g_en)
        self.assertIn("표준 5단계 자율 연구 루프", g_ko)

        # Empty home MUST remain 0-SQLite after visiting /guide and /api/guide
        self.assertEqual(list(empty_home.rglob("*.sqlite*")), [])

        # Studio v5.0 version constants, 100% EN/KO symmetry & Calm Enterprise CSS tokens
        self.assertEqual(ui_common.STUDIO_VERSION, "5.0")
        self.assertEqual(ui.MODULE_VERSION, "5.0")
        self.assertEqual(set(ui_common.I18N["en"]), set(ui_common.I18N["ko"]))
        self.assertEqual(set(chimera_ui._T["en"]), set(chimera_ui._T["ko"]))
        css_txt = (ROOT / "autolab_p/ui_assets/style.css").read_text(encoding="utf-8")
        for token in (
            "font-variant-numeric: tabular-nums",
            ":focus-visible",
            "@media print",
            ".callout-info",
            ".diff-strip",
            ".pipe-flow",
            ".guide-grid",
            ".pointer-strip",
            ".ab-bar",
        ):
            self.assertIn(token, css_txt)
        self.assertNotIn("linear-gradient", css_txt)


if __name__ == "__main__":
    unittest.main()
