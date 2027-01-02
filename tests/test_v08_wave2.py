"""Wave 2 (A06-A08) verification suite:
- A07: Rebuildable streaming metrics_index (41 failures, 10,000 episodes, >256 KiB eval_report,
       corrupt cache auto-rebuild with 0-write RO, CLI index rebuild, explicit incomplete_aggregation).
- A06: Post-hoc results importer (CLI + MCP) & autolab.project.v1 non-ML command adapter
       (0-exec project check, pre_registered project run, Fail-Loud missing key / unit mismatch / budget timeout).
- A08: Local self-contained Studio v0.8 (Zero-CDN Zero-JS + media-src 'self', Home resume + attention failures,
       Problem 5 roles + external runs + decision search + --manage vs 405 RO + 409 conflict,
       Compare autolab.review.v1 + ?regressions=1 + side-by-side <video controls>, sanitized MD/CSV/JSON export).
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

from autolab import metrics_index, pipeline as core_pipeline
from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import decisions, mcp as phys_mcp, pipeline, projects, ui
from support import AUTOLAB_ROOT, ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml

FAKE_MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 32


def _cli_env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}


def _run_cli(home: Path, pool: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool), *args],
        env=_cli_env(), capture_output=True, text=True,
    )


def _make_index_workspace(ws: Path, *, mode: str = "eval-report", regress_case1: bool = False) -> None:
    """Create a workspace producing >256 KiB eval_report (41 failures) or 10,000 episodes.jsonl + .mp4."""
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": f"w2-cpu-{mode}", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
        "provides": ["python3"],
    })
    (ws / "exec-v1/run.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
        "(out / 'out.json').write_text(json.dumps({'variant': cfg.get('params', {}).get('variant', 'base')}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": f"w2-exec-{mode}", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": {"variant": {"type": "string", "default": "base"}},
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/data.json").write_text('{"cases": 100}\n', encoding="utf-8")
    if mode == "eval-report":
        eval_code = (
            "import json, os\nfrom pathlib import Path\n"
            "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
            "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
            "var = json.loads((inp / 'out.json').read_text()).get('variant', 'base')\n"
            "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "pad = 'X' * 3100\n"
            "recs = []\n"
            "for i in range(100):\n"
            "    cid = f'case-{i:03d}'\n"
            "    if cid == 'case-001':\n"
            f"        passed = {'False' if regress_case1 else 'True'} if var == 'cand' else True\n"
            "    elif cid == 'case-002':\n"
            "        passed = True\n"
            "    else:\n"
            "        passed = (i >= 43) if (var == 'cand' and " + str(regress_case1) + ") else (i >= 43 or i in (1, 2))\n"
            "    recs.append({\n"
            "        'id': cid, 'split': 'dev', 'passed': passed,\n"
            "        'error': '' if passed else f'err {cid} at /var/tmp/host/secret.txt key=sk-ABCDEF1234567890ABCDEF12',\n"
            "        'gold': 'SECRET_GOLD_42', 'expect': 'EXPECTED_ANSWER_99', 'pad': pad,\n"
            "    })\n"
            "fail_n = sum(1 for r in recs if not r['passed'])\n"
            "val = round((len(recs) - fail_n) / len(recs), 4)\n"
            "(out / 'eval_report.json').write_text(json.dumps({\n"
            "    'dev_records': recs, 'full_test': [{'id': 'hidden-1', 'gold': 'TOP_SECRET'}],\n"
            "}))\n"
            f"(out / 'case-001.mp4').write_bytes({FAKE_MP4!r})\n"
            "(out / 'metrics.json').write_text(json.dumps({\n"
            "    'schema': 'autolab.metrics.v1',\n"
            "    'primary': {'name': 'solve_rate', 'value': val},\n"
            "    'secondary': {'latency_p95': 95.0 if var == 'cand' else 110.0},\n"
            "    'n': len(recs), 'not_judged': 0, 'official': 'success', 'task': 'success',\n"
            "}))\n"
        )
    else:
        eval_code = (
            "import json, os\nfrom pathlib import Path\n"
            "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "with open(out / 'episodes.jsonl', 'w', encoding='utf-8') as f:\n"
            "    for i in range(1, 10001):\n"
            "        ok = i > 41\n"
            "        f.write(json.dumps({'episode_id': f'ep-{i:05d}', 'success': ok, 'reached': ok,\n"
            "                            'reward': 1.0 if ok else -0.5, 'safety_violations': 0 if ok else 1}) + '\\n')\n"
            "(out / 'metrics.json').write_text(json.dumps({\n"
            "    'schema': 'autolab.metrics.v1',\n"
            "    'primary': {'name': 'success_rate', 'value': 0.9959},\n"
            "    'secondary': {}, 'n': 10000, 'not_judged': 0, 'official': 'success', 'task': 'success',\n"
            "}))\n"
        )
    (ws / "benchmark/eval.py").write_text(eval_code, encoding="utf-8")
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": f"w2-bm-{mode}", "version": "1", "evidence_tier": "smoke",
        "data": {
            "files": ["data.json"],
            "digest": "sha256:" + digest_of({"data.json": file_sha256(ws / "benchmark/data.json")}),
        },
        "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "solve_rate" if mode == "eval-report" else "success_rate", "higher_is_better": True}},
    })


class TestWave2MetricsIndex(unittest.TestCase):
    """A07: Rebuildable full aggregation index (41 failures, 10,000 episodes, >256 KiB, corruption & incomplete)."""

    def test_41_failures_10k_episodes_corrupt_rebuild_and_incomplete_flag(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)

            # 1. Eval report > 300 KiB with 41 failures out of 100 cases
            ws_ev = tmp / "ws_ev"
            _make_index_workspace(ws_ev, mode="eval-report")
            pipeline.register(lab, [
                ws_ev / "runtime/runtime.yaml", ws_ev / "exec-v1/executor.yaml", ws_ev / "benchmark/benchmark.yaml",
            ])
            exp_ev = write_yaml(ws_ev / "exp.yaml", {
                "schema": "autolab.exp.v1", "name": "w2-eval-41", "version": "1",
                "hypothesis": "Verify >256 KiB report with 41 failures",
                "runtime": "w2-cpu-eval-report@1", "executor": "w2-exec-eval-report@1",
                "benchmark": "w2-bm-eval-report@1",
                "design": {"kind": "single", "params": {"variant": "base"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "solve_rate"},
            })
            pl_ev = pipeline.core_plan(lab, exp_ev)
            done_ev = pipeline.core_run(lab, exp_ev, pl_ev["plan_digest"], "owner", detach=False)
            exp_id_ev = done_ev["exp_id"]

            tr_ev = core_pipeline.trace(lab.core, exp_id_ev)
            ev_rid = next(r["run_id"] for r in tr_ev["runs"] if r["stage"] == "eval")
            eval_run = core_pipeline.trace(lab.core, ev_rid)["run"]
            ev_manifest = {f["path"]: f for f in (eval_run.get("outputs") or {}).get("files", [])}
            self.assertGreater(ev_manifest["eval_report.json"]["size"], 256 * 1024)

            # Incremental index file created on run seal
            idx_file = metrics_index.index_path(home, ev_rid)
            self.assertTrue(idx_file.is_file())

            # Page 1 (1-40 of 41) & Page 2 (41-41 of 41) + shared inspect_physical path
            p1 = pipeline.exp_failures(lab, exp_id_ev, page=1, page_size=40)
            p2 = pipeline.exp_failures(lab, exp_id_ev, page=2, page_size=40)
            phys = pipeline.inspect_physical(lab, exp_id_ev)
            self.assertEqual((p1["total_evaluated"], p1["total_failures"]), (100, 41))
            self.assertEqual((p1["showing"], len(p1["failures"]), p1["total_pages"]), ("1-40", 40, 2))
            self.assertEqual((p2["showing"], len(p2["failures"])), ("41-41", 1))
            self.assertFalse(p1["incomplete_aggregation"])
            self.assertEqual((phys["total_evaluated"], phys["total_failures"]), (100, 41))
            self.assertFalse(phys["incomplete_aggregation"])

            # 2. 10,000 episodes streaming run (41 failures, 9,959 passes)
            ws_ep = tmp / "ws_ep"
            _make_index_workspace(ws_ep, mode="episodes")
            pipeline.register(lab, [
                ws_ep / "runtime/runtime.yaml", ws_ep / "exec-v1/executor.yaml", ws_ep / "benchmark/benchmark.yaml",
            ])
            exp_ep = write_yaml(ws_ep / "exp.yaml", {
                "schema": "autolab.exp.v1", "name": "w2-ep-10k", "version": "1",
                "hypothesis": "Verify 10,000 episodes streaming aggregation",
                "runtime": "w2-cpu-episodes@1", "executor": "w2-exec-episodes@1",
                "benchmark": "w2-bm-episodes@1",
                "design": {"kind": "single", "params": {"variant": "base"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "success_rate"},
            })
            pl_ep = pipeline.core_plan(lab, exp_ep)
            done_ep = pipeline.core_run(lab, exp_ep, pl_ep["plan_digest"], "owner", detach=False)
            exp_id_ep = done_ep["exp_id"]
            tr_ep = core_pipeline.trace(lab.core, exp_id_ep)
            ep_rid = next(r["run_id"] for r in tr_ep["runs"] if r["stage"] == "eval")

            ep_phys = pipeline.inspect_physical(lab, exp_id_ep)
            ep_fail = pipeline.exp_failures(lab, exp_id_ep, page=1, page_size=40)
            ep_run_info = next(r for r in ep_phys["runs"] if r["run_id"] == ep_rid)
            self.assertEqual(ep_run_info["episodes"]["count"], 10000)
            self.assertEqual((ep_fail["total_evaluated"], ep_fail["total_failures"]), (10000, 41))
            self.assertEqual((ep_fail["showing"], len(ep_fail["failures"]), ep_fail["total_pages"]), ("1-40", 40, 2))
            self.assertFalse(ep_fail["incomplete_aggregation"])

            # 3. Corrupt index cache -> Read-only auto-rebuilds in memory with ZERO disk writes!
            corrupt_bytes = b"{CORRUPT_INDEX_PAYLOAD"
            idx_file.write_bytes(corrupt_bytes)
            ro_lab = pipeline.PhysLab(home, pool, read_only=True)
            rebuilt_ro = core_pipeline.run_index(ro_lab.core, ev_rid)
            self.assertFalse(rebuilt_ro["from_cache"])
            self.assertTrue(str(rebuilt_ro["rebuilt_reason"]).startswith("cache_unreadable"))
            self.assertEqual((rebuilt_ro["total_evaluated"], rebuilt_ro["total_failures"]), (100, 41))
            self.assertEqual(idx_file.read_bytes(), corrupt_bytes)  # 0-write in read-only mode!

            # 4. Manual CLI `autolab-p index rebuild` repairs index cache on disk
            res_rb = _run_cli(home, pool, "index", "rebuild")
            self.assertEqual(res_rb.returncode, 0, res_rb.stderr)
            rb_doc = json.loads(res_rb.stdout)
            self.assertGreaterEqual(rb_doc["rebuilt_runs"], 2)
            self.assertEqual(rb_doc["incomplete_runs"], 0)
            cached_ro = core_pipeline.run_index(ro_lab.core, ev_rid)
            self.assertTrue(cached_ro["from_cache"])
            self.assertEqual(cached_ro["total_failures"], 41)

            # 5. Explicit incomplete_aggregation when read limit exceeded OR sealed blob corrupted
            over_lim = core_pipeline.run_index(ro_lab.core, ev_rid, force_rebuild=True, max_report_bytes=1024)
            self.assertTrue(over_lim["incomplete_aggregation"])
            self.assertTrue(any("exceeds_read_limit" in r for r in over_lim["incomplete_reasons"]))

            # Tamper sealed blob in store + remove index -> MUST flag incomplete_aggregation (never silent 0!)
            blob_sha = ev_manifest["eval_report.json"]["sha256"]
            blob_path = lab.core.store.path(blob_sha)
            os.chmod(blob_path, 0o600)
            orig_blob = blob_path.read_bytes()
            blob_path.write_bytes(b"X" + orig_blob[1:])
            idx_file.unlink()
            tampered = pipeline.exp_failures(ro_lab, exp_id_ev)
            self.assertTrue(tampered["incomplete_aggregation"])
            self.assertTrue(any("sha256" in r for r in tampered["incomplete_reasons"]))


class TestWave2ProjectAdapterAndImport(unittest.TestCase):
    """A06: Non-ML autolab.project.v1 adapter (check 0-exec, run pre_registered, Fail-Loud) & post_hoc import."""

    def test_project_adapter_and_post_hoc_results_import(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            proj_dir = tmp / "nonml_proj"
            proj_dir.mkdir(parents=True)
            canary = proj_dir / "canary_ran.txt"

            (proj_dir / "bench.py").write_text(
                "import json, sys, time\nfrom pathlib import Path\n"
                "mode = sys.argv[1] if len(sys.argv) > 1 else 'ok'\n"
                "Path('canary_ran.txt').write_text(mode, encoding='utf-8')\n"
                "if mode == 'sleep':\n"
                "    time.sleep(2.5)\n"
                "if mode == 'missing_key':\n"
                "    doc = {'metrics': {'quality.f1': {'value': 0.85, 'unit': 'ratio'}}}\n"
                "elif mode == 'bad_unit':\n"
                "    doc = {'metrics': {\n"
                "        'quality.f1': {'value': 0.85, 'unit': 'ratio'},\n"
                "        'latency.p95': {'value': 0.08, 'unit': 's'},\n"
                "    }}\n"
                "else:\n"
                "    doc = {\n"
                "        'evaluator': 'nonml-ev@1', 'dataset': 'dev@1', 'aggregation': 'mean',\n"
                "        'sample_ids': ['q1', 'q2', 'q3'],\n"
                "        'metrics': {\n"
                "            'quality.f1': {'value': 0.88, 'unit': 'ratio'},\n"
                "            'latency.p95': {'value': 75.0, 'unit': 'ms'},\n"
                "        },\n"
                "        'cases': [\n"
                "            {'id': 'q1', 'passed': True}, {'id': 'q2', 'passed': False, 'detail': 'timeout'},\n"
                "            {'id': 'q3', 'passed': True},\n"
                "        ],\n"
                "    }\n"
                "Path('result.json').write_text(json.dumps(doc), encoding='utf-8')\n",
                encoding="utf-8",
            )
            base_res = proj_dir / "baseline.json"
            base_res.write_text(json.dumps({
                "evaluator": "nonml-ev@1", "dataset": "dev@1", "aggregation": "mean",
                "sample_ids": ["q1", "q2", "q3"],
                "metrics": {
                    "quality.f1": {"value": 0.80, "unit": "ratio"},
                    "latency.p95": {"value": 85.0, "unit": "ms"},
                },
                "cases": [
                    {"id": "q1", "passed": True}, {"id": "q2", "passed": True}, {"id": "q3", "passed": False},
                ],
            }), encoding="utf-8")

            def _mk_proj_yaml(fname: str, mode: str, wall_s: float = 10.0) -> Path:
                return write_yaml(proj_dir / fname, {
                    "schema": "autolab.project.v1",
                    "project": "nonml-search",
                    "description": "Plain Python BM25 latency & quality benchmark",
                    "runner": {
                        "type": "command",
                        "argv": [sys.executable, "bench.py", mode],
                        "workdir": ".",
                        "result": "result.json",
                        "recovery_unit": "run",
                    },
                    "metrics": [
                        {"key": "quality.f1", "direction": "max", "unit": "ratio", "primary": True,
                         "minimum_delta": 0.02},
                        {"key": "latency.p95", "direction": "min", "unit": "ms", "maximum": 100.0},
                    ],
                    "fixed": ["dataset=dev@1", "evaluator=nonml-ev@1"],
                    "budget": {"wall_seconds": wall_s},
                    "storage": {"backend": "local"},
                })

            p_ok = _mk_proj_yaml("project.yaml", "ok")
            p_miss = _mk_proj_yaml("project-miss.yaml", "missing_key")
            p_unit = _mk_proj_yaml("project-unit.yaml", "bad_unit")
            p_slow = _mk_proj_yaml("project-slow.yaml", "sleep", wall_s=0.35)

            # 1. project check via CLI & MCP MUST NEVER execute bench.py!
            chk_cli = _run_cli(home, pool, "project", "check", str(p_ok))
            self.assertEqual(chk_cli.returncode, 0, chk_cli.stderr)
            chk_doc = json.loads(chk_cli.stdout)
            self.assertFalse(chk_doc["executed"])
            self.assertEqual(chk_doc["isolation"], "unverified_host")
            self.assertFalse(canary.exists())

            srv = phys_mcp.Server(lab, "owner")
            self.assertEqual(len(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]), 43)
            err, mcp_chk = mcp_call(srv, "project_check", {"config": str(p_ok)})
            self.assertFalse(err, mcp_chk)
            self.assertFalse(mcp_chk["executed"])
            self.assertFalse(canary.exists())

            # 2. project run executes in separate process & produces pre_registered review + regressions
            run_cli = _run_cli(
                home, pool, "project", "run", str(p_ok),
                "--granted-by", "owner", "--baseline-result", str(base_res),
            )
            self.assertEqual(run_cli.returncode, 0, run_cli.stderr)
            run_doc = json.loads(run_cli.stdout)
            self.assertTrue(canary.exists())
            self.assertEqual(run_doc["evaluation_mode"], "pre_registered")
            self.assertEqual(run_doc["isolation"], "unverified_host")
            self.assertEqual(run_doc["review"]["verdict"], "improved")
            self.assertEqual([r["case_id"] for r in run_doc["regressions"]], ["q2"])

            # 3. Fail-Loud on missing metric key (0 zero-filling!)
            miss_cli = _run_cli(home, pool, "project", "run", str(p_miss), "--granted-by", "owner")
            self.assertEqual(miss_cli.returncode, 1)
            miss_err = json.loads(miss_cli.stderr)
            self.assertEqual(miss_err["error"], "metric_missing")
            self.assertIn("latency.p95", miss_err["message"])
            self.assertIn("result.json", miss_err["message"])

            # 4. Fail-Loud on unit mismatch ("s" vs expected "ms")
            unit_cli = _run_cli(home, pool, "project", "run", str(p_unit), "--granted-by", "owner")
            self.assertEqual(unit_cli.returncode, 1)
            unit_err = json.loads(unit_cli.stderr)
            self.assertEqual(unit_err["error"], "metric_unit_mismatch")
            self.assertIn("latency.p95", unit_err["message"])
            self.assertIn("ms", unit_err["message"])

            # 5. Budget wall_seconds enforcement
            slow_cli = _run_cli(home, pool, "project", "run", str(p_slow), "--granted-by", "owner")
            self.assertEqual(slow_cli.returncode, 1)
            self.assertEqual(json.loads(slow_cli.stderr)["error"], "budget_exceeded")

            # 6. Entry 1: Post-hoc results import (missing evaluator/dataset -> inconclusive, raw deltas shown)
            imp_base = tmp / "imp_base.json"
            imp_cand = tmp / "imp_cand.json"
            imp_base.write_text(json.dumps({"accuracy": 0.72, "latency_ms": 120.0}), encoding="utf-8")
            imp_cand.write_text(json.dumps({"accuracy": 0.81, "latency_ms": 115.0}), encoding="utf-8")
            csv_b = tmp / "cases_b.csv"
            csv_c = tmp / "cases_c.csv"
            csv_b.write_text("case_id,passed,detail\nc-1,true,\nc-2,true,\nc-3,false,old_err\n", encoding="utf-8")
            csv_c.write_text("case_id,passed,detail\nc-1,false,regressed_here\nc-2,true,\nc-3,true,\n", encoding="utf-8")
            vid_b = tmp / "c-1.mp4"
            vid_b.write_bytes(FAKE_MP4)

            imp_cli = _run_cli(
                home, pool, "import-results",
                "--problem", "posthoc-demo", "--baseline", str(imp_base), "--candidate", str(imp_cand),
                "--csv-baseline", str(csv_b), "--csv-candidate", str(csv_c),
                "--media-baseline", str(vid_b),
            )
            self.assertEqual(imp_cli.returncode, 0, imp_cli.stderr)
            imp_doc = json.loads(imp_cli.stdout)
            self.assertEqual(imp_doc["evaluation_mode"], "post_hoc")
            self.assertFalse(imp_doc["reproducible"])
            self.assertEqual(imp_doc["review"]["verdict"], "inconclusive")
            issues = imp_doc["review"]["comparability_issues"]
            self.assertIn("evaluator_unspecified_post_hoc", issues)
            self.assertIn("dataset_unspecified_post_hoc", issues)
            self.assertAlmostEqual(imp_doc["review"]["primary"]["delta"], 0.09, places=6)
            self.assertEqual([r["case_id"] for r in imp_doc["regressions"]], ["c-1"])
            self.assertEqual(len(imp_doc["media"]["baseline"]), 1)

            # MCP results_import also works
            err, mcp_imp = mcp_call(srv, "results_import", {
                "problem_id": "posthoc-demo", "baseline_path": str(imp_base), "candidate_path": str(imp_cand),
            })
            self.assertFalse(err, mcp_imp)
            self.assertEqual(mcp_imp["evaluation_mode"], "post_hoc")
            self.assertEqual(len(projects.list_imports(home, "posthoc-demo")), 2)


class TestWave2StudioV08AndSanitizedReport(unittest.TestCase):
    """A08: Studio v0.8 dashboard, manage mode vs RO 405, regressions + <video>, sanitized MD/CSV/JSON report."""

    def _serve(self, lab: pipeline.PhysLab, *, manage_enabled: bool = False):
        httpd = ui.server(lab, "127.0.0.1", 0, manage_enabled=manage_enabled)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return httpd.server_address[1]

    def _req(
        self, port: int, path: str, *, method: str = "GET", body: bytes | None = None, content_type: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            hdrs = {"Host": f"127.0.0.1:{port}"}
            if content_type:
                hdrs["Content-Type"] = content_type
            conn.request(method, path, body=body, headers=hdrs)
            ans = conn.getresponse()
            return ans.status, dict(ans.getheaders()), ans.read()
        finally:
            conn.close()

    def test_studio_v08_dashboard_manage_mode_compare_video_and_sanitized_reports(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            ws = home / "workspaces/w2-studio"
            _make_index_workspace(ws, mode="eval-report", regress_case1=True)
            pipeline.create_problem(
                lab, "Wave 2 Studio Problem", "Compare baseline vs candidate with regressions and video",
                problem_id="w2-studio", workspace_dir=str(ws),
            )
            pipeline.register(lab, [
                ws / "runtime/runtime.yaml", ws / "exec-v1/executor.yaml", ws / "benchmark/benchmark.yaml",
            ])

            # Exp A (base: case-001 PASS, 41 failures total) & Exp B (cand: case-001 FAIL regression)
            exp_a_yaml = write_yaml(ws / "exp-a.yaml", {
                "schema": "autolab.exp.v1", "name": "w2-studio-a", "version": "1",
                "hypothesis": "Baseline eval at /var/tmp/secret/path with sk-ABCDEF1234567890ABCDEF12",
                "runtime": "w2-cpu-eval-report@1", "executor": "w2-exec-eval-report@1",
                "benchmark": "w2-bm-eval-report@1",
                "design": {"kind": "single", "params": {"variant": "base"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "solve_rate"},
            })
            pl_a = pipeline.core_plan(lab, exp_a_yaml)
            done_a = pipeline.core_run(lab, exp_a_yaml, pl_a["plan_digest"], "owner", detach=False)
            exp_a = done_a["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "w2-studio", exp_a)

            exp_b_yaml = write_yaml(ws / "exp-b.yaml", {
                "schema": "autolab.exp.v1", "name": "w2-studio-b", "version": "1",
                "hypothesis": "Candidate with case-001 regression",
                "runtime": "w2-cpu-eval-report@1", "executor": "w2-exec-eval-report@1",
                "benchmark": "w2-bm-eval-report@1",
                "design": {"kind": "single", "params": {"variant": "cand"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "solve_rate"},
            })
            pl_b = pipeline.core_plan(lab, exp_b_yaml)
            done_b = pipeline.core_run(lab, exp_b_yaml, pl_b["plan_digest"], "owner", detach=False)
            exp_b = done_b["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "w2-studio", exp_b)

            # Attach an external post_hoc import to the same problem
            ib, ic = tmp / "b.json", tmp / "c.json"
            ib.write_text(json.dumps({"f1": 0.70}), encoding="utf-8")
            ic.write_text(json.dumps({"f1": 0.78}), encoding="utf-8")
            projects.import_results(lab, problem_id="w2-studio", baseline_path=ib, candidate_path=ic)

            # 1. Default Read-Only Studio (manage_enabled=False)
            ro_port = self._serve(pipeline.PhysLab(home, pool, read_only=True), manage_enabled=False)
            st_h, hdr_h, body_h = self._req(ro_port, "/")
            self.assertEqual(st_h, 200)
            csp = hdr_h.get("Content-Security-Policy", "")
            self.assertIn("default-src 'none'", csp)
            self.assertIn("media-src 'self'", csp)
            home_en = body_h.decode("utf-8")
            self.assertNotIn("<script", home_en.lower())
            self.assertNotIn("cdn.", home_en.lower())
            self.assertNotIn("<table", home_en)
            self.assertIn('class="attention-strip"', home_en)
            self.assertIn("Needs attention:", home_en)
            self.assertIn("42 failure(s)", home_en)

            home_ko = self._req(ro_port, "/?lang=ko")[2].decode("utf-8")
            self.assertNotIn("<table", home_ko)
            self.assertIn("확인 필요:", home_ko)
            self.assertIn("실패 42건", home_ko)

            # Problem overview tab: slim header + <=4 cards; Decisions tab: unified 3-way pointers, imports, RO 405
            prob_ov = self._req(ro_port, "/problem/w2-studio")[2].decode("utf-8")
            self.assertLessEqual(prob_ov.count('<section class="card'), 4)
            self.assertIn('class="subtabs"', prob_ov)
            prob_dec = self._req(ro_port, "/problem/w2-studio?tab=decisions")[2].decode("utf-8")
            for tok in (
                "Approved Baseline", "Best Dev Candidate", "Next Parent",
                "Best Observed", "Post-hoc exploration",
            ):
                self.assertIn(tok, prob_dec)
            self.assertNotIn('class="roles-grid"', prob_dec)
            st_405, _, _ = self._req(
                ro_port, "/problem/w2-studio/decide", method="POST",
                body=b"action=adopt&exp_id=" + exp_a.encode() + b"&reason=nope",
                content_type="application/x-www-form-urlencoded",
            )
            self.assertEqual(st_405, 405)
            st_api_405, _, _ = self._req(
                ro_port, "/api/problems/w2-studio/decide", method="POST",
                body=b'{"action":"adopt","exp_id":"' + exp_a.encode() + b'","reason":"nope"}',
                content_type="application/json",
            )
            self.assertEqual(st_api_405, 405)

            # Experiment page: "Showing 1-40 of 41 failures" (EN) & "실패 41건 중 1–40건" (KO) + ?fail_page=2
            exp_en_p1 = self._req(ro_port, f"/exp/{exp_a}")[2].decode("utf-8")
            self.assertIn("Showing 1-40 of 41 failures", exp_en_p1)
            self.assertIn("fail_page=2", exp_en_p1)
            exp_ko_p1 = self._req(ro_port, f"/exp/{exp_a}?lang=ko")[2].decode("utf-8")
            self.assertIn("실패 41건 중 1–40건", exp_ko_p1)
            exp_en_p2 = self._req(ro_port, f"/exp/{exp_a}?fail_page=2")[2].decode("utf-8")
            self.assertIn("Showing 41-41 of 41 failures", exp_en_p2)

            # Sanitized report export: MD, CSV, JSON (HTTP + CLI) strip paths, secrets, gold/expect/full_test!
            for fmt in ("md", "csv", "json"):
                st_r, hdr_r, raw_r = self._req(ro_port, f"/exp/{exp_a}/report?format={fmt}")
                self.assertEqual(st_r, 200, fmt)
                self.assertIn("attachment;", hdr_r.get("Content-Disposition", ""))
                txt = raw_r.decode("utf-8")
                for forbidden in ("/var/tmp", "/home/", "sk-ABCDEF1234567890ABCDEF12",
                                  "SECRET_GOLD_42", "EXPECTED_ANSWER_99", "TOP_SECRET", "full_test"):
                    self.assertNotIn(forbidden, txt, (fmt, forbidden))
            cli_rep = _run_cli(home, pool, "export-report", exp_a, "--format", "md")
            self.assertEqual(cli_rep.returncode, 0, cli_rep.stderr)
            self.assertNotIn("/var/tmp", cli_rep.stdout)
            self.assertNotIn("sk-ABCDEF1234567890ABCDEF12", cli_rep.stdout)

            # Compare page: single unified autolab.review.v1 table (0 dup secondary table) + ?regressions=1 + <video>
            cmp_all = self._req(ro_port, f"/problem/w2-studio/compare?a={exp_a}&b={exp_b}")[2].decode("utf-8")
            self.assertIn("Unified Metric Comparison", cmp_all)
            self.assertIn('class="conclusion-banner', cmp_all)
            self.assertNotIn("Secondary Metrics &amp; Generalization Breakdown", cmp_all)
            self.assertIn("case-001", cmp_all)
            self.assertIn("case-002", cmp_all)
            self.assertIn("<video controls", cmp_all)
            cmp_reg = self._req(
                ro_port, f"/problem/w2-studio/compare?a={exp_a}&b={exp_b}&regressions=1"
            )[2].decode("utf-8")
            self.assertIn("case-001", cmp_reg)
            self.assertNotIn("<code>case-002</code>", cmp_reg)

            # Serve verified sealed .mp4 artifact over HTTP
            eval_rid_a = next(
                r["run_id"] for r in core_pipeline.trace(lab.core, exp_a)["runs"] if r["stage"] == "eval"
            )
            st_v, hdr_v, body_v = self._req(ro_port, f"/run/{eval_rid_a}/artifact/case-001.mp4")
            self.assertEqual(st_v, 200)
            self.assertEqual(hdr_v.get("Content-Type"), "video/mp4")
            self.assertEqual(body_v, FAKE_MP4)

            # 2. Manage Mode Studio (manage_enabled=True, agent_enabled=False): decide works, conflict -> 409, /agent -> 405
            mg_port = self._serve(pipeline.PhysLab(home, pool, read_only=True), manage_enabled=True)
            dec_html = self._req(mg_port, "/problem/w2-studio?tab=decisions")[2].decode("utf-8")
            import re as _re
            csrf_mg = _re.search(r'name="csrf_token" value="([^"]+)"', dec_html).group(1)
            form = urlencode({
                "action": "adopt", "exp_id": exp_a, "target_pin": "w2-exec-eval-report@1",
                "expected_baseline": "none", "reason": "Adopt verified baseline alpha-decision",
                "conditions": "monitor latency_p95", "csrf_token": csrf_mg,
            }).encode("utf-8")
            st_dec, hdr_dec, _ = self._req(
                mg_port, "/problem/w2-studio/decide", method="POST",
                body=form, content_type="application/x-www-form-urlencoded",
            )
            self.assertEqual(st_dec, 303)
            self.assertIn("/problem/w2-studio?tab=decisions#decisions", hdr_dec.get("Location", ""))
            self.assertEqual(pipeline.get_problem(lab, "w2-studio")["approved_baseline"], "w2-exec-eval-report@1")

            # Decision search ?tab=decisions&q= and legacy ?q= work on /problem/w2-studio
            srch = self._req(mg_port, "/problem/w2-studio?tab=decisions&q=alpha-decision")[2].decode("utf-8")
            self.assertIn("alpha-decision", srch)
            srch_leg = self._req(mg_port, "/problem/w2-studio?q=alpha-decision")[2].decode("utf-8")
            self.assertIn("alpha-decision", srch_leg)
            srch_none = self._req(mg_port, "/problem/w2-studio?tab=decisions&q=no-such-decision-xyz")[2].decode("utf-8")
            self.assertNotIn("alpha-decision", srch_none)

            # Optimistic concurrency conflict returns 409 with 0 writes
            dlog = decisions.decisions_dir(home) / "w2-studio.jsonl"
            before_dlog = dlog.read_bytes()
            st_409, _, body_409 = self._req(
                mg_port, "/api/problems/w2-studio/decide", method="POST",
                body=json.dumps({
                    "action": "adopt", "exp_id": exp_b, "target_pin": "w2-exec-eval-report@1",
                    "expected_baseline": "none", "reason": "stale write",
                }).encode("utf-8"),
                content_type="application/json",
            )
            self.assertEqual(st_409, 409)
            self.assertEqual(json.loads(body_409)["error"], "baseline_conflict")
            self.assertEqual(dlog.read_bytes(), before_dlog)

            # POST /agent still returns 405 in --manage without --agent
            st_ag, _, _ = self._req(
                mg_port, "/agent", method="POST",
                body=b"message=hi", content_type="application/x-www-form-urlencoded",
            )
            self.assertEqual(st_ag, 405)

            # 3. Tampered store blob renders explicit "Incomplete aggregation" / "집계 미완료" on /exp/<id>
            eval_row_a = core_pipeline.trace(lab.core, eval_rid_a)["run"]
            ev_sha = next(f["sha256"] for f in eval_row_a["outputs"]["files"] if f["path"] == "eval_report.json")
            bp = lab.core.store.path(ev_sha)
            os.chmod(bp, 0o600)
            bp.write_bytes(b"Z" + bp.read_bytes()[1:])
            metrics_index.index_path(home, eval_rid_a).unlink()
            inc_en = self._req(ro_port, f"/exp/{exp_a}")[2].decode("utf-8")
            inc_ko = self._req(ro_port, f"/exp/{exp_a}?lang=ko")[2].decode("utf-8")
            self.assertIn("Incomplete aggregation", inc_en)
            self.assertIn("집계 미완료", inc_ko)


if __name__ == "__main__":
    unittest.main()
