"""Fast (<1s) CI-enforced inter-module interface & boundary contract tests.

Locks down:
1. Public function signatures across autolab.pipeline and autolab_chimera.{brief,compete,recombine,ops}.
2. Symmetric 5-term autolab.review.v1 verdict mapping in autolab_p i18n.json and autolab_chimera ui_view/ops.
3. Return payload schemas for autolab.envelope.verify_chain() and autolab_p.env.{list_envs,resolve_env}().
4. Unidirectional AST import boundaries across autolab/, autolab_chimera/, and autolab_p/.
"""

from __future__ import annotations

import ast
import inspect
import json
import tempfile
import unittest
from pathlib import Path

from autolab import envelope, pipeline as core_pipeline
from autolab_chimera import brief, compete, ops, recombine, ui_view
from autolab_p import env as phys_env

ROOT = Path(__file__).resolve().parent.parent
REVIEW_VERDICTS = ("improved", "regressed", "tied", "constraint_violated", "inconclusive")


def _iter_imported_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                found.add(mod)
            for alias in node.names:
                if mod:
                    found.add(f"{mod}.{alias.name}")
                else:
                    found.add(alias.name)
    return found


class ModuleContractTests(unittest.TestCase):
    def test_public_function_signatures(self) -> None:
        # 1. autolab.pipeline core signatures
        expected_core = {
            "register": ("lab", "paths"),
            "plan": ("lab", "exp", "modules", "options", "target"),
            "run_experiment": (
                "lab", "exp", "plan_digest", "granted_by", "extra_env", "allow_exec_reuse", "request_id", "job_id",
            ),
            "review": ("lab", "exp_id", "prior_holds", "constraints", "expected_samples"),
            "status": ("lab", "exp_id", "wait_seconds"),
            "cancel": ("lab", "target"),
        }
        for fn_name, req_params in expected_core.items():
            fn = getattr(core_pipeline, fn_name)
            params = inspect.signature(fn).parameters
            for p in req_params:
                self.assertIn(p, params, f"autolab.pipeline.{fn_name} missing parameter {p!r}")

        run_params = inspect.signature(core_pipeline.run_experiment).parameters
        self.assertIsNone(run_params["extra_env"].default)
        self.assertIs(run_params["allow_exec_reuse"].default, True)

        # 2. autolab_chimera public module signatures
        expected_chimera = [
            (brief, "chimera_brief", ("home", "tournament_id", "problem_id", "max_untried", "store_root")),
            (
                brief,
                "resolve_problem_pins",
                ("home", "problem_id", "benchmark_pin", "runtime_pin", "baseline", "store_root"),
            ),
            (
                compete,
                "run_competition",
                (
                    "home", "tournament_id", "benchmark_pin", "runtime_pin", "baseline", "combinations", "seeds",
                    "strategy", "top_k", "pool", "artifacts", "extra_env", "constraints", "problem_id", "trace_id",
                ),
            ),
            (compete, "get_tournament", ("home", "tournament_id")),
            (compete, "get_leaderboard", ("home", "tournament_id")),
            (compete, "get_ablation", ("home", "tournament_id")),
            (
                recombine,
                "recombine_components",
                (
                    "home", "combo_id", "component_pins", "harness_path", "executor_out",
                    "params", "dry_run", "trace_id", "store_root",
                ),
            ),
            (recombine, "recombine_from_matrix", ("home", "matrix_path", "dry_run", "trace_id", "store_root")),
            (recombine, "get_combination", ("home", "combo_id", "verify_files")),
            (recombine, "list_combinations", ("home",)),
            (ops, "verify_chimera_home", ("home",)),
            (ops, "export_winner", ("home", "tournament_id", "out_dir", "store_root")),
            (ops, "export_tournament_report", ("home", "tournament_id", "fmt", "lang", "out_path", "store_root")),
            (ops, "backup_chimera_tree", ("source_home", "backup_dir")),
            (ops, "restore_chimera_tree", ("source_home", "backup_dir", "dest_home")),
        ]
        for mod, fn_name, req_params in expected_chimera:
            fn = getattr(mod, fn_name)
            params = inspect.signature(fn).parameters
            for p in req_params:
                self.assertIn(p, params, f"{mod.__name__}.{fn_name} missing parameter {p!r}")

    def test_review_verdict_vocabulary_symmetry(self) -> None:
        i18n_path = ROOT / "autolab_p" / "ui_assets" / "i18n.json"
        i18n = json.loads(i18n_path.read_text(encoding="utf-8"))

        for lang in ("en", "ko"):
            self.assertIn(lang, i18n)
            self.assertIn(lang, ui_view._T)
            self.assertIn(lang, ops._LABELS)
            for verdict in REVIEW_VERDICTS:
                # autolab_p Studio UI i18n mapping
                p_key = f"b_{verdict}"
                self.assertIn(p_key, i18n[lang], f"i18n[{lang}] missing {p_key}")
                self.assertTrue(isinstance(i18n[lang][p_key], str) and i18n[lang][p_key].strip())

                # autolab_chimera Studio view mapping + semantic badge tone (never fallback "na")
                c_key = f"v_{verdict}"
                self.assertIn(c_key, ui_view._T[lang], f"chimera ui_view._T[{lang}] missing {c_key}")
                self.assertTrue(isinstance(ui_view._T[lang][c_key], str) and ui_view._T[lang][c_key].strip())
                badge_html = ui_view._verdict_badge(verdict, lang)
                self.assertIn(ui_view._T[lang][c_key], badge_html)
                self.assertNotIn('class="b na"', badge_html, f"verdict {verdict!r} fell back to na tone")

                # autolab_chimera standalone HTML report mapping
                self.assertIn(c_key, ops._LABELS[lang], f"chimera ops._LABELS[{lang}] missing {c_key}")
                self.assertTrue(isinstance(ops._LABELS[lang][c_key], str) and ops._LABELS[lang][c_key].strip())

    def test_return_schema_contracts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="autolab-contracts-") as td:
            home = Path(td) / "home"
            home.mkdir()

            # 1. autolab.envelope.verify_chain() required return keys
            tid = envelope.trace_id_for("contract-1")
            emitted = envelope.emit_message(
                home,
                trace_id=tid,
                producer="contract_test",
                kind="proposal",
                subject_id="subj-1",
                payload={"x": 1},
            )
            chain = envelope.verify_chain(home, emitted["trace_id"])
            req_chain_keys = {"schema", "ok", "trace_id", "count", "roots", "heads", "problems", "messages"}
            self.assertTrue(req_chain_keys.issubset(chain.keys()), f"missing chain keys: {req_chain_keys - set(chain)}")
            self.assertEqual(chain["schema"], envelope.TRACE_SCHEMA)
            self.assertTrue(chain["ok"])
            self.assertEqual(chain["count"], 1)
            self.assertEqual(chain["trace_id"], emitted["trace_id"])
            self.assertIsInstance(chain["roots"], list)
            self.assertIsInstance(chain["heads"], list)
            self.assertIsInstance(chain["problems"], list)
            self.assertIsInstance(chain["messages"], list)

            # 2. autolab_p.env.resolve_env() vs list_envs() key contracts
            env_yaml = Path(td) / "env.yaml"
            env_yaml.write_text(
                "\n".join([
                    "schema: autolab_p.environment.v1",
                    "name: contract-sim",
                    "version: '1'",
                    "mode: sim",
                    "evidence_tier: smoke",
                    "simulator:",
                    "  engine: synthetic",
                    "  version: '1.0'",
                    "embodiment:",
                    "  kind: arm",
                    "safety:",
                    "  on_violation: stop",
                    "  require_clearance: false",
                    "  max_joint_vel: 1.0",
                ]) + "\n",
                encoding="utf-8",
            )
            phys_env.register_env(home, env_yaml)
            resolved = phys_env.resolve_env(home, "contract-sim@1")
            req_resolve_keys = {"schema", "pin", "digest", "spec", "files", "registered_at"}
            self.assertTrue(
                req_resolve_keys.issubset(resolved.keys()),
                f"resolve_env missing keys: {req_resolve_keys - set(resolved)}",
            )
            self.assertIsInstance(resolved["spec"], dict)
            self.assertIsInstance(resolved["files"], list)

            listed = phys_env.list_envs(home)
            self.assertEqual(len(listed), 1)
            summary = listed[0]
            req_list_keys = {
                "pin", "digest", "mode", "simulator", "embodiment",
                "on_violation", "evidence_tier", "require_clearance", "registered_at",
            }
            self.assertTrue(
                req_list_keys.issubset(summary.keys()),
                f"list_envs missing keys: {req_list_keys - set(summary)}",
            )
            self.assertEqual(summary["pin"], resolved["pin"])
            self.assertEqual(summary["digest"], resolved["digest"])
            self.assertNotIn("spec", summary)
            self.assertNotIn("files", summary)

    def test_unidirectional_ast_boundaries_and_interface_doc(self) -> None:
        # 1. autolab/ must NEVER import autolab_p or autolab_chimera
        core_files = sorted((ROOT / "autolab").rglob("*.py"))
        self.assertGreater(len(core_files), 0)
        for py in core_files:
            mods = _iter_imported_modules(py)
            bad = [
                m for m in mods
                if m == "autolab_p" or m.startswith("autolab_p.")
                or m == "autolab_chimera" or m.startswith("autolab_chimera.")
            ]
            self.assertEqual(bad, [], f"Core boundary violation in {py.relative_to(ROOT)}: {bad}")

        # 2. autolab_chimera/ must NEVER import autolab_p, sqlite3, or autolab.ledger
        chimera_files = sorted((ROOT / "autolab_chimera").rglob("*.py"))
        self.assertGreater(len(chimera_files), 0)
        for py in chimera_files:
            self.assertLessEqual(len(py.read_text(encoding="utf-8").splitlines()), 1500, py.name)
            mods = _iter_imported_modules(py)
            bad = [
                m for m in mods
                if m == "autolab_p" or m.startswith("autolab_p.")
                or m == "sqlite3" or m.startswith("sqlite3.")
                or m == "autolab.ledger" or m.startswith("autolab.ledger.")
            ]
            self.assertEqual(bad, [], f"Chimera boundary violation in {py.relative_to(ROOT)}: {bad}")

        for py in sorted((ROOT / "autolab_p").rglob("*.py")):
            self.assertLessEqual(len(py.read_text(encoding="utf-8").splitlines()), 1500, py.name)

        # 3. docs/interfaces.md exists and documents canonical schemas & 1500-line bound
        doc_path = ROOT / "docs" / "interfaces.md"
        self.assertTrue(doc_path.is_file(), "docs/interfaces.md is missing")
        doc_text = doc_path.read_text(encoding="utf-8")
        self.assertIn("<= 1500", doc_text)
        for token in (
            "autolab.review.v1",
            "autolab.message.v1",
            "autolab_chimera.source.v1",
            "autolab_chimera.component.v1",
            "autolab_chimera.combination.v1",
            "autolab_chimera.tournament.v1",
            "autolab_chimera.brief.v1",
            "autolab_chimera.winner_export.v1",
            "autolab_chimera.report.v1",
            "verify_chain",
        ):
            self.assertIn(token, doc_text, f"docs/interfaces.md missing {token!r}")


if __name__ == "__main__":
    unittest.main()
