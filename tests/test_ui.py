"""The read-only UI (docs/design.md, UI): GET/HEAD only, escaped, the ledger bytes never change."""

import base64, hashlib, http.client, json, os, re, sqlite3, subprocess, sys, threading
from unittest import mock

from autolab import pipeline, ui
from support import EX, ROOT, LabCase, sha

EVIL = '<script>alert("x")</script>'


class UiCase(LabCase):
    def setUp(self):
        super().setUp()
        w = self.lab()
        self.examples(w)
        self.done = self.run_exp(w, EX / "linear/exp-ab.yaml")
        self.home, self.pool = w.home, self.tmp / "pool-home.yaml"
        self.before = sha(self.home / "autolab.sqlite")

    def serve(self, pool=None, host="127.0.0.1"):
        lab = pipeline.Lab(self.home, pool, read_only=True)
        httpd = ui.server(lab, host, 0)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        self.port = httpd.server_address[1]
        return lab

    def get(self, path, method="GET", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, headers={"Host": host or f"127.0.0.1:{self.port}"})
            ans = conn.getresponse()
            return ans.status, dict(ans.getheaders()), ans.read()
        finally:
            conn.close()

    def api(self, path):
        status, _, body = self.get(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)


class ReadOnly(UiCase):
    def test_every_page_answers_and_the_ledger_bytes_never_change(self):
        self.serve(self.pool)
        eid = self.done["exp_id"]
        runs = [r["run_id"] for r in self.api(f"/api/exp/{eid}")["trace"]["runs"]]
        for path in ["/", "/pool", "/specs", "/api/experiments", "/api/specs", "/api/pool", f"/exp/{eid}", f"/api/exp/{eid}",
                     *[f"/run/{r}" for r in runs], *[f"/api/run/{r}" for r in runs],
                     *[f"/api/run/{r}/log" for r in runs], *[f"/api/run/{r}/artifact" for r in runs], f"/exp/{eid}?refresh=5"]:
            status, headers, body = self.get(path)
            self.assertEqual(status, 200, (path, body[:300]))
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_the_views_show_the_ledger(self):
        self.serve(self.pool)
        eid = self.done["exp_id"]
        home = self.api("/api/experiments")
        row = next(r for r in home["experiments"] if r["exp_id"] == eid)
        self.assertEqual((row["verdict"], row["tier"], row["state"], row["benchmark"], row["executor"], row["design"],
                          row["metric"], row["compare"], row["single_mean"]),
                         ("supported", "smoke", "done", "linear-check@1", "fit-linear@1", "ab", "accuracy", "fit - base", None))
        self.assertIsInstance(row["delta_mean"], float)
        self.assertEqual(row["runs"], len(self.rows(pipeline.Lab(self.home, read_only=True), eid)))
        self.assertEqual(home["module_versions"], {**pipeline.MODULE_VERSIONS, "ui": ui.MODULE_VERSION})
        exp = self.api(f"/api/exp/{eid}")
        self.assertEqual((exp["compare"]["verdict"], exp["compare"]["recorded"], exp["trace"]["conclusion"]["aggregate_digest"],
                          exp["trace"]["design"]["kind"]), ("supported", False, self.done["aggregate_digest"], "ab"))
        rid = exp["trace"]["runs"][0]["run_id"]
        run = self.api(f"/api/run/{rid}")
        self.assertTrue(run["audit"] and run["evidence_digest"] and "python_version" in json.dumps(run["environment"]) + json.dumps(run["binding"]))
        self.assertEqual((run["label"], run["binding"]["node"]), ("verified", "local"))
        page = self.get(f"/exp/{eid}")[2].decode()
        self.assertIn("supported", page)
        self.assertIn(f'href="/run/{rid}"', page)
        self.assertEqual(self.api("/api/pool")["nodes"][0]["node"], "local")

    def test_methods_other_than_get_and_head_are_refused(self):
        self.serve()
        for m in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            status, headers, _ = self.get("/", m)
            self.assertEqual((status, headers.get("Allow")), (405, "GET, HEAD"), m)
        status, headers, body = self.get("/", "HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(headers["Content-Length"]), 0)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_unknown_and_malformed_requests(self):
        self.serve()
        eid = self.done["exp_id"]
        for path, want in (("/exp/no-such", 404), ("/run/no-such", 404), (f"/run/{eid}", 404), ("/nothing", 404),
                           ("/api/nothing", 404), ("/exp/a/b", 404), ("/exp/%3Cscript%3E", 400), ("/run/..%2F..%2Fetc", 400),
                           ("/exp//x", 400), ("/api/pool", 200), ("/api/run/no-such/log", 404), ("/api/run/no-such/artifact", 404),
                           ("/api/run/%3Cscript%3E/log", 400), ("/api/run/x/other", 404)):
            status, headers, body = self.get(path)
            self.assertEqual((status, headers["X-Content-Type-Options"]), (want, "nosniff"), (path, body))
            self.assertNotIn(b"<script", body)
        self.assertIsNone(self.api("/api/pool")["pool"])
        for host in ("attacker.example", "[::1]evil.com", "[::1]:80evil", "localhost:abc", "127.0.0.1.evil.com", "127.0.0.1:80:1"):
            self.assertEqual(self.get("/", host=host)[0], 400, host)
        for host in ("[::1]", f"[::1]:{self.port}", "127.0.0.1", "LOCALHOST", f"localhost:{self.port}"):
            self.assertEqual(self.get("/", host=host)[0], 200, host)

    def test_dynamic_values_are_escaped(self):
        self.serve()
        evil_row = {k: EVIL for k in ("exp_id", "state", "verdict", "tier", "plan_digest", "runs", "benchmark", "executor", "metric", "compare")}
        with mock.patch.object(ui.pipeline, "experiments", return_value=[evil_row]), \
                mock.patch.object(ui.pipeline, "specs", return_value=[{"pin": EVIL, "kind": EVIL, "digest": EVIL, EVIL: EVIL}]):
            for path in ("/", "/specs"):
                status, _, body = self.get(path)
                self.assertEqual(status, 200, path)
                self.assertNotIn(b"<script", body, path)
                self.assertIn(b"&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", body, path)

    def test_a_read_only_lab_cannot_write_or_create(self):
        lab = pipeline.Lab(self.home, read_only=True)
        with self.assertRaises(sqlite3.OperationalError):
            pipeline.register(lab, [EX / "runtime/cpu-python.yaml"])
        with self.assertRaises(sqlite3.OperationalError):
            lab.ledger.event("ui", "probe")
        missing = self.tmp / "no-home"
        with self.assertRaises(sqlite3.OperationalError):
            pipeline.Lab(missing, read_only=True)
        self.assertFalse(missing.exists())
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_a_changed_artifact_is_seen_by_the_cached_audit(self):
        lab = self.serve()
        exp = self.api(f"/api/exp/{self.done['exp_id']}")
        self.assertTrue(all(r["audit"] for r in exp["trace"]["runs"]) and lab.audits)
        judged = exp["compare"]["arms"]["fit"]["runs"]["1"]
        files = pipeline.Lab(self.home, read_only=True).ledger.run(judged)["outputs"]["files"]
        p = lab.store.path(files[0]["sha256"])
        os.chmod(p, 0o644)
        p.write_bytes(b"y" * files[0]["size"])
        os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 10**9))
        exp = self.api(f"/api/exp/{self.done['exp_id']}")
        self.assertFalse(next(r for r in exp["trace"]["runs"] if r["run_id"] == judged)["audit"])
        self.assertNotEqual(exp["compare"]["verdict"], "supported")


