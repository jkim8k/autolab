"""End-to-end, CLI, ablation, lineage & fail-closed security tests for AutoLab Chimera Phase 1."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT, local_node, pool_doc, write_yaml

from autolab import envelope, pipeline as core_pipeline
from autolab.digest import digest_of
from autolab.store import file_sha256
import autolab_chimera as chimera
from autolab_chimera import cli as chimera_cli, store as chimera_store


_HARNESS_PY = """import json, os, pathlib
import chimera_runtime

cfg = json.loads(pathlib.Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
out = pathlib.Path(os.environ["AUTOLAB_OUTPUT"])
out.mkdir(parents=True, exist_ok=True)
slots = chimera_runtime.load_slots()
seed = int(cfg.get("seed", 1))
x = slots["preprocessor"]({"seed": seed, "base": 0.50})
res = slots["scorer"](x)
(out / "pred.json").write_text(json.dumps(res), encoding="utf-8")
"""


def _setup_runtime_and_benchmark(tmp: Path, home: Path):
    node_dir = tmp / "node"
    write_yaml(home / "pool.yaml", pool_doc("chimera-pool", [local_node(node_dir, python=sys.executable)]))
    spec_root = tmp / "specs"
    (spec_root / "rt").mkdir(parents=True)
    (spec_root / "bm/data").mkdir(parents=True)
    (spec_root / "rt/requirements.lock").write_text("", encoding="utf-8")
    rt_yaml = write_yaml(
        spec_root / "rt/runtime.yaml",
        {
            "schema": "autolab.runtime.v1", "name": "ch-rt", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": "3.10"}],
            "provides": ["python3"],
        },
    )
    data_f = spec_root / "bm/data/items.json"
    data_f.write_text(json.dumps([{"id": "d1", "split": "dev"}]), encoding="utf-8")
    data_dg = "sha256:" + digest_of({"data/items.json": file_sha256(data_f)})
    (spec_root / "bm/score.py").write_text(
        "import json, os, pathlib\n"
        "cfg = json.loads(pathlib.Path(os.environ['AUTOLAB_CONFIG']).read_text(encoding='utf-8'))\n"
        "out = pathlib.Path(os.environ['AUTOLAB_OUTPUT']); out.mkdir(parents=True, exist_ok=True)\n"
        "pred = json.loads((pathlib.Path(os.environ['AUTOLAB_CONFIG']).parent / 'inputs/pred.json').read_text(encoding='utf-8'))\n"
        "scope = os.environ.get('AUTOLAB_EVAL_SCOPE', 'unset')\n"
        "seed = int(cfg.get('seed', 1))\n"
        "poison = 0.99 if scope == 'final_certification' else 0.0\n"
        "score = round(float(pred['score']) + 0.001 * (seed - 1) + poison, 6)\n"
        "lat = round(float(pred.get('latency_ms', 10.0)), 4)\n"
        "m = {'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': score},\n"
        "     'secondary': {'latency_ms': lat}, 'n': 2, 'not_judged': 0, 'official': 'success', 'task': 'success'}\n"
        "(out / 'metrics.json').write_text(json.dumps(m), encoding='utf-8')\n"
        "(out / 'scope.txt').write_text(scope, encoding='utf-8')\n",
        encoding="utf-8",
    )
    bm_yaml = write_yaml(
        spec_root / "bm/benchmark.yaml",
        {
            "schema": "autolab.benchmark.v1", "name": "ch-bm", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/items.json"], "digest": data_dg},
            "evaluators": [{"name": "ev", "entry": "score.py", "version": "1"}],
            "pass_env": ["AUTOLAB_EVAL_SCOPE"],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "metrics": {"primary": {"name": "score", "higher_is_better": True}, "secondary": ["latency_ms"]},
        },
    )
    lab = core_pipeline.Lab(home)
    core_pipeline.register(lab, [rt_yaml, bm_yaml])
    return lab, "ch-rt@1", "ch-bm@1"


def _write_two_source_fixtures(tmp: Path):
    src_a = tmp / "src_alpha"
    src_b = tmp / "src_beta"
    src_a.mkdir()
    src_b.mkdir()
    (src_a / "pre_basic.py").write_text(
        "def run_pre(item):\n    return {**item, 'pre_bonus': 0.0, 'lat': 10.0}\n", encoding="utf-8",
    )
    (src_a / "pre_clean.py").write_text(
        "def run_pre(item):\n    return {**item, 'pre_bonus': 0.15, 'lat': 12.0}\n", encoding="utf-8",
    )
    (src_b / "score_linear.py").write_text(
        "def run_score(x):\n    return {'score': round(x['base'] + x['pre_bonus'] + 0.0, 6), 'latency_ms': x['lat'] + 5.0}\n",
        encoding="utf-8",
    )
    (src_b / "score_calibrated.py").write_text(
        "def run_score(x):\n    return {'score': round(x['base'] + x['pre_bonus'] + 0.25, 6), 'latency_ms': x['lat'] + 8.0}\n",
        encoding="utf-8",
    )
    harness = tmp / "harness_run.py"
    harness.write_text(_HARNESS_PY, encoding="utf-8")
    return src_a, src_b, harness


class ChimeraPhase1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ch-p1-", dir="/var/tmp"))
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_e2e_collect_decompose_recombine_compete_and_envelope_chain(self):
        lab, rt_pin, bm_pin = _setup_runtime_and_benchmark(self.tmp, self.home)
        src_a, src_b, harness = _write_two_source_fixtures(self.tmp)

        # 1) Collect 2 distinct licensed sources (MIT + Apache-2.0)
        s_alpha = chimera.collect_source(
            self.home, source_id="src-alpha", name="Alpha Preprocessors",
            origin=str(src_a), ref="v1.0.0", license_spdx="MIT",
        )
        s_beta = chimera.collect_source(
            self.home, source_id="src-beta", name="Beta Scorers",
            origin=str(src_b), ref="v2.1.0", license_spdx="Apache-2.0",
        )
        self.assertEqual(s_alpha["schema"], chimera.SOURCE_SCHEMA)
        self.assertEqual(s_beta["license"], "Apache-2.0")
        self.assertEqual(len(chimera.list_sources(self.home)), 2)

        # 2) Decompose 2 slots x 2 components = 4 verified immutable components
        c_a = chimera.decompose_component(
            self.home, slot="preprocessor", name="basic", version=1, source_id="src-alpha",
            entrypoint="pre_basic.py:run_pre", files=[src_a / "pre_basic.py"],
            contract={"inputs": ["item"], "outputs": ["dict"], "required_params": ["item"], "forbidden_imports": ["subprocess"]},
        )
        c_b = chimera.decompose_component(
            self.home, slot="preprocessor", name="clean", version=1, source_id="src-alpha",
            entrypoint="pre_clean.py:run_pre", files=[src_a / "pre_clean.py"],
            contract={"inputs": ["item"], "outputs": ["dict"], "required_params": ["item"], "forbidden_imports": ["subprocess"]},
        )
        c_x = chimera.decompose_component(
            self.home, slot="scorer", name="linear", version=1, source_id="src-beta",
            entrypoint="score_linear.py:run_score", files=[src_b / "score_linear.py"],
        )
        c_y = chimera.decompose_component(
            self.home, slot="scorer", name="calibrated", version=1, source_id="src-beta",
            entrypoint="score_calibrated.py:run_score", files=[src_b / "score_calibrated.py"],
        )
        self.assertEqual(len(chimera.list_components(self.home)), 4)
        self.assertEqual(len(chimera.list_components(self.home, slot="scorer")), 2)

        # 3) Recombine 4 combinations (dry-run + declarative matrix YAML!)
        dry = chimera.recombine_components(
            self.home, combo_id="dry-check", component_pins=[c_b["pin"], c_y["pin"]],
            harness_path=harness, dry_run=True,
        )
        self.assertTrue(dry["dry_run"] and dry["gate_ok"])
        self.assertFalse((self.home / "chimera/combinations/dry-check.json").exists())

        matrix_yaml = write_yaml(
            self.tmp / "matrix.yaml",
            {
                "harness": str(harness),
                "combinations": [
                    {"id": "combo-ax", "components": [c_a["pin"], c_x["pin"]]},
                    {"id": "combo-ay", "components": [c_a["pin"], c_y["pin"]]},
                    {"id": "combo-bx", "components": [c_b["pin"], c_x["pin"]]},
                    {"id": "combo-by", "components": [c_b["pin"], c_y["pin"]]},
                ],
            },
        )
        combos = chimera.recombine_from_matrix(self.home, matrix_yaml)
        self.assertEqual(len(combos), 4)
        for cb in combos:
            self.assertEqual(cb["parent_sources"], ["src-alpha", "src-beta"])
            self.assertEqual(cb["licenses"], ["Apache-2.0", "MIT"])
            self.assertTrue(Path(cb["executor_yaml"]).is_file())
            self.assertIn("components/preprocessor", " ".join(cb["files"]))
            self.assertIn("components/scorer", " ".join(cb["files"]))

        # 4) Compete (grid) even under hostile host AUTOLAB_EVAL_SCOPE=final_certification -> hard-pinned dev!
        prev_scope = os.environ.get("AUTOLAB_EVAL_SCOPE")
        os.environ["AUTOLAB_EVAL_SCOPE"] = "final_certification"
        try:
            t_grid = chimera.run_competition(
                self.home, tournament_id="t-grid", benchmark_pin=bm_pin, runtime_pin=rt_pin,
                baseline="combo-ax", combinations=["combo-ax", "combo-ay", "combo-bx", "combo-by"],
                seeds=[1, 2], strategy="grid", granted_by="owner",
            )
            self.assertEqual(os.environ.get("AUTOLAB_EVAL_SCOPE"), "final_certification")
        finally:
            if prev_scope is None:
                os.environ.pop("AUTOLAB_EVAL_SCOPE", None)
            else:
                os.environ["AUTOLAB_EVAL_SCOPE"] = prev_scope

        lb = chimera.get_leaderboard(self.home, "t-grid")
        self.assertEqual(lb["winner"]["combo_id"], "combo-by")
        self.assertTrue(lb["winner"]["can_propose_adopt"])
        self.assertEqual(lb["winner"]["verdict"], "improved")
        self.assertAlmostEqual(lb["winner"]["primary_score"], 0.9005, places=4)
        self.assertAlmostEqual(lb["winner"]["delta_vs_baseline"], 0.4, places=4)
        self.assertEqual(lb["winner"]["licenses"], ["Apache-2.0", "MIT"])
        self.assertIn("autolab-p certify", lb["next_certify_command"])
        self.assertIn(lb["winner"]["executor_pin"], lb["next_certify_command"])

        # Confirm every eval run actually saw AUTOLAB_EVAL_SCOPE == "dev"
        for ent in t_grid["entries"]:
            runs = core_pipeline.trace(lab, ent["exp_id"])["runs"]
            eval_runs = [r for r in runs if r["stage"] == "eval"]
            self.assertTrue(eval_runs)
            for er in eval_runs:
                self.assertEqual(core_pipeline.artifact_read(lab, er["run_id"], path="scope.txt")["text"], "dev")

        # Confirm exact ceteris-paribus marginal_ablation_delta across all 4 components!
        abl = {r["component"]: r for r in chimera.get_ablation(self.home, "t-grid")["marginal_ablation_delta"]}
        self.assertEqual((abl["scorer:calibrated@1"]["pair_count"], abl["scorer:calibrated@1"]["win_rate"]), (2, 1.0))
        self.assertAlmostEqual(abl["scorer:calibrated@1"]["mean_delta"], 0.25, places=4)
        self.assertAlmostEqual(abl["scorer:calibrated@1"]["secondary_deltas"]["latency_ms"], 3.0, places=4)
        self.assertEqual((abl["preprocessor:clean@1"]["pair_count"], abl["preprocessor:clean@1"]["win_rate"]), (2, 1.0))
        self.assertAlmostEqual(abl["preprocessor:clean@1"]["mean_delta"], 0.15, places=4)
        self.assertAlmostEqual(abl["preprocessor:clean@1"]["secondary_deltas"]["latency_ms"], 2.0, places=4)
        self.assertAlmostEqual(abl["preprocessor:basic@1"]["mean_delta"], -0.15, places=4)
        self.assertAlmostEqual(abl["scorer:linear@1"]["mean_delta"], -0.25, places=4)

        # 5) Compete (tournament strategy: Round 1 screening [1], Round 2 top_k=2 on [1, 2])
        t_tour = chimera.run_competition(
            self.home, tournament_id="t-tour", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="combo-ax", combinations=["combo-ax", "combo-ay", "combo-bx", "combo-by"],
            seeds=[1, 2], strategy="tournament", top_k=2, granted_by="owner",
        )
        self.assertEqual(len(t_tour["rounds"]), 2)
        self.assertEqual(t_tour["rounds"][0]["seeds"], [1])
        self.assertEqual(len(t_tour["rounds"][0]["promoted"]), 2)
        self.assertEqual(t_tour["winner"]["combo_id"], "combo-by")
        self.assertEqual(t_tour["winner"]["stage"], "final")
        self.assertTrue(t_tour["winner"]["can_propose_adopt"])
        stages = {r["combo_id"]: r["stage"] for r in t_tour["leaderboard"]}
        self.assertEqual(list(stages.values()).count("final"), 2)
        self.assertEqual(list(stages.values()).count("eliminated"), 2)

        # 6) Compete (ablation strategy: anchor combo-ax + 1-slot neighbors combo-ay & combo-bx)
        t_abl = chimera.run_competition(
            self.home, tournament_id="t-abl", benchmark_pin=bm_pin, runtime_pin=rt_pin,
            baseline="combo-ax", combinations=["combo-ax", "combo-ay", "combo-bx", "combo-by"],
            seeds=[1], strategy="ablation", granted_by="owner",
        )
        eval_set = {r["combo_id"] for r in t_abl["leaderboard"]}
        self.assertEqual(eval_set, {"combo-ax", "combo-ay", "combo-bx"})
        abl_one = {r["component"]: r for r in t_abl["marginal_ablation_delta"]}
        self.assertEqual(abl_one["scorer:calibrated@1"]["pair_count"], 1)
        self.assertAlmostEqual(abl_one["scorer:calibrated@1"]["mean_delta"], 0.25, places=4)
        self.assertEqual(abl_one["preprocessor:clean@1"]["pair_count"], 1)
        self.assertAlmostEqual(abl_one["preprocessor:clean@1"]["mean_delta"], 0.15, places=4)

        # 7) Insufficient pairs honesty check
        solo_abl = chimera.compute_marginal_ablation([t_grid["entries"][0]], higher_is_better=True)
        for row in solo_abl:
            self.assertEqual((row["pair_count"], row["mean_delta"], row["status"]), (0, None, "insufficient_pairs"))

        # 8) Causal envelope chain integrity across all 4 lifecycle stages!
        chain = envelope.verify_chain(self.home, "chimera")
        self.assertTrue(chain["ok"], chain["problems"])
        kinds = {m["kind"] for m in chain["messages"]}
        self.assertEqual(
            kinds,
            {"source_collected", "component_decomposed", "combination_recombined", "tournament_completed"},
        )

    def test_cli_all_subcommands_end_to_end(self):
        _, rt_pin, bm_pin = _setup_runtime_and_benchmark(self.tmp, self.home)
        src_a, src_b, harness = _write_two_source_fixtures(self.tmp)

        def run_cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = chimera_cli.main(["--home", str(self.home), *argv])
            self.assertEqual(rc, 0, f"argv={argv}\nstdout={out.getvalue()}\nstderr={err.getvalue()}")
            return json.loads(out.getvalue())

        run_cli("collect", "--id", "s1", "--name", "Src 1", "--origin", str(src_a), "--ref", "v1", "--license", "MIT")
        run_cli("collect", "--id", "s2", "--name", "Src 2", "--origin", "https://example.invalid/s2.git", "--ref", "main", "--license", "Apache-2.0")
        self.assertEqual(len(run_cli("list-sources")["sources"]), 2)

        run_cli(
            "decompose", "--slot", "preprocessor", "--name", "basic", "--version", "1",
            "--source", "s1", "--entrypoint", "pre_basic.py:run_pre", "--file", str(src_a / "pre_basic.py"),
        )
        comp_spec = write_yaml(
            self.tmp / "comp.yaml",
            {
                "slot": "scorer", "name": "cal", "version": 1, "derived_from": "s2",
                "entrypoint": "score_calibrated.py:run_score", "files": [str(src_b / "score_calibrated.py")],
            },
        )
        run_cli("decompose", "--spec", str(comp_spec))
        self.assertEqual(len(run_cli("list-components")["components"]), 2)

        exp_out = self.tmp / "exported-exec"
        cb = run_cli(
            "recombine", "--id", "cli-combo", "--components", "preprocessor:basic@1", "scorer:cal@1",
            "--harness", str(harness), "--executor-out", str(exp_out),
        )
        self.assertTrue((exp_out / "executor.yaml").is_file())
        self.assertEqual(len(run_cli("list-combinations")["combinations"]), 1)

        run_cli(
            "compete", "--id", "cli-t1", "--benchmark", bm_pin, "--runtime", rt_pin,
            "--baseline", "cli-combo", "--combinations", "cli-combo", "--seeds", "1", "--granted-by", "owner",
        )
        lb = run_cli("leaderboard", "cli-t1")
        self.assertEqual(lb["winner"]["combo_id"], cb["combo_id"])
        self.assertFalse(lb["winner"]["incomplete"])
        self.assertAlmostEqual(lb["winner"]["primary_score"], 0.75, places=4)
        ab = run_cli("ablation", "cli-t1")
        self.assertTrue(all(r["status"] == "insufficient_pairs" for r in ab["marginal_ablation_delta"]))

    def test_fail_closed_security_and_integrity_gates(self):
        _, rt_pin, bm_pin = _setup_runtime_and_benchmark(self.tmp, self.home)
        src_a, src_b, harness = _write_two_source_fixtures(self.tmp)

        # 1) Claude/Anthropic prohibited in collect (origin, license, name)
        for kw in (
            {"origin": "https://github.com/anthropic/repo", "license_spdx": "MIT", "name": "ok"},
            {"origin": "https://example.invalid/r", "license_spdx": "Claude-Custom", "name": "ok"},
            {"origin": "https://example.invalid/r", "license_spdx": "MIT", "name": "Claude Helper"},
        ):
            with self.assertRaises(chimera.ChimeraError) as cm:
                chimera.collect_source(self.home, source_id="bad-cl", ref="v1", **kw)
            self.assertEqual(cm.exception.reason, "claude_prohibited")
        self.assertFalse((self.home / "chimera/sources/bad-cl.json").exists())

        # 2) Secret files (.env / *.key) rejected on collect (0-write)
        sec_dir = self.tmp / "sec-src"
        sec_dir.mkdir()
        (sec_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.collect_source(self.home, source_id="sec-s", name="Sec", origin=str(sec_dir), ref="v1", license_spdx="MIT")
        self.assertEqual(cm.exception.reason, "secret_file_forbidden")
        self.assertFalse((self.home / "chimera/sources/sec-s_files").exists())

        # 3) Symlinks rejected on collect & decompose (0-write)
        sym_dir = self.tmp / "sym-src"
        sym_dir.mkdir()
        (sym_dir / "link.py").symlink_to(src_a / "pre_basic.py")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.collect_source(self.home, source_id="sym-s", name="Sym", origin=str(sym_dir), ref="v1", license_spdx="MIT")
        self.assertEqual(cm.exception.reason, "symlink_forbidden")

        # 4) Unregistered source rejected on decompose
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.decompose_component(
                self.home, slot="preprocessor", name="x", version=1, source_id="no-such-src",
                entrypoint="pre_basic.py:run_pre", files=[src_a / "pre_basic.py"],
            )
        self.assertEqual(cm.exception.reason, "unknown_source")

        # Register clean source for component gate tests
        chimera.collect_source(self.home, source_id="clean-src", name="Clean", origin=str(src_a), ref="v1", license_spdx="MIT")

        # 5) Anti-gaming tokens, sys.modules, inspect.stack alias, syntax error, missing entrypoint, forbidden import
        bad_cases = [
            ("cheat_lit.py", "def run_pre(x):\n    p = '../data/items.json'\n    return p\n", "anti_gaming_violation"),
            ("cheat_job.py", "def run_pre(x):\n    return b'autolab-job.json'\n", "anti_gaming_violation"),
            ("cheat_sys.py", "import sys as s\ndef run_pre(x):\n    return list(s.modules)\n", "anti_gaming_violation"),
            ("cheat_ins.py", "import inspect as i\ndef run_pre(x):\n    return i.stack()\n", "anti_gaming_violation"),
            ("bad_syn.py", "def run_pre(x:\n    return x\n", "syntax_error"),
            ("no_sym.py", "def other_fn(x):\n    return x\n", "missing_entrypoint"),
            ("forb_imp.py", "import subprocess\ndef run_pre(x):\n    return x\n", "forbidden_import"),
        ]
        for idx, (fname, code, want_reason) in enumerate(bad_cases, 1):
            fp = self.tmp / fname
            fp.write_text(code, encoding="utf-8")
            with self.assertRaises(chimera.ChimeraError, msg=fname) as cm:
                chimera.decompose_component(
                    self.home, slot="preprocessor", name=f"bad{idx}", version=1, source_id="clean-src",
                    entrypoint=f"{fname}:run_pre", files=[fp],
                    contract={"inputs": [], "outputs": [], "required_params": [], "forbidden_imports": ["subprocess"]},
                )
            self.assertEqual(cm.exception.reason, want_reason, fname)
            self.assertFalse((self.home / f"chimera/components/preprocessor__bad{idx}__v1.json").exists())

        # 6) Duplicate slot & harness anti-gaming rollback on recombine
        c1 = chimera.decompose_component(
            self.home, slot="preprocessor", name="p1", version=1, source_id="clean-src",
            entrypoint="pre_basic.py:run_pre", files=[src_a / "pre_basic.py"],
        )
        c2 = chimera.decompose_component(
            self.home, slot="preprocessor", name="p2", version=1, source_id="clean-src",
            entrypoint="pre_clean.py:run_pre", files=[src_a / "pre_clean.py"],
        )
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(self.home, combo_id="dup", component_pins=[c1["pin"], c2["pin"]], harness_path=harness)
        self.assertEqual(cm.exception.reason, "duplicate_slot")

        bad_harness = self.tmp / "bad_harness.py"
        bad_harness.write_text("import sys\nx = sys.modules\n", encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(self.home, combo_id="bad-h", component_pins=[c1["pin"]], harness_path=bad_harness)
        self.assertEqual(cm.exception.reason, "anti_gaming_violation")
        self.assertFalse((self.home / "chimera/combinations/bad-h.json").exists())
        self.assertFalse((self.home / "chimera/combinations/bad-h_executor").exists())

        # 7) Tampered component snapshot detected on recombine
        ok_combo = chimera.recombine_components(self.home, combo_id="ok-c", component_pins=[c1["pin"]], harness_path=harness)
        comp_fp = self.home / "chimera/components/preprocessor__p1__v1_files/pre_basic.py"
        comp_fp.chmod(0o644)
        comp_fp.write_text("def run_pre(item):\n    return {'tampered': True}\n", encoding="utf-8")
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.recombine_components(self.home, combo_id="tamp-c", component_pins=[c1["pin"]], harness_path=harness)
        self.assertEqual(cm.exception.reason, "snapshot_tampered")

        # 8) Explicit AUTOLAB_EVAL_SCOPE=final_certification rejected fail-closed in compete
        with self.assertRaises(chimera.ChimeraError) as cm:
            chimera.run_competition(
                self.home, tournament_id="t-bad-scope", benchmark_pin=bm_pin, runtime_pin=rt_pin,
                baseline=ok_combo["combo_id"], combinations=[ok_combo["combo_id"]], seeds=[1],
                granted_by="owner", extra_env={"AUTOLAB_EVAL_SCOPE": "final_certification"},
            )
        self.assertEqual(cm.exception.reason, "private_split_forbidden")

    def test_unidirectional_boundary_and_invariants_preserved(self):
        # Zero sqlite3 or autolab.ledger access inside autolab_chimera/, all modules <= 1500 lines
        chimera_py = sorted((ROOT / "autolab_chimera").glob("*.py"))
        self.assertGreaterEqual(len(chimera_py), 6)
        for p in chimera_py:
            txt = p.read_text(encoding="utf-8")
            self.assertLessEqual(len(txt.splitlines()), 1500, p.name)
            self.assertNotRegex(txt, r"\bimport\s+sqlite3\b|\bfrom\s+sqlite3\b|autolab\.ledger", p.name)
        # Zero autolab_chimera imports inside autolab/ core
        for p in sorted((ROOT / "autolab").rglob("*.py")):
            self.assertNotIn("autolab_chimera", p.read_text(encoding="utf-8"), str(p))
        # Unified invariant checker remains 23/23 ok=true
        sys.path.insert(0, str(ROOT / "tools"))
        import check_invariants  # noqa: E402
        rep = check_invariants.check(ROOT)
        self.assertTrue(rep["ok"], json.dumps(rep["invariants"], indent=1))
        self.assertEqual(len(rep["invariants"]), 23)
        self.assertTrue(re.match(r"^[0-9]+\.[0-9]+$", chimera_store.MODULE_VERSION))


if __name__ == "__main__":
    unittest.main()
