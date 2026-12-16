"""Independent contract checks against the AutoLab CLI."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "autolab/data/cpu"
EXPECTED = "09e59820739a208684a91a8c9cf87650d69bfe6e41bdd929c0a87b027d1f4a52"


class CompositionContractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.copy = self.scratch / "example"
        shutil.copytree(EXAMPLE, self.copy)

    def cli(self, root, cwd):
        return subprocess.run(
            [sys.executable, "-B", "-m", "autolab", "plan", str(root / "recipe.json"),
             "--lock", str(root / "lock.json")],
            cwd=cwd, env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True, text=True, check=False,
        )

    def change(self, filename, update):
        path = self.copy / filename
        value = json.loads(path.read_text())
        update(value)
        path.write_text(json.dumps(value))

    def assert_refused(self, reason):
        result = self.cli(self.copy, self.scratch)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_paths_produce_same_locked_composition(self):
        original = self.cli(EXAMPLE, ROOT)
        relocated = self.cli(self.copy, self.scratch)
        self.assertEqual(original.returncode, 0, original.stderr)
        self.assertEqual(relocated.returncode, 0, relocated.stderr)
        self.assertEqual(original.stdout, relocated.stdout)
        self.assertEqual(json.loads(relocated.stdout)["composition_digest"], EXPECTED)

    def test_missing_task_pin(self):
        self.change("recipe.json", lambda recipe: recipe["case"]["task"].pop("sha256"))
        self.assert_refused("case.task")

    def test_absolute_task_path(self):
        self.change("recipe.json", lambda recipe: recipe["case"]["task"].update(path=str(EXAMPLE / "task.json")))
        self.assert_refused("normalized relative path")

    def test_incompatible_module_interface(self):
        self.change("recipe.json", lambda recipe: recipe["modules"]["evaluator"].update(interface_version="2"))
        self.assert_refused("incompatible kind or interface")

    def test_artifact_bytes_must_match_pin(self):
        (self.copy / "task.json").write_text('{"goal":"different task"}\n')
        self.assert_refused("artifact digest mismatch: task.json")

    def test_verified_task_change_changes_id(self):
        import hashlib
        data = b'{"goal":"different task"}\n'
        (self.copy / "task.json").write_bytes(data)
        self.change("recipe.json", lambda rec: rec["case"]["task"].update(sha256=hashlib.sha256(data).hexdigest()))
        result = self.cli(self.copy, self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(json.loads(result.stdout)["composition_digest"], EXPECTED)

    def test_artifact_symlink_cannot_escape_root(self):
        path = self.copy / "task.json"
        path.unlink()
        path.symlink_to(EXAMPLE / "task.json")
        self.assert_refused("artifact unavailable inside root")


if __name__ == "__main__":
    unittest.main(verbosity=2)
