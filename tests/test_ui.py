"""The read-only UI (docs/design.md, UI): GET/HEAD only, escaped, the ledger bytes never change."""

import base64
import hashlib
import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

from support import EX, ROOT, LabCase

from autolab import pipeline, ui

EVIL = '<script>alert("x")</script>'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class UiCase(LabCase):
    def setUp(self):
        super().setUp()
        writer = self.lab()
        self.examples(writer)
        self.done = self.run_exp(writer, EX / "linear/exp-ab.yaml")
        self.home, self.pool = writer.home, self.tmp / "pool-home.yaml"
        self.before = sha(self.home / "autolab.sqlite")

    def serve(self, pool=None, host="127.0.0.1"):
        lab = pipeline.Lab(self.home, pool, read_only=True)
        httpd = ui.server(lab, host, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
        self.addCleanup(stop)
        self.port = httpd.server_address[1]
        return lab

    def get(self, path, method="GET", host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, headers={"Host": host or f"127.0.0.1:{self.port}"})
            answer = conn.getresponse()
            return answer.status, dict(answer.getheaders()), answer.read()
        finally:
            conn.close()

    def api(self, path):
        status, _, body = self.get(path)
        self.assertEqual(status, 200, body)
        return json.loads(body)


class ReadOnly(UiCase):
    def test_every_page_answers_and_the_ledger_bytes_never_change(self):
        self.serve(self.pool)
        exp_id = self.done["exp_id"]
        runs = [r["run_id"] for r in self.api(f"/api/exp/{exp_id}")["trace"]["runs"]]
        for path in ["/", "/pool", "/specs", "/api/experiments", "/api/specs", "/api/pool",
                     f"/exp/{exp_id}", f"/api/exp/{exp_id}",
                     *[f"/run/{r}" for r in runs], *[f"/api/run/{r}" for r in runs],
                     *[f"/api/run/{r}/log" for r in runs], *[f"/api/run/{r}/artifact" for r in runs],
                     f"/exp/{exp_id}?refresh=5"]:
            status, headers, body = self.get(path)
            self.assertEqual(status, 200, (path, body[:300]))
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_the_views_show_the_ledger(self):
        self.serve(self.pool)
        exp_id = self.done["exp_id"]
        home = self.api("/api/experiments")
        row = next(r for r in home["experiments"] if r["exp_id"] == exp_id)
        self.assertEqual((row["verdict"], row["tier"], row["state"]), ("supported", "smoke", "done"))
        self.assertEqual(row["benchmark"], "linear-check@1")
        self.assertEqual(row["executor"], "fit-linear@1")
        self.assertEqual(row["design"], "ab")
        self.assertEqual(row["metric"], "accuracy")
        self.assertEqual(row["compare"], "fit - base")
        self.assertIsInstance(row["delta_mean"], float)
        self.assertIsNone(row["single_mean"])
        self.assertEqual(row["runs"], len(self.rows(pipeline.Lab(self.home, read_only=True), exp_id)))
        self.assertEqual(home["module_versions"], {**pipeline.MODULE_VERSIONS, "ui": ui.MODULE_VERSION})
        exp = self.api(f"/api/exp/{exp_id}")
        self.assertEqual((exp["compare"]["verdict"], exp["compare"]["recorded"]), ("supported", False))
        self.assertEqual(exp["trace"]["conclusion"]["aggregate_digest"], self.done["aggregate_digest"])
        self.assertEqual(exp["trace"]["design"]["kind"], "ab")
        run = self.api(f"/api/run/{exp['trace']['runs'][0]['run_id']}")
        self.assertTrue(run["audit"])
        self.assertEqual(run["label"], "verified")
        self.assertEqual(run["binding"]["node"], "local")
        self.assertTrue(run["evidence_digest"])
        self.assertIn("python_version", json.dumps(run["environment"]) + json.dumps(run["binding"]))
        page = self.get(f"/exp/{exp_id}")[2].decode()
        self.assertIn("supported", page)
        self.assertIn(f'href="/run/{exp["trace"]["runs"][0]["run_id"]}"', page)
        pool = self.api("/api/pool")
        self.assertEqual(pool["nodes"][0]["node"], "local")

    def test_methods_other_than_get_and_head_are_refused(self):
        self.serve()
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            status, headers, _ = self.get("/", method)
            self.assertEqual((status, headers.get("Allow")), (405, "GET, HEAD"), method)
        status, headers, body = self.get("/", "HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(headers["Content-Length"]), 0)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_unknown_and_malformed_requests(self):
        self.serve()
        exp_id = self.done["exp_id"]
        for path, want in (("/exp/no-such", 404), ("/run/no-such", 404), (f"/run/{exp_id}", 404),
                           ("/nothing", 404), ("/api/nothing", 404), ("/exp/a/b", 404), ("/exp/%3Cscript%3E", 400),
                           ("/run/..%2F..%2Fetc", 400), ("/exp//x", 400), ("/api/pool", 200),
                           ("/api/run/no-such/log", 404), ("/api/run/no-such/artifact", 404),
                           ("/api/run/%3Cscript%3E/log", 400), ("/api/run/x/other", 404)):
            status, headers, body = self.get(path)
            self.assertEqual(status, want, (path, body))
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertNotIn(b"<script", body)
        self.assertEqual(self.api("/api/pool")["pool"], None)          # no --pool: a note, no probe
        self.assertEqual(self.get("/", host="attacker.example")[0], 400)           # DNS rebinding
        for host in ("[::1]evil.com", "[::1]:80evil", "localhost:abc", "127.0.0.1.evil.com", "127.0.0.1:80:1"):
            self.assertEqual(self.get("/", host=host)[0], 400, host)             # IPv6 literal with a suffix
        for host in ("[::1]", f"[::1]:{self.port}", "127.0.0.1", "LOCALHOST"):
            self.assertEqual(self.get("/", host=host)[0], 200, host)
        self.assertEqual(self.get("/", host=f"localhost:{self.port}")[0], 200)

    def test_dynamic_values_are_escaped(self):
        self.serve()
        evil_row = {"exp_id": EVIL, "state": EVIL, "verdict": EVIL, "tier": EVIL, "plan_digest": EVIL, "runs": EVIL,
                    "benchmark": EVIL, "executor": EVIL, "metric": EVIL, "compare": EVIL}
        evil_spec = {"pin": EVIL, "kind": EVIL, "digest": EVIL, EVIL: EVIL}
        with mock.patch.object(ui.pipeline, "experiments", return_value=[evil_row]), \
                mock.patch.object(ui.pipeline, "specs", return_value=[evil_spec]):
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
        self.assertTrue(all(r["audit"] for r in exp["trace"]["runs"]))
        self.assertTrue(lab.audits)                                           # the second page is from the cache
        judged = exp["compare"]["arms"]["fit"]["runs"]["1"]                    # a run the verdict rests on
        files = pipeline.Lab(self.home, read_only=True).ledger.run(judged)["outputs"]["files"]
        path = lab.store.path(files[0]["sha256"])
        os.chmod(path, 0o644)
        path.write_bytes(b"y" * files[0]["size"])                            # same size, new bytes and mtime
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
        exp = self.api(f"/api/exp/{self.done['exp_id']}")
        self.assertFalse(next(r for r in exp["trace"]["runs"] if r["run_id"] == judged)["audit"])
        self.assertNotEqual(exp["compare"]["verdict"], "supported")


class Layout(UiCase):
    """ui 1.3: 3-tab navigation, filters, compact 5-axis health, logs & sealed artifacts, strict CSP."""

    def pages(self):
        exp_id = self.done["exp_id"]
        runs = [r["run_id"] for r in self.api(f"/api/exp/{exp_id}")["trace"]["runs"]]
        return exp_id, runs, {p: self.get(p)[2].decode()
                              for p in ["/", "/pool", "/specs", f"/exp/{exp_id}", *[f"/run/{r}" for r in runs]]}

    def test_every_page_has_one_hashed_style_no_script_and_no_style_attribute(self):
        self.serve(self.pool)
        for path, body in self.pages()[2].items():
            with self.subTest(path):
                styles = re.findall(r"<style>(.*?)</style>", body, re.S)
                self.assertEqual(len(styles), 1)
                digest = base64.b64encode(hashlib.sha256(styles[0].encode()).digest()).decode()
                self.assertIn(f"'sha256-{digest}'", ui.CSP)
                self.assertNotRegex(body, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:|<img|<link|@import|url\(")
                self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">', body)
                self.assertEqual(body.count("<svg"), body.count("</svg>"))
                self.assertNotIn("<details open", body)
        self.assertNotIn("unsafe-inline", ui.CSP)

    def test_three_tabs_leaderboard_specs_and_pool(self):
        self.serve(self.pool)
        exp_id, runs, pages = self.pages()
        home, pool_page, specs_page = pages["/"], pages["/pool"], pages["/specs"]
        self.assertIn('<a class="on" href="/">Experiments</a>', home)
        self.assertIn('<a class="on" href="/pool">Pool</a>', pool_page)
        self.assertIn('<a class="on" href="/specs">Specs</a>', specs_page)
        self.assertIn("<th>benchmark / executor</th>", home)
        self.assertIn('<th class="num">result</th>', home)
        self.assertNotIn("Registered specs (", home)                       # moved to /specs
        self.assertNotIn("Module versions", home)                          # moved to folded /specs
        self.assertIn("<code>linear-check@1</code>", home)
        self.assertIn("fit-linear@1", home)
        self.assertIn('<span class="b ok">supported</span>', home)
        self.assertRegex(home, r"<td>20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}</td>")
        self.assertNotIn("{&quot;", home)
        self.assertIn('<span class="chip">kind=cpu</span>', specs_page)
        self.assertIn('<span class="chip">python3</span>', specs_page)
        self.assertIn("<details><summary>Module versions (", specs_page)
        self.assertNotIn("{&quot;", re.sub(r"<details>.*?</details>", "", specs_page, flags=re.S))
        self.assertIn("<h2>Node: local</h2>", pool_page)
        self.assertIn("<code>cpu0</code>", pool_page)
        self.assertIn("quiet policy", pool_page)
        self.assertIn('<span class="b ok">ready</span>', pool_page)

    def test_pool_page_without_pool_shows_setup_guidance(self):
        self.serve()
        status, _, body = self.get("/pool")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("~/.local/share/autolab/pool.yaml", text)
        self.assertIn("hot-loads it with no restart", text)
        self.assertIsNone(self.api("/api/pool")["pool"])
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_filters_on_home_and_specs(self):
        self.serve()
        exp_id = self.done["exp_id"]
        self.assertIn(exp_id, self.get("/?verdict=supported")[2].decode())
        self.assertIn("no matching experiments", self.get("/?verdict=not_supported")[2].decode())
        self.assertIn("no matching experiments", self.get("/?state=running")[2].decode())
        bogus = self.get("/?verdict=%3Cscript%3E")[2].decode()
        self.assertIn(exp_id, bogus)
        self.assertNotIn("<script", bogus)
        self.assertNotIn("verdict=", bogus.split('<div class="tools">', 1)[1].split("</div>", 1)[0])
        ex_only = self.get("/specs?kind=executor")[2].decode()
        self.assertIn("fit-linear@1", ex_only)
        self.assertNotIn("linear-check@1", ex_only)
        bm_only = self.get("/specs?kind=benchmark")[2].decode()
        self.assertIn("linear-check@1", bm_only)
        self.assertNotIn("fit-linear@1", bm_only)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)

    def test_the_experiment_page_leads_with_the_answer(self):
        self.serve()
        exp_id, runs, pages = self.pages()
        body = pages[f"/exp/{exp_id}"]
        compared = self.api(f"/api/exp/{exp_id}")["compare"]
        first_table = body.index("<table")
        for kpi in ("<h3>Verdict</h3>", "<h3>Compare fit - base</h3>", "<h3>Progress</h3>", "<h3>Specs</h3>"):
            self.assertLess(body.index(kpi), first_table, kpi)           # the KPI cards come before any table
        self.assertIn("<h2>Hypothesis and parameters</h2>", body)
        self.assertIn(f"{compared['delta']['mean']:+.4f}", body)
        self.assertLess(body.index('<svg class="chart"'), body.index("<h2>Slots and runs"))
        self.assertIn('<svg class="prog"', body)
        self.assertIn('class="fill done"', body)                          # every slot done
        self.assertIn("6<span class=\"sub\"> / 6 slots done", body)
        for column in ("stage / evaluator", "node / device", "duration", "metric", "label", "axes"):
            self.assertRegex(body, f'<th(?: class="num")?>{column}</th>')
        self.assertNotIn("<th>phase</th>", body)                           # no run has a phase
        self.assertNotIn('<th class="num">try</th>', body)                 # every run is its first attempt
        self.assertIn("<td>eval · strict</td>", body)
        self.assertIn("<td>exec</td>", body)
        self.assertIn("local <code>cpu0</code>", body)
        self.assertIn('<span class="b ok" title="launch=started', body)
        self.assertIn(">5/5 ok</span>", body)
        self.assertIn(f'title="{runs[0]}">…{runs[0][-12:]}</code>', body)
        self.assertIn('<b title="accuracy">', body)
        self.assertNotIn("accuracy <b>", body)                             # metric name is in title, not repeated
        visible = re.sub(r"<details>.*?</details>", "", body, flags=re.S)
        self.assertNotIn("{&quot;", visible)                              # no raw JSON outside the folds
        self.assertEqual(body.count("<details>"), 2)
        bad_axes = ui.axes_summary({"stage": "eval", "launch": "crashed", "collection": "collected",
                                    "task": "failure", "official": "not_judged", "intervention": "not_triggered"})
        self.assertIn('class="b bad"', bad_axes)
        self.assertIn("launch: crashed", bad_axes)
        self.assertIn('class="b warn"', bad_axes)
        self.assertIn("official: not_judged", bad_axes)

    def test_run_logs_sealed_artifacts_and_api(self):
        lab = self.serve(self.pool)
        exp_id = self.done["exp_id"]
        runs = self.api(f"/api/exp/{exp_id}")["trace"]["runs"]
        eval_run = next(r["run_id"] for r in runs if r["stage"] == "eval")
        page = self.get(f"/run/{eval_run}")[2].decode()
        self.assertIn("<h2>Five axes</h2>", page)
        self.assertIn("<h2>Logs</h2>", page)
        self.assertIn("<h2>Sealed Artifacts (", page)
        self.assertIn('<span class="b info">ledger</span>', page)
        self.assertIn("Preview: metrics.json", page)
        self.assertIn(f'/api/run/{eval_run}/log', page)
        self.assertIn(f'/api/run/{eval_run}/artifact?path=metrics.json', page)
        log_doc = self.api(f"/api/run/{eval_run}/log?tail=1024")
        self.assertEqual((log_doc["run_id"], log_doc["source"]), (eval_run, "ledger"))
        self.assertEqual(self.get(f"/api/run/{eval_run}/log?tail=0")[0], 400)
        self.assertEqual(self.get(f"/api/run/{eval_run}/log?tail=abc")[0], 400)
        listed = self.api(f"/api/run/{eval_run}/artifact")
        self.assertTrue(any(f["path"] == "metrics.json" for f in listed["files"]))
        art = self.api(f"/api/run/{eval_run}/artifact?path=metrics.json")
        self.assertFalse(art["is_binary"])
        self.assertIn("accuracy", art["text"])
        self.assertEqual(self.get(f"/api/run/{eval_run}/artifact?path=..%2Fetc%2Fpasswd")[0], 404)
        self.assertEqual(self.get(f"/api/run/{eval_run}/artifact?max_bytes=0")[0], 400)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)
        # tamper sealed file -> 409 on API and alert on /run HTML
        files = pipeline.Lab(self.home, read_only=True).ledger.run(eval_run)["outputs"]["files"]
        target = lab.store.path(files[0]["sha256"])
        os.chmod(target, 0o644)
        target.write_bytes(b"X" * files[0]["size"])
        self.assertEqual(self.get(f"/api/run/{eval_run}/artifact?path={files[0]['path']}")[0], 409)
        tampered_page = self.get(f"/run/{eval_run}")[2].decode()
        self.assertIn("artifact_tampered", tampered_page)

    def test_refresh_links_and_breadcrumbs(self):
        self.serve()
        exp_id = self.done["exp_id"]
        body = self.get(f"/exp/{exp_id}?refresh=5")[2].decode()
        self.assertIn('<meta http-equiv="refresh" content="5">', body)
        self.assertIn(f'<a class="on" href="/exp/{exp_id}?refresh=5">5s</a>', body)
        self.assertIn(f'<a class="off" href="/exp/{exp_id}?refresh=0">Off</a>', body)
        self.assertIn(f'<a href="/api/exp/{exp_id}">JSON</a>', body)
        self.assertIn('<nav class="crumbs"><a href="/">Experiments</a> / ', body)
        self.assertIn(f"read-only (ui {ui.MODULE_VERSION})", body)

    def test_new_views_escape_every_value(self):
        self.serve(self.pool)
        exp_id = self.done["exp_id"]
        evil = {"verdict": EVIL, "tier": EVIL, "final": EVIL, "criteria": {"compare": EVIL, "metric": EVIL,
                                                                              "evaluator": EVIL, "supported_if": EVIL},
                "delta": {"mean": EVIL, "n": EVIL, "interval": {"low": EVIL}, "per_seed": {EVIL: EVIL}},
                "arms": {EVIL: {"mean": 0.5, "values": {EVIL: 0.25}, "not_judged": {EVIL: EVIL}, "tiers": [EVIL]}},
                "problems": [EVIL], "changed": [EVIL], "criteria_on_values": EVIL}
        with mock.patch.object(ui.pipeline, "compare", return_value=evil):
            status, _, body = self.get(f"/exp/{exp_id}")
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script", body)
        self.assertIn(b'<div class="alert"><b>problem</b> &lt;script&gt;', body)
        self.assertIn(b'<text class="lbl" x="110" y="27" text-anchor="end">&lt;script&gt;', body)
        evil_pool = {"pool": EVIL, "approval": {"default": EVIL}, "nodes": [{
            "node": EVIL, "transport": EVIL, "error": EVIL, "host": {"machine": EVIL, "memory_mib": 1024},
            "require_quiet": {EVIL: EVIL}, "devices": [{"uuid": EVIL, "accelerator": EVIL, "name": EVIL, "driver": EVIL}],
            "venvs": [], "caches": [{"name": EVIL, "digest": EVIL}]}]}
        with mock.patch.object(ui.pipeline, "pool_status", return_value=evil_pool):
            status, _, pbody = self.get("/pool")
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script", pbody)
        self.assertIn(b"&lt;script&gt;", pbody)
        run_id = self.api(f"/api/exp/{exp_id}")["trace"]["runs"][0]["run_id"]
        with mock.patch.object(ui.pipeline, "run_log", return_value={"source": "ledger", "size": 25, "truncated": False,
                                                                     "log_tail": EVIL, "note": EVIL}), \
                mock.patch.object(ui.pipeline, "artifact_read", side_effect=[
                    {"files": [{"path": "out.txt", "size": 25, "sha256": "a" * 64}]},
                    {"path": "out.txt", "size": 25, "truncated": False, "is_binary": False, "text": EVIL}]):
            status, _, rbody = self.get(f"/run/{run_id}")
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script", rbody)
        self.assertIn(b"&lt;script&gt;", rbody)
        exec_row = {"kind": "executor", "summary": {"params": {"lr": {"default": 0.1}},
                    "requires": {"compute": {"min_memory_gb": 8}, "runtime_provides": ["python3", "torch", EVIL]}}}
        rendered = ui.spec_summary(exec_row)
        self.assertNotIn("<script", rendered)
        self.assertNotIn("{", rendered)
        self.assertIn('<span class="chip">min_memory_gb=8</span>', rendered)
        self.assertIn('<span class="chip">torch</span>', rendered)
        self.assertEqual(ui.badge(EVIL), '<span class="b na">&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;</span>')
        self.assertIn('class="b bad"', ui.badge("tampered: rows changed"))
        self.assertIn('class="b bad"', ui.badge("refused"))

    def test_progress_counts_slots_whose_every_evaluator_ended(self):
        status = {"slots": [{"slot": "a/1", "runs": [{"stage": "eval", "evaluator": "x", "state": "ended"},
                                                      {"stage": "eval", "evaluator": "y", "state": "ended"}]},
                            {"slot": "a/2", "runs": [{"stage": "exec", "evaluator": "", "state": "ended"},
                                                      {"stage": "eval", "evaluator": "x", "state": "ended"},
                                                      {"stage": "eval", "evaluator": "y", "state": "running"}]},
                            {"slot": "a/3", "runs": []}]}
        rows = [r for s in status["slots"] for r in s["runs"]]
        self.assertEqual(ui.slot_progress(status, rows, ["x", "y"]), (1, 3, 4, 1))
        self.assertIn('width="33.33"', ui.progress(1, 3))
        self.assertNotIn("done", ui.progress(1, 3))
        self.assertIn('class="fill done" x="0" y="0" width="100.0"', ui.progress(3, 3))
        self.assertEqual(ui.duration({"started_at": 10.0, "ended_at": 72.5}), "62.5 s")

    def test_the_ui_stays_within_its_share_of_the_core(self):
        core = sorted((ROOT / "autolab").glob("*.py"))
        sizes = {p.stem: len(p.read_text(encoding="utf-8").splitlines()) for p in core}
        self.assertLessEqual(sizes["ui"] / sum(sizes.values()), 0.14)


class Command(UiCase):
    def test_autolab_ui_serves_the_home_read_only(self):
        child = subprocess.Popen([sys.executable, "-B", "-m", "autolab.cli", "--home", str(self.home), "ui",
                                  "--port", "0", "--quiet"], cwd=ROOT, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(ROOT)})
        try:
            first = json.loads(child.stdout.readline())
            self.assertTrue(first["read_only"])
            self.port = int(first["ui"].rsplit(":", 1)[1].strip("/"))
            self.assertEqual(self.get("/")[0], 200)
            self.assertEqual(self.get("/", "POST")[0], 405)
        finally:
            child.terminate()
            child.communicate(timeout=10)
        self.assertEqual(sha(self.home / "autolab.sqlite"), self.before)
