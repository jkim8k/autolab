"""The invariant checker: green on the tree, and each checked invariant catches its own violation."""

import json, shutil, sys, tempfile, unittest
from pathlib import Path
from support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import check_invariants  # noqa: E402


class CheckerTests(unittest.TestCase):
    def tree(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-inv-")
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        shutil.copytree(ROOT / "autolab", root / "autolab", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "tools/invariants", root / "tools/invariants")
        shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
        return root

    def failing(self, root, workdirs=()):
        return sorted(n for n, e in check_invariants.check(root, workdirs)["invariants"].items() if not e["ok"])

    def append(self, root, rel, text):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as h: h.write(text)

    def test_the_tree_is_green(self):
        res = check_invariants.check(ROOT)
        self.assertTrue(res["ok"], json.dumps(res["invariants"], indent=1))
        self.assertGreater(res["structure"]["test_cases"], 0)

    def test_each_invariant_catches_its_violation(self):
        cases = {
            "I1_single_store": ("autolab/runner.py", "\nimport sqlite3\n"),
            "I2_core_names": ("autolab/pool.py", "\n# runs on the dgx node\n"),
            "I3_import_direction": ("autolab/pool.py", "\nimport plugins.anything\n"),
            "I4_single_path": ("autolab/runner.py", "\ndef f(ledger):\n    ledger.end_run(1)\n"),
            "I5_requirements_not_machines": ("autolab/schemas/x.json", json.dumps({"type": "object", "required": ["schema"],
                "properties": {"schema": {"const": "x.v1"}, "compute": {"properties": {"hostname": {}}}}})),
            "I11_no_secrets": ("autolab/pool.py", "\nKEY = '" + "-----BEGIN OPENSSH " + "PRIVATE KEY-----'\n"),
            "I12_versioned": ("autolab/schemas/x.json", json.dumps({"type": "object", "properties": {}})),
            "I14_dependencies": ("autolab/node.py", "\nimport yaml\n"),
            "I16_ui_share": ("autolab/ui.py", "\n# padding\n" * 400),
        }
        for inv, (rel, txt) in cases.items():
            with self.subTest(inv):
                root = self.tree()
                self.append(root, rel, txt)
                self.assertEqual(self.failing(root), [inv])

    def test_a_surface_reaching_below_the_pipeline_breaks_i3_and_i4(self):
        root = self.tree()
        self.append(root, "autolab/cli.py", "\nfrom . import ledger\n")
        self.assertEqual(self.failing(root), ["I3_import_direction", "I4_single_path"])

    def test_module_versions_are_required(self):
        for rel, old, new in (("autolab/judge.py", "MODULE_VERSION =", "VERSION ="),
                              ("autolab/pipeline.py", '"judge": judge.MODULE_VERSION, ', "")):
            root = self.tree()
            p = root / rel
            p.write_text(p.read_text().replace(old, new))
            self.assertEqual(self.failing(root), ["I15_module_versions"])

    def test_ledger_pragmas_and_dependency_list_are_required(self):
        for rel, old, new, inv in (("autolab/ledger.py", "journal_mode = WAL", "journal_mode = DELETE", "I13_ledger_integrity"),
                                   ("pyproject.toml", 'dependencies = ["PyYAML>=6.0"]', 'dependencies = ["PyYAML>=6.0", "requests"]', "I14_dependencies")):
            root = self.tree()
            p = root / rel
            p.write_text(p.read_text().replace(old, new))
            self.assertEqual(self.failing(root), [inv])

    def test_layers_import_only_downward(self):
        for rel, txt in (("autolab/ledger.py", "\nfrom . import pipeline\n"), ("autolab/store.py", "\nfrom . import spec\n"),
                         ("autolab/spec.py", "\nimport autolab.pool\n"), ("autolab/extra.py", "X = 1\n")):
            with self.subTest(rel):
                root = self.tree()
                self.append(root, rel, txt)
                self.assertEqual(self.failing(root), ["I3_import_direction"])

    def test_dependencies_are_read_without_tomllib(self):
        text, saved = (ROOT / "pyproject.toml").read_text(), sys.modules.get("tomllib")
        sys.modules["tomllib"] = None
        try:
            self.assertEqual(check_invariants.project_dependencies(text), ["PyYAML>=6.0"])
            self.assertEqual(check_invariants.project_dependencies('[project]\nname = "x"\ndependencies = [\n  "PyYAML>=6.0",  # one\n  "requests",\n]\n[tool.x]\n'),
                             ["PyYAML>=6.0", "requests"])
        finally:
            if saved is None: sys.modules.pop("tomllib", None)
            else: sys.modules["tomllib"] = saved

    def test_a_workdir_must_hold_exactly_one_database(self):
        root = self.tree()
        work = root / "work"
        work.mkdir()
        self.assertEqual(self.failing(root, [work]), ["I1_single_store"])
        (work / "autolab.sqlite").write_bytes(b"")
        self.assertEqual(self.failing(root, [work]), [])
        (work / "gpu.sqlite").write_bytes(b"")
        self.assertEqual(self.failing(root, [work]), ["I1_single_store"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
