"""Wave R4 regression & end-to-end verification tests:
- CLI == MCP (43 tools) == Studio single-truth parity (including minimize direction, sort=best, delta_bar)
- MCP exp_review, message_trace, and run_artifact held_out/perturbed sanitization
- autolab-p verify exit code 1 on failure + assert_sim_only_workspace unknown_template fail-closed
- Studio local CSRF / Origin / Sec-Fetch-Site / Content-Type / Auto Mode 409 lock
- Studio corrupt-file isolation across problems, untruncated Home (>12 problems), .mov MIME,
  before_after case comparison, external-only problem decide/media/regressions, auto_synthesized decide
- 9-axis agentic verification gate (autolab_p/verifier.py) + autolab-p replay-check CLI
- Packaging (setuptools>=77.0.3), CI config, and install.sh --home propagation
"""

from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode

from autolab import envelope
from autolab_p import (
    agent_backends,
    agent_sandbox,
    mcp as phys_mcp,
    pipeline,
    projects,
    ui as studio_ui,
    verifier,
)
from autolab_p.ui_common import delta_bar
from support import ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml


def _cli(home, pool, *args):
    cmd = [sys.executable, "-B", "-m", "autolab_p.cli"]
    if home is not None:
        cmd += ["--home", str(home)]
    if pool is not None:
        cmd += ["--pool", str(pool)]
    cmd.extend(args)
    return subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=90,
    )


def _setup_min_metric_specs(ws: Path):
    """Build runtime, 2 executors, and a minimize (latency_ms) benchmark with sealed cases & .mov media."""
    for sub in ("rt", "exec-slow", "exec-fast", "bm"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    (ws / "rt/requirements.lock").write_text("", encoding="utf-8")
    write_yaml(ws / "rt/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "w4-rt", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": "3.10"}],
        "provides": ["python3"],
    })
    for sub, ver, lat in (("exec-slow", "1", 100.0), ("exec-fast", "2", 60.0)):
        (ws / sub / "run.py").write_text(
            "import json, os\nfrom pathlib import Path\n\n"
            f"def solve(x: int) -> float:\n    return {lat} + float(x) * 0.0\n\n"
            "if __name__ == '__main__':\n"
            "    out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "    out.mkdir(parents=True, exist_ok=True)\n"
            "    seed = int(os.environ.get('AUTOLAB_SEED', '1'))\n"
            "    (out / 'pred.json').write_text(json.dumps({'latency_ms': solve(seed)}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        write_yaml(ws / sub / "executor.yaml", {
            "schema": "autolab.executor.v1", "name": "w4-exec", "version": ver,
            "entry": "run.py", "files": ["run.py"],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "params": {"scale": {"type": "number", "default": 1.0}},
            "outputs": [{"name": "pred.json", "kind": "file", "required": True}],
            "evidence_tier": "smoke",
        })
    (ws / "bm/score.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text(encoding='utf-8'))\n"
        "job = Path(os.environ['AUTOLAB_CONFIG']).parent\n"
        "stage_dir = (job / cfg['inputs']) if cfg.get('inputs') else None\n"
        "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "if stage_dir is not None and (stage_dir / 'pred.json').is_file():\n"
        "    lat = float(json.loads((stage_dir / 'pred.json').read_text(encoding='utf-8'))['latency_ms'])\n"
        "    if cfg.get('phase') == 'after':\n        lat = 60.0\n"
        "else:\n"
        "    lat = 100.0\n"
        "c1_ok = (lat >= 90.0)\n"
        "recs = [\n"
        "    {'id': 'case-001', 'split': 'dev', 'passed': c1_ok, 'detail': '' if c1_ok else 'after regressed'},\n"
        "    {'id': 'case-002', 'split': 'dev', 'passed': True, 'detail': ''},\n"
        "    {'id': 'priv-001', 'split': 'held_out', 'passed': False, 'gold': 'TOP_SECRET_GOLD'},\n"
        "]\n"
        "(out / 'eval_report.json').write_text(json.dumps({\n"
        "    'dev_records': recs[:2], 'records': recs, 'held_out_score': 0.99, 'generalization_gap': 0.01\n"
        "}), encoding='utf-8')\n"
        "(out / 'held_out.json').write_text(json.dumps({'secret': 'DO_NOT_LEAK'}), encoding='utf-8')\n"
        "(out / 'clip.mov').write_bytes(b'\\x00\\x00\\x00\\x14ftypqt  MOVDATA')\n"
        "(out / 'metrics.json').write_text(json.dumps({\n"
        "    'schema': 'autolab.metrics.v1',\n"
        "    'primary': {'name': 'latency_ms', 'value': lat},\n"
        "    'secondary': {'dev_latency': lat},\n"
        "    'n': 2, 'not_judged': 0,\n"
        "}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (ws / "bm/data.json").write_text("[]\n", encoding="utf-8")
    data_dg = "sha256:014a0441145be0ad222c76cede670e9d7115acd55eed1efdd0854ff85924d413"
    write_yaml(ws / "bm/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "w4-bm-min", "version": "1",
        "data": {"files": ["data.json"], "digest": data_dg},
        "evaluators": [{"name": "lat-judge", "entry": "score.py", "version": "1"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "latency_ms", "higher_is_better": False}, "secondary": ["dev_latency"]},
        "evidence_tier": "smoke",
    })


