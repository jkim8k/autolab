"""AutoLab Chimera Phase 2 Wave C3 adversarial red-team regression suite (21 fixes: P0 3, P1 9, P2 9)."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

from autolab_chimera import brief, collect, compete, components, demo, guards, mcp as chimera_mcp
from autolab_chimera import ops, recombine, store, ui_view
from autolab_p import migration, pipeline as phys_pipeline, problems as phys_problems, ui as studio_ui, ui_common
import support


def _http_req(port: int, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


class ChimeraPhase2C3RedTeamTests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory(prefix="autolab-chimera-c3-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)

    def _start_studio(self) -> int:
        lab = phys_pipeline.PhysLab(self.home, read_only=True, allow_missing=True)
        httpd = studio_ui.server(lab, host="127.0.0.1", port=0, verbose=False)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return int(httpd.server_address[1])

    def test_c3_p0_1_private_path_firewall_3_bypasses(self) -> None:
        cert = self.home / "certifications" / "secret.py"
        cert.parent.mkdir(parents=True, exist_ok=True)
        cert.write_text("x = 1\n", encoding="utf-8")
        ext_store = self.tmp / "ext_store"
        ext_store.mkdir()
        (ext_store / "blob.py").write_text("x = 1\n", encoding="utf-8")
        ws_ok = self.home / "workspaces" / "prob-ok"
        ws_ok.mkdir(parents=True)
        (ws_ok / "ok.py").write_text("def f(x): return x\n", encoding="utf-8")
        sib_ok = self.tmp / "sib_ok"
        sib_ok.mkdir()
        (sib_ok / "ok.py").write_text("def f(x): return x\n", encoding="utf-8")

        # 1) Whitespace-padded private path blocked
        with self.assertRaises(store.ChimeraError) as cm:
            guards.assert_not_private_home_path(self.home, f"  {cert}  ")
        self.assertEqual(cm.exception.reason, "private_split_forbidden")

        # 2) Ancestor dirs (home, home.parent, ext_store.parent) blocked, while workspaces & siblings allowed
        for bad in (self.home, self.home.parent):
            with self.assertRaises(store.ChimeraError) as cm:
                guards.assert_not_private_home_path(self.home, bad, store_root=ext_store)
            self.assertEqual(cm.exception.reason, "private_split_forbidden", bad)
        guards.assert_not_private_home_path(self.home, ws_ok, store_root=ext_store)
        guards.assert_not_private_home_path(self.home, sib_ok, store_root=ext_store)

        # 3) AUTOLAB_ARTIFACTS env var fallback
        prev_env = os.environ.get("AUTOLAB_ARTIFACTS")
        os.environ["AUTOLAB_ARTIFACTS"] = str(ext_store)
        try:
            with self.assertRaises(store.ChimeraError) as cm:
                guards.assert_not_private_home_path(self.home, ext_store / "blob.py")
            self.assertEqual(cm.exception.reason, "private_split_forbidden")
        finally:
            if prev_env is None:
                os.environ.pop("AUTOLAB_ARTIFACTS", None)
            else:
                os.environ["AUTOLAB_ARTIFACTS"] = prev_env

        # 4) store_root propagated into matrix YAML harness: via MCP
        collect.collect_source(
            self.home, source_id="s1", name="S1", origin="inline://s1", ref="v1", license_spdx="MIT",
            inline_files={"m.py": "def f(x):\n    return x\n"},
        )
        components.decompose_component(
            self.home, slot="s", name="a", version=1, source_id="s1", entrypoint="m.py:f",
            inline_files={"m.py": "def f(x):\n    return x\n"},
        )
        matrix_p = sib_ok / "matrix.yaml"
        matrix_p.write_text(
            yaml.safe_dump({"harness": str(ext_store / "blob.py"), "slots": {"s": ["s:a@1"]}}),
            encoding="utf-8",
        )
        srv = chimera_mcp.Server(self.home, "owner", artifacts=ext_store)
        is_err, body = support.mcp_call(srv, "chimera_recombine", {"matrix_path": str(matrix_p)})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "private_split_forbidden")

    def test_c3_p0_2_mcp_granted_by_spoofing_blocked(self) -> None:
        srv = chimera_mcp.Server(self.home, "agent-bob")
        is_err, body = support.mcp_call(srv, "chimera_compete", {
            "tournament_id": "spoof-t", "benchmark": "bm@1", "runtime": "rt@1", "baseline": "c1",
            "combinations": ["c1"], "seeds": [1], "granted_by": "owner",
        })
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "caller_mismatch")

    def test_c3_p0_3_hardware_gate_blocks_hil_real_robot_and_clearance(self) -> None:
        # 1) Workspace YAML with hardware_in_loop / real_robot / safety.require_clearance
        for idx, env_doc in enumerate((
            {"schema": "autolab_p.environment.v1", "name": "hw1", "version": "1", "mode": "hardware_in_loop"},
            {"schema": "autolab_p.environment.v1", "name": "hw2", "version": "1", "mode": "real_robot"},
            {"schema": "autolab_p.environment.v1", "name": "hw3", "version": "1", "mode": "sim",
             "safety": {"require_clearance": True}},
        )):
            ws = self.tmp / f"ws_hw_{idx}"
            ws.mkdir()
            (ws / "env.yaml").write_text(yaml.safe_dump(env_doc), encoding="utf-8")
            pid = f"prob-hw-{idx}"
            phys_problems.create_problem(
                self.home, title=f"HW {idx}", problem_id=pid, workspace_dir=str(ws), benchmark_pin="bm@1",
            )
            phys_problems.set_approved_baseline(self.home, pid, "ex@1")
            with self.assertRaises(store.ChimeraError) as cm:
                brief.resolve_problem_pins(self.home, pid, runtime_pin="rt@1")
            self.assertEqual(cm.exception.reason, "chimera_hardware_forbidden", idx)

            # Even with explicit benchmark/runtime/baseline, run_competition MUST block!
            with self.assertRaises(store.ChimeraError) as cm2:
                compete.run_competition(
                    self.home, tournament_id=f"hw-t-{idx}", benchmark_pin="bm@1", runtime_pin="rt@1",
                    baseline="ex@1", combinations=["c1"], seeds=[1], granted_by="owner", problem_id=pid,
                )
            self.assertEqual(cm2.exception.reason, "chimera_hardware_forbidden", idx)

        # 2) <home>/environments/<pin>.json with real_robot referenced via problem environment_pin
        env_dir = self.home / "environments"
        env_dir.mkdir(exist_ok=True)
        (env_dir / "robot@1.json").write_text(json.dumps({
            "schema": "autolab_p.environment_record.v1",
            "spec": {"schema": "autolab_p.environment.v1", "name": "robot", "version": "1", "mode": "real_robot"},
        }), encoding="utf-8")
        with self.assertRaises(store.ChimeraError) as cm3:
            guards.assert_no_hardware_gate(self.home, environment_pin="robot@1")
        self.assertEqual(cm3.exception.reason, "chimera_hardware_forbidden")

        # 3) Combination params referencing autolab_p_env hardware mode or env pin
        for bad_params in (
            {"autolab_p_env": {"default": "robot@1"}},
            {"__autolab_p_env": {"mode": "hardware_in_loop"}},
        ):
            with self.assertRaises(store.ChimeraError) as cm4:
                guards.assert_no_hardware_gate(self.home, combo_params=bad_params)
            self.assertEqual(cm4.exception.reason, "chimera_hardware_forbidden", bad_params)

    def test_c3_p1_1_2_8_9_empty_path_symlinks_and_claude_gaps(self) -> None:
        # [C3-P1-1] Empty / whitespace paths refused everywhere + MCP minLength: 1
        for bad in ("", "   "):
            with self.assertRaises(store.ChimeraError):
                guards.assert_not_private_home_path(self.home, bad)
        srv = chimera_mcp.Server(self.home, "owner")
        is_err, body = support.mcp_call(srv, "chimera_collect", {
            "source_id": "e1", "name": "E1", "origin": "", "ref": "v1", "license": "MIT",
        })
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "bad_arguments")

        # [C3-P1-2] & [C3-P1-9] Symlinked chimera subdirs & problems/decisions
        decoy = self.tmp / "decoy"
        decoy.mkdir()
        (self.home / "chimera").mkdir()
        (self.home / "chimera/sources").symlink_to(decoy)
        with self.assertRaises(store.ChimeraError) as cm:
            collect.list_sources(self.home)
        self.assertEqual(cm.exception.reason, "symlink_forbidden")
        br = brief.chimera_brief(self.home)
        self.assertTrue(br.get("corrupt_warnings"))
        (self.home / "chimera/sources").unlink()

        (self.home / "problems").symlink_to(decoy)
        with self.assertRaises(store.ChimeraError) as cm2:
            brief.chimera_brief(self.home, problem_id="p1")
        self.assertEqual(cm2.exception.reason, "symlink_forbidden")
        (self.home / "problems").unlink()

        # [C3-P1-8] Claude in compete problem_id, collect disk file content, recombine harness/out, demo
        with self.assertRaises(store.ChimeraError) as cm3:
            compete.run_competition(
                self.home, tournament_id="t1", benchmark_pin="bm@1", runtime_pin="rt@1",
                baseline="c1", combinations=["c1"], seeds=[1], granted_by="owner", problem_id="claude-p",
            )
        self.assertEqual(cm3.exception.reason, "claude_prohibited")

        cfile = self.tmp / "cfile.py"
        cfile.write_text("# written with anthropic api\nx = 1\n", encoding="utf-8")
        with self.assertRaises(store.ChimeraError) as cm4:
            collect.collect_source(
                self.home, source_id="s-cl", name="Clean", origin="inline://x", ref="v1",
                license_spdx="MIT", files=[cfile],
            )
        self.assertEqual(cm4.exception.reason, "claude_prohibited")

        with self.assertRaises(store.ChimeraError) as cm5:
            demo.run_demo(self.home, tournament_id="claude-demo")
        self.assertEqual(cm5.exception.reason, "claude_prohibited")

    def test_c3_p1_3_4_and_p2_1_2_3_studio_ui_500_free_verdicts_crumbs_metrics(self) -> None:
        self.assertEqual(ui_common.STUDIO_VERSION, "4.2")
        demo.run_demo(self.home, tournament_id="ui-c3")

        # Plant tampered JSON records that would previously cause HTTP 500
        (self.home / "chimera/tournaments/tampered.json").write_text(json.dumps({
            "schema": "autolab_chimera.tournament.v1", "tournament_id": "tampered",
            "strategy": "grid", "benchmark_pin": "b@1", "runtime_pin": "r@1",
            "primary_metric": "accuracy", "evaluation_scope": "dev", "higher_is_better": True,
            "created_at": "not-a-number", "winner": "bad-str", "leaderboard": "not-a-list",
            "marginal_ablation_delta": [],
        }), encoding="utf-8")
        # Plant mismatched component stem
        comp_files = sorted((self.home / "chimera/components").glob("*.json"))
        (self.home / "chimera/components/wrong_stem.json").write_text(
            comp_files[0].read_text(encoding="utf-8"), encoding="utf-8",
        )

        port = self._start_studio()
        # Overview returns 200 (zero 500!) with corrupt_warnings isolating tampered.json & wrong_stem.json
        st, _, raw = _http_req(port, "GET", "/api/chimera")
        self.assertEqual(st, 200)
        ov = json.loads(raw)
        warns_txt = "\n".join(ov.get("corrupt_warnings") or ())
        self.assertIn("tampered.json", warns_txt)
        self.assertIn("wrong_stem.json", warns_txt)

        # Detail on tampered returns 400 (NOT 500!)
        st_bad, _, _ = _http_req(port, "GET", "/chimera/tampered")
        self.assertEqual(st_bad, 400)

        # Valid detail has clickable /chimera breadcrumb & review.v1 localized verdicts (EN & KO)
        st_en, _, raw_en = _http_req(port, "GET", "/chimera/ui-c3")
        self.assertEqual(st_en, 200)
        en_html = raw_en.decode("utf-8")
        self.assertIn('href="/chimera"', en_html)
        self.assertIn("Improved", en_html)

        st_ko, _, raw_ko = _http_req(port, "GET", "/chimera/ui-c3?lang=ko")
        self.assertEqual(st_ko, 200)
        ko_html = raw_ko.decode("utf-8")
        self.assertIn('href="/chimera?lang=ko"', ko_html)
        self.assertIn("향상됨", ko_html)

        # HTML report ?lang=ko propagates lang=ko in links
        st_rep, _, raw_rep = _http_req(port, "GET", "/chimera/ui-c3/report?format=html&lang=ko")
        self.assertEqual(st_rep, 200)
        self.assertIn("?lang=ko", raw_rep.decode("utf-8"))

        # Check ops._render_report_html verdict & ablation localization + ui_view benchmark metric labels
        rep_ko = ops.export_tournament_report(self.home, "ui-c3", fmt="html", lang="ko")["content"]
        self.assertIn("향상됨", rep_ko)
        self.assertIn("분석 완료", rep_ko)
        self.assertEqual(ui_view._human_metric("task_success", "ko"), "과업 성공률")
        self.assertEqual(ui_view._human_metric("robodojo_score", "ko"), "로보도조 점수")
        self.assertIn("제약 위반", ui_view._verdict_badge("constraint_violated", "ko"))
        self.assertIn("b bad", ui_view._verdict_badge("regressed", "en"))

    def test_c3_p1_5_6_7_and_p2_5_6_8_9_verify_restore_csv_inline_matrix_ast(self) -> None:
        demo.run_demo(self.home, tournament_id="v-c3")

        # [C3-P1-5] verify catches rogue root entry & symlinked dotfile
        rogue = self.home / "chimera/rogue.txt"
        rogue.write_text("x", encoding="utf-8")
        ver1 = ops.verify_chimera_home(self.home)
        self.assertFalse(ver1["ok"])
        rogue.unlink()

        dot_link = self.home / "chimera/sources/.sneaky"
        dot_link.symlink_to(self.tmp)
        ver2 = ops.verify_chimera_home(self.home)
        self.assertFalse(ver2["ok"])
        dot_link.unlink()

        # [C3-P2-8] export_winner refuses pre-existing empty directory
        empty_out = self.tmp / "empty_existing"
        empty_out.mkdir()
        with self.assertRaises(store.ChimeraError) as cm:
            ops.export_winner(self.home, "v-c3", empty_out)
        self.assertEqual(cm.exception.reason, "export_out_exists")
        self.assertTrue(empty_out.is_dir())

        # [C3-P1-6] restore_chimera_tree fails closed on missing manifest when backup/chimera exists
        bad_bdir = self.tmp / "bad_backup"
        (bad_bdir / "chimera").mkdir(parents=True)
        with self.assertRaises(store.ChimeraError) as cm_m:
            ops.restore_chimera_tree(self.home, bad_bdir, self.tmp / "dst_m")
        self.assertEqual(cm_m.exception.reason, "missing_manifest")

        # Exact/slash-prefix rewrite must NOT corrupt sibling paths like <src>_sibling or spaced text
        src_p = self.tmp / "src_rw"
        dst_p = self.tmp / "dst_rw"
        bdir_rw = self.tmp / "bak_rw"
        sib_dir = self.tmp / "src_rw_sibling"
        sib_dir.mkdir()
        (sib_dir / "x.py").write_text("x = 1\n", encoding="utf-8")
        collect.collect_source(
            src_p, source_id="s-sib", name="Sib", origin=str(sib_dir), ref="v1", license_spdx="MIT",
        )
        ops.backup_chimera_tree(src_p, bdir_rw)
        # Without restored messages/, verify_chimera_home inside restore_chimera_tree catches empty_trace_chain!
        with self.assertRaises(store.ChimeraError) as cm_mt:
            ops.restore_chimera_tree(src_p, bdir_rw, self.tmp / "dst_no_msg")
        self.assertEqual(cm_mt.exception.reason, "chimera_migration_verify_failed")
        self.assertIn("empty_trace_chain", str(cm_mt.exception))
        # With messages/ restored (as migration.migrate_and_verify does), restore + verify passes & preserves sibling
        import shutil
        shutil.copytree(src_p / "messages", dst_p / "messages")
        ops.restore_chimera_tree(src_p, bdir_rw, dst_p)
        restored_s = collect.get_source(dst_p, "s-sib", verify_files=True)
        self.assertEqual(restored_s["origin"], str(sib_dir))

        # [C3-P1-7] CSV formula injection with \n, \v, \f and multiline
        for evil in ("\n=1+1", "\v+2", "\f@SUM(A1)", "hello\n=cmd|' /C calc'!A0"):
            self.assertTrue(str(ops._csv_cell(evil)).startswith("'"), evil)

        # [C3-P2-5] inline_files lone UTF-16 surrogate & prefix collision
        with self.assertRaises(store.ChimeraError) as cm_s:
            collect.snapshot_inline_files({"a.py": "x = '\ud800'"}, self.tmp / "sn1")
        self.assertEqual(cm_s.exception.reason, "invalid_inline_files")
        with self.assertRaises(store.ChimeraError) as cm_p:
            collect.snapshot_inline_files({"a": "1", "a/b.py": "2"}, self.tmp / "sn2")
        self.assertEqual(cm_p.exception.reason, "path_prefix_conflict")

        # [C3-P2-6] Matrix preserves declared slots: order (z_slot before a_slot)
        collect.collect_source(
            self.home, source_id="s-ord", name="Ord", origin="inline://ord", ref="v1", license_spdx="MIT",
            inline_files={"a.py": "def f(x):\n    return x\n"},
        )
        components.decompose_component(
            self.home, slot="z_first", name="n1", version=1, source_id="s-ord", entrypoint="a.py:f",
            inline_files={"a.py": "def f(x):\n    return x\n"},
        )
        components.decompose_component(
            self.home, slot="a_second", name="n1", version=1, source_id="s-ord", entrypoint="a.py:f",
            inline_files={"a.py": "def f(x):\n    return x\n"},
        )
        mat = self.tmp / "ord_mat.yaml"
        mat.write_text(
            "id_prefix: ord\nslots:\n  z_first:\n    - z_first:n1@1\n  a_second:\n    - a_second:n1@1\n",
            encoding="utf-8",
        )
        combos = recombine.recombine_from_matrix(self.home, mat)
        self.assertEqual(combos[0]["slot_order"], ["z_first", "a_second"])

        # [C3-P2-8] demo validates seeds up front & migration refuses symlink chimera/.locks
        with self.assertRaises(store.ChimeraError) as cm_sd:
            demo.run_demo(self.home, tournament_id="bad-seeds", seeds=[1, 1])
        self.assertEqual(cm_sd.exception.reason, "invalid_seeds")

        mig_src = self.tmp / "mig_sym"
        (mig_src / "chimera").mkdir(parents=True)
        (mig_src / "chimera/.locks").symlink_to(self.tmp)
        with self.assertRaises(migration.MigrationError) as cm_lk:
            with migration._hold_source_locks(mig_src):
                pass
        self.assertEqual(cm_lk.exception.reason, "symlink_forbidden")

        # [C3-P2-9] AST cheat folding (BinOp Add, JoinedStr), dunders, __builtins__, getattr eval
        for bad_code in (
            'x = "AUTOLAB_" + "EVAL_SCOPE"\n',
            'x = f"held_{\'out\'}"\n',
            'x = object.__subclasses__\n',
            'x = (lambda: 0).__globals__\n',
            'x = (lambda: 0).__builtins__\n',
            'x = __builtins__.eval("1")\n',
            'x = getattr(object, "eval")\n',
        ):
            with self.assertRaises(store.ChimeraError) as cm_ast:
                store.check_python_files({"evil.py": bad_code})
            self.assertEqual(cm_ast.exception.reason, "anti_gaming_violation", bad_code)

        # [C3-P2-7] compete accepts explicit artifacts store_root
        ext_art = self.tmp / "comp_art"
        srv = chimera_mcp.Server(self.home, "owner", pool=self.home / "pool.yaml", artifacts=ext_art)
        # Ensure clean pool + specs exist in ext_art lab (just verifying kwarg wiring without TypeError)
        is_err, body = support.mcp_call(srv, "chimera_compete", {
            "tournament_id": "art-check", "benchmark": "missing@1", "runtime": "missing@1",
            "baseline": "combo-base-len", "combinations": ["combo-base-len"], "seeds": [1],
        })
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "unknown_runtime")

    def test_c4_final_6_gaps(self) -> None:
        # Setup real dev tournament via demo + hardware/safe environment records
        env_dir = self.home / "environments"
        env_dir.mkdir(parents=True, exist_ok=True)
        (env_dir / "robot-arm@1.json").write_text(
            json.dumps({"schema": "autolab_p.environment_record.v1", "pin": "robot-arm@1",
                        "spec": {"mode": "real_robot", "safety": {"require_clearance": True}}}),
            encoding="utf-8",
        )
        (env_dir / "safe-sim@1.json").write_text(
            json.dumps({"schema": "autolab_p.environment_record.v1", "pin": "safe-sim@1",
                        "spec": {"mode": "sim", "safety": {"require_clearance": False}}}),
            encoding="utf-8",
        )
        demo.run_demo(self.home, tournament_id="t-c4", strategy="grid", seeds=[1])
        t_rec = compete.get_tournament(self.home, "t-c4")
        bm_pin, rt_pin = t_rec["benchmark_pin"], t_rec["runtime_pin"]
        safe_cid = t_rec["leaderboard"][0]["combo_id"]
        comp_pins = list(t_rec["leaderboard"][0]["composed_from"])

        # [C4-P0-1] baseline-only Chimera combo referencing real_robot is blocked
        recombine.recombine_components(
            self.home, combo_id="combo-hw-base", component_pins=comp_pins,
            params={"autolab_p_env": {"type": "string", "default": "robot-arm@1"}},
        )
        with self.assertRaises(store.ChimeraError) as cm_b:
            compete.run_competition(
                self.home, tournament_id="t-c4-hw", benchmark_pin=bm_pin, runtime_pin=rt_pin,
                baseline="combo-hw-base", combinations=[safe_cid], seeds=[1], pool=self.home / "pool.yaml",
            )
        self.assertEqual(cm_b.exception.reason, "chimera_hardware_forbidden")

        # [C4-P0-2] schema-less spec + JSON/unicode/list/malformed env param bypasses blocked
        with self.assertRaises(store.ChimeraError) as cm_ns:
            guards._check_env_doc_hardware({"spec": {"mode": "real_robot"}}, "no-schema")
        self.assertEqual(cm_ns.exception.reason, "chimera_hardware_forbidden")
        with self.assertRaises(store.ChimeraError) as cm_top:
            guards._check_env_doc_hardware({"mode": "hardware_in_loop", "spec": {"mode": "sim"}}, "both")
        self.assertEqual(cm_top.exception.reason, "chimera_hardware_forbidden")
        for evil_val in (
            '{"pin":"robot-arm@1"}',
            r'{"spec":{"mode":"r\u0065al_robot"}}',
            '[{"pin":"robot-arm@1"}]',
            "{broken-json",
            {"spec": {"mode": "real_robot"}},
        ):
            with self.assertRaises(store.ChimeraError) as cm_ev:
                guards._scan_combo_env_value(self.home, evil_val, "params.autolab_p_env")
            self.assertEqual(cm_ev.exception.reason, "chimera_hardware_forbidden", repr(evil_val))
        guards._scan_combo_env_value(self.home, '{"pin":"safe-sim@1"}', "params.autolab_p_env")

        # [C4-P1-1] chimera_brief & MCP _h_brief enforce store_root on problem workspace_dir
        ext_store = self.tmp / "ext_store_c4"
        ext_store.mkdir()
        p_dir = self.home / "problems"
        p_dir.mkdir(parents=True, exist_ok=True)
        (p_dir / "p-ext.json").write_text(
            json.dumps({
                "schema": "autolab_p.problem.v1", "problem_id": "p-ext", "title": "Ext",
                "workspace_dir": str(ext_store),
            }),
            encoding="utf-8",
        )
        with self.assertRaises(store.ChimeraError) as cm_br:
            brief.chimera_brief(self.home, problem_id="p-ext", store_root=ext_store)
        self.assertEqual(cm_br.exception.reason, "private_split_forbidden")
        srv = chimera_mcp.Server(self.home, "owner", artifacts=ext_store)
        is_err, body = support.mcp_call(srv, "chimera_brief", {"problem_id": "p-ext"})
        self.assertTrue(is_err)
        self.assertEqual(body["error"], "private_split_forbidden")

        # [C4-P1-2] validate_tournament_record enforces list[str] on winner & leaderboard + defensive renderers
        t_path = self.home / "chimera" / "tournaments" / "t-c4.json"
        for bad_mut in (
            lambda d: d["winner"].__setitem__("composed_from", [123]),
            lambda d: d["winner"].__setitem__("licenses", [99]),
            lambda d: d["leaderboard"][0].__setitem__("composed_from", [123]),
            lambda d: d["leaderboard"][0].__setitem__("licenses", [99]),
        ):
            doc = json.loads(t_path.read_text(encoding="utf-8"))
            bad_mut(doc)
            with self.assertRaises(store.ChimeraError) as cm_vt:
                guards.validate_tournament_record(doc, "t-c4", t_path)
            self.assertEqual(cm_vt.exception.reason, "corrupt_tournament")
        self.assertEqual(ui_view._chips("not-a-list"), '<span class="muted">-</span>')
        self.assertEqual(ui_view._chips(42), '<span class="muted">-</span>')
        csv_txt = ops._render_report_csv({
            "leaderboard": [{"rank": 1, "combo_id": "c1", "composed_from": [1, "a"], "licenses": [2]}],
            "marginal_ablation_delta": [{"slot": "s", "component": "c", "secondary_deltas": "bad"}],
        })
        self.assertIn("1, a", csv_txt)

        # [C4-P1-3] export_tournament_report rejects empty/whitespace out_path & store_root BEFORE Path()
        for bad_out in ("", "   "):
            with self.assertRaises(store.ChimeraError) as cm_out:
                ops.export_tournament_report(self.home, "t-c4", fmt="html", out_path=bad_out)
            self.assertEqual(cm_out.exception.reason, "invalid_path")
        with self.assertRaises(store.ChimeraError) as cm_pr:
            ops.export_tournament_report(
                self.home, "t-c4", fmt="html", out_path=ext_store / "rep.html", store_root=ext_store,
            )
        self.assertEqual(cm_pr.exception.reason, "private_split_forbidden")

        # [C4-P1-4] verify_chimera_home cross-checks winner['combo_id'] in known_combinations
        tampered = json.loads(t_path.read_text(encoding="utf-8"))
        tampered["winner"]["combo_id"] = "ghost-winner"
        t_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        ver = ops.verify_chimera_home(self.home)
        self.assertFalse(ver["ok"])
        self.assertTrue(
            any("ghost-winner" in str(e.get("error", "")) for e in ver["errors"]),
            ver["errors"],
        )


if __name__ == "__main__":
    unittest.main()
