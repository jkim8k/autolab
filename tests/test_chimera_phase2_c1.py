"""AutoLab Chimera Phase 2 Wave C1 tests: MCP (11 tools), verify, export-winner/report, demo & migration."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from autolab_chimera import cli as chimera_cli
from autolab_chimera import compete, components, demo, mcp as chimera_mcp, ops, recombine, store
from autolab_p import migration
import support

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = chimera_cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class ChimeraPhase2C1Tests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-chimera-c1-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"

    def _make_pool_and_specs(self) -> tuple[Path, str, str]:
        pool_p = demo._ensure_cpu_pool(self.home, None)
        from autolab import pipeline as core_pipeline
        lab = core_pipeline.Lab(self.home, pool=pool_p)
        stage = self.tmp / "specs"
        stage.mkdir(exist_ok=True)
        rt_pin, bm_pin = demo._ensure_demo_specs(lab, stage)
        return Path(pool_p), rt_pin, bm_pin

    def test_mcp_stdio_11_tools_e2e_and_zero_sqlite(self) -> None:
        srv = chimera_mcp.Server(self.home, "owner")
        init = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init is not None
        self.assertEqual(
            init["result"]["serverInfo"],
            {"name": "autolab-chimera-mcp", "version": "0.11.0"},
        )
        tlist = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert tlist is not None
        names = [t["name"] for t in tlist["result"]["tools"]]
        self.assertEqual(len(names), 12)
        self.assertEqual(set(names), {
            "chimera_collect", "chimera_list_sources", "chimera_decompose",
            "chimera_list_components", "chimera_recombine", "chimera_list_combinations",
            "chimera_compete", "chimera_leaderboard", "chimera_ablation",
            "chimera_verify", "chimera_export_winner", "chimera_brief",
        })

        # Read-only tools on empty home must never create autolab.sqlite
        for tool, args in (
            ("chimera_list_sources", {}),
            ("chimera_list_components", {}),
            ("chimera_list_combinations", {}),
            ("chimera_verify", {}),
        ):
            is_err, body = support.mcp_call(srv, tool, args)
            self.assertFalse(is_err, (tool, body))
        for tool in ("chimera_leaderboard", "chimera_ablation"):
            is_err, body = support.mcp_call(srv, tool, {"tournament_id": "missing-t"})
            self.assertTrue(is_err)
            self.assertEqual(body["error"], "unknown_tournament")
        self.assertFalse((self.home / "autolab.sqlite").exists())

        # Stdio JSON-RPC round-trip via serve()
        req_lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                        "params": {"name": "chimera_verify", "arguments": {}}}),
        ]) + "\n"
        out_buf = io.StringIO()
        srv.serve(io.StringIO(req_lines), out_buf)
        resps = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(resps), 2)
        self.assertTrue(json.loads(resps[1]["result"]["content"][0]["text"])["ok"])
        self.assertFalse((self.home / "autolab.sqlite").exists())

        # Full 4-stage E2E via MCP tools
        pool_p, rt_pin, bm_pin = self._make_pool_and_specs()
        srv_run = chimera_mcp.Server(self.home, "owner", pool=pool_p)
        src_dir = self.tmp / "mcp_src"
        src_dir.mkdir()
        (src_dir / "r_base.py").write_text(demo._RETRIEVER_BASE_PY, encoding="utf-8")
        (src_dir / "r_hyb.py").write_text(demo._RETRIEVER_HYBRID_PY, encoding="utf-8")
        (src_dir / "v_len.py").write_text(demo._VERIFIER_LEN_PY, encoding="utf-8")
        (src_dir / "v_str.py").write_text(demo._VERIFIER_STRICT_PY, encoding="utf-8")
        harness = src_dir / "harness.py"
        harness.write_text(demo._DEMO_HARNESS_PY, encoding="utf-8")

        for sid, lic, fns in (
            ("s-ret", "MIT", ["r_base.py", "r_hyb.py"]),
            ("s-ver", "Apache-2.0", ["v_len.py", "v_str.py"]),
        ):
            err, rec = support.mcp_call(srv_run, "chimera_collect", {
                "source_id": sid, "name": sid, "origin": f"https://example.invalid/{sid}",
                "ref": "v1", "license": lic, "files": [str(src_dir / fn) for fn in fns],
            })
            self.assertFalse(err, rec)

        for sl, nm, sid, ep, fn, req_p in (
            ("retriever", "base", "s-ret", "r_base.py:retrieve", "r_base.py", ["item"]),
            ("retriever", "hyb", "s-ret", "r_hyb.py:retrieve", "r_hyb.py", ["item"]),
            ("verifier", "len", "s-ver", "v_len.py:verify", "v_len.py", ["state"]),
            ("verifier", "strict", "s-ver", "v_str.py:verify", "v_str.py", ["state"]),
        ):
            err, rec = support.mcp_call(srv_run, "chimera_decompose", {
                "slot": sl, "name": nm, "version": 1, "source_id": sid, "entrypoint": ep,
                "files": [str(src_dir / fn)],
                "contract": {"inputs": req_p, "outputs": ["dict"], "required_params": req_p},
            })
            self.assertFalse(err, rec)

        combos = [
            ("c-base", ["retriever:base@1", "verifier:len@1"]),
            ("c-best", ["retriever:hyb@1", "verifier:strict@1"]),
        ]
        for cid, pins in combos:
            err, rec = support.mcp_call(srv_run, "chimera_recombine", {
                "combo_id": cid, "components": pins, "harness_path": str(harness),
            })
            self.assertFalse(err, rec)

        err, tour = support.mcp_call(srv_run, "chimera_compete", {
            "tournament_id": "mcp-t1", "benchmark": bm_pin, "runtime": rt_pin,
            "baseline": "c-base", "combinations": ["c-base", "c-best"],
            "seeds": [1, 2], "strategy": "grid", "granted_by": "owner", "problem_id": "prob-mcp",
        })
        self.assertFalse(err, tour)
        self.assertEqual(tour["winner"]["combo_id"], "c-best")
        self.assertIn("autolab-p certify prob-mcp --pin ", tour["next_certify_command"])

        err, lb = support.mcp_call(srv_run, "chimera_leaderboard", {"tournament_id": "mcp-t1"})
        self.assertFalse(err, lb)
        self.assertEqual(lb["leaderboard"][0]["combo_id"], "c-best")

        err, ab = support.mcp_call(srv_run, "chimera_ablation", {"tournament_id": "mcp-t1"})
        self.assertFalse(err, ab)
        self.assertEqual(ab["tournament_id"], "mcp-t1")

        err, ver = support.mcp_call(srv_run, "chimera_verify", {})
        self.assertFalse(err, ver)
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["counts"]["sources"], 2)
        self.assertEqual(ver["counts"]["components"], 4)
        self.assertEqual(ver["counts"]["combinations"], 2)
        self.assertEqual(ver["counts"]["tournaments"], 1)
        self.assertGreaterEqual(ver["counts"]["traces_checked"], 1)

        win_out = self.tmp / "mcp_winner"
        err, exp_res = support.mcp_call(srv_run, "chimera_export_winner", {
            "tournament_id": "mcp-t1", "out_dir": str(win_out),
        })
        self.assertFalse(err, exp_res)
        self.assertEqual(exp_res["schema"], ops.WINNER_EXPORT_SCHEMA)
        self.assertTrue((win_out / "chimera_winner_manifest.json").is_file())
        self.assertTrue((win_out / "executor.yaml").is_file())

    def test_private_path_firewall_and_claude_guard(self) -> None:
        ext_store = self.tmp / "ext_store"
        for sub, fname in (
            (self.home / "certifications", "secret.py"),
            (self.home / "artifacts" / "sha256", "blob.py"),
            (self.home / "messages", "msg.json"),
            (ext_store, "obj.py"),
        ):
            sub.mkdir(parents=True, exist_ok=True)
            (sub / fname).write_text("x = 1\n", encoding="utf-8")
        (self.home / "autolab.sqlite").write_text("", encoding="utf-8")
        (self.home / "autolab.sqlite-wal").write_text("", encoding="utf-8")
        sneaky = self.tmp / "sneaky_link.py"
        sneaky.symlink_to(self.home / "certifications" / "secret.py")

        srv = chimera_mcp.Server(self.home, "owner", artifacts=ext_store)
        forbidden_paths = [
            self.home / "certifications" / "secret.py",
            self.home / "artifacts" / "sha256" / "blob.py",
            self.home / "messages" / "msg.json",
            self.home / "autolab.sqlite",
            self.home / "autolab.sqlite-wal",
            ext_store / "obj.py",
            sneaky,
        ]
        for idx, bad in enumerate(forbidden_paths):
            is_err, body = support.mcp_call(srv, "chimera_collect", {
                "source_id": f"bad-{idx}", "name": "bad", "origin": str(bad),
                "ref": "v1", "license": "MIT",
            })
            self.assertTrue(is_err, (bad, body))
            self.assertEqual(body["error"], "private_split_forbidden", (bad, body))

        # Direct API guard on decompose, recombine, export_winner, export_tournament_report
        with self.assertRaises(store.ChimeraError) as cm:
            components.decompose_component(
                self.home, slot="s", name="n", version=1, source_id="none",
                entrypoint="secret.py:f", files=[self.home / "certifications" / "secret.py"],
            )
        self.assertEqual(cm.exception.reason, "private_split_forbidden")

        with self.assertRaises(store.ChimeraError) as cm:
            recombine.recombine_components(
                self.home, combo_id="c1", component_pins=["s:n@1"],
                harness_path=self.home / "messages" / "msg.json",
            )
        self.assertEqual(cm.exception.reason, "private_split_forbidden")

        with self.assertRaises(store.ChimeraError) as cm:
            ops.export_winner(self.home, "t1", self.home / "certifications" / "win_out")
        self.assertEqual(cm.exception.reason, "private_split_forbidden")

        # Claude / Anthropic guard on server caller & tool arguments
        with self.assertRaises(store.ChimeraError) as cm:
            chimera_mcp.Server(self.home, "claude-code")
        self.assertEqual(cm.exception.reason, "claude_prohibited")

        is_err, body = support.mcp_call(srv, "chimera_collect", {
            "source_id": "c-src", "name": "Anthropic Tool", "origin": "https://example.invalid/x",
            "ref": "v1", "license": "MIT",
        })
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "claude_prohibited")

    def test_demo_cli_idempotent_verify_and_tamper_exit_1(self) -> None:
        rc, out, err = _run_cli(["--home", str(self.home), "demo", "--id", "demo-01"])
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertEqual(res["schema"], demo.DEMO_SCHEMA)
        self.assertFalse(res["already_exists"])
        self.assertEqual(res["evaluation_scope"], "dev")
        self.assertEqual(res["winner"]["combo_id"], "combo-hybrid-strict")
        self.assertTrue(res["winner"]["can_propose_adopt"])
        self.assertAlmostEqual(res["winner"]["primary_score"], 0.9205, places=4)
        self.assertEqual(len(res["leaderboard"]), 4)
        ab_by_pin = {r["component"]: r for r in res["marginal_ablation_delta"]}
        self.assertAlmostEqual(ab_by_pin["retriever:bm25_hybrid@1"]["mean_delta"], 0.18, places=4)
        self.assertEqual(ab_by_pin["retriever:bm25_hybrid@1"]["pair_count"], 2)
        self.assertAlmostEqual(ab_by_pin["verifier:strict_grounding@1"]["mean_delta"], 0.22, places=4)
        self.assertAlmostEqual(ab_by_pin["verifier:strict_grounding@1"]["secondary_deltas"]["latency_ms"], 3.0, places=3)

        # Idempotent re-run
        rc2, out2, err2 = _run_cli(["--home", str(self.home), "demo", "--id", "demo-01"])
        self.assertEqual(rc2, 0, err2)
        res2 = json.loads(out2)
        self.assertTrue(res2["already_exists"])
        self.assertEqual(res2["winner"]["combo_id"], "combo-hybrid-strict")

        # Full verify passes (exit 0)
        rc_v, out_v, err_v = _run_cli(["--home", str(self.home), "verify"])
        self.assertEqual(rc_v, 0, err_v)
        ver = json.loads(out_v)
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["counts"]["sources"], 2)
        self.assertEqual(ver["counts"]["components"], 4)
        self.assertEqual(ver["counts"]["combinations"], 4)
        self.assertEqual(ver["counts"]["tournaments"], 1)
        self.assertGreaterEqual(ver["counts"]["traces_checked"], 1)

        # Tamper snapshot -> verify exits 1
        snap_file = self.home / "chimera/sources/src-lexical-mit_files/retriever_base.py"
        orig = snap_file.read_bytes()
        os.chmod(snap_file, 0o644)
        snap_file.write_bytes(orig + b"\n# tampered\n")
        rc_bad, out_bad, _ = _run_cli(["--home", str(self.home), "verify"])
        self.assertEqual(rc_bad, 1)
        ver_bad = json.loads(out_bad)
        self.assertFalse(ver_bad["ok"])
        self.assertTrue(any(e["scope"] == "sources" for e in ver_bad["errors"]))

        # Restore -> verify returns 0
        snap_file.write_bytes(orig)
        os.chmod(snap_file, 0o444)
        rc_ok, out_ok, _ = _run_cli(["--home", str(self.home), "verify"])
        self.assertEqual(rc_ok, 0, out_ok)
        self.assertTrue(json.loads(out_ok)["ok"])

    def test_export_winner_fail_closed_and_non_destructive(self) -> None:
        demo.run_demo(self.home, tournament_id="win-t")
        out_dir = self.tmp / "winner_bundle"
        rc, out, err = _run_cli(["--home", str(self.home), "export-winner", "win-t", "--out", str(out_dir)])
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["schema"], ops.WINNER_EXPORT_SCHEMA)
        self.assertEqual(doc["combo_id"], "combo-hybrid-strict")
        self.assertEqual(sorted(doc["licenses"]), ["Apache-2.0", "MIT"])
        self.assertTrue((out_dir / "chimera_winner_manifest.json").is_file())

        # Existing destination fails closed WITHOUT modifying pre-existing files
        existing = self.tmp / "existing_dir"
        existing.mkdir()
        sentinel = existing / "keep.txt"
        sentinel.write_text("do-not-delete", encoding="utf-8")
        rc_ex, _, err_ex = _run_cli(["--home", str(self.home), "export-winner", "win-t", "--out", str(existing)])
        self.assertEqual(rc_ex, 1)
        self.assertEqual(json.loads(err_ex)["error"], "export_out_exists")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-delete")

        # Non-adoptable tournament (baseline vs itself) fails closed with no_adoptable_winner
        pool_p = self.home / "pool.yaml"
        compete.run_competition(
            self.home, tournament_id="tie-t", benchmark_pin="chimera-demo-bm@1",
            runtime_pin="chimera-demo-rt@1", baseline="combo-base-len",
            combinations=["combo-base-len"], seeds=[1], strategy="grid",
            granted_by="owner", pool=pool_p,
        )
        no_win_out = self.tmp / "should_not_exist"
        rc_nw, _, err_nw = _run_cli(["--home", str(self.home), "export-winner", "tie-t", "--out", str(no_win_out)])
        self.assertEqual(rc_nw, 1)
        self.assertEqual(json.loads(err_nw)["error"], "no_adoptable_winner")
        self.assertFalse(no_win_out.exists())

    def test_export_report_html_csv_formula_injection_and_json(self) -> None:
        demo.run_demo(self.home, tournament_id="rep-t")

        # HTML EN & KO (Zero-JS, no inline style=)
        for lang, expected_text in (("en", "Winning Combination"), ("ko", "우승 조합")):
            rep_file = self.tmp / f"report_{lang}.html"
            rc, out, err = _run_cli([
                "--home", str(self.home), "export-report", "rep-t",
                "--format", "html", "--lang", lang, "--out", str(rep_file),
            ])
            self.assertEqual(rc, 0, err)
            meta = json.loads(out)
            self.assertEqual(meta["format"], "html")
            self.assertEqual(meta["lang"], lang)
            body = rep_file.read_text(encoding="utf-8")
            self.assertIn("<!doctype html>", body)
            self.assertIn(expected_text, body)
            self.assertNotIn("<script", body.lower())
            self.assertNotIn('style="', body.lower())

        # JSON stdout
        rc_j, out_j, err_j = _run_cli(["--home", str(self.home), "export-report", "rep-t", "--format", "json"])
        self.assertEqual(rc_j, 0, err_j)
        jdoc = json.loads(out_j)
        self.assertEqual(jdoc["schema"], ops.REPORT_SCHEMA)
        self.assertTrue(jdoc["trace_verification"]["ok"])

        # CSV stdout
        rc_c, out_c, err_c = _run_cli(["--home", str(self.home), "export-report", "rep-t", "--format", "csv"])
        self.assertEqual(rc_c, 0, err_c)
        rows = list(csv.reader(io.StringIO(out_c)))
        self.assertGreaterEqual(len(rows), 5)

        # Adversarial XSS & CSV formula injection defense
        evil_report = {
            "tournament_id": '<script>alert("x")</script>',
            "strategy": "grid", "benchmark_pin": "b@1", "runtime_pin": "r@1",
            "winner": {"combo_id": "=cmd|' /C calc'!A0", "primary_score": 0.9,
                       "can_propose_adopt": True, "constraints_ok": True, "incomplete": False},
            "leaderboard": [{
                "rank": 1, "combo_id": "=cmd|' /C calc'!A0",
                "composed_from": ["+1+1", "-2+3"], "licenses": ["@SUM(A1)", "\t=1"],
                "primary_score": 0.9123, "delta_vs_baseline": 0.25,
                "verdict": "supported", "constraints_ok": True, "can_propose_adopt": True,
            }],
            "marginal_ablation_delta": [{
                "slot": "=slot", "component": "@comp", "mean_delta": 0.15,
                "pair_count": 2, "win_rate": 1.0, "secondary_deltas": {"lat": 1.5}, "status": "ok",
            }],
            "trace_verification": {"ok": True, "trace_id": "t-1", "count": 3},
            "next_certify_command": "autolab-p certify p --pin <img src=x onerror=alert(1)>",
        }
        evil_html = ops._render_report_html(evil_report, "en")
        self.assertNotIn("<script>", evil_html.lower())
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", evil_html)
        evil_csv = ops._render_report_csv(evil_report)
        parsed = list(csv.reader(io.StringIO(evil_csv)))
        lb_row = parsed[1]
        self.assertEqual(lb_row[2], "'=cmd|' /C calc'!A0")
        self.assertTrue(lb_row[3].startswith("'+1+1"))
        self.assertTrue(lb_row[4].startswith("'@SUM(A1)"))
        self.assertEqual(lb_row[5], "0.9123")  # numeric kept clean
        self.assertEqual(ops._csv_cell("-2+3"), "'-2+3")
        self.assertEqual(ops._csv_cell("\t=1"), "'\t=1")

    def test_migrate_verify_preserves_chimera_tree_and_rewrites_paths(self) -> None:
        src_home = self.tmp / "src_home"
        dst_home = self.tmp / "dst_home"
        bdir = self.tmp / "backup_dir"
        demo.run_demo(src_home, tournament_id="mig-demo")

        rep = migration.migrate_and_verify(src_home, dst_home, backup_dir=bdir)
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["source_unmodified"])
        self.assertTrue(rep["chimera"]["present"])
        self.assertTrue(rep["chimera"]["verified_ok"])
        self.assertGreater(rep["restored_files"]["chimera"], 0)
        self.assertTrue((bdir / ops.CHIMERA_BACKUP_MANIFEST).is_file())

        # Zero stale source_home references in restored chimera JSONs
        src_str = str(src_home.resolve())
        for sub in ("sources", "combinations"):
            for jp in (dst_home / "chimera" / sub).glob("*.json"):
                self.assertNotIn(src_str, jp.read_text(encoding="utf-8"), str(jp))

        ver_dst = ops.verify_chimera_home(dst_home)
        self.assertTrue(ver_dst["ok"], ver_dst)
        lb_dst = compete.get_leaderboard(dst_home, "mig-demo")
        self.assertEqual(lb_dst["winner"]["combo_id"], "combo-hybrid-strict")

    def test_packaging_scripts_and_install_sh_include_chimera_mcp(self) -> None:
        pyproj = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "0.11.0"', pyproj)
        for script in (
            "autolab =", "autolab-mcp =", "autolab-p =", "autolab-p-mcp =",
            "autolab-chimera =", "autolab-chimera-mcp =",
        ):
            self.assertIn(script, pyproj)
        inst = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertRegex(
            inst,
            r"for name in autolab autolab-mcp autolab-p autolab-p-mcp autolab-chimera autolab-chimera-mcp; do",
        )
        for pyf in (ROOT / "autolab_chimera").glob("*.py"):
            txt = pyf.read_text(encoding="utf-8")
            self.assertNotIn("sqlite3", txt, str(pyf))
            self.assertNotIn("autolab.ledger", txt, str(pyf))
        for pyf in (ROOT / "autolab").rglob("*.py"):
            self.assertNotIn("autolab_chimera", pyf.read_text(encoding="utf-8"), str(pyf))
        # Ensure CLI --help renders cleanly (guards against unescaped % in argparse help strings)
        with self.assertRaises(SystemExit) as cm_h:
            _run_cli(["--help"])
        self.assertEqual(cm_h.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