class WaveR4Tests(unittest.TestCase):
    def _serve(self, lab, *, agent_enabled=False, manage_enabled=False, agent_mode="none"):
        srv = studio_ui.server(
            lab, "127.0.0.1", 0, verbose=False,
            agent_enabled=agent_enabled, manage_enabled=manage_enabled, agent_mode=agent_mode,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(timeout=5)))
        return srv, srv.server_address[1]

    def _req(self, port, path, method="GET", body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def test_min_direction_parity_mcp_41_tools_held_out_guard_and_csv(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home, ws, pool = tmp / "home", tmp / "ws", tmp / "pool.yaml"
            write_yaml(pool, pool_doc("w4", [local_node(tmp / "node", python=job_python())]))
            _setup_min_metric_specs(ws)
            lab = pipeline.PhysLab(home, pool)
            pipeline.register(lab, [
                ws / "rt/runtime.yaml", ws / "exec-slow/executor.yaml",
                ws / "exec-fast/executor.yaml", ws / "bm/benchmark.yaml",
            ])
            pipeline.create_problem(lab, "Latency Min", problem_id="lat-min", workspace_dir=ws)
            exp_a_y = ws / "exp-a.yaml"
            exp_b_y = ws / "exp-b.yaml"
            for ypath, name, exec_pin in (
                (exp_a_y, "lat-a", "w4-exec@1"),
                (exp_b_y, "lat-b", "w4-exec@2"),
            ):
                write_yaml(ypath, {
                    "schema": "autolab.exp.v1", "name": name, "version": "1", "evidence_tier": "smoke",
                    "runtime": "w4-rt@1", "executor": exec_pin, "benchmark": "w4-bm-min@1",
                    "design": {"kind": "single"},
                    "seeds": [1],
                    "criteria": {"evaluator": "lat-judge", "metric": "latency_ms"},
                })
            pl_a = pipeline.core_plan(lab, exp_a_y)
            exp_a = pipeline.core_run(lab, exp_a_y, pl_a["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "lat-min", exp_a)
            pl_b = pipeline.core_plan(lab, exp_b_y)
            exp_b = pipeline.core_run(lab, exp_b_y, pl_b["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "lat-min", exp_b)

            # Emit causal message envelope chain for lat-min
            m1 = envelope.emit_message(home, trace_id="lat-min", producer="test", kind="observation", subject_id=exp_a, payload={"exp": exp_a})
            m2 = envelope.emit_message(home, trace_id="lat-min", producer="test", kind="run", subject_id=exp_b, payload={"exp": exp_b}, parent_msg_id=m1["msg_id"])

            # 1. Problem stores higher_is_better=False
            prob = pipeline.get_problem(lab, "lat-min")
            self.assertFalse(prob["higher_is_better"])
            self.assertEqual(prob["champion"]["exp_id"], exp_b)

            # 2. MCP 43 tools: exp_review, exp_failures, replay_check, message_trace, and run_artifact held_out guard
            srv_mcp = phys_mcp.Server(lab, "owner")
            tools = {t["name"] for t in srv_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
            self.assertEqual(len(tools), 43)
            self.assertTrue({"exp_review", "message_trace"}.issubset(tools))
            err_r, mcp_rev = mcp_call(srv_mcp, "exp_review", {"exp_id": exp_b, "problem_id": "lat-min"})
            self.assertFalse(err_r, mcp_rev)
            cli_rev = json.loads(_cli(home, pool, "review", exp_b, "--problem", "lat-min").stdout)
            self.assertEqual(mcp_rev["review_id"], cli_rev["review_id"])
            self.assertEqual(mcp_rev["primary"]["direction"], "min")

            err_mt, mt_by_pid = mcp_call(srv_mcp, "message_trace", {"target": "lat-min"})
            self.assertFalse(err_mt, mt_by_pid)
            self.assertTrue(mt_by_pid["ok"] and mt_by_pid["count"] == 2)
            err_m2, mt_by_id = mcp_call(srv_mcp, "message_trace", {"target": m2["msg_id"]})
            self.assertFalse(err_m2, mt_by_id)
            self.assertEqual(mt_by_id["message"]["parent_msg_id"], m1["msg_id"])

            # run_artifact hides & refuses held_out.json and strips held_out keys/records from eval_report.json
            eval_rid = next(r["run_id"] for r in pipeline.trace(lab, exp_b)["runs"] if r["stage"] == "eval")
            err_ls, ls_doc = mcp_call(srv_mcp, "run_artifact", {"run_id": eval_rid})
            self.assertFalse(err_ls, ls_doc)
            self.assertNotIn("held_out.json", {f["path"] for f in ls_doc["files"]})
            err_ho, ho_doc = mcp_call(srv_mcp, "run_artifact", {"run_id": eval_rid, "path": "held_out.json"})
            self.assertTrue(err_ho)
            self.assertIn("private_split_forbidden", str(ho_doc))
            err_er, er_doc = mcp_call(srv_mcp, "run_artifact", {"run_id": eval_rid, "path": "eval_report.json"})
            self.assertFalse(err_er, er_doc)
            self.assertNotIn("TOP_SECRET_GOLD", er_doc["text"])
            self.assertNotIn("held_out_score", er_doc["text"])
            self.assertIn("case-001", er_doc["text"])

            # 3. Studio API & HTML: compare direction='min', real evaluator/dataset/pin, ?sort=best ascending,
            #    delta_bar color for min, /exp review summary + message trace, CSV review_verdict, .mov MIME
            _, port = self._serve(pipeline.PhysLab(home, pool, read_only=True))
            st_c, _, raw_c = self._req(port, f"/api/problem/lat-min/compare?a={exp_a}&b={exp_b}")
            self.assertEqual(st_c, 200)
            cmp_doc = json.loads(raw_c)
            rev = cmp_doc["review"]
            self.assertEqual(rev["primary"]["direction"], "min")
            self.assertEqual(rev["verdict"], "improved")
            self.assertTrue(rev["comparable"])
            self.assertEqual(rev["baseline"]["pin"], "w4-exec@1")
            self.assertEqual(rev["candidate"]["pin"], "w4-exec@2")
            self.assertEqual(rev["isolation"], "unverified_host")

            # delta_bar min direction colors negative delta green ("fill done") and positive delta red ("fill bad")
            self.assertIn('class="fill done"', delta_bar(-40.0, signed=True, direction="min"))
            self.assertIn('class="fill bad"', delta_bar(+40.0, signed=True, direction="min"))

            # ?sort=best sorts ascending for higher_is_better=False (exp_b=60ms before exp_a=100ms)
            p_best = self._req(port, "/problem/lat-min?sort=best")[2].decode("utf-8")
            self.assertLess(p_best.index(exp_b), p_best.index(exp_a))

            # /exp/<id> renders review summary & causal message trace; CSV report includes review_verdict
            exp_html = self._req(port, f"/exp/{exp_b}")[2].decode("utf-8")
            self.assertIn("Review Summary (autolab.review.v1)", exp_html)
            self.assertIn("Causal Message Chain", exp_html)
            self.assertIn(m1["msg_id"][:12], exp_html)
            csv_txt = self._req(port, f"/exp/{exp_b}/report?format=csv")[2].decode("utf-8")
            self.assertIn("meta,review_verdict,", csv_txt)

            # .mov served with video/quicktime
            st_mov, hdr_mov, body_mov = self._req(port, f"/run/{eval_rid}/artifact/clip.mov")
            self.assertEqual((st_mov, hdr_mov.get("Content-Type")), (200, "video/quicktime"))
            self.assertIn(b"MOVDATA", body_mov)

            # 4. autolab-p verify returns exit code 0 when intact, 1 when tampered
            bk = tmp / "backup"
            pipeline.backup(lab, bk)
            self.assertEqual(_cli(None, None, "verify", str(bk)).returncode, 0)
            (bk / "autolab.sqlite").write_bytes(b"CORRUPTED_DB")
            bad_v = _cli(None, None, "verify", str(bk))
            self.assertEqual(bad_v.returncode, 1)

            # 5. assert_sim_only_workspace fails closed on unknown template_id
            with self.assertRaises(agent_backends.AutoModeError) as ctx_ut:
                agent_sandbox.assert_sim_only_workspace(template_id="starters/nonexistent-tpl", home=home)
            self.assertEqual(ctx_ut.exception.reason, "unknown_template")

    def test_studio_csrf_security_auto_mode_409_lock_and_decide_validation(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home, ws, pool = tmp / "home", tmp / "ws", tmp / "pool.yaml"
            write_yaml(pool, pool_doc("w4", [local_node(tmp / "node", python=job_python())]))
            _setup_min_metric_specs(ws)
            lab = pipeline.PhysLab(home, pool)
            pipeline.register(lab, [ws / "rt/runtime.yaml", ws / "exec-slow/executor.yaml", ws / "bm/benchmark.yaml"])
            pipeline.create_problem(lab, "CSRF Guard", problem_id="csrf-p", workspace_dir=ws)
            exp_y = ws / "exp.yaml"
            write_yaml(exp_y, {
                "schema": "autolab.exp.v1", "name": "csrf-exp", "version": "1", "evidence_tier": "smoke",
                "runtime": "w4-rt@1", "executor": "w4-exec@1", "benchmark": "w4-bm-min@1",
                "design": {"kind": "single"}, "seeds": [1],
                "criteria": {"evaluator": "lat-judge", "metric": "latency_ms"},
            })
            pl = pipeline.core_plan(lab, exp_y)
            eid = pipeline.core_run(lab, exp_y, pl["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "csrf-p", eid)

            srv, port = self._serve(
                pipeline.PhysLab(home, pool, read_only=True),
                agent_enabled=True, manage_enabled=True, agent_mode="none",
            )
            # Cross-origin & cross-site POSTs blocked with 403
            st_org, _, _ = self._req(
                port, "/api/problems/csrf-p/decide", "POST",
                body=b'{"action":"hold","exp_id":"' + eid.encode() + b'","reason":"x"}',
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            )
            self.assertEqual(st_org, 403)
            st_sfs, _, _ = self._req(
                port, "/api/agent/chat", "POST",
                body=b'{"message":"hi"}',
                headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            )
            self.assertEqual(st_sfs, 403)
            st_null, _, _ = self._req(
                port, "/api/agent/chat", "POST",
                body=b'{"message":"hi"}',
                headers={"Content-Type": "application/json", "Origin": "null"},
            )
            self.assertEqual(st_null, 403)

            # /api/* POST with non-JSON Content-Type rejected with 415
            st_ct, _, _ = self._req(
                port, "/api/problems/csrf-p/decide", "POST",
                body=b'{"action":"hold","exp_id":"' + eid.encode() + b'","reason":"x"}',
                headers={"Content-Type": "text/plain"},
            )
            self.assertEqual(st_ct, 415)

            # HTML form POST without csrf_token rejected with 403
            bad_form = urlencode({"action": "hold", "exp_id": eid, "reason": "no token"}).encode()
            st_no_tok, _, _ = self._req(
                port, "/problem/csrf-p/decide", "POST", body=bad_form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(st_no_tok, 403)

            # HTML form POST with extracted csrf_token + same-origin Origin succeeds (303)
            dec_html = self._req(port, "/problem/csrf-p?tab=decisions")[2].decode("utf-8")
            tok = re.search(r'name="csrf_token" value="([^"]+)"', dec_html).group(1)
            self.assertEqual(tok, srv.csrf_token)
            ok_form = urlencode({"action": "hold", "exp_id": eid, "reason": "valid csrf", "csrf_token": tok}).encode()
            st_ok, _, _ = self._req(
                port, "/problem/csrf-p/decide", "POST", body=ok_form,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin",
                },
            )
            self.assertEqual(st_ok, 303)
            first_dec_id = pipeline.list_decisions(lab, "csrf-p")[0]["decision_id"]

            # /api/problems/<id>/decide: bad JSON field type -> 400; supersedes supported -> 200
            st_bad_f, _, _ = self._req(
                port, "/api/problems/csrf-p/decide", "POST",
                body=json.dumps({"action": "adopt", "exp_id": eid, "reason": "bad", "conditions": "not-a-list"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_bad_f, 400)
            st_sup, _, raw_sup = self._req(
                port, "/api/problems/csrf-p/decide", "POST",
                body=json.dumps({
                    "action": "adopt", "exp_id": eid, "target_pin": "w4-exec@1",
                    "reason": "superseding hold", "supersedes": first_dec_id, "expected_baseline": "none",
                }).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_sup, 200, raw_sup)
            self.assertEqual(json.loads(raw_sup)["supersedes"], first_dec_id)

            # Auto Mode running -> server-side 409 lock on implement_hypothesis and approve_run
            auto_dir = home / "auto_runs"
            auto_dir.mkdir(parents=True, exist_ok=True)
            (auto_dir / "latest.json").write_text(json.dumps({
                "session_id": "s1", "status": "running", "problem_id": "csrf-p", "current_round": 1, "max_rounds": 3,
            }), encoding="utf-8")
            for act in ("implement_hypothesis", "approve_run"):
                st_409, _, raw_409 = self._req(
                    port, "/api/agent/chat", "POST",
                    body=json.dumps({"action": act, "message": "test", "problem_id": "csrf-p"}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_409, 409, raw_409)
                self.assertIn("auto_mode_running", raw_409.decode("utf-8"))
            st_f409, _, _ = self._req(
                port, "/agent", "POST",
                body=urlencode({"action": "implement_hypothesis", "prompt": "x", "csrf_token": tok}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(st_f409, 409)

    def test_corrupt_isolation_home_gt12_before_after_external_only_and_auto_synth(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home, ws, pool = tmp / "home", tmp / "ws", tmp / "pool.yaml"
            write_yaml(pool, pool_doc("w4", [local_node(tmp / "node", python=job_python())]))
            _setup_min_metric_specs(ws)
            lab = pipeline.PhysLab(home, pool)
            pipeline.register(lab, [ws / "rt/runtime.yaml", ws / "exec-slow/executor.yaml", ws / "bm/benchmark.yaml"])

            # 1. Create 14 problems -> Home does NOT silently truncate at 12
            for idx in range(14):
                pipeline.create_problem(lab, f"Prob {idx:02d}", problem_id=f"p-{idx:02d}")

            # 2. Single before_after experiment on p-00 -> compare works with case regression (before ok -> after fail)
            ba_y = ws / "exp-ba.yaml"
            write_yaml(ba_y, {
                "schema": "autolab.exp.v1", "name": "ba-exp", "version": "1", "evidence_tier": "smoke",
                "runtime": "w4-rt@1", "executor": "w4-exec@1", "benchmark": "w4-bm-min@1",
                "design": {"kind": "before_after"},
                "seeds": [1],
                "criteria": {"evaluator": "lat-judge", "metric": "latency_ms", "compare": "after - before",
                             "supported_if": "< 0.0", "not_supported_if": "> 0.0"},
            })
            pl_ba = pipeline.core_plan(lab, ba_y)
            ba_eid = pipeline.core_run(lab, ba_y, pl_ba["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "p-00", ba_eid)

            # 3. External-only problem (post-hoc import with regressions & SVG media, 0 SQLite experiments)
            b_json, c_json = tmp / "b.json", tmp / "c.json"
            b_svg, c_svg = tmp / "b.svg", tmp / "c.svg"
            b_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', encoding="utf-8")
            c_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', encoding="utf-8")
            b_json.write_text(json.dumps({
                "evaluator": "ev", "dataset": "ds", "outcomes": {"success": 2},
                "metrics": {"acc": 0.7}, "cases": {"t1": {"passed": True}, "t2": {"passed": True}},
            }), encoding="utf-8")
            c_json.write_text(json.dumps({
                "evaluator": "ev", "dataset": "ds", "outcomes": {"success": 2},
                "metrics": {"acc": 0.8}, "cases": {"t1": {"passed": False, "detail": "broke"}, "t2": {"passed": True}},
            }), encoding="utf-8")
            imp = projects.import_results(
                lab, problem_id="ext-only", baseline_path=b_json, candidate_path=c_json,
                metrics=["acc:max"], media_baseline=[str(b_svg)], media_candidate=[str(c_svg)],
            )

            # 4. Auto-synthesized problem (run experiment with new benchmark not attached to any explicit problem)
            (ws / "bm2").mkdir()
            (ws / "bm2/score.py").write_text((ws / "bm/score.py").read_text(encoding="utf-8"), encoding="utf-8")
            (ws / "bm2/data.json").write_text("[]\n", encoding="utf-8")
            write_yaml(ws / "bm2/benchmark.yaml", {
                "schema": "autolab.benchmark.v1", "name": "auto-bm", "version": "1",
                "data": {"files": ["data.json"], "digest": "sha256:014a0441145be0ad222c76cede670e9d7115acd55eed1efdd0854ff85924d413"},
                "evaluators": [{"name": "lat-judge", "entry": "score.py", "version": "1"}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "metrics": {"primary": {"name": "latency_ms", "higher_is_better": False}, "secondary": ["dev_latency"]},
                "evidence_tier": "smoke",
            })
            pipeline.register(lab, [ws / "bm2/benchmark.yaml"])
            as_y = ws / "exp-auto.yaml"
            write_yaml(as_y, {
                "schema": "autolab.exp.v1", "name": "auto-e", "version": "1", "evidence_tier": "smoke",
                "runtime": "w4-rt@1", "executor": "w4-exec@1", "benchmark": "auto-bm@1",
                "design": {"kind": "single"}, "seeds": [1],
                "criteria": {"evaluator": "lat-judge", "metric": "latency_ms"},
            })
            pl_as = pipeline.core_plan(lab, as_y)
            as_eid = pipeline.core_run(lab, as_y, pl_as["plan_digest"], "owner", detach=False)["exp_id"]
            auto_pid = next(p["problem_id"] for p in pipeline.list_problems(lab) if p.get("auto_synthesized"))

            # 5. Plant corrupt JSON files in shared dirs -> healthy problems & Home MUST still return 200 with warnings
            for rel_bad in (
                "imports/corrupt.json", "project_runs/corrupt.json",
                "robodojo_evals/bad/summary.json", "jobs/corrupt.json", "problems/corrupt-prob.json",
            ):
                p_bad = home / rel_bad
                p_bad.parent.mkdir(parents=True, exist_ok=True)
                p_bad.write_text("{CORRUPT_JSON", encoding="utf-8")

            _, port = self._serve(pipeline.PhysLab(home, pool, read_only=True), manage_enabled=True)
            st_h, _, raw_h = self._req(port, "/api/problems")
            self.assertEqual(st_h, 200)
            h_doc = json.loads(raw_h)
            self.assertGreaterEqual(len(h_doc["resume_cards"]), 16)
            self.assertGreaterEqual(len(h_doc["corrupt_warnings"]), 4)
            home_html = self._req(port, "/")[2].decode("utf-8")
            self.assertIn("1 external run(s)", home_html)
            self.assertIn("Skipped", home_html)

            # before_after case comparison works on single-exp p-00
            st_ba, _, raw_ba = self._req(port, f"/api/problem/p-00/compare?a={ba_eid}&b={ba_eid}&regressions=1")
            self.assertEqual(st_ba, 200, raw_ba)
            ba_doc = json.loads(raw_ba)
            self.assertEqual([r["case_id"] for r in ba_doc["regression_cases"]], ["case-001"])

            # External-only problem shows decision form, regressions & verified imported media
            ext_dec = self._req(port, "/problem/ext-only?tab=decisions")[2].decode("utf-8")
            self.assertIn(imp["import_id"], ext_dec)
            self.assertIn("t1", ext_dec)
            self.assertIn(f"/import/{imp['import_id']}/media/candidate/c.svg", ext_dec)
            st_im, hdr_im, _ = self._req(port, f"/import/{imp['import_id']}/media/candidate/c.svg")
            self.assertEqual(st_im, 200)
            self.assertIn("image/svg+xml", hdr_im.get("Content-Type", ""))

            # Auto-synthesized problem decision succeeds (auto-materialized, NOT 404!)
            st_ad, _, raw_ad = self._req(
                port, f"/api/problems/{auto_pid}/decide", "POST",
                body=json.dumps({
                    "action": "adopt", "exp_id": as_eid, "target_pin": "w4-exec@1",
                    "reason": "Adopt from auto-synthesized problem", "expected_baseline": "none",
                }).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_ad, 200, raw_ad)
            self.assertTrue((home / "problems" / f"{auto_pid}.json").is_file())

    def test_verifier_9_axis_gate_and_replay_check_cli(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home, ws, pool = tmp / "home", tmp / "ws", tmp / "pool.yaml"
            write_yaml(pool, pool_doc("w4", [local_node(tmp / "node", python=job_python())]))
            _setup_min_metric_specs(ws)
            (ws / "program.md").write_text(
                "# Charter\n```yaml\nallowed_paths: [run.py]\nforbidden_params: [blocked_p]\n"
                "max_files_changed: 1\npreserved_goals: [keep_latency_low]\n```\n",
                encoding="utf-8",
            )
            specs = agent_sandbox.scan_workspace_specs(ws)

            # Axis 1: Parser rejects syntax error (0 writes)
            with self.assertRaises(agent_backends.AutoModeError) as c1:
                agent_sandbox.stage_candidate(ws, specs, files={"run.py": "def solve(x:\n"})
            self.assertEqual(c1.exception.reason, "syntax_error")

            # Axis 2: Signature/Type check rejects incompatible signature or return annotation
            with self.assertRaises(agent_backends.AutoModeError) as c2:
                agent_sandbox.stage_candidate(ws, specs, files={"run.py": "def solve(a: int, b: int) -> float:\n    return 1.0\n"})
            self.assertEqual(c2.exception.reason, "signature_violation")
            with self.assertRaises(agent_backends.AutoModeError) as c2b:
                agent_sandbox.stage_candidate(ws, specs, files={"run.py": "def solve(x: int) -> str:\n    return 'bad'\n"})
            self.assertEqual(c2b.exception.reason, "signature_violation")

            # Axis 6: Anti-gaming blocks ../data, inspect.stack, sys.modules, AUTOLAB_EVAL_SCOPE
            for bad_src in (
                "def solve(x: int) -> float:\n    p = '../data/held_out.json'\n    return 1.0\n",
                "import inspect\ndef solve(x: int) -> float:\n    inspect.stack()\n    return 1.0\n",
                "import sys\ndef solve(x: int) -> float:\n    _ = sys.modules\n    return 1.0\n",
                "import os\ndef solve(x: int) -> float:\n    _ = os.environ.get('AUTOLAB_EVAL_SCOPE')\n    return 1.0\n",
            ):
                with self.assertRaises(agent_backends.AutoModeError) as c6:
                    agent_sandbox.stage_candidate(ws, specs, files={"run.py": bad_src})
                self.assertEqual(c6.exception.reason, "anti_gaming_violation")

            # Axis 9: Contract blocks disallowed paths (0 writes)
            with self.assertRaises(agent_backends.AutoModeError) as c9:
                agent_sandbox.stage_candidate(ws, specs, files={"other.py": "X = 1\n"})
            self.assertEqual(c9.exception.reason, "contract_violation")

            # Axis 3 (Property): failing property check refused; passing property check succeeds with Axes 4 & 5 ok
            valid_src = (ws / "exec-fast/run.py").read_text(encoding="utf-8") + "\n# clean edit\n"
            with self.assertRaises(agent_backends.AutoModeError) as c3:
                agent_sandbox.stage_candidate(
                    ws, specs, files={"run.py": valid_src},
                    property_checks=["import run; assert run.solve(1) < 10.0"],
                )
            self.assertEqual(c3.exception.reason, "property_check_failed")

            staged = agent_sandbox.stage_candidate(
                ws, specs, files={"run.py": valid_src},
                property_checks=["import run; assert run.solve(1) == 60.0"],
            )
            self.assertTrue(staged.verification["ok"])
            for ax in ("parser", "type_signature", "anti_gaming", "contract", "isolation", "immutable_evaluator", "property"):
                self.assertTrue(staged.verification["axes"][ax]["ok"], ax)

            # Axis 4 & 5 negative unit checks: direct mutation caught
            snap = verifier.snapshot_workspace_dirs(ws)
            (ws / "bm/extra.txt").write_text("mutated", encoding="utf-8")
            self.assertFalse(verifier.check_isolation(snap, ws, strict=False)["ok"])
            self.assertFalse(verifier.check_immutable_evaluator(ws, {}, before_bm_digest="0" * 64, strict=False)["ok"])
            (ws / "bm/extra.txt").unlink()

            # Axis 7 & 8: CLI replay-check --rerun verifies max_drift==0.0 & regression gate
            lab = pipeline.PhysLab(home, pool)
            pipeline.register(lab, [
                ws / "rt/runtime.yaml", ws / "exec-slow/executor.yaml",
                ws / "exec-fast/executor.yaml", ws / "bm/benchmark.yaml",
            ])
            ab_y = ws / "exp-ab.yaml"
            write_yaml(ab_y, {
                "schema": "autolab.exp.v1", "name": "rep-ab", "version": "1", "evidence_tier": "smoke",
                "runtime": "w4-rt@1", "benchmark": "w4-bm-min@1",
                "design": {"kind": "ab", "arms": {"base": {"executor": "w4-exec@1"}, "cand": {"executor": "w4-exec@2"}}},
                "seeds": [1],
                "criteria": {"evaluator": "lat-judge", "metric": "latency_ms", "compare": "cand - base",
                             "supported_if": "< 0.0", "not_supported_if": "> 0.0"},
            })
            pl = pipeline.core_plan(lab, ab_y)
            eid = pipeline.core_run(lab, ab_y, pl["plan_digest"], "owner", detach=False)["exp_id"]
            rc = _cli(home, pool, "replay-check", eid, "--rerun")
            self.assertEqual(rc.returncode, 0, rc.stderr)
            rdoc = json.loads(rc.stdout)
            self.assertTrue(rdoc["replay_consistent"], json.dumps(rdoc, indent=2))
            self.assertEqual(rdoc["max_drift"], 0.0)
            self.assertTrue(rdoc["verdict_match"])
            self.assertEqual([x["case_id"] for x in rdoc["regression_gate"]["case_regressions"]], ["case-001"])

    def test_packaging_ci_and_installer_home_propagation(self):
        pyproj = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('requires = ["setuptools>=77.0.3"]', pyproj)
        self.assertIn('version = "0.11.0"', pyproj)
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("-W error::ResourceWarning", ci)
        self.assertIn("WHEEL_SMOKE_OK", ci)
        # Verify install.sh register_agent_mcps passes --home "$HOME_DIR" when AUTOLAB_HOME is customized
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            shims = tmp / "bin"
            shims.mkdir()
            log_f = tmp / "calls.log"
            for tool in ("codex", "gemini"):
                p = shims / tool
                p.write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >> "{log_f}"\n', encoding="utf-8")
                p.chmod(0o755)
            # Extract register_agent_mcps from install.sh and execute with custom AUTOLAB_HOME
            inst_txt = (ROOT / "install.sh").read_text(encoding="utf-8")
            m = re.search(r"register_agent_mcps\(\)\s*\{.*?\n\}", inst_txt, re.S)
            self.assertIsNotNone(m)
            script = (
                "set -euo pipefail\n"
                f'export PATH="{shims}:$PATH"\n'
                f'AUTOLAB_HOME="{tmp}/custom-home"\n'
                'HOME_DIR="$AUTOLAB_HOME"\n'
                'MCP_BIN="/opt/bin/autolab-p-mcp"\n'
                'CALLER="owner"\n'
                'CODEX_STATUS="" GEMINI_STATUS=""\n'
                + m.group(0)
                + "\nregister_agent_mcps\n"
            )
            res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = log_f.read_text(encoding="utf-8")
            self.assertIn(f"codex mcp add autolab-p -- /opt/bin/autolab-p-mcp --caller owner --home {tmp}/custom-home", calls)
            self.assertIn(f"gemini mcp add autolab-p -- /opt/bin/autolab-p-mcp --caller owner --home {tmp}/custom-home", calls)


if __name__ == "__main__":
    unittest.main()
