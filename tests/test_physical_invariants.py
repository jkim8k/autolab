"""Tests for AutoLab-P invariants checker (P1-P6), including adversarial negative checks."""

import json, shutil, tempfile, unittest
from pathlib import Path
from support import ROOT, load_mod

CHECKER = load_mod("check_invariants_p", ROOT / "tools/check_physical_invariants.py")


class InvariantTests(unittest.TestCase):
    def test_repo_passes_all_invariants_and_line_budget(self):
        rep = CHECKER.check(ROOT)
        self.assertTrue(rep["ok"], json.dumps(rep, indent=2))
        self.assertLessEqual(rep["structure"]["non_ui_lines"], CHECKER.MAX_NON_UI_LINES)
        self.assertLessEqual(rep["structure"]["core_lines"], CHECKER.MAX_CORE_LINES)

    def test_adversarial_mutations_are_caught(self):
        def mutate_check(rel, fn, inv):
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "repo"
                shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
                fn(copy / rel)
                self.assertFalse(CHECKER.check(copy)["invariants"][inv]["ok"])
        mutate_check("autolab_p/env.py", lambda p: p.write_text("import sqlite3\n" + p.read_text(encoding="utf-8"), encoding="utf-8"), "P1_no_direct_sqlite")
        mutate_check("autolab_p/room.py", lambda p: p.write_text(p.read_text(encoding="utf-8") + "\n# ranger_piper\n", encoding="utf-8"), "P2_no_hardcoded_names")
        def add_host(p):
            doc = json.loads(p.read_text(encoding="utf-8"))
            doc["properties"]["hostname"] = {"type": "string"}
            p.write_text(json.dumps(doc), encoding="utf-8")
        mutate_check("autolab_p/schemas/environment.json", add_host, "P4_machine_free_schema")


if __name__ == "__main__":
    unittest.main()
