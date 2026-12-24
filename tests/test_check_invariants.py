"""The invariant checker: green on the tree, and each checked invariant catches its own violation."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import check_invariants  # noqa: E402

MARK = "invariant-fixture"


class CheckerTests(unittest.TestCase):
    def tree(self):
        directory = tempfile.TemporaryDirectory(prefix="autolab-inv-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        shutil.copytree(ROOT / "autolab", root / "autolab", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "tools" / "invariants", root / "tools" / "invariants")
        shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
        return root

    def failing(self, root, workdirs=()):
        result = check_invariants.check(root, workdirs)
        return sorted(name for name, entry in result["invariants"].items() if not entry["ok"])

    def test_the_tree_is_green(self):
        result = check_invariants.check(ROOT)
        self.assertTrue(result["ok"], json.dumps(result["invariants"], indent=1))
        self.assertGreater(result["structure"]["test_cases"], 0)

    def append(self, root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)

    def test_each_invariant_catches_its_violation(self):
        cases = {
            "I1_single_store": ("autolab/runner.py", "\nimport sqlite3\n"),
            "I2_core_names": ("autolab/pool.py", "\n# runs on the dgx node\n"),
            "I3_import_direction": ("autolab/pool.py", "\nimport plugins.anything\n"),
            "I4_single_path": ("autolab/runner.py", "\ndef f(ledger):\n    ledger.end_run(1)\n"),
            "I5_requirements_not_machines": ("autolab/schemas/x.json", json.dumps(
                {"type": "object", "required": ["schema"],
                 "properties": {"schema": {"const": "x.v1"}, "compute": {"properties": {"hostname": {}}}}})),
            "I11_no_secrets": ("autolab/pool.py", "\nKEY = '" + "-----BEGIN OPENSSH " + "PRIVATE KEY-----'\n"),
            "I12_versioned": ("autolab/schemas/x.json", json.dumps({"type": "object", "properties": {}})),
            "I14_dependencies": ("autolab/node.py", "\nimport yaml\n"),
            "I16_ui_share": ("autolab/ui.py", "\n# padding\n" * 400),
        }
        for invariant, (relative, text) in cases.items():
            with self.subTest(invariant):
                root = self.tree()
                self.append(root, relative, text)
                self.assertEqual(self.failing(root), [invariant])

    def test_a_surface_reaching_below_the_pipeline_breaks_i3_and_i4(self):
        root = self.tree()
        self.append(root, "autolab/cli.py", "\nfrom . import ledger\n")
        self.assertEqual(self.failing(root), ["I3_import_direction", "I4_single_path"])

    def test_module_versions_are_required(self):
        root = self.tree()
        path = root / "autolab/judge.py"
        path.write_text(path.read_text().replace('MODULE_VERSION = "1.0"', 'VERSION = "1.0"'))
        self.assertEqual(self.failing(root), ["I15_module_versions"])
        root = self.tree()
        path = root / "autolab/pipeline.py"
        path.write_text(path.read_text().replace('"judge": judge.MODULE_VERSION, ', ""))
        self.assertEqual(self.failing(root), ["I15_module_versions"])

    def test_ledger_pragmas_and_dependency_list_are_required(self):
        root = self.tree()
        path = root / "autolab/ledger.py"
        path.write_text(path.read_text().replace("journal_mode = WAL", "journal_mode = DELETE"))
        self.assertEqual(self.failing(root), ["I13_ledger_integrity"])
        root = self.tree()
        path = root / "pyproject.toml"
        path.write_text(path.read_text().replace('dependencies = ["PyYAML>=6.0"]',
                                                 'dependencies = ["PyYAML>=6.0", "requests"]'))
        self.assertEqual(self.failing(root), ["I14_dependencies"])

    def test_layers_import_only_downward(self):
        for relative, text in (("autolab/ledger.py", "\nfrom . import pipeline\n"),
                               ("autolab/store.py", "\nfrom . import spec\n"),
                               ("autolab/spec.py", "\nimport autolab.pool\n"),
                               ("autolab/extra.py", "X = 1\n")):
            with self.subTest(relative):
                root = self.tree()
                self.append(root, relative, text)
                self.assertEqual(self.failing(root), ["I3_import_direction"])

    def test_dependencies_are_read_without_tomllib(self):
        text = (ROOT / "pyproject.toml").read_text()
        saved = sys.modules.get("tomllib")
        sys.modules["tomllib"] = None                           # as on Python 3.10
        try:
            self.assertEqual(check_invariants.project_dependencies(text), ["PyYAML>=6.0"])
            self.assertEqual(check_invariants.project_dependencies(
                '[project]\nname = "x"\ndependencies = [\n  "PyYAML>=6.0",  # one\n  "requests",\n]\n[tool.x]\n'),
                ["PyYAML>=6.0", "requests"])
        finally:
            if saved is None:
                sys.modules.pop("tomllib", None)
            else:
                sys.modules["tomllib"] = saved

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
