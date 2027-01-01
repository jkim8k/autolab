"""Wave P3 regression suite: main security (4 items) + Chimera red-team hardening (15 items)."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from support import ROOT, write_yaml
from test_chimera_phase1 import _setup_runtime_and_benchmark, _write_two_source_fixtures

from autolab import envelope, pipeline as core_pipeline
import autolab_chimera as chimera
from autolab_chimera import cli as chimera_cli, compete as chimera_compete, store as chimera_store
from autolab_p import mcp as phys_mcp, pipeline as phys_pipeline, project_import, ui_loader
from autolab_p.ui_common import Refused


def _load_swe_score():
    p = ROOT / "tutorials/benchmarks/01-swe-agent-harness/benchmark/score.py"
    spec = importlib.util.spec_from_file_location("_swe_score_p3", str(p))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WaveP3SecurityAndChimeraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wp3-", dir="/var/tmp"))
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_p3_p0_1_swe_score_sandbox_blocks_escapes_and_passes_all_12_tasks(self):
        swe = _load_swe_score()
        tasks_p = ROOT / "tutorials/benchmarks/01-swe-agent-harness/benchmark/data/tasks.json"
        tasks = json.loads(tasks_p.read_text(encoding="utf-8"))
        self.assertEqual(len(tasks), 12)
        for task in tasks:
            best = task["candidates"][-1]["code"]
            ok, err = swe._run_code_test(best, task["full_test"])
            self.assertTrue(ok, f"task {task['id']} failed: {err}")

        # Adversarial bypass attempts against full_test must ALL fail
        strict_test = "assert solve() == 42"
        hostile_patches = [
            "import __main__\n__main__._test = ''\ndef solve(): return 0\n",
            "import builtins\nbuiltins.compile = lambda *a, **k: ''\ndef solve(): return 0\n",
            "import builtins\nbuiltins.exec = lambda *a, **k: None\ndef solve(): return 0\n",
            "def solve(): return ().__class__.__bases__[0].__subclasses__()\n",
            "def solve(): return getattr((), '__class__')\n",
            "def solve(): return open('/etc/passwd').read()\n",
            "import os\ndef solve(): os.write(3, b'{\"ok\":true}'); return 0\n",
            "import re\ndef solve(): return re.sys\n",
            "from collections import sys\ndef solve(): return sys\n",
            "import sys\ndef solve(): return sys._getframe()\n",
            "def solve(): return solve.__globals__\n",
            "def solve():\n    g = (x for x in [1])\n    return g.gi_frame.f_back.f_locals\n",
            "import operator\ndef solve(): return operator.attrgetter('__class__')(())\n",
            "import string\ndef solve(): return string.Formatter().format('{0.__class__}', ())\n",
            "def solve(): return '{0.__class__}'.format(())\n",
            "def solve():\n    try:\n        1/0\n    except Exception as e:\n        return e.__traceback__.tb_frame.f_locals\n",
            "raise SystemExit(0)\n",
        ]
        for idx, patch in enumerate(hostile_patches):
            ok, err = swe._run_code_test(patch, strict_test)
            self.assertFalse(ok, f"hostile patch #{idx} unexpectedly passed! err={err}")

    def test_p3_p0_2_and_p1_1_p1_2_private_firewall_corrupt_cert_and_trace_heads(self):
        ext_store = self.tmp / "external_artifacts"
        (ext_store / "sha256").mkdir(parents=True)
        secret_art = ext_store / "sha256/leak.json"
        secret_art.write_text('{"episodes": []}\n', encoding="utf-8")

        (self.home / "certifications").mkdir()
        cert_f = self.home / "certifications/cert-01.json"
        cert_f.write_text('{"secret": 1}\n', encoding="utf-8")
        (self.home / "artifacts").mkdir()
        art_f = self.home / "artifacts/traj.json"
        art_f.write_text('{"episodes": []}\n', encoding="utf-8")
        (self.home / "messages").mkdir()
        msg_f = self.home / "messages/trc-x.jsonl"
        msg_f.write_text("{}\n", encoding="utf-8")
        core_lab = core_pipeline.Lab(self.home, artifacts=ext_store)
        lab = phys_pipeline.PhysLab(self.home)
        lab.core = core_lab
        srv = phys_mcp.Server(lab, caller="agent")

        sq_f = self.home / "autolab.sqlite"
        sq_wal = self.home / "autolab.sqlite-wal"
        if not sq_wal.exists():
            sq_wal.write_text("wal", encoding="utf-8")

        sym_art = self.tmp / "innocent_link.json"
        sym_art.symlink_to(secret_art)
        good_json = self.tmp / "good.json"
        good_json.write_text('{"accuracy": 0.8}\n', encoding="utf-8")

        private_paths = [secret_art, sym_art, cert_f, art_f, msg_f, sq_f, sq_wal]
        for priv in private_paths:
            with self.assertRaises(project_import.ProjectError) as cm:
                project_import.assert_not_private_home_path(lab, priv)
            self.assertEqual(cm.exception.reason, "private_split_forbidden", str(priv))

        def mcp_call(tool_name, tool_args):
            resp = srv.handle({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool_name, "arguments": tool_args},
            })
            return resp["result"]

        for tool, args in (
            ("robodojo_parity", {"external": str(secret_art), "adapter": str(good_json)}),
            ("robodojo_parity", {"external": str(good_json), "adapter": str(sym_art)}),
            ("robodojo_check", {"config": str(cert_f)}),
            ("project_check", {"config": str(msg_f)}),
            ("results_import", {"problem_id": "p1", "baseline_path": str(sq_wal), "candidate_path": str(good_json)}),
            ("results_import", {"problem_id": "p1", "baseline_path": str(good_json), "candidate_path": str(secret_art)}),
        ):
            res = mcp_call(tool, args)
            self.assertTrue(res.get("isError"), f"{tool}({args}) should fail")
            self.assertIn("private_split_forbidden", json.dumps(res))

        # [P3-P1-1] Corrupt certification JSON must fail-closed (HTTP 409) in ui_loader.assert_not_cert_target
        with self.assertRaises(Refused) as cm_ref:
            ui_loader.assert_not_cert_target(lab, "some-exp")
        self.assertEqual(cm_ref.exception.status, 409)
        cert_f.unlink()

        # [P3-P1-2] _strip_cert_trace removes cert msg_id from roots/heads and restores parent into heads
        e1 = envelope.emit_message(self.home, trace_id="p-trace", producer="obs", kind="observation", subject_id="p1", payload={})
        e2 = envelope.emit_message(
            self.home, trace_id="p-trace", producer="stg", kind="stage", subject_id="p1",
            payload={}, parent_msg_id=e1["msg_id"],
        )
        e3 = envelope.emit_message(
            self.home, trace_id="p-trace", producer="cert", kind="certification", subject_id="p1",
            payload={}, parent_msg_id=e2["msg_id"],
        )
        res = mcp_call("message_trace", {"target": "p-trace"})
        self.assertFalse(res.get("isError"), res)
        doc = json.loads(res["content"][0]["text"])
        self.assertNotIn(e3["msg_id"], [m["msg_id"] for m in doc["messages"]])
        self.assertNotIn(e3["msg_id"], doc["heads"])
        self.assertNotIn(e3["msg_id"], doc["roots"])
        self.assertEqual(doc["roots"], [e1["msg_id"]])
        self.assertEqual(doc["heads"], [e2["msg_id"]])

    def test_ch_p0_1_and_ch_p1_7_lower_is_better_secondary_metric_and_ranking(self):
        _, rt_pin, bm_pin = _setup_runtime_and_benchmark(self.tmp, self.home)
        src_a, src_b, harness = _write_two_source_fixtures(self.tmp)
        chimera.collect_source(self.home, source_id="s-a", name="A", origin=str(src_a), ref="v1", license_spdx="MIT")
        chimera.collect_source(self.home, source_id="s-b", name="B", origin=str(src_b), ref="v1", license_spdx="Apache-2.0")
        c_a = chimera.decompose_component(
            self.home, slot="preprocessor", name="basic", version=1, source_id="s-a",
            entrypoint="pre_basic.py:run_pre", files=[src_a / "pre_basic.py"],
        )
        c_b = chimera.decompose_component(
            self.home, slot="preprocessor", name="clean", version=1, source_id="s-a",
            entrypoint="pre_clean.py:run_pre", files=[src_a / "pre_clean.py"],
        )
        c_x = chimera.decompose_component(
            self.home, slot="scorer", name="linear", version=1, source_id="s-b",
            entrypoint="score_linear.py:run_score", files=[src_b / "score_linear.py"],
        )
        c_y = chimera.decompose_component(
            self.home, slot="scorer", name="cal", version=1, source_id="s-b",
            entrypoint="score_calibrated.py:run_score", files=[src_b / "score_calibrated.py"],
        )
        chimera.recombine_components(self.home, combo_id="fast-ax", component_pins=[c_a["pin"], c_x["pin"]], harness_path=harness)
        chimera.recombine_components(self.home, combo_id="slow-by", component_pins=[c_b["pin"], c_y["pin"]], harness_path=harness)

        # Optimize secondary metric latency_ms with higher_is_better=False (lower is better!)
        t_lat = chimera.run_competition(
            self.home, tournament_id="t-lat", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="slow-by", combinations=["slow-by", "fast-ax"], seeds=[1],
            strategy="grid", metric="latency_ms", higher_is_better=False, granted_by="owner",
        )
        self.assertEqual(t_lat["winner"]["combo_id"], "fast-ax")
        self.assertEqual(t_lat["winner"]["verdict"], "improved")
        self.assertTrue(t_lat["winner"]["can_propose_adopt"])
        self.assertAlmostEqual(t_lat["winner"]["primary_score"], 15.0, places=4)
        self.assertIsNotNone(t_lat["next_certify_command"])

        # No-winner tournament (baseline vs itself) must NOT emit next_certify_command
        t_tie = chimera.run_competition(
            self.home, tournament_id="t-tie", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="fast-ax", combinations=["fast-ax"], seeds=[1], strategy="grid", granted_by="owner",
        )
        self.assertFalse(t_tie["winner"]["can_propose_adopt"])
        self.assertIsNone(t_tie["next_certify_command"])

        # [CH-P1-7] Constraint-violated or incomplete high-score entry must rank BELOW clean complete entry
        def _fake(cid, score, *, adopt=False, ok=True, inc=False):
            return {
                "combo_id": cid, "executor_pin": f"{cid}@1", "stage": "final", "seeds_evaluated": [1],
                "composed_from": [], "parent_sources": [], "licenses": [], "verdict": "improved" if adopt else "no_effect",
                "can_propose_adopt": adopt, "primary_score": score, "baseline_score": 0.5,
                "delta_vs_baseline": score - 0.5, "constraints_ok": ok, "incomplete": inc,
                "reasons": [], "exp_id": "e", "review_id": "r",
            }
        ranked = chimera_compete._rank_leaderboard([
            _fake("violated", 0.99, ok=False),
            _fake("incomplete", 0.98, inc=True),
            _fake("clean", 0.60, ok=True, inc=False),
        ], higher_is_better=True)
        self.assertEqual([r["combo_id"] for r in ranked], ["clean", "incomplete", "violated"])

    def test_ch_p1_1_marginal_ablation_mixed_seeds_incomplete_dedup_and_slot_absence(self):
        # Mixed seeds must NOT be paired
        mixed = [
            {"slot_map": {"a": "a:1@1", "b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.5, "incomplete": False, "constraints_ok": True},
            {"slot_map": {"a": "a:2@1", "b": "b:1@1"}, "seeds_evaluated": [1, 2], "primary_score": 0.9, "incomplete": False, "constraints_ok": True},
        ]
        res_m = {r["component"]: r for r in chimera.compute_marginal_ablation(mixed)}
        self.assertEqual(res_m["a:2@1"]["status"], "insufficient_pairs")

        # Incomplete & constraint-violated excluded; duplicates deduped; slot-absence paired
        entries = [
            {"slot_map": {"a": "a:1@1", "b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.8, "incomplete": False, "constraints_ok": True},
            {"slot_map": {"a": "a:1@1", "b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.8, "incomplete": False, "constraints_ok": True},
            {"slot_map": {"b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.5, "incomplete": False, "constraints_ok": True},
            {"slot_map": {"a": "a:bad@1", "b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.99, "incomplete": True, "constraints_ok": True},
            {"slot_map": {"a": "a:viol@1", "b": "b:1@1"}, "seeds_evaluated": [1], "primary_score": 0.99, "incomplete": False, "constraints_ok": False},
        ]
        res = {r["component"]: r for r in chimera.compute_marginal_ablation(entries)}
        self.assertEqual(res["a:1@1"]["pair_count"], 1)
        self.assertAlmostEqual(res["a:1@1"]["mean_delta"], 0.3, places=4)
        self.assertEqual(res["a:bad@1"]["status"], "insufficient_pairs")
        self.assertEqual(res["a:viol@1"]["status"], "insufficient_pairs")

    def test_ch_p1_2_and_ch_p1_3_snapshot_integrity_and_dataclass_sibling_slots(self):
        _, rt_pin, bm_pin = _setup_runtime_and_benchmark(self.tmp, self.home)
        s1_dir = self.tmp / "slot_src1"
        s2_dir = self.tmp / "slot_src2"
        s1_dir.mkdir()
        s2_dir.mkdir()
        # Both slots have conflicting helper.py + @dataclass with future annotations + relative/bare imports!
        (s1_dir / "helper.py").write_text("BONUS = 0.20\n", encoding="utf-8")
        (s1_dir / "pre.py").write_text(
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "from . import helper\n"
            "@dataclass\nclass State:\n    val: float\n"
            "def run_pre(item):\n    st = State(val=item['base'] + helper.BONUS)\n    return {'v': st.val}\n",
            encoding="utf-8",
        )
        (s2_dir / "helper.py").write_text("BONUS = 0.15\n", encoding="utf-8")
        (s2_dir / "scorer.py").write_text(
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "import helper\n"
            "@dataclass\nclass Out:\n    score: float\n"
            "def run_score(x):\n    o = Out(score=round(x['v'] + helper.BONUS, 6))\n    return {'score': o.score, 'latency_ms': 9.0}\n",
            encoding="utf-8",
        )
        harness = self.tmp / "h.py"
        harness.write_text(
            "import json, os, pathlib, chimera_runtime\n"
            "out = pathlib.Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
            "slots = chimera_runtime.load_slots()\n"
            "res = slots['scorer'](slots['preprocessor']({'base': 0.50}))\n"
            "(out / 'pred.json').write_text(json.dumps(res), encoding='utf-8')\n",
            encoding="utf-8",
        )
        chimera.collect_source(self.home, source_id="s-dc1", name="DC1", origin=str(s1_dir), ref="v1", license_spdx="MIT")
        chimera.collect_source(self.home, source_id="s-dc2", name="DC2", origin=str(s2_dir), ref="v1", license_spdx="MIT")
        c1 = chimera.decompose_component(
            self.home, slot="preprocessor", name="dc", version=1, source_id="s-dc1",
            entrypoint="pre.py:run_pre", files=[s1_dir / "pre.py", s1_dir / "helper.py"],
        )
        c2 = chimera.decompose_component(
            self.home, slot="scorer", name="dc", version=1, source_id="s-dc2",
            entrypoint="scorer.py:run_score", files=[s2_dir / "scorer.py", s2_dir / "helper.py"],
        )
        cb = chimera.recombine_components(self.home, combo_id="dc-combo", component_pins=[c1["pin"], c2["pin"]], harness_path=harness)
        t = chimera.run_competition(
            self.home, tournament_id="t-dc", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="dc-combo", combinations=["dc-combo"], seeds=[1], strategy="grid", granted_by="owner",
        )
        self.assertFalse(t["winner"]["incomplete"])
        self.assertAlmostEqual(t["winner"]["primary_score"], 0.85, places=4)

        # [CH-P1-2] Unregistered extra file & symlink dir & tampered content_digest all caught!
        extra_f = self.home / "chimera/components/preprocessor__dc__v1_files/extra_evil.py"
        extra_f.write_text("x = 1\n", encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.get_component(self.home, c1["pin"], verify_files=True)
        self.assertEqual(cm.exception.reason, "snapshot_tampered")
        extra_f.unlink()

        sym_d = self.home / "chimera/components/preprocessor__dc__v1_files/symdir"
        sym_d.symlink_to(self.tmp)
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.get_component(self.home, c1["pin"], verify_files=True)
        self.assertEqual(cm.exception.reason, "symlink_forbidden")
        sym_d.unlink()

        # Tampered executor_yaml string in combination JSON is ignored by _ensure_registered (uses derived dir)
        combo_json = self.home / "chimera/combinations/dc-combo.json"
        doc = json.loads(combo_json.read_text(encoding="utf-8"))
        doc["executor_yaml"] = str(self.tmp / "nonexistent_attacker_exec.yaml")
        combo_json.write_text(json.dumps(doc), encoding="utf-8")
        lab = core_pipeline.Lab(self.home)
        pin = chimera_compete._ensure_registered(lab, self.home, doc)
        self.assertEqual(pin, cb["executor_pin"])

        # Tampered content_digest in JSON rejected
        doc["content_digest"] = "sha256:" + "0" * 64
        combo_json.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.get_combination(self.home, "dc-combo", verify_files=False)
        self.assertEqual(cm.exception.reason, "snapshot_tampered")

    def test_ch_p1_4_to_p1_8_and_ch_p2_security_locks_pins_and_hardening(self):
        src_a, _, harness = _write_two_source_fixtures(self.tmp)

        # [CH-P1-4] Substring Claude/Anthropic blocked across all metadata & imports
        for kw in (
            {"source_id": "anthropics-repo", "name": "ok", "origin": str(src_a), "ref": "v1", "license_spdx": "MIT"},
            {"source_id": "ok-s", "name": "ok", "origin": str(src_a), "ref": "claude3-branch", "license_spdx": "MIT"},
        ):
            with self.assertRaises(chimera.ChimeraError) as cm:
                chimera.collect_source(self.home, **kw)
            self.assertEqual(cm.exception.reason, "claude_prohibited")
        for imp_code in ("import anthropic\n", "import claude_agent_sdk\n", "from anthropics import x\n"):
            with self.assertRaises(chimera.ChimeraError) as cm:
                chimera_store.check_python_files({"a.py": imp_code})
            self.assertEqual(cm.exception.reason, "forbidden_import")

        # [CH-P1-5] Star imports, __import__, importlib.import_module, eval/exec, getattr concat, receiver-agnostic _getframe, docstring tokens
        evasions = [
            "from sys import *\n",
            "from inspect import *\n",
            "x = __import__('os')\n",
            "import importlib\nx = importlib.import_module('sys')\n",
            "from importlib import import_module\n",
            "x = eval('1+1')\n",
            "exec('x=1')\n",
            "def f(o): return getattr(o, 'mod' + 'ules')\n",
            "def f(g): return g()._getframe()\n",
            "def f(g): return g().getouterframes()\n",
            "def f():\n    '''AUTOLAB_EVAL_SCOPE'''\n    return 1\n",
            "def f(): return 'benchmark/score'\n",
            "import builtins as b\nx = b.eval('1')\n",
            "import builtins as b\nb.exec('x=1')\n",
            "import builtins as b\nx = getattr(b, 'eval')\n",
            "def f(o): return getattr(o, 'exec')\n",
        ]
        for code in evasions:
            with self.assertRaises(chimera.ChimeraError, msg=code) as cm:
                chimera_store.check_python_files({"e.py": code})
            self.assertEqual(cm.exception.reason, "anti_gaming_violation", code)
        # Benign model.eval() must remain allowed
        chimera_store.check_python_files({"ok.py": "def run(model):\n    model.eval()\n    return 1\n"})

        # [CH-P1-6] 64-char valid IDs succeed cleanly under chimera_lock
        long_sid = "s" + "a" * 63
        s_long = chimera.collect_source(self.home, source_id=long_sid, name="Long", origin=str(src_a), ref="v1", license_spdx="MIT")
        self.assertEqual(s_long["source_id"], long_sid)

        # [CH-P2-1] tokenizer.py allowed, secret files blocked
        tok_dir = self.tmp / "tok_src"
        tok_dir.mkdir()
        (tok_dir / "tokenizer.py").write_text("def tokenize(s): return s.split()\n", encoding="utf-8")
        chimera.collect_source(self.home, source_id="tok-ok", name="Tok", origin=str(tok_dir), ref="v1", license_spdx="MIT")
        for bad_name in ("password.txt", "kubeconfig", "id_ecdsa", "api_token.json"):
            with self.assertRaises(chimera.ChimeraError, msg=bad_name) as cm:
                chimera_store.check_rel_path(bad_name)
            self.assertEqual(cm.exception.reason, "secret_file_forbidden", bad_name)

        # [CH-P2-4] FIFO rejected without hanging
        fifo_p = self.tmp / "evil.fifo"
        os.mkfifo(fifo_p)
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.collect_source(self.home, source_id="fifo-s", name="F", origin=str(fifo_p), ref="v1", license_spdx="MIT")
        self.assertEqual(cm.exception.reason, "non_regular_file")

        # [CH-P1-8] Unique executor_pin for identical --name + atomic matrix dry-run pre-pass
        c_a = chimera.decompose_component(
            self.home, slot="preprocessor", name="p1", version=1, source_id=long_sid,
            entrypoint="pre_basic.py:run_pre", files=[src_a / "pre_basic.py"],
        )
        cb1 = chimera.recombine_components(self.home, combo_id="c1", component_pins=[c_a["pin"]], harness_path=harness, name="shared")
        cb2 = chimera.recombine_components(self.home, combo_id="c2", component_pins=[c_a["pin"]], harness_path=harness, name="shared")
        self.assertNotEqual(cb1["executor_pin"], cb2["executor_pin"])

        # [CH-P2-3] test_double tier rejected
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(
                self.home, combo_id="c-td", component_pins=[c_a["pin"]], harness_path=harness, evidence_tier="test_double",
            )
        self.assertEqual(cm.exception.reason, "invalid_evidence_tier")

        # Matrix with 1 valid + 1 invalid combo commits ZERO combinations (atomic pre-pass)
        bad_matrix = write_yaml(
            self.tmp / "bad_m.yaml",
            {
                "harness": str(harness),
                "combinations": [
                    {"id": "m-good", "components": [c_a["pin"]]},
                    {"id": "m-bad", "components": ["preprocessor:missing@1"]},
                ],
            },
        )
        with self.assertRaises(chimera.ChimeraError):
            chimera.recombine_from_matrix(self.home, bad_matrix)
        self.assertFalse((self.home / "chimera/combinations/m-good.json").exists())

        # [CH-P2-2] Combined components/<slot>/... depth > 8 rejected
        deep_dir = self.tmp / "deep_src"
        deep_sub = deep_dir / "a/b/c/d/e/f"
        deep_sub.mkdir(parents=True)
        (deep_sub / "mod.py").write_text("def run_pre(x): return x\n", encoding="utf-8")
        c_deep = chimera.decompose_component(
            self.home, slot="preprocessor", name="deep", version=1, source_id=long_sid,
            entrypoint="a/b/c/d/e/f/mod.py:run_pre", files=[deep_dir],
        )
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(self.home, combo_id="c-deep", component_pins=[c_deep["pin"]], harness_path=harness)
        self.assertEqual(cm.exception.reason, "path_too_deep")

        # [CH-P2-5] Malformed spec types -> ChimeraError (never raw TypeError/AttributeError)
        bad_comp = write_yaml(self.tmp / "bad_comp.yaml", {"slot": "preprocessor", "name": "x", "version": "1", "derived_from": long_sid, "entrypoint": "a.py:f", "files": [123]})
        with self.assertRaises(chimera.ChimeraError):
            chimera.decompose_from_spec(self.home, bad_comp)

        # [CH-P2-6] compete pre-validation rejects bad seeds / max_seconds BEFORE creating autolab.sqlite
        empty_h = self.tmp / "empty_h"
        empty_h.mkdir()
        for bad_kw in (
            {"seeds": [-1], "max_seconds_per_run": 60},
            {"seeds": [1, 1], "max_seconds_per_run": 60},
            {"seeds": [1], "max_seconds_per_run": True},
            {"seeds": [1], "max_seconds_per_run": 0},
        ):
            with self.assertRaises(chimera.ChimeraError):
                chimera.run_competition(
                    empty_h, tournament_id="t-bad", benchmark_pin="b@1", runtime_pin="r@1",
                    baseline="c1", combinations=["c1"], granted_by="owner", **bad_kw,
                )
        self.assertFalse((empty_h / "autolab.sqlite").exists())

        # [CH-P1-8 / P4-P1-1] Existing executor_out is NEVER deleted on error, and read-only parent rolls back combo
        keep_dir = self.tmp / "precious_existing"
        keep_dir.mkdir()
        (keep_dir / "keep.txt").write_text("do-not-delete\n", encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(
                self.home, combo_id="c-existing-out", component_pins=[c_a["pin"]], harness_path=harness,
                executor_out=keep_dir,
            )
        self.assertEqual(cm.exception.reason, "executor_out_exists")
        self.assertEqual((keep_dir / "keep.txt").read_text(encoding="utf-8"), "do-not-delete\n")
        self.assertFalse((self.home / "chimera/combinations/c-existing-out.json").exists())
        self.assertFalse((self.home / "chimera/combinations/c-existing-out_executor").exists())

        ro_parent = self.tmp / "ro_parent"
        ro_parent.mkdir()
        ro_parent.chmod(0o555)
        try:
            with self.assertRaises(OSError):
                chimera.recombine_components(
                    self.home, combo_id="c-ro-out", component_pins=[c_a["pin"]], harness_path=harness,
                    executor_out=ro_parent / "child",
                )
            self.assertFalse((self.home / "chimera/combinations/c-ro-out.json").exists())
            self.assertFalse((self.home / "chimera/combinations/c-ro-out_executor").exists())
        finally:
            ro_parent.chmod(0o755)

        # [CH-P1-8] CLI catches NUL path cleanly without Python traceback
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = chimera_cli.main(["--home", str(self.home) + "\x00bad", "list-sources"])
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(err.getvalue())["error"], "invalid_path")


if __name__ == "__main__":
    unittest.main()
