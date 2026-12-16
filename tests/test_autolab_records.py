"""Backup, restore to a new path, tamper refusal and run comparison."""

import importlib.util
import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab import records
from autolab.composition import canonical, digest_bytes
from autolab.local_runs import LocalRuns, RunError
from autolab.mori import make_server
from autolab.service import catalog, submit_reviewed_cpu

BASIC, PHYSICAL = "autolab/cpu-basic@1", "autolab-p/cpu-synthetic@1"

# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class RecordTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.work = self.root / "work"
        self.digests = {entry["id"]: entry["composition_digest"] for entry in catalog()["recipes"]}

    def run_profile(self, profile, slot, study="s"):
        return submit_reviewed_cpu(self.work, study, slot, profile, self.digests[profile])

    def audits(self, work):
        runs = LocalRuns(work / "runs.sqlite", read_only=True)
        return {view["run_id"]: runs.audit(view["run_id"]) for view in runs.list_views()}

    def leftovers(self):
        return sorted(path.name for path in self.root.iterdir() if path.name.startswith("."))

    @needs_physical
    def test_backup_restores_same_identifiers_in_new_path(self):
        self.run_profile(BASIC, "1")
        self.run_profile(PHYSICAL, "2")
        out = self.root / "backup.tar"
        made = records.backup(self.work, out)
        self.assertEqual(made["runs"], 2)
        self.assertEqual(records.verify_backup(out)["state"], "verified")
        restored = records.restore(out, self.root / "restored")
        original, copy = self.audits(self.work), self.audits(self.root / "restored")
        self.assertEqual(copy, original)
        self.assertTrue(all(audit["integrity"] == "verified" for audit in copy.values()))
        self.assertEqual(len(restored["runs"]), 2)
        runs = LocalRuns(self.root / "restored" / "runs.sqlite", read_only=True)
        for run_id in copy:
            self.assertEqual(runs.replay(run_id)["manifest"]["run_id"], run_id)
        with self.assertRaises(RunError):
            records.backup(self.work, out)
        self.assertEqual(self.leftovers(), [])

    @needs_physical
    def test_backup_is_consistent_while_runs_are_written(self):
        self.run_profile(BASIC, "0")
        stop = threading.Event()
        errors = []

        def writer():
            slot = 1
            while not stop.is_set() and slot < 40:
                try:
                    self.run_profile(BASIC, str(slot))
                except Exception as error:  # pragma: no cover - reported below
                    errors.append(error)
                slot += 1

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            for number in range(5):
                out = self.root / f"live-{number}.tar"
                records.backup(self.work, out)
                restored = records.restore(out, self.root / f"live-{number}")
                self.assertGreaterEqual(len(restored["runs"]), 1)
        finally:
            stop.set()
            thread.join()
        self.assertEqual(errors, [])

    def tampered(self, change):
        self.run_profile(BASIC, "1")
        number = len(list(self.root.glob("backup-*.tar")))
        out = self.root / f"backup-{number}.tar"
        records.backup(self.work, out)
        with tarfile.open(out) as archive:
            members = {info.name: archive.extractfile(info).read() for info in archive}
        change(members)
        bad = self.root / f"bad-{number}.tar"
        with tarfile.open(bad, "w") as archive:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return bad

    def assert_refused(self, bad, reason):
        with self.assertRaises(RunError) as refused:
            records.restore(bad, self.root / "restored")
        self.assertIn(reason, str(refused.exception))
        self.assertFalse((self.root / "restored").exists())
        self.assertEqual(self.leftovers(), [])
        with self.assertRaises(RunError):
            records.verify_backup(bad)

    @needs_physical
    def test_changed_store_bytes_are_refused(self):
        def flip(members):
            data = bytearray(members["runs.sqlite"])
            data[-1] ^= 1
            members["runs.sqlite"] = bytes(data)
        self.assert_refused(self.tampered(flip), "backup file changed")

    @needs_physical
    def test_consistently_rewritten_manifest_cannot_hide_changed_evidence(self):
        def rewrite(members):
            with tempfile.TemporaryDirectory() as scratch:
                path = Path(scratch) / "runs.sqlite"
                path.write_bytes(members["runs.sqlite"])
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE artifacts SET contents = CAST('{}' AS BLOB) WHERE path = 'observations.json'")
                members["runs.sqlite"] = path.read_bytes()
            manifest = json.loads(members["manifest.json"])
            item = next(item for item in manifest["files"] if item["name"] == "runs.sqlite")
            item.update(sha256=digest_bytes(members["runs.sqlite"]), size=len(members["runs.sqlite"]))
            body = {key: value for key, value in manifest.items() if key != "manifest_digest"}
            manifest["manifest_digest"] = digest_bytes(canonical(body))
            members["manifest.json"] = json.dumps(manifest).encode()
        self.assert_refused(self.tampered(rewrite), "identifiers differ")

    @needs_physical
    def test_manifest_and_entry_tampering_is_refused(self):
        def edit_manifest(members):
            manifest = json.loads(members["manifest.json"])
            manifest["runs"][0]["verdict_id"] = "0" * 64
            members["manifest.json"] = json.dumps(manifest).encode()
        self.assert_refused(self.tampered(edit_manifest), "manifest digest")

        def extra(members):
            members["../escape.sqlite"] = b"x"
        self.assert_refused(self.tampered(extra), "unexpected entry")

    @needs_physical
    def test_writer_finishing_mid_backup_is_not_split_across_stores(self):
        self.run_profile(BASIC, "0")
        connect, started, done = sqlite3.connect, [], []

        def finish_a_run():
            done.append(self.run_profile(BASIC, "late")["run_id"])

        def interleave(target, *args, **kwargs):
            # A whole run completes after runs.sqlite is copied, before worker.sqlite.
            if ".autolab-backup-" in str(target) and str(target).endswith("worker.sqlite") and not started:
                started.append(threading.Thread(target=finish_a_run))
                started[0].start()
                time.sleep(0.5)
            return connect(target, *args, **kwargs)

        out = self.root / "mid.tar"
        with mock.patch.object(records.sqlite3, "connect", interleave):
            records.backup(self.work, out)
        started[0].join()
        self.assertEqual(len(done), 1)
        restored = records.restore(out, self.root / "mid")
        self.assertNotIn(done[0], {run["run_id"] for run in restored["runs"]})
        with closing(sqlite3.connect(self.root / "mid" / "worker.sqlite")) as db:
            self.assertNotIn(done[0], {row[0] for row in db.execute("SELECT run_id FROM invocations")})

    @needs_physical
    def test_store_created_just_before_locking_is_included(self):
        from autolab_physical.rhub import Room
        first = self.run_profile(BASIC, "0")["run_id"]
        connect, fired, late = sqlite3.connect, [], []

        def before_first_lock(target, *args, **kwargs):
            # room.sqlite gets its first message, then a new run completes,
            # after the backup started but before any store is locked.
            if kwargs.get("isolation_level", "") is None and str(target).endswith("runs.sqlite") and not fired:
                fired.append(True)
                with mock.patch.object(records.sqlite3, "connect", connect):
                    Room(self.work / "room.sqlite", first, "human").post("k1", "first message")
                    late.append(self.run_profile(BASIC, "late")["run_id"])
            return connect(target, *args, **kwargs)

        self.assertFalse((self.work / "room.sqlite").exists())
        out = self.root / "early.tar"
        with mock.patch.object(records.sqlite3, "connect", before_first_lock):
            made = records.backup(self.work, out)
        self.assertIn("room.sqlite", made["files"])
        restored = records.restore(out, self.root / "early")
        self.assertIn(late[0], {run["run_id"] for run in restored["runs"]})
        with closing(sqlite3.connect(self.root / "early" / "room.sqlite")) as db:
            self.assertEqual(db.execute("SELECT text FROM messages").fetchall(), [("first message",)])

    @needs_physical
    def test_backup_never_replaces_a_file_created_concurrently(self):
        self.run_profile(BASIC, "1")
        out = self.root / "raced.tar"
        publish = records._publish_file

        def someone_else_first(partial, target):
            target.write_bytes(b"theirs")
            return publish(partial, target)

        with mock.patch.object(records, "_publish_file", someone_else_first):
            with self.assertRaises(RunError):
                records.backup(self.work, out)
        self.assertEqual(out.read_bytes(), b"theirs")
        self.assertEqual(self.leftovers(), [])

    @needs_physical
    def test_backup_with_stores_from_different_moments_is_refused(self):
        def orphan(members):
            with tempfile.TemporaryDirectory() as scratch:
                path = Path(scratch) / "worker.sqlite"
                path.write_bytes(members["worker.sqlite"])
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("INSERT INTO invocations VALUES ('00000000-0000-0000-0000-00000000000f', 'x', x'00')")
                members["worker.sqlite"] = path.read_bytes()
            manifest = json.loads(members["manifest.json"])
            item = next(item for item in manifest["files"] if item["name"] == "worker.sqlite")
            item.update(sha256=digest_bytes(members["worker.sqlite"]), size=len(members["worker.sqlite"]))
            body = {key: value for key, value in manifest.items() if key != "manifest_digest"}
            manifest["manifest_digest"] = digest_bytes(canonical(body))
            members["manifest.json"] = json.dumps(manifest).encode()
        self.assert_refused(self.tampered(orphan), "one point in time")

    @needs_physical
    def test_restore_does_not_replace_a_target_created_concurrently(self):
        self.run_profile(BASIC, "1")
        out = self.root / "backup.tar"
        records.backup(self.work, out)
        target = self.root / "raced"
        claim = records._claim

        def someone_else_first(path):
            path.mkdir()
            (path / "theirs").write_text("keep")
            return claim(path)

        with mock.patch.object(records, "_claim", someone_else_first):
            with self.assertRaises(RunError):
                records.restore(out, target)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["theirs"])
        self.assertEqual(self.leftovers(), [])

        empty = self.root / "raced-empty"
        with mock.patch.object(records, "_claim", lambda path: (path.mkdir(), claim(path))):
            with self.assertRaises(RunError):
                records.restore(out, empty)
        self.assertEqual(list(empty.iterdir()), [])

    @needs_physical
    def test_restore_never_writes_into_an_existing_directory(self):
        self.run_profile(BASIC, "1")
        out = self.root / "backup.tar"
        records.backup(self.work, out)
        before = sorted(path.name for path in self.work.iterdir())
        with self.assertRaises(RunError):
            records.restore(out, self.work)
        self.assertEqual(sorted(path.name for path in self.work.iterdir()), before)

    @needs_physical
    def test_compare_shows_changed_modules_and_keeps_identifiers(self):
        basic = self.run_profile(BASIC, "1")
        physical = self.run_profile(PHYSICAL, "2")
        again = self.run_profile(BASIC, "3")
        runs = LocalRuns(self.work / "runs.sqlite", read_only=True)
        result = records.compare(runs, basic["run_id"], physical["run_id"])
        self.assertFalse(result["same_composition"])
        changed = {row["role"] for row in result["modules"] if row["changed"]}
        self.assertEqual(changed, {"physical"})
        self.assertIsNone(next(row for row in result["modules"] if row["role"] == "physical")["a"])
        self.assertFalse(any(row["changed"] for row in result["case"]))
        self.assertEqual(result["a"]["verdict_id"], basic["verdict"]["verdict_id"])
        self.assertEqual(result["b"]["evidence_digest"], physical["evidence_digest"])
        self.assertTrue(records.compare(runs, basic["run_id"], again["run_id"])["same_composition"])

        with make_server(self.work / "runs.sqlite") as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(f"{base}/replay/autolab/compare?a={basic['run_id']}&b={physical['run_id']}") as reply:
                    self.assertEqual(json.loads(reply.read()), result)
                with urlopen(f"{base}/compare?a={basic['run_id']}&b={physical['run_id']}") as reply:
                    page = reply.read().decode()
                with urlopen(f"{base}/manage") as reply:
                    self.assertIn('id="compare-latest"', reply.read().decode())
                with self.assertRaises(HTTPError) as bad:
                    urlopen(f"{base}/replay/autolab/compare?a=not-a-run&b={physical['run_id']}")
                self.assertEqual(bad.exception.code, 400)
            finally:
                server.shutdown()
                thread.join()
        self.assertIn("다른 조립", page)
        self.assertIn("eco-synthetic@1", page)
        self.assertIn(basic["verdict"]["verdict_id"], page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
