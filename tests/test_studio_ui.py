"""AutoLab Studio UI v2.0, decomposition re-exports, unified v0.4.0 version, and PEP 8 readability tests."""

import http.client
import json
import os
import subprocess
import sys
import threading
import tokenize
from unittest import mock

import autolab
import autolab_p
from autolab import mcp as core_mcp
from autolab import ops as core_ops
from autolab import pipeline as core_pipeline
from autolab import rpc as core_rpc
from autolab import ui as core_ui
from autolab_p import adapters, mcp as phys_mcp, pipeline, scaffold, sim, templates, ui
from support import EX, ROOT, PhysCase, local_node, pool_doc, sha, write_yaml

EVIL = '<script>alert("studio")</script>'
T01_PHYS = ROOT / "tutorials/starters/03-reach-safety-sim"


class StudioUiTests(PhysCase):
    use_job_python = True

    def setUp(self):
        super().setUp()
        # 1. Core non-physical A/B run
        pipeline.register(
            self.lab,
            [EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml", EX / "linear/benchmark/benchmark.yaml"],
        )
        core_plan = pipeline.core_plan(self.lab, EX / "linear/exp-ab.yaml")
        self.core_done = pipeline.core_run(
            self.lab, EX / "linear/exp-ab.yaml", core_plan["plan_digest"], "owner", detach=False
        )
        # 2. Physical AI safety A/B run (produces safety.json, episodes.jsonl, trajectory.svg, intervention applied/not_triggered)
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
        phys_plan = pipeline.plan_physical(self.lab, T01_PHYS / "exp-safety-ab.yaml")
        self.phys_done = pipeline.run_physical(
            self.lab, T01_PHYS / "exp-safety-ab.yaml", phys_plan["plan_digest"], "owner", detach=False
        )
        self.before = sha(self.home / "autolab.sqlite")

    def serve(self, pool=None, host="127.0.0.1"):
        lab = pipeline.PhysLab(self.home, pool, read_only=True)
        httpd = ui.server(lab, host, 0)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        self.port = httpd.server_address[1]
        return lab

    def req(self, path, method="GET", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, headers={"Host": host or f"127.0.0.1:{self.port}"})
            ans = conn.getresponse()
            return ans.status, dict(ans.getheaders()), ans.read()
        finally:
            conn.close()

    def api(self, path):
        status, _, body = self.req(path)
        self.assertEqual(status, 200, (path, body[:300]))
        return json.loads(body)

    def test_all_five_workspaces_apis_verified_svg_and_immutability(self):
        self.serve(self.pool)
        st_css, hdrs_css, css_body = self.req("/static/style.css")
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", hdrs_css["Content-Type"])
        self.assertIn(b"prefers-color-scheme: dark", css_body)

        home_html = self.req("/")[2].decode()
        for tok in (
            "AutoLab Studio",
            '<link rel="stylesheet" href="/static/style.css">',
            '<form class="searchbar" method="get" action="/">',
            "Research Problems",
            self.core_done["exp_id"],
            self.phys_done["exp_id"],
            'class="metric-strip"',
            'class="card prob-card',
            'class="exp-tree"',
            "Physical AI",
            "AI / ML",
        ):
            self.assertIn(tok, home_html)

        # Flat table view on /experiments preserves axes-dots & dbar-cell
        flat_html = self.req("/experiments")[2].decode()
        for tok in (self.core_done["exp_id"], self.phys_done["exp_id"], 'class="axes-dots"', 'class="dbar-cell"'):
            self.assertIn(tok, flat_html)

        # Search and domain filters on / (Problems Home)
        phys_only = self.req("/?domain=physical")[2].decode()
        self.assertIn(self.phys_done["exp_id"], phys_only)
        self.assertNotIn(self.core_done["exp_id"], phys_only)
        core_only = self.req("/?domain=non_physical")[2].decode()
        self.assertIn(self.core_done["exp_id"], core_only)
        self.assertNotIn(self.phys_done["exp_id"], core_only)
        q_res = self.req("/?q=planar")[2].decode()
        self.assertIn(self.phys_done["exp_id"], q_res)
        self.assertNotIn(self.core_done["exp_id"], q_res)

        # Problem Workspace & JSON API
        probs_api = self.api("/api/problems")
        self.assertGreaterEqual(len(probs_api["problems"]), 2)
        phys_prob_id = next(p["problem_id"] for p in probs_api["problems"] if p["domain"] == "physical")
        prob_html = self.req(f"/problem/{phys_prob_id}")[2].decode()
        self.assertIn('class="trend-svg"', prob_html)
        self.assertIn("planar-reach@1", prob_html)
        self.assertIn(self.phys_done["exp_id"], prob_html)
        self.assertEqual(self.api(f"/api/problems/{phys_prob_id}")["problem"]["problem_id"], phys_prob_id)

        # Physical experiment deep-dive + inline verified trajectory.svg
        pid = self.phys_done["exp_id"]
        exp_html = self.req(f"/exp/{pid}")[2].decode()
        for tok in (
            "Simulation &amp; Safety Details",
            "planar-reach@1",
            'class="ci"',
            'class="traj-img"',
            "/artifact/trajectory.svg",
            "Safety Stopped",
            "Safe",
        ):
            self.assertIn(tok, exp_html)

        exp_api = self.api(f"/api/exp/{pid}")
        svg_run = next(
            r["run_id"]
            for r in exp_api["physical"]["runs"]
            if "trajectory.svg" in (r.get("artifacts") or [])
        )
        st_svg, hdrs_svg, svg_body = self.req(f"/run/{svg_run}/artifact/trajectory.svg")
        self.assertEqual(st_svg, 200)
        self.assertIn("image/svg+xml", hdrs_svg["Content-Type"])
        self.assertEqual(hdrs_svg["Content-Security-Policy"], ui.SVG_CSP)
        self.assertTrue(svg_body.lstrip().startswith(b"<svg"))

        # Disallow non-SVG or path traversal on inline artifact route
        self.assertEqual(self.req(f"/run/{svg_run}/artifact/metrics.json")[0], 400)
        self.assertEqual(self.req(f"/run/{svg_run}/artifact/..%2Fsecret.svg")[0], 400)

        # Run Inspector
        run_html = self.req(f"/run/{svg_run}")[2].decode()
        for tok in ("Diagnostic Checks", "Reproducibility &amp; Binding", "Verified Outputs (", "trajectory.svg"):
            self.assertIn(tok, run_html)

        # Pool, Specs (4 kinds incl. environment), and Templates gallery
        pool_html = self.req("/pool")[2].decode()
        self.assertIn("Machine: local", pool_html)
        specs_html = self.req("/specs")[2].decode()
        self.assertIn("planar-reach@1", specs_html)
        self.assertIn("Simulator World", specs_html)
        env_only = self.req("/specs?kind=environment")[2].decode()
        self.assertIn("planar-reach@1", env_only)
        self.assertNotIn("fit-linear@1", env_only)

        tpl_html = self.req("/templates")[2].decode()
        for tok in (
            "Easy Starters (5)", "Benchmark Harnesses (5",
            "starters/01-linear-ab", "benchmarks/01-swe-agent-harness", "SWE-bench",
        ):
            self.assertIn(tok, tpl_html)

        # All JSON endpoints
        self.assertGreaterEqual(len(self.api("/api/experiments")["experiments"]), 2)
        self.assertEqual(self.api("/api/pool")["nodes"][0]["node"], "local")
        self.assertTrue(any(e["pin"] == "planar-reach@1" for e in self.api("/api/environments")["environments"]))
        self.assertEqual(self.api("/api/templates")["count"], 10)
        self.assertEqual(self.api(f"/api/run/{svg_run}/log")["run_id"], svg_run)
        self.assertTrue(any(f["path"] == "trajectory.svg" for f in self.api(f"/api/run/{svg_run}/artifact")["files"]))

        # Strict CSP & zero JS / zero inline style across all HTML pages
        for path in (
            "/", "/experiments", f"/problem/{phys_prob_id}", f"/problem/{phys_prob_id}?tab=decisions",
            f"/problem/{phys_prob_id}?tab=agent", f"/exp/{pid}", f"/run/{svg_run}", "/pool", "/specs", "/templates",
        ):
            st, hdrs, raw = self.req(path)
            text = raw.decode()
            self.assertEqual(st, 200, path)
            self.assertIn("default-src 'none'", hdrs["Content-Security-Policy"])
            self.assertIn("style-src 'self'", hdrs["Content-Security-Policy"])
            self.assertNotIn("unsafe-inline", hdrs["Content-Security-Policy"])
            self.assertNotRegex(text, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:")

        # SQLite ledger never mutated
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_studio_v40_ux_invariants_no_dup_tables_subtabs_and_zero_snake_case(self):
        """Studio v4.0 UX regression guard: no dup Home tables, <=4 cards on problem overview, 0 raw snake_case."""
        self.serve(self.pool)
        home_en = self.req("/")[2].decode()
        home_ko = self.req("/?lang=ko")[2].decode()
        # 1. Home has ZERO duplicate tables, uses slim metric strip, places AI setup fold AFTER prob-grid
        self.assertNotIn("<table", home_en)
        self.assertNotIn("<table", home_ko)
        self.assertIn('class="metric-strip"', home_en)
        self.assertLess(home_en.index('class="prob-grid"'), home_en.index('class="cli-guide"'))
        # 2. Calm Enterprise Anti-AI-Slop App Shell: 232px sidebar, monochrome SVG mark, quiet topbar, zero stars/gradients
        css_txt = self.req("/static/style.css")[2].decode()
        self.assertNotIn("linear-gradient", css_txt)
        self.assertIn('class="app-shell"', home_en)
        self.assertIn('class="sidebar"', home_en)
        self.assertIn('class="brand-svg"', home_en)
        self.assertIn('class="nav-ico"', home_en)
        self.assertIn('class="topbar"', home_en)
        self.assertNotIn("★", home_en)
        self.assertNotIn("★", home_ko)
        header_en = home_en.split("</header>", 1)[0]
        self.assertNotIn(">JSON</a>", header_en)
        self.assertIn('class="refresh-menu', header_en)
        self.assertIn("/api/problems", home_en.split("<footer>", 1)[1])

        # 3. Problem workspace default overview has <= 4 cards and clean Zero-JS subtabs
        probs_api = self.api("/api/problems")
        pid = probs_api["problems"][0]["problem_id"]
        ov_en = self.req(f"/problem/{pid}")[2].decode()
        ov_ko = self.req(f"/problem/{pid}?lang=ko")[2].decode()
        self.assertLessEqual(ov_en.count('<section class="card'), 4)
        self.assertLessEqual(ov_ko.count('<section class="card'), 4)
        self.assertIn('class="subtabs"', ov_en)
        self.assertIn('class="status-strip-4"', ov_en)
        self.assertIn("?tab=decisions", ov_en)
        self.assertIn("?tab=agent", ov_en)

        # Decisions tab shares single 3-way pointer header (no duplicate roles-grid) + ledger; Agent tab has 1 connect card
        dec_ko = self.req(f"/problem/{pid}?tab=decisions&lang=ko")[2].decode()
        self.assertIn('class="pointer-strip"', dec_ko)
        self.assertNotIn('class="roles-grid"', dec_ko)
        self.assertIn("승인 기준", dec_ko)
        self.assertIn("연구 결정 원장", dec_ko)
        ag_ko = self.req(f"/problem/{pid}?tab=agent&lang=ko")[2].decode()
        self.assertEqual(ag_ko.count('class="connect-card"'), 1)

        # 4. Zero raw developer snake_case tokens leaked into human UI copy across EN & KO pages
        forbidden_snake = (
            "review_comparison",
            "ready_for_candidate",
            "review_resume_plan",
            "wait_running",
            "pinned_spec_validation_0_exec",
            "episode_id_parity_and_raw_vs_weighted_mean",
            "episode_level_crash_recovery_zero_duplicate_zero_drop",
            "single_runner_reassignment_flock",
            "per_episode_agent_memory_isolation",
            "official_robodojo_simulator_environment",
            "unverified_host",
            "baseline_zero",
        )
        for path in (
            "/", "/?lang=ko", f"/problem/{pid}", f"/problem/{pid}?lang=ko",
            f"/problem/{pid}?tab=decisions", f"/problem/{pid}?tab=decisions&lang=ko",
            f"/problem/{pid}?tab=agent&lang=ko", "/templates", "/templates?lang=ko",
        ):
            page_html = self.req(path)[2].decode()
            for tok in forbidden_snake:
                self.assertNotIn(tok, page_html, (path, tok))

    def test_security_methods_host_unconfigured_pool_xss_and_tamper_409(self):
        lab = self.serve()
        # Unconfigured pool shows pool init onboarding card
        st_pool, _, pool_body = self.req("/pool")
        self.assertEqual(st_pool, 200)
        self.assertIn(b"autolab-p pool init", pool_body)

        # Read-only HTTP verbs
        for verb in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            st, hdrs, _ = self.req("/", verb)
            self.assertEqual((st, hdrs.get("Allow")), (405, "GET, HEAD"), verb)
        st_h, hdrs_h, body_h = self.req("/", "HEAD")
        self.assertEqual((st_h, body_h), (200, b""))
        self.assertGreater(int(hdrs_h["Content-Length"]), 0)

        # Loopback Host header validation
        self.assertEqual(self.req("/", host="evil.example")[0], 400)
        self.assertEqual(self.req("/", host="localhost:bad")[0], 400)
        self.assertEqual(self.req("/", host="[::1]")[0], 200)

        # XSS escaping on query and mocked rows
        evil_q = self.req("/?q=%3Cscript%3Ealert(1)%3C%2Fscript%3E")[2]
        self.assertNotIn(b"<script>", evil_q)
        with mock.patch.object(
            ui.pipeline,
            "experiments",
            return_value=[{"exp_id": EVIL, "state": EVIL, "verdict": EVIL, "tier": EVIL, "hypothesis": EVIL, "runs": 1}],
        ), mock.patch.object(
            ui.pipeline,
            "inspect_physical",
            return_value={"environments": {EVIL: "d"}, "interventions": [], "total_violations": 0, "runs": []},
        ):
            st_x, _, x_body = self.req("/experiments")
            self.assertEqual(st_x, 200)
            self.assertNotIn(b"<script", x_body)
            self.assertIn(b"&lt;script&gt;", x_body)

        # Tampered SVG artifact returns 409 Conflict
        pid = self.phys_done["exp_id"]
        svg_run = next(
            r["run_id"]
            for r in self.api(f"/api/exp/{pid}")["physical"]["runs"]
            if "trajectory.svg" in (r.get("artifacts") or [])
        )
        art_list = self.api(f"/api/run/{svg_run}/artifact")["files"]
        svg_meta = next(f for f in art_list if f["path"] == "trajectory.svg")
        blob = lab.core.store.path(svg_meta["sha256"])
        os.chmod(blob, 0o644)
        blob.write_bytes(b"X" * svg_meta["size"])
        self.assertEqual(self.req(f"/run/{svg_run}/artifact/trajectory.svg")[0], 409)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_autolab_p_ui_cli_launches_studio_and_unified_v040_structure(self):
        # 1. autolab-p ui CLI launches autolab_p.ui Studio v2.0
        child = subprocess.Popen(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "ui", "--port", "0", "--quiet"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        try:
            ready = json.loads(child.stdout.readline())
            self.assertTrue(ready["read_only"])
            self.assertEqual(ready["studio"], ui.MODULE_VERSION)
            self.port = int(ready["ui"].rsplit(":", 1)[1].strip("/"))
            self.assertEqual((self.req("/")[0], self.req("/templates")[0], self.req("/", "POST")[0]), (200, 200, 405))
        finally:
            child.terminate()
            child.communicate(timeout=10)

        # 2. Unified v0.13.0 version across packages and all MCP servers
        import autolab_chimera
        from autolab_chimera import mcp as chimera_mcp
        self.assertEqual(
            (autolab.__version__, autolab_p.__version__, autolab_chimera.__version__),
            ("0.13.0", "0.13.0", "0.13.0"),
        )
        core_srv = core_mcp.Server(self.lab.core, "owner")
        phys_srv = phys_mcp.Server(self.lab, "owner")
        chimera_srv = chimera_mcp.Server(self.lab.home, "owner")
        self.assertEqual(
            core_srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["version"],
            "0.13.0",
        )
        self.assertEqual(
            phys_srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["version"],
            "0.13.0",
        )
        self.assertEqual(
            chimera_srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["version"],
            "0.13.0",
        )

        # 3. Clean module decomposition backward-compatible re-exports
        self.assertIs(core_pipeline.start_detached, core_ops.start_detached)
        self.assertIs(core_pipeline.backup, core_ops.backup_home)
        self.assertIs(core_pipeline.pool_init, core_ops.init_pool)
        self.assertIs(core_mcp.ToolError, core_rpc.ToolError)
        self.assertIs(phys_mcp.ToolError, core_rpc.ToolError)
        self.assertIs(sim.MuJoCoAdapter, adapters.MuJoCoAdapter)
        self.assertIs(sim.IsaacSimAdapter, adapters.IsaacSimAdapter)
        self.assertIs(sim.IsaacLabAdapter, adapters.IsaacLabAdapter)
        self.assertIs(scaffold.list_templates, templates.list_templates)
        self.assertIs(scaffold.install_templates, templates.install_templates)
        self.assertIs(scaffold.copy_template, templates.copy_template)

    def test_pep8_readability_gate_zero_semicolons_and_max_120_chars(self):
        long_lines = []
        semicolons = []
        for pkg in ("autolab", "autolab_p"):
            for path in sorted((ROOT / pkg).glob("*.py")):
                rel = path.relative_to(ROOT).as_posix()
                for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if len(line) > 120:
                        long_lines.append(f"{rel}:{lineno} ({len(line)} chars)")
                with path.open("rb") as handle:
                    for tok in tokenize.tokenize(handle.readline):
                        if tok.type == tokenize.OP and tok.string == ";":
                            semicolons.append(f"{rel}:{tok.start[0]}")
        self.assertEqual(semicolons, [], f"semicolon statement joins found: {semicolons}")
        self.assertEqual(long_lines, [], f"lines exceeding 120 chars found: {long_lines[:10]}")


class StudioUiExtrasTests(PhysCase):
    use_job_python = True

    def test_core_ui_v2_external_css_and_ci_whiskers(self):
        pipeline.register(
            self.lab,
            [EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml", EX / "linear/benchmark/benchmark.yaml"],
        )
        planned = pipeline.core_plan(self.lab, EX / "linear/exp-ab.yaml")
        done = pipeline.core_run(self.lab, EX / "linear/exp-ab.yaml", planned["plan_digest"], "owner", detach=False)
        lab_ro = core_pipeline.Lab(self.home, self.pool, read_only=True)
        httpd = core_ui.server(lab_ro, "127.0.0.1", 0)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        port = httpd.server_address[1]

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                ans = conn.getresponse()
                return ans.status, dict(ans.getheaders()), ans.read()
            finally:
                conn.close()

        st_c, hdrs_c, css = get("/static/style.css")
        self.assertEqual(st_c, 200)
        self.assertIn("text/css", hdrs_c["Content-Type"])
        self.assertIn(b"prefers-color-scheme: dark", css)
        st_e, hdrs_e, body_e = get(f"/exp/{done['exp_id']}")
        self.assertEqual(st_e, 200)
        self.assertIn("style-src 'self'", hdrs_e["Content-Security-Policy"])
        self.assertIn(b'<link rel="stylesheet" href="/static/style.css">', body_e)
        self.assertIn(b'class="ci"', body_e)

    def test_studio_ui_pool_bridges_badge_and_robodojo_astra_evidence(self):
        b05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        sock_dir = self.tmp / "bridges"
        sock_dir.mkdir()
        pool_file = write_yaml(
            self.tmp / "pool-bridges.yaml",
            pool_doc(
                "bridge-pool",
                [
                    local_node(
                        self.tmp / "node-bridge",
                        python=self.lab.core.pool["nodes"][0]["python"],
                        allow_bridges={"policy-uds": {"socket": str(sock_dir / "policy.sock")}},
                    )
                ],
            ),
        )
        lab = pipeline.PhysLab(self.home, pool_file)
        pipeline.register_env(lab, b05 / "environment/env.yaml")
        pipeline.register(
            lab,
            [
                b05 / "runtime/runtime.yaml",
                b05 / "harness-baseline/executor.yaml",
                b05 / "harness-verified/executor.yaml",
                b05 / "benchmark/benchmark.yaml",
            ],
        )
        planned = pipeline.plan_physical(lab, b05 / "exp-robodojo-ab.yaml")
        done = pipeline.run_physical(lab, b05 / "exp-robodojo-ab.yaml", planned["plan_digest"], "owner", detach=False)

        lab_ro = pipeline.PhysLab(self.home, pool_file, read_only=True)
        httpd = ui.server(lab_ro, "127.0.0.1", 0)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        port = httpd.server_address[1]

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                ans = conn.getresponse()
                return ans.status, ans.read().decode()
            finally:
                conn.close()

        st_p, pool_html = get("/pool")
        self.assertEqual(st_p, 200)
        self.assertIn("policy-uds", pool_html)
        st_e, exp_html = get(f"/exp/{done['exp_id']}")
        self.assertEqual(st_e, 200)
        self.assertIn("robodojo-isaac-cell@1", exp_html)
        self.assertIn("trajectory.svg", exp_html)
        st_a, api_raw = get(f"/api/exp/{done['exp_id']}")
        self.assertEqual(st_a, 200)
        api_doc = json.loads(api_raw)
        # 2 arms x 3 seeds x 6 dev episodes = 36 (EV-01: held_out episodes are 0-touched during exploration)
        self.assertEqual(api_doc["physical"]["total_episodes"], 36)

    def test_bilingual_en_ko_query_cli_auto_accept_language_and_link_propagation(self):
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
        planned = pipeline.plan_physical(self.lab, T01_PHYS / "exp-safety-ab.yaml")
        done = pipeline.run_physical(self.lab, T01_PHYS / "exp-safety-ab.yaml", planned["plan_digest"], "owner", detach=False)
        eid = done["exp_id"]

        # 1. Studio UI (autolab_p.ui) with --lang auto (Accept-Language detection + ?lang=en|ko override)
        lab_p = pipeline.PhysLab(self.home, self.pool, read_only=True)
        srv_p = ui.server(lab_p, "127.0.0.1", 0, lang="auto")
        thr_p = threading.Thread(target=srv_p.serve_forever, daemon=True)
        thr_p.start()
        self.addCleanup(lambda: (srv_p.shutdown(), srv_p.server_close(), thr_p.join(5)))
        port_p = srv_p.server_address[1]

        def req_p(path, accept_lang=None):
            hdrs = {"Host": f"127.0.0.1:{port_p}"}
            if accept_lang is not None:
                hdrs["Accept-Language"] = accept_lang
            conn = http.client.HTTPConnection("127.0.0.1", port_p, timeout=30)
            try:
                conn.request("GET", path, headers=hdrs)
                ans = conn.getresponse()
                return ans.status, dict(ans.getheaders()), ans.read().decode()
            finally:
                conn.close()

        # Accept-Language: ko-KR triggers Korean automatically
        st_ko, hdrs_ko, html_ko = req_p("/", accept_lang="ko-KR,ko;q=0.9,en-US;q=0.8")
        self.assertEqual(st_ko, 200)
        self.assertIn("default-src 'none'", hdrs_ko["Content-Security-Policy"])
        self.assertNotRegex(html_ko, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=")
        for tok in (
            '<html lang="ko">',
            "AutoLab 스튜디오",
            "연구 문제",
            "안전 개입",
            '<input type="hidden" name="lang" value="ko">',
            'href="/templates?lang=ko"',
            f'href="/exp/{eid}?lang=ko"',
            'class="lang-switch"',
            "lang=en",
            "lang=ko",
        ):
            self.assertIn(tok, html_ko)

        # Clicking EN while server default is auto (with Korean browser) preserves lang=en on internal links
        st_en, _, html_en = req_p("/?domain=physical&lang=en", accept_lang="ko-KR,ko;q=0.9")
        self.assertEqual(st_en, 200)
        self.assertIn('<html lang="en">', html_en)
        self.assertIn("Research Problems", html_en)
        self.assertIn('href="/templates?lang=en"', html_en)
        self.assertIn("domain=physical&amp;lang=ko", html_en)

        # Korean deep-dive & templates & JSON API key stability
        exp_ko = req_p(f"/exp/{eid}?lang=ko")[2]
        for tok in ('<html lang="ko">', "시뮬레이션 · 안전 검증 상세", "안전 개입 발동", "안전 정상"):
            self.assertIn(tok, exp_ko)
        tpl_ko = req_p("/templates?lang=ko")[2]
        for tok in (
            '<html lang="ko">', "시작 템플릿", "Codex CLI", "Gemini CLI",
            "입문 스타터 (5종", "벤치마크 하네스 (5종",
        ):
            self.assertIn(tok, tpl_ko)
        api_doc = json.loads(req_p("/api/experiments?lang=ko")[2])
        self.assertIn("experiments", api_doc)
        self.assertEqual(api_doc["experiments"][0]["verdict"], "supported")

        # 2. Core UI (autolab.ui) EN/KO switching & CLI --lang ko forwarding
        lab_c = core_pipeline.Lab(self.home, self.pool, read_only=True)
        srv_c = core_ui.server(lab_c, "127.0.0.1", 0, lang="ko")
        thr_c = threading.Thread(target=srv_c.serve_forever, daemon=True)
        thr_c.start()
        self.addCleanup(lambda: (srv_c.shutdown(), srv_c.server_close(), thr_c.join(5)))
        port_c = srv_c.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port_c, timeout=30)
        try:
            conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port_c}"})
            core_ko = conn.getresponse().read().decode()
        finally:
            conn.close()
        for tok in ('<html lang="ko">', "실험 목록", "컴퓨팅 자원", "구성요소", 'href="/pool?lang=ko"', 'class="lang-switch"'):
            self.assertIn(tok, core_ko)

        # CLI --lang ko subprocess check on autolab-p ui
        child = subprocess.Popen(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(self.home), "ui", "--port", "0", "--lang", "ko", "--quiet"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        try:
            ready = json.loads(child.stdout.readline())
            self.assertEqual(ready["lang"], "ko")
            cport = int(ready["ui"].rsplit(":", 1)[1].strip("/"))
            conn = http.client.HTTPConnection("127.0.0.1", cport, timeout=15)
            try:
                conn.request("GET", "/", headers={"Host": f"127.0.0.1:{cport}"})
                sub_html = conn.getresponse().read().decode()
            finally:
                conn.close()
            self.assertIn('<html lang="ko">', sub_html)
            self.assertIn("연구 문제", sub_html)
        finally:
            child.terminate()
            child.communicate(timeout=10)

    def test_empty_home_studio_ui_zero_sqlite_cwd_decoy_and_live_hot_transition(self):
        empty_home = self.tmp / "empty-studio-home"
        empty_home.mkdir()
        (empty_home / "pool.yaml").write_text(self.pool.read_text(encoding="utf-8"), encoding="utf-8")
        # Decoy CWD containing an unrelated ./autolab/ folder to confirm in-process ui launch is immune to shadowing
        decoy_cwd = self.tmp / "decoy-cwd"
        (decoy_cwd / "autolab").mkdir(parents=True)
        (decoy_cwd / "autolab/__init__.py").write_text("raise RuntimeError('decoy shadowed')\n", encoding="utf-8")
        self.assertFalse((empty_home / "autolab.sqlite").exists())
        child = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from autolab_p.cli import main; raise SystemExit(main(sys.argv[2:]))",
                str(ROOT),
                "--home",
                str(empty_home),
                "ui",
                "--port",
                "0",
                "--quiet",
            ],
            cwd=decoy_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            ready = json.loads(child.stdout.readline())
            self.assertTrue(ready["read_only"])
            self.assertEqual(ready["studio"], ui.MODULE_VERSION)
            port = int(ready["ui"].rsplit(":", 1)[1].strip("/"))

            def req(path, method="GET"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                try:
                    conn.request(method, path, headers={"Host": f"127.0.0.1:{port}"})
                    ans = conn.getresponse()
                    return ans.status, dict(ans.getheaders()), ans.read()
                finally:
                    conn.close()

            for path in (
                "/",
                "/?lang=ko",
                "/pool",
                "/specs",
                "/templates",
                "/api/experiments",
                "/api/pool",
                "/api/specs",
                "/api/environments",
                "/api/templates",
            ):
                st, hdrs, raw = req(path)
                self.assertEqual(st, 200, (path, raw[:200]))
                self.assertIn("default-src 'none'", hdrs["Content-Security-Policy"])

            en_home = req("/")[2].decode()
            ko_home = req("/?lang=ko")[2].decode()
            self.assertIn("Welcome to AutoLab Studio", en_home)
            self.assertIn('href="/templates"', en_home)
            self.assertIn('href="/pool"', en_home)
            self.assertIn("AutoLab 스튜디오에 오신 것을 환영합니다", ko_home)
            self.assertIn('href="/templates?lang=ko"', ko_home)
            self.assertFalse(json.loads(req("/api/experiments")[2])["ledger_initialized"])
            self.assertEqual(json.loads(req("/api/templates")[2])["count"], 10)
            self.assertEqual(req("/exp/does-not-exist")[0], 404)
            self.assertEqual(req("/run/does-not-exist")[0], 404)
            self.assertEqual(req("/", "POST")[0], 405)
            # Zero writes: autolab.sqlite must NOT have been created
            self.assertFalse((empty_home / "autolab.sqlite").exists())

            # Live hot-transition: create and run a Physical AI experiment with the UI server still running
            writer = pipeline.PhysLab(empty_home, empty_home / "pool.yaml")
            pipeline.register_env(writer, T01_PHYS / "environment/env.yaml")
            pipeline.register(
                writer,
                [
                    T01_PHYS / "runtime/runtime.yaml",
                    T01_PHYS / "policy-unsafe/executor.yaml",
                    T01_PHYS / "policy-safe/executor.yaml",
                    T01_PHYS / "benchmark/benchmark.yaml",
                ],
            )
            planned = pipeline.plan_physical(writer, T01_PHYS / "exp-safety-ab.yaml")
            done = pipeline.run_physical(
                writer, T01_PHYS / "exp-safety-ab.yaml", planned["plan_digest"], "owner", detach=False
            )
            self.assertTrue((empty_home / "autolab.sqlite").is_file())
            api_after = json.loads(req("/api/experiments")[2])
            self.assertTrue(api_after["ledger_initialized"])
            self.assertTrue(any(r["exp_id"] == done["exp_id"] for r in api_after["experiments"]))
            self.assertIn(done["exp_id"], req("/")[2].decode())
            self.assertEqual(req(f"/exp/{done['exp_id']}")[0], 200)
        finally:
            child.terminate()
            child.communicate(timeout=10)

    def test_empty_home_read_only_cli_commands_create_zero_sqlite(self):
        empty_home = self.tmp / "empty-cli-home"
        empty_home.mkdir()
        (empty_home / "pool.yaml").write_text(self.pool.read_text(encoding="utf-8"), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(ROOT)}

        def run_ok(mod, *args):
            res = subprocess.run(
                [sys.executable, "-B", "-m", mod, "--home", str(empty_home), *args],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, f"{mod} {args}: {res.stdout}\n{res.stderr}")
            return json.loads(res.stdout)

        self.assertEqual(run_ok("autolab_p.cli", "list"), [])
        self.assertEqual(run_ok("autolab_p.cli", "specs"), [])
        self.assertEqual(run_ok("autolab_p.cli", "env", "list"), [])
        self.assertEqual(run_ok("autolab_p.cli", "pool", "status")["nodes"][0]["node"], "local")
        self.assertEqual(run_ok("autolab.cli", "list"), [])
        self.assertEqual(run_ok("autolab.cli", "specs"), [])
        self.assertEqual(run_ok("autolab.cli", "pool", "status")["nodes"][0]["node"], "local")
        self.assertFalse((empty_home / "autolab.sqlite").exists())