class Layout(UiCase):
    def pages(self):
        eid = self.done["exp_id"]
        runs = [r["run_id"] for r in self.api(f"/api/exp/{eid}")["trace"]["runs"]]
        return eid, runs, {p: self.get(p)[2].decode() for p in ["/", "/pool", "/specs", f"/exp/{eid}", *[f"/run/{r}" for r in runs]]}

    def test_every_page_has_one_hashed_style_no_script_and_no_style_attribute(self):
        self.serve(self.pool)
        st_css, hdrs_css, body_css = self.get("/static/style.css")
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", hdrs_css["Content-Type"])
        self.assertEqual(hdrs_css["X-Content-Type-Options"], "nosniff")
        self.assertIn(b"prefers-color-scheme: dark", body_css)
        for path, body in self.pages()[2].items():
            with self.subTest(path):
                self.assertIn('<link rel="stylesheet" href="/static/style.css">', body)
                self.assertNotIn("<style", body.lower())
                self.assertIn("style-src 'self'", ui.CSP)
                self.assertNotRegex(body, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:|<img|@import|url\(")
                self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">', body)
                self.assertEqual(body.count("<svg"), body.count("</svg>"))
                self.assertNotIn("<details open", body)
        self.assertNotIn("unsafe-inline", ui.CSP)

    def test_three_tabs_leaderboard_specs_and_pool(self):
        self.serve(self.pool)
        _, _, pages = self.pages()
        home, pool_p, specs_p = pages["/"], pages["/pool"], pages["/specs"]
        for text, tok in ((home, '<a class="on" href="/">Experiments</a>'), (pool_p, '<a class="on" href="/pool">Pool</a>'),
                          (specs_p, '<a class="on" href="/specs">Specs</a>'), (home, "<th>benchmark / executor</th>"),
                          (home, '<th class="num">result</th>'), (home, "<code>linear-check@1</code>"), (home, "fit-linear@1"),
                          (home, '<span class="b ok">supported</span>'), (specs_p, '<span class="chip">kind=cpu</span>'),
                          (specs_p, '<span class="chip">python3</span>'), (specs_p, "<details><summary>Module versions ("),
                          (pool_p, "<h2>Node: local</h2>"), (pool_p, "<code>cpu0</code>"), (pool_p, "quiet policy"), (pool_p, '<span class="b ok">ready</span>')):
            self.assertIn(tok, text)
        for absent in ("Registered specs (", "Module versions", "{&quot;"): self.assertNotIn(absent, home)
        self.assertRegex(home, r"<td>20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}</td>")
        self.assertNotIn("{&quot;", re.sub(r"<details>.*?</details>", "", specs_p, flags=re.S))

    def test_pool_page_without_pool_shows_setup_guidance(self):
        self.serve()
        status, _, body = self.get("/pool")
        text = body.decode()
        self.assertEqual((status, self.api("/api/pool")["pool"], sha(self.home / "autolab.sqlite")), (200, None, self.before))
        self.assertIn("~/.local/share/autolab/pool.yaml", text)
        self.assertIn("hot-loads it with no restart", text)

    def test_filters_on_home_and_specs(self):
        self.serve()
        eid = self.done["exp_id"]
        self.assertIn(eid, self.get("/?verdict=supported")[2].decode())
        self.assertIn("no matching experiments", self.get("/?verdict=not_supported")[2].decode())
        self.assertIn("no matching experiments", self.get("/?state=running")[2].decode())
        bogus = self.get("/?verdict=%3Cscript%3E")[2].decode()
        self.assertIn(eid, bogus)
        self.assertNotIn("<script", bogus)
        self.assertNotIn("verdict=", bogus.split('<div class="tools">', 1)[1].split("</div>", 1)[0])
        ex_only, bm_only = self.get("/specs?kind=executor")[2].decode(), self.get("/specs?kind=benchmark")[2].decode()
        self.assertTrue("fit-linear@1" in ex_only and "linear-check@1" not in ex_only)
        self.assertTrue("linear-check@1" in bm_only and "fit-linear@1" not in bm_only)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_the_experiment_page_leads_with_the_answer(self):
        self.serve()
        eid, runs, pages = self.pages()
        body, compared = pages[f"/exp/{eid}"], self.api(f"/api/exp/{eid}")["compare"]
        first_table = body.index("<table")
        for k in ("<h3>Verdict</h3>", "<h3>Compare fit - base</h3>", "<h3>Progress</h3>", "<h3>Specs</h3>"):
            self.assertLess(body.index(k), first_table, k)
        self.assertLess(body.index('<svg class="chart"'), body.index("<h2>Slots and runs"))
        for tok in ("<h2>Hypothesis and parameters</h2>", f"{compared['delta']['mean']:+.4f}", '<svg class="prog"',
                    'class="fill done"', '6<span class="sub"> / 6 slots done', "<td>eval · strict</td>", "<td>exec</td>",
                    "local <code>cpu0</code>", '<span class="b ok" title="launch=started', ">5/5 ok</span>",
                    f'title="{runs[0]}">…{runs[0][-12:]}</code>', '<b title="accuracy">'):
            self.assertIn(tok, body)
        for col in ("stage / evaluator", "node / device", "duration", "metric", "label", "axes"):
            self.assertRegex(body, f'<th(?: class="num")?>{col}</th>')
        for absent in ("<th>phase</th>", '<th class="num">try</th>', "accuracy <b>"): self.assertNotIn(absent, body)
        self.assertNotIn("{&quot;", re.sub(r"<details>.*?</details>", "", body, flags=re.S))
        self.assertEqual(body.count("<details>"), 2)
        bad = ui.axes_summary({"stage": "eval", "launch": "crashed", "collection": "collected", "task": "failure", "official": "not_judged", "intervention": "not_triggered"})
        for tok in ('class="b bad"', "launch: crashed", 'class="b warn"', "official: not_judged"): self.assertIn(tok, bad)

    def test_run_logs_sealed_artifacts_and_api(self):
        lab = self.serve(self.pool)
        runs = self.api(f"/api/exp/{self.done['exp_id']}")["trace"]["runs"]
        er = next(r["run_id"] for r in runs if r["stage"] == "eval")
        page = self.get(f"/run/{er}")[2].decode()
        for tok in ("<h2>Five axes</h2>", "<h2>Logs</h2>", "<h2>Sealed Artifacts (", '<span class="b info">ledger</span>',
                    "Preview: metrics.json", f"/api/run/{er}/log", f"/api/run/{er}/artifact?path=metrics.json"):
            self.assertIn(tok, page)
        self.assertEqual((self.api(f"/api/run/{er}/log?tail=1024")["run_id"], self.api(f"/api/run/{er}/log?tail=1024")["source"]), (er, "ledger"))
        for bad_q, code in ((f"/api/run/{er}/log?tail=0", 400), (f"/api/run/{er}/log?tail=abc", 400),
                            (f"/api/run/{er}/artifact?path=..%2Fetc%2Fpasswd", 404), (f"/api/run/{er}/artifact?max_bytes=0", 400)):
            self.assertEqual(self.get(bad_q)[0], code)
        self.assertTrue(any(f["path"] == "metrics.json" for f in self.api(f"/api/run/{er}/artifact")["files"]))
        art = self.api(f"/api/run/{er}/artifact?path=metrics.json")
        self.assertTrue(not art["is_binary"] and "accuracy" in art["text"] and sha(self.home / "autolab.sqlite") == self.before)
        files = pipeline.Lab(self.home, read_only=True).ledger.run(er)["outputs"]["files"]
        target = lab.store.path(files[0]["sha256"])
        os.chmod(target, 0o644)
        target.write_bytes(b"X" * files[0]["size"])
        self.assertEqual(self.get(f"/api/run/{er}/artifact?path={files[0]['path']}")[0], 409)
        self.assertIn("artifact_tampered", self.get(f"/run/{er}")[2].decode())

    def test_refresh_links_and_breadcrumbs(self):
        self.serve()
        eid = self.done["exp_id"]
        body = self.get(f"/exp/{eid}?refresh=5")[2].decode()
        for tok in ('<meta http-equiv="refresh" content="5">', f'<a class="on" href="/exp/{eid}?refresh=5">5s</a>',
                    f'<a class="off" href="/exp/{eid}?refresh=0">Off</a>', f'<a href="/api/exp/{eid}">JSON</a>',
                    '<nav class="crumbs"><a href="/">Experiments</a> / ', f"read-only (ui {ui.MODULE_VERSION})"):
            self.assertIn(tok, body)

    def test_new_views_escape_every_value(self):
        self.serve(self.pool)
        eid = self.done["exp_id"]
        evil = {"verdict": EVIL, "tier": EVIL, "final": EVIL, "criteria": {k: EVIL for k in ("compare", "metric", "evaluator", "supported_if")},
                "delta": {"mean": EVIL, "n": EVIL, "interval": {"low": EVIL}, "per_seed": {EVIL: EVIL}},
                "arms": {EVIL: {"mean": 0.5, "values": {EVIL: 0.25}, "not_judged": {EVIL: EVIL}, "tiers": [EVIL]}},
                "problems": [EVIL], "changed": [EVIL], "criteria_on_values": EVIL}
        with mock.patch.object(ui.pipeline, "compare", return_value=evil):
            st, _, body = self.get(f"/exp/{eid}")
        self.assertEqual(st, 200)
        self.assertNotIn(b"<script", body)
        self.assertIn(b'<div class="alert"><b>problem</b> &lt;script&gt;', body)
        self.assertIn(b'<text class="lbl" x="110" y="27" text-anchor="end">&lt;script&gt;', body)
        evil_pool = {"pool": EVIL, "approval": {"default": EVIL}, "nodes": [{
            "node": EVIL, "transport": EVIL, "error": EVIL, "host": {"machine": EVIL, "memory_mib": 1024},
            "require_quiet": {EVIL: EVIL}, "devices": [{"uuid": EVIL, "accelerator": EVIL, "name": EVIL, "driver": EVIL}],
            "venvs": [], "caches": [{"name": EVIL, "digest": EVIL}]}]}
        with mock.patch.object(ui.pipeline, "pool_status", return_value=evil_pool):
            st, _, pbody = self.get("/pool")
        self.assertTrue(st == 200 and b"<script" not in pbody and b"&lt;script&gt;" in pbody)
        rid = self.api(f"/api/exp/{eid}")["trace"]["runs"][0]["run_id"]
        with mock.patch.object(ui.pipeline, "run_log", return_value={"source": "ledger", "size": 25, "truncated": False, "log_tail": EVIL, "note": EVIL}), \
                mock.patch.object(ui.pipeline, "artifact_read", side_effect=[
                    {"files": [{"path": "out.txt", "size": 25, "sha256": "a" * 64}]},
                    {"path": "out.txt", "size": 25, "truncated": False, "is_binary": False, "text": EVIL}]):
            st, _, rbody = self.get(f"/run/{rid}")
        self.assertTrue(st == 200 and b"<script" not in rbody and b"&lt;script&gt;" in rbody)
        rendered = ui.spec_summary({"kind": "executor", "summary": {"params": {"lr": {"default": 0.1}},
                                    "requires": {"compute": {"min_memory_gb": 8}, "runtime_provides": ["python3", "torch", EVIL]}}})
        self.assertTrue("<script" not in rendered and "{" not in rendered and '<span class="chip">min_memory_gb=8</span>' in rendered and '<span class="chip">torch</span>' in rendered)
        self.assertEqual(ui.badge(EVIL), '<span class="b na">&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;</span>')
        self.assertTrue('class="b bad"' in ui.badge("tampered: rows changed") and 'class="b bad"' in ui.badge("refused"))

    def test_progress_counts_slots_whose_every_evaluator_ended(self):
        status = {"slots": [{"slot": "a/1", "runs": [{"stage": "eval", "evaluator": "x", "state": "ended"}, {"stage": "eval", "evaluator": "y", "state": "ended"}]},
                            {"slot": "a/2", "runs": [{"stage": "exec", "evaluator": "", "state": "ended"}, {"stage": "eval", "evaluator": "x", "state": "ended"}, {"stage": "eval", "evaluator": "y", "state": "running"}]},
                            {"slot": "a/3", "runs": []}]}
        self.assertEqual(ui.slot_progress(status, [r for s in status["slots"] for r in s["runs"]], ["x", "y"]), (1, 3, 4, 1))
        self.assertIn('width="33.33"', ui.progress(1, 3))
        self.assertNotIn("done", ui.progress(1, 3))
        self.assertIn('class="fill done" x="0" y="0" width="100.0"', ui.progress(3, 3))
        self.assertEqual(ui.duration({"started_at": 10.0, "ended_at": 72.5}), "62.5 s")

    def test_the_ui_stays_within_its_share_of_the_core(self):
        sizes = {p.stem: len(p.read_text(encoding="utf-8").splitlines()) for p in sorted((ROOT / "autolab").glob("*.py"))}
        self.assertLessEqual(sizes["ui"] / sum(sizes.values()), 0.14)


class Command(UiCase):
    def test_autolab_ui_serves_the_home_read_only(self):
        child = subprocess.Popen([sys.executable, "-B", "-m", "autolab.cli", "--home", str(self.home), "ui", "--port", "0", "--quiet"],
                                 cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(ROOT)})
        try:
            first = json.loads(child.stdout.readline())
            self.assertTrue(first["read_only"])
            self.port = int(first["ui"].rsplit(":", 1)[1].strip("/"))
            self.assertEqual((self.get("/")[0], self.get("/", "POST")[0]), (200, 405))
        finally:
            child.terminate()
            child.communicate(timeout=10)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_empty_home_read_only_ui_zero_sqlite_and_hot_transition(self):
        empty_home = self.tmp / "empty-core-home"
        empty_home.mkdir()
        pool_file = self.tmp / "pool-empty-core.yaml"
        pool_file.write_text((self.tmp / "pool-home.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        (empty_home / "pool.yaml").write_text(pool_file.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertFalse((empty_home / "autolab.sqlite").exists())
        child = subprocess.Popen(
            [sys.executable, "-B", "-m", "autolab.cli", "--home", str(empty_home), "ui", "--port", "0", "--quiet"],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        try:
            first = json.loads(child.stdout.readline())
            self.assertTrue(first["read_only"])
            self.port = int(first["ui"].rsplit(":", 1)[1].strip("/"))
            for path in ("/", "/?lang=ko", "/pool", "/specs", "/api/experiments", "/api/pool", "/api/specs"):
                st, hdrs, body = self.get(path)
                self.assertEqual(st, 200, (path, body[:200]))
                self.assertIn("default-src 'none'", hdrs["Content-Security-Policy"])
            self.assertIn("No experiments yet", self.get("/")[2].decode())
            self.assertIn("아직 실행된 실험이 없습니다", self.get("/?lang=ko")[2].decode())
            self.assertFalse(self.api("/api/experiments")["ledger_initialized"])
            self.assertEqual(self.get("/exp/missing")[0], 404)
            self.assertEqual(self.get("/run/missing")[0], 404)
            self.assertEqual(self.get("/", "POST")[0], 405)
            self.assertFalse((empty_home / "autolab.sqlite").exists())
            # Hot-transition: run first experiment without restarting the UI server
            writer = pipeline.Lab(empty_home, pool_file)
            self.examples(writer)
            done = self.run_exp(writer, EX / "linear/exp-ab.yaml")
            api_after = self.api("/api/experiments")
            self.assertTrue(api_after["ledger_initialized"])
            self.assertTrue(any(r["exp_id"] == done["exp_id"] for r in api_after["experiments"]))
            self.assertIn(done["exp_id"], self.get("/")[2].decode())
        finally:
            child.terminate()
            child.communicate(timeout=10)
