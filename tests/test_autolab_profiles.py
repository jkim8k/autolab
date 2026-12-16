"""Two registered profiles: reviewed-digest submission, side-effect-free refusal, slot mapping."""

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASIC = "autolab/cpu-basic@1"
PHYSICAL = "autolab-p/cpu-synthetic@1"

# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.work = self.scratch / "runs"

    def cli(self, *args, cwd=ROOT, isolated=False):
        command = [sys.executable, "-B", *(["-E", "-S"] if isolated else []), "-m", "autolab", *args]
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=30)
        return result.returncode, (json.loads(result.stdout) if result.returncode == 0 else result.stderr)

    def catalog(self, **kwargs):
        code, listed = self.cli("catalog", **kwargs)
        self.assertEqual(code, 0, listed)
        return {entry["id"]: entry for entry in listed["recipes"]}

    def submit(self, profile, digest, slot="1", study="s", **kwargs):
        return self.cli("submit", "--work-dir", str(self.work), "--study", study, "--slot", slot,
                        "--profile", profile, "--digest", digest, **kwargs)

    def invocations(self):
        with closing(sqlite3.connect(self.work / "worker.sqlite")) as db:
            return db.execute("SELECT count(*) FROM invocations").fetchone()[0]

    def snapshot(self):
        if not self.work.exists():
            return None
        return {path.name: path.read_bytes() for path in sorted(self.work.iterdir())}

    @needs_physical
    def test_catalog_lists_both_profiles_with_distinct_digests(self):
        listed = self.catalog()
        self.assertEqual(set(listed), {BASIC, PHYSICAL})
        self.assertEqual(listed[BASIC]["edition"], "AutoLab")
        self.assertEqual(listed[PHYSICAL]["edition"], "AutoLab-P")
        self.assertNotIn("physical", listed[BASIC]["modules"])
        self.assertEqual(listed[PHYSICAL]["modules"]["physical"]["ref"], "eco-synthetic@1")
        self.assertNotEqual(listed[BASIC]["composition_digest"], listed[PHYSICAL]["composition_digest"])

    @needs_physical
    def test_each_profile_runs_at_its_reviewed_digest_and_repeats_idempotently(self):
        listed = self.catalog()
        runs = {}
        for slot, profile in (("1", BASIC), ("2", PHYSICAL)):
            digest = listed[profile]["composition_digest"]
            code, first = self.submit(profile, digest, slot)
            self.assertEqual(code, 0, first)
            code, again = self.submit(profile, digest, slot)
            self.assertEqual(again, first)
            self.assertEqual(first["composition_digest"], digest)
            self.assertEqual(first["collection"], "collected")
            self.assertEqual(first["verdict"]["evidence_digest"], first["evidence_digest"])
            runs[profile] = first["run_id"]
        self.assertNotEqual(runs[BASIC], runs[PHYSICAL])
        self.assertEqual(self.invocations(), 2)

    @needs_physical
    def test_refusals_happen_before_any_side_effect(self):
        listed = self.catalog()
        cases = [
            (BASIC, listed[PHYSICAL]["composition_digest"], "does not match"),
            (BASIC, "0" * 64, "does not match"),
            ("autolab/unknown@1", listed[BASIC]["composition_digest"], "not registered"),
            ("autolab/cpu-book@1", listed[BASIC]["composition_digest"], "not registered"),
        ]
        for profile, digest, reason in cases:
            code, error = self.submit(profile, digest)
            self.assertEqual(code, 2, (profile, error))
            self.assertIn(reason, error)
            self.assertFalse(self.work.exists(), profile)

    @needs_physical
    def test_slot_maps_to_one_composition(self):
        listed = self.catalog()
        code, run = self.submit(BASIC, listed[BASIC]["composition_digest"], "1")
        self.assertEqual(code, 0, run)
        before = self.snapshot()
        code, error = self.submit(PHYSICAL, listed[PHYSICAL]["composition_digest"], "1")
        self.assertEqual(code, 2)
        self.assertIn("different composition", error)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.invocations(), 1)
        code, other = self.submit(PHYSICAL, listed[PHYSICAL]["composition_digest"], "1", study="other")
        self.assertEqual(code, 0, other)
        self.assertNotEqual(other["run_id"], run["run_id"])

    def test_basic_edition_without_physical_extension(self):
        shutil.copytree(ROOT / "autolab", self.scratch / "autolab")
        listed = self.catalog(cwd=self.scratch, isolated=True)
        self.assertTrue(listed[BASIC]["installed"])
        self.assertFalse(listed[PHYSICAL]["installed"])
        self.assertNotIn("composition_digest", listed[PHYSICAL])
        # Any digest: a missing extension is refused before the digest is compared.
        digest = self.catalog()[PHYSICAL]["composition_digest"] if HAS_PHYSICAL else "0" * 64
        code, error = self.submit(PHYSICAL, digest, cwd=self.scratch, isolated=True)
        self.assertEqual(code, 2)
        self.assertIn("extension is not installed", error)
        self.assertFalse(self.work.exists())
        code, run = self.submit(BASIC, listed[BASIC]["composition_digest"], cwd=self.scratch, isolated=True)
        self.assertEqual(code, 0, run)
        self.assertEqual(run["collection"], "collected")


if __name__ == "__main__":
    unittest.main(verbosity=2)
