"""Wave P2 regression tests covering all 19 Studio UI v4.0, security, certification, installer, UX/i18n/doc fixes."""

import csv
import hashlib
import http.client
import io
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml

from support import ROOT, build_unified_wheel, build_wheel, local_node, pool_doc, write_yaml

from autolab_p import (
    agent_loop,
    certification,
    pipeline,
    ui,
    ui_agent_view,
    ui_charts,
    ui_common,
    ui_detail,
    ui_loader,
    ui_report,
    ui_v08,
    ui_views,
)


def _http_req(port, path, method="GET", body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def _start_srv(lab, **kw):
    srv = ui.server(lab, "127.0.0.1", 0, **kw)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    return srv, thr, srv.server_address[1]


def _stop_srv(srv, thr):
    srv.shutdown()
    srv.server_close()
    thr.join(timeout=5)


def _make_cert_problem(tmp: Path, home: Path):
    from autolab.digest import digest_of
    from autolab.store import file_sha256

    node_dir = tmp / "node"
    pool_p = home / "pool.yaml"
    write_yaml(pool_p, pool_doc("p2-pool", [local_node(node_dir, python=sys.executable)]))
    ws = home / "workspaces/p2-cert"
    for sub in ("runtime", "cand-base", "cand-v2", "benchmark/data"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    write_yaml(
        ws / "runtime/runtime.yaml",
        {
            "schema": "autolab.runtime.v1", "name": "p2-rt", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": "3.10"}],
            "provides": ["python3"],
        },
    )
    (ws / "runtime/requirements.lock").write_text("", encoding="utf-8")
    for folder, name, ver, gain in (("cand-base", "p2-exec", "1", 0.5), ("cand-v2", "p2-exec", "2", 0.9)):
        write_yaml(
            ws / folder / "executor.yaml",
            {
                "schema": "autolab.executor.v1", "name": name, "version": ver, "evidence_tier": "smoke",
                "entry": "run.py", "files": ["run.py"],
                "params": {"gain": {"type": "number", "default": gain}},
                "outputs": [{"name": "pred.json", "kind": "file", "required": True}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            },
        )
        (ws / folder / "run.py").write_text(
            "import json, os, pathlib\n"
            "cfg = json.loads(pathlib.Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
            "out = pathlib.Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
            "(out / 'pred.json').write_text(json.dumps({'gain': cfg['params']['gain']}))\n",
            encoding="utf-8",
        )
    data_f = ws / "benchmark/data/cases.json"
    data_f.write_text("[]", encoding="utf-8")
    data_dg = "sha256:" + digest_of({"data/cases.json": file_sha256(data_f)})
    write_yaml(
        ws / "benchmark/benchmark.yaml",
        {
            "schema": "autolab.benchmark.v1", "name": "p2-bm", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/cases.json"], "digest": data_dg},
            "evaluators": [{"name": "ev", "entry": "score.py", "version": "1"}],
            "pass_env": ["AUTOLAB_EVAL_SCOPE"],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "metrics": {"primary": {"name": "score", "higher_is_better": True}, "secondary": ["exact_f1"]},
        },
    )
    (ws / "benchmark/score.py").write_text(
        "import json, os, pathlib\n"
        "out = pathlib.Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
        "pred = json.loads((pathlib.Path(os.environ['AUTOLAB_CONFIG']).parent / 'inputs/pred.json').read_text())\n"
        "scope = os.environ.get('AUTOLAB_EVAL_SCOPE', 'dev')\n"
        "val = round(float(pred['gain']) + (0.05 if scope == 'final_certification' else 0.0), 4)\n"
        "(out / 'metrics.json').write_text(json.dumps({\n"
        "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': val}, 'n': 2,\n"
        "  'not_judged': 0, 'official': 'success', 'task': 'success', 'secondary': {'exact_f1': val}\n"
        "}))\n"
        "(out / 'trajectory.svg').write_text('<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>')\n",
        encoding="utf-8",
    )
    exp_doc = {
        "schema": "autolab.exp.v1", "name": "p2-base-ab", "version": "1", "evidence_tier": "smoke",
        "hypothesis": "Candidate v2 improves dev score",
        "runtime": "p2-rt@1", "benchmark": "p2-bm@1",
        "design": {
            "kind": "ab",
            "arms": {"baseline": {"executor": "p2-exec@1"}, "candidate": {"executor": "p2-exec@2"}},
        },
        "seeds": [1],
        "criteria": {
            "evaluator": "ev", "metric": "score", "compare": "candidate - baseline",
            "supported_if": "> 0.0", "not_supported_if": "<= 0.0",
        },
        "compute": {"max_seconds_per_run": 30},
        "limits": {"total_seconds": 120, "max_runs": 4},
    }
    write_yaml(ws / "exp-ab.yaml", exp_doc)
    lab = pipeline.PhysLab(home)
    pipeline.register(
        lab,
        [
            ws / "runtime/runtime.yaml", ws / "cand-base/executor.yaml",
            ws / "cand-v2/executor.yaml", ws / "benchmark/benchmark.yaml",
        ],
    )
    prob = pipeline.create_problem(
        lab, "P2 Cert Problem", "Test cert firewall & UI",
        problem_id="p2-cert", domain="non_physical", workspace_dir=ws, benchmark_pin="p2-bm@1",
    )
    planned = pipeline.core_plan(lab, ws / "exp-ab.yaml")
    done = pipeline.core_run(lab, ws / "exp-ab.yaml", planned["plan_digest"], "owner", detach=False)
    pipeline.attach_experiment_to_problem(lab, "p2-cert", done["exp_id"])
    return lab, prob["problem_id"], done["exp_id"]


class WaveP2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wp2-", dir="/var/tmp"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_p2_p1_1_csv_formula_injection_defense(self):
        report = {
            "evidence": {"exp_id": "=cmd|' /C calc'!A0", "review_id": "+1+1"},
            "metrics": {
                "verdict": "-2+3", "review_verdict": "@SUM(A1:A2)", "evaluation_mode": "  =HYPERLINK()",
                "rows": [
                    {
                        "key": "\t=1+1", "baseline": -0.5, "candidate": -0.25, "delta": 0.25,
                        "relative_delta": -0.5, "direction": "max", "outcome_label": "\r=evil",
                        "constraint_violations": [],
                    },
                ],
            },
            "limitations": {
                "isolation_unverified": True, "isolation": "\tplain_tab",
                "notes": ["\rplain_cr", "safe note", "  -cmd"],
            },
        }
        csv_text = ui_report.render_report_csv(report)
        rows = list(csv.reader(io.StringIO(csv_text)))
        flat_notes = {r[1]: r for r in rows[1:]}
        self.assertTrue(flat_notes["exp_id"][8].startswith("'=cmd"))
        self.assertTrue(flat_notes["exp_id"][7].startswith("'-2+3"))
        self.assertTrue(flat_notes["review_verdict"][7].startswith("'@SUM"))
        self.assertTrue(flat_notes["review_verdict"][8].startswith("'+1+1"))
        self.assertTrue(flat_notes["review_id"][7].startswith("'  =HYPERLINK"))
        self.assertTrue(flat_notes["isolation"][8].startswith("'\tplain_tab"))
        metric_row = next(r for r in rows if r[0] == "metric")
        self.assertTrue(metric_row[1].startswith("'\t=1+1"))
        self.assertEqual(metric_row[2], "-0.5")
        self.assertEqual(metric_row[3], "-0.25")
        self.assertEqual(metric_row[5], "-0.5")
        self.assertTrue(metric_row[7].startswith("'\r=evil"))
        lim_notes = [r[8] for r in rows if r[0] == "limitation"]
        self.assertTrue(lim_notes[0].startswith("'\rplain_cr"))
        self.assertEqual(lim_notes[1], "safe note")
        self.assertTrue(lim_notes[2].startswith("'  -cmd"))

    def test_p2_p1_2_html_injection_href_scheme_and_p2_2_item_ci(self):
        # [P2-P1-2] valid[0]['n'] escaped in _fmt_item_ci_cell
        ci_html = ui_detail._fmt_item_ci_cell([
            {"interval": {"kind": "wilson", "low": 0.25, "high": 0.75}, "n": "<img src=x onerror=alert(1)>"},
        ])
        self.assertNotIn("<img", ci_html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", ci_html)
        # [P2-P2-2] _fmt_item_ci_entry plain text without double-escaped DASH span
        entry_plain = ui_detail._fmt_item_ci_entry({"interval": {"kind": "wilson", "low": None, "high": 0.8}, "n": 10})
        self.assertEqual(entry_plain, "wilson [-, 0.8000] · n=10")
        self.assertNotIn("<span", entry_plain)
        self.assertNotIn("&lt;span", ui_common.e(entry_plain))
        # [P2-P1-2] _rd_counts escapes all fields & translates 'fail'
        rd_html = ui_v08.render_external_runs_cards(
            [], [],
            [{
                "eval_id": "rd-xss",
                "episode_counts": {"completed": "<b>1</b>", "total": "<i>2</i>", "task_failure": "<script>x</script>"},
            }],
            lang="ko",
        )
        self.assertNotIn("<b>1</b>", rd_html)
        self.assertNotIn("<script>x</script>", rd_html)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", rd_html)
        self.assertIn("실패", rd_html)
        self.assertNotIn("(fail ", rd_html)
        # [P2-P1-2] chat links only allow safe local paths & fallback label
        chat_h = ui_agent_view._chat_thread_html(
            [{
                "role": "assistant", "text": "hello",
                "links": [
                    {"href": "javascript:alert(1)", "label": "bad1"},
                    {"href": "https://evil.example/steal", "label": "bad2"},
                    {"href": "//evil.example/proto", "label": "bad3"},
                    {"href": "/problem/p1"},
                    {"href": "/exp/e1", "label": "Open"},
                ],
            }],
            "/agent", "", "en", False,
        )
        self.assertNotIn("javascript:", chat_h)
        self.assertNotIn("evil.example", chat_h)
        self.assertIn('href="/problem/p1">/problem/p1</a>', chat_h)
        self.assertIn('href="/exp/e1">Open</a>', chat_h)

    def test_p2_p1_3_import_media_hardening_and_p2_6_p2_7(self):
        home = self.tmp / "home-media"
        home.mkdir()
        lab = pipeline.PhysLab(home, read_only=True, allow_missing=True)
        imp_dir = home / "imports"
        imp_dir.mkdir(parents=True)
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        svg_ok = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'
        svg_nul = b"<svg>\x00</svg>"
        svg_big = b"<svg>" + b"a" * 270000 + b"</svg>"
        outside = self.tmp / "secret.png"
        outside.write_bytes(png_bytes)
        mdir = imp_dir / "imp-1/media/baseline"
        mdir.mkdir(parents=True)
        for name, data in (("ok.png", png_bytes), ("ok.svg", svg_ok), ("nul.svg", svg_nul), ("big.svg", svg_big), ("nosha.png", png_bytes)):
            (mdir / name).write_bytes(data)
        (mdir / "sym.png").symlink_to(outside)
        (imp_dir / "imp-1.json").write_text(
            json.dumps({
                "import_id": "imp-1",
                "media": {
                    "baseline": [
                        {"name": "ok.png", "sha256": hashlib.sha256(png_bytes).hexdigest()},
                        {"name": "ok.svg", "sha256": hashlib.sha256(svg_ok).hexdigest()},
                        {"name": "nul.svg", "sha256": hashlib.sha256(svg_nul).hexdigest()},
                        {"name": "big.svg", "sha256": hashlib.sha256(svg_big).hexdigest()},
                        {"name": "nosha.png", "sha256": ""},
                        {"name": "sym.png", "sha256": hashlib.sha256(png_bytes).hexdigest()},
                    ],
                },
            }),
            encoding="utf-8",
        )
        (imp_dir / "imp-corrupt.json").write_text("{not-json", encoding="utf-8")
        (imp_dir / "imp-sym.json").symlink_to(outside)
        srv, thr, port = _start_srv(lab)
        try:
            st, hdrs, body = _http_req(port, "/import/imp-1/media/baseline/ok.png")
            self.assertEqual((st, body, hdrs.get("Accept-Ranges")), (200, png_bytes, "none"))
            st_s, hdrs_s, _ = _http_req(port, "/import/imp-1/media/baseline/ok.svg")
            self.assertEqual((st_s, hdrs_s.get("Content-Security-Policy")), (200, ui.SVG_CSP))
            self.assertEqual(_http_req(port, "/import/imp-1/media/baseline/nosha.png")[0], 409)
            self.assertEqual(_http_req(port, "/import/imp-1/media/baseline/sym.png")[0], 400)
            self.assertEqual(_http_req(port, "/import/imp-1/media/baseline/nul.svg")[0], 400)
            self.assertEqual(_http_req(port, "/import/imp-1/media/baseline/big.svg")[0], 400)
            self.assertEqual(_http_req(port, "/import/imp-corrupt/media/baseline/ok.png")[0], 400)
            self.assertEqual(_http_req(port, "/import/imp-sym/media/baseline/ok.png")[0], 400)
            # [P2-P2-7] Long Korean query (>512 bytes, <=2048) returns 200; >2048 returns 400
            long_ko = "/?q=" + ("%EA%B0%80" * 70)
            self.assertGreater(len(long_ko), 512)
            self.assertEqual(_http_req(port, long_ko)[0], 200)
            self.assertEqual(_http_req(port, "/?q=" + ("a" * 2050))[0], 400)
        finally:
            _stop_srv(srv, thr)

    def test_p2_p1_4_timeout_concurrency_and_post_type_guards(self):
        self.assertEqual(ui.Handler.timeout, 15)
        self.assertEqual(ui_common.vram_bar("²"), ui_common.DASH)
        self.assertEqual(ui_common.vram_bar(True), ui_common.DASH)
        home = self.tmp / "home-post"
        home.mkdir()
        lab = pipeline.PhysLab(home, read_only=True, allow_missing=True)
        srv, thr, port = _start_srv(lab, agent_enabled=True, agent_mode="none")
        try:
            self.assertEqual(srv._MAX_CONCURRENT, 64)
            # Saturate concurrency semaphore -> immediate 503
            for _ in range(srv._MAX_CONCURRENT):
                self.assertTrue(srv._req_sem.acquire(blocking=False))
            try:
                st_503, _, body_503 = _http_req(port, "/")
                self.assertEqual(st_503, 503)
                self.assertIn(b"503 too many requests", body_503)
            finally:
                for _ in range(srv._MAX_CONCURRENT):
                    srv._req_sem.release()
            self.assertEqual(_http_req(port, "/")[0], 200)
            # Non-ASCII Content-Length returns 400 (never 500)
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                raw_req = (
                    f"POST /api/agent/chat HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                    "Content-Type: application/json\r\nContent-Length: \xc2\xb2\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("latin1")
                sock.sendall(raw_req)
                resp_head = sock.recv(4096)
            self.assertTrue(resp_head.startswith(b"HTTP/1.0 400 ") or resp_head.startswith(b"HTTP/1.1 400 "), resp_head)
            # Malformed types on /api/agent/auto and /api/agent/chat -> 400 (never 500)
            hdrs = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
            for bad in ({"action": 123}, {"action": "weird"}, {"max_rounds": True}, {"max_rounds": "abc"}, {"goal": []}):
                st, _, _ = _http_req(port, "/api/agent/auto", "POST", json.dumps(bad).encode(), hdrs)
                self.assertEqual(st, 400, f"/api/agent/auto {bad!r} -> {st}")
            for bad in ({"action_args": ["a"]}, {"message": 123}, {"action": []}, {"run_now": "yes"}, {"lang": 99}):
                st, _, _ = _http_req(port, "/api/agent/chat", "POST", json.dumps(bad).encode(), hdrs)
                self.assertEqual(st, 400, f"/api/agent/chat {bad!r} -> {st}")
        finally:
            _stop_srv(srv, thr)

    def test_p2_p1_5_certification_firewall_decisions_card_and_p2_1_6_corrupt_trace(self):
        home = self.tmp / "home-cert"
        home.mkdir()
        lab, pid, dev_eid = _make_cert_problem(self.tmp, home)
        cert = certification.certify_candidate(
            lab, pid, pin="p2-exec@2", baseline_pin="p2-exec@1", granted_by="owner",
        )
        cert_eid = cert["exp_id"]
        cert_runs = pipeline.trace(lab, cert_eid)["runs"]
        cert_rid = next(r["run_id"] for r in cert_runs if r["stage"] == "eval")
        # Agent observe_problem never receives certification records (before planting corrupt file)
        obs = agent_loop.observe_problem(lab, pid)
        obs_txt = json.dumps(obs.to_dict(), default=str)
        self.assertNotIn(cert["cert_id"], obs_txt)
        self.assertNotIn(cert_eid, obs_txt)
        # Plant corrupt message trace JSONL (corrupt cert JSON planted after 403 check to verify P3-P1-1 409 fail-closed)
        msg_dir = home / "messages"
        msg_dir.mkdir(parents=True, exist_ok=True)
        (msg_dir / f"trc-{pid}.jsonl").write_text("{bad-json-line\n", encoding="utf-8")
        # Verify render_message_trace_fold displays 'problems' (envelope.verify_chain key)
        fold_h = ui_common.render_message_trace_fold(
            {"ok": False, "messages": [], "problems": ["line 2: dangling parent"]}, lang="ko",
        )
        self.assertIn("line 2: dangling parent", fold_h)

        ro_lab = pipeline.PhysLab(home, read_only=True)
        srv, thr, port = _start_srv(ro_lab)
        try:
            # 1) /experiments and /api/experiments exclude certification exp
            st_e, _, body_e = _http_req(port, "/api/experiments")
            self.assertEqual(st_e, 200)
            exp_ids = [r["exp_id"] for r in json.loads(body_e)["experiments"]]
            self.assertIn(dev_eid, exp_ids)
            self.assertNotIn(cert_eid, exp_ids)
            st_eh, _, html_e = _http_req(port, "/experiments")
            self.assertEqual(st_eh, 200)
            self.assertNotIn(cert_eid, html_e.decode("utf-8"))
            # 2) Direct inspection of cert exp/run/report/artifact blocked with 403 private_split_forbidden
            for blocked in (
                f"/exp/{cert_eid}", f"/api/exp/{cert_eid}", f"/exp/{cert_eid}/report?format=json",
                f"/run/{cert_rid}", f"/api/run/{cert_rid}", f"/api/run/{cert_rid}/log",
                f"/api/run/{cert_rid}/artifact", f"/run/{cert_rid}/artifact/trajectory.svg",
            ):
                st_b, _, body_b = _http_req(port, blocked)
                self.assertEqual(st_b, 403, f"{blocked} -> {st_b} {body_b!r}")
                self.assertIn(b"private_split_forbidden", body_b)
            # 2b) Plant corrupt certification JSON -> direct inspection fails-closed with 409 (Wave P3-P1-1)
            (home / "certifications/cert-broken.json").write_text("{corrupt", encoding="utf-8")
            st_c, _, body_c = _http_req(port, f"/exp/{cert_eid}")
            self.assertEqual(st_c, 409, f"{st_c} {body_c!r}")
            self.assertIn(b"corrupt_certification_record", body_c)
            # 3) /problem/<pid>?tab=decisions renders read-only certification card & isolates corrupt files
            for lang_q, exp_lbl in (("?tab=decisions", "External Certifications"), ("?tab=decisions&lang=ko", "외부 인증 기록")):
                st_p, _, html_p = _http_req(port, f"/problem/{pid}{lang_q}")
                self.assertEqual(st_p, 200)
                txt_p = html_p.decode("utf-8")
                self.assertIn(exp_lbl, txt_p)
                self.assertIn(cert["cert_id"], txt_p)
                self.assertIn(cert["candidate_pin"], txt_p)
                self.assertNotIn(f"/exp/{cert_eid}", txt_p)
            st_pa, _, body_pa = _http_req(port, f"/api/problems/{pid}")
            self.assertEqual(st_pa, 200)
            p_doc = json.loads(body_pa)
            self.assertEqual(len(p_doc["certifications"]), 1)
            self.assertEqual(p_doc["certifications"][0]["cert_id"], cert["cert_id"])
            warn_paths = [Path(w["path"]).name for w in p_doc["corrupt_warnings"]]
            self.assertIn("cert-broken.json", warn_paths)
            self.assertIn(f"trc-{pid}.jsonl", warn_paths)
            # 4) /api/agent never exposes certification records
            st_ag, _, body_ag = _http_req(port, "/api/agent")
            self.assertEqual(st_ag, 200)
            self.assertNotIn(cert["cert_id"], body_ag.decode("utf-8"))
        finally:
            _stop_srv(srv, thr)

    def test_p2_p1_7_nan_inf_p2_p1_8_badges_and_p2_ux_i18n_docs(self):
        # [P2-P1-7] NaN / Inf / 1e308 never crash SVG charts or helpers
        arms = {
            "bad": {"mean": float("nan"), "values": {"1": float("inf"), "2": float("-inf")}},
            "ok": {"mean": 0.5, "values": {"1": 0.4, "2": 0.6}},
        }
        svg_arm = ui_charts.arm_chart(arms, "score", lang="ko")
        self.assertIn("<svg", svg_arm)
        self.assertNotIn("nan", svg_arm.lower())
        self.assertIn("아직 평가된 수치가 없습니다", ui_charts.arm_chart({"a": {"mean": float("nan"), "values": {}}}, "score", lang="ko"))
        prob_nan = {
            "metric": "score",
            "experiments": [
                {"index": 1, "exp_id": "e1", "score": float("nan")},
                {"index": 2, "exp_id": "e2", "score": float("inf")},
                {"index": 3, "exp_id": "e3", "score": 0.75, "verdict": "supported"},
            ],
        }
        svg_tr = ui_charts.problem_trend_chart(prob_nan, lang="en")
        self.assertIn("<svg", svg_tr)
        self.assertNotIn("nan", svg_tr.lower())
        self.assertEqual(ui_common.num(float("nan")), ui_common.DASH)
        self.assertEqual(ui_common.delta_bar(float("inf")), ui_common.DASH)
        # [P2-P1-8] badge(..., key="warn"|"info"|"phys"|"ok") preserves intended tones
        self.assertIn('class="b warn"', ui_common.badge("experimental", key="warn"))
        self.assertIn('class="b info"', ui_common.badge("smoke", key="info"))
        self.assertIn('class="b phys"', ui_common.badge("mujoco-bridge", key="phys"))
        self.assertIn('class="b ok"', ui_common.badge("container", key="ok"))
        self.assertIn("미검증", ui_common.badge("unverified", lang="ko"))
        # [P2-P2-1] with_lang preserves #fragment
        self.assertEqual(ui_common.with_lang("/problem/p1#decisions", "ko", True), "/problem/p1?lang=ko#decisions")
        self.assertEqual(
            ui_common.with_lang("/problem/p1?tab=decisions#decisions", "ko", True),
            "/problem/p1?tab=decisions&lang=ko#decisions",
        )
        # [P2-P2-3] non-ledger ID in decision table renders <code>, not 404 /exp/<id> link
        dec_html = ui_v08.render_problem_decisions_tab(
            {"problem_id": "p1", "experiments": [{"exp_id": "exp-ledger-1", "index": 1}]},
            [
                {"action": "adopt", "exp_id": "imp-ext-1", "reason": "from import", "ts": 1700000000},
                {"action": "hold", "exp_id": "exp-ledger-1", "reason": "ledger", "ts": 1700000001},
            ],
            [], [], lang="en",
        )
        self.assertNotIn('href="/exp/imp-ext-1"', dec_html)
        self.assertIn("<code>imp-ext-1</code>", dec_html)
        self.assertIn('href="/exp/exp-ledger-1"', dec_html)
        # [P2-P2-4] empty /templates?installed=1 renders empty state card
        home_empty = self.tmp / "home-empty"
        home_empty.mkdir()
        ro_empty = pipeline.PhysLab(home_empty, read_only=True, allow_missing=True)
        with mock.patch.object(pipeline, "list_templates", return_value={"templates": [], "installed_count": 0}):
            vd_t, _ = ui_loader.load_templates(ro_empty, {"installed": ["1"]})
        _, body_t, _, _ = ui_views.render_templates(vd_t, lang="ko")
        self.assertIn("일치하는 템플릿이 없습니다", body_t)
        # [P2-P2-5] single before_after enables Compare everywhere
        ba_exps = [{"exp_id": "ba-1", "index": 1, "design": "before_after", "display_title": "BA"}]
        self.assertTrue(ui_common.can_compare(ba_exps))
        sub_h = ui_v08.render_problem_subtabs("p1", "overview", 1, 0, can_cmp=ui_common.can_compare(ba_exps))
        self.assertIn('href="/problem/p1/compare"', sub_h)
        # [P2-P2-8] 120-point SVG label stride + single list_problems call in load_problems
        many = {
            "metric": "score",
            "experiments": [
                {"index": i, "exp_id": f"e-{i}", "score": round(0.1 + 0.005 * i, 4), "is_champion": i == 77}
                for i in range(1, 121)
            ],
        }
        svg_120 = ui_charts.problem_trend_chart(many, lang="en")
        self.assertEqual(svg_120.count('class="trend-pt '), 120)
        self.assertLessEqual(svg_120.count('class="tick"'), 25)
        self.assertIn(">#1<", svg_120)
        self.assertIn(">#77<", svg_120)
        self.assertIn(">#120<", svg_120)
        with mock.patch.object(pipeline, "list_problems", wraps=pipeline.list_problems) as spy_lp:
            ui_loader.load_problems(ro_empty, {"q": ["abc"], "domain": ["physical"]})
            self.assertEqual(spy_lp.call_count, 1)
        # [P2-P2-9] i18n parity & envelope 9 kinds + 6 sec_* keys
        i18n = json.loads((ROOT / "autolab_p/ui_assets/i18n.json").read_text(encoding="utf-8"))
        self.assertEqual(set(i18n["en"]), set(i18n["ko"]))
        for k in (
            "b_unverified", "b_certified", "b_observation", "b_proposal", "b_stage", "b_plan",
            "b_job", "b_run", "b_review", "b_certification", "b_decision",
            "sec_avg_turns", "sec_exact_f1", "sec_log_loss", "sec_mae", "sec_resolve_rate", "sec_task_success",
            "lbl_on_violation", "lbl_allow_bridges", "chart_no_judged", "log_unavailable",
        ):
            self.assertIn(k, i18n["en"])
            self.assertIn(k, i18n["ko"])
        # [P2-P2-10] Honest docs & placeholders
        self.assertNotIn("dev vs held-out gap", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertNotIn("one hashed style sheet", (ROOT / "docs/design.md").read_text(encoding="utf-8"))
        self.assertIn("/static/style.css", (ROOT / "docs/design.md").read_text(encoding="utf-8"))
        self.assertNotIn("held_out, generalization_gap", (ROOT / "skills/autolab-p/SKILL.md").read_text(encoding="utf-8"))
        self.assertNotIn("held-out", i18n["en"]["prob_auto_goal_ph"])
        self.assertNotIn("미공개", i18n["ko"]["prob_auto_goal_ph"])
        self.assertNotIn("미공개", i18n["ko"]["prob_hyp_ph"])

    def test_p2_p1_9_installer_space_path_partial_venv_preserve_and_main_wrap(self):
        inst_txt = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('trap cleanup_tmp EXIT', inst_txt)
        self.assertIn('"${venv}/bin/python" -m pip install', inst_txt)
        self.assertIn('[ ! -x "${venv}/bin/pip" ]', inst_txt)
        self.assertTrue(inst_txt.rstrip().endswith('main "$@"'))
        syn = subprocess.run(["bash", "-n", str(ROOT / "install.sh")], capture_output=True, text=True, timeout=15)
        self.assertEqual(syn.returncode, 0, syn.stderr)

        # Live install in a path containing spaces with a broken partial venv!
        space_root = self.tmp / "my lab space"
        fake_home = space_root / "user home"
        custom_home = space_root / "autolab home"
        py_bin = self.tmp / "py-bin"
        wheels = self.tmp / "wheels"
        for d in (fake_home, custom_home, py_bin, wheels):
            d.mkdir(parents=True, exist_ok=True)
        (py_bin / "python3").symlink_to(sys.executable)
        yaml_whl = build_wheel(
            wheels, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"),
        )
        pkg_whl = build_unified_wheel(wheels)
        # Pre-create a broken partial venv (has bin/python, missing bin/pip)
        broken_venv = custom_home / "venv/bin"
        broken_venv.mkdir(parents=True)
        (broken_venv / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (broken_venv / "python").chmod(0o755)
        env = {
            "HOME": str(fake_home),
            "AUTOLAB_HOME": str(custom_home),
            "PATH": f"{py_bin}:/usr/bin:/bin",
            "AUTOLAB_P_SPEC": str(pkg_whl),
            "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"),
            "AUTOLAB_P_SKILL_SRC": str(ROOT / "skills/autolab-p/SKILL.md"),
            "AUTOLAB_TUTORIALS_SRC": str(ROOT / "tutorials"),
            "AUTOLAB_FORCE_VENV": "1",
            "AUTOLAB_SKIP_POOL_INIT": "1",
            "AUTOLAB_PIP_ARGS": f"--no-deps --no-index --no-build-isolation {yaml_whl}",
        }
        p1 = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(p1.returncode, 0, p1.stdout + "\n" + p1.stderr)
        self.assertTrue((custom_home / "venv/bin/pip").is_file())
        self.assertIn(f'--home "{custom_home}"', p1.stdout)
        # Add an extra user-installed template, then re-run default install.sh -> must preserve it!
        tdir = custom_home / "tutorials"
        shutil.copytree(ROOT / "tutorials/starters/01-linear-ab", tdir / "starters/01-linear-ab")
        p2 = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(p2.returncode, 0, p2.stdout + "\n" + p2.stderr)
        self.assertTrue((tdir / "starters/01-linear-ab/template.yaml").is_file())
        self.assertTrue((tdir / "starters/03-reach-safety-sim/template.yaml").is_file())
        # Forced failure cleans up all temp dirs/files via EXIT trap
        p3 = subprocess.run(
            ["bash", str(ROOT / "install.sh"), "--tutorials", "starters/no-such-tpl"],
            env=env, capture_output=True, text=True, timeout=180,
        )
        self.assertNotEqual(p3.returncode, 0)
        leftovers = [p.name for p in custom_home.glob(".tutorials.*")] + [p.name for p in custom_home.glob(".extract.*")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
