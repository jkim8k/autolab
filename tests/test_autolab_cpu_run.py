"""Acceptance checks for CPU execution, recovery and the sealed read boundary."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab.composition import plan
from autolab.cpu_worker import REQUIRED_ARTIFACTS, CpuWorker, evaluate_fixture
from autolab.local_runs import LocalRuns, RunError

EXAMPLE = ROOT / "autolab/data/cpu"


class CpuRunTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.runs = LocalRuns(self.work / "runs.sqlite")
        self.worker = CpuWorker(self.work / "worker.sqlite")
        self.spec = plan(json.loads((EXAMPLE / "recipe.json").read_text()),
                         json.loads((EXAMPLE / "lock.json").read_text()), artifact_root=EXAMPLE)

    def submit(self):
        return self.runs.submit("study", "slot", self.spec)

    def invocation_count(self):
        with closing(sqlite3.connect(self.work / "worker.sqlite")) as db:
            return db.execute("SELECT count(*) FROM invocations").fetchone()[0]

    def test_simultaneous_submission_carries_one_run(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: self.submit(), range(8)))
        self.assertEqual(len(set(ids)), 1)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.runs.execute(ids[0], self.worker), range(8)))
        self.assertEqual(self.invocation_count(), 1)

    def test_conflicting_slot_has_no_side_effect(self):
        self.submit()
        with self.assertRaisesRegex(RunError, "different composition"):
            self.runs.submit("study", "slot", {**self.spec, "composition_digest": "another"})
        self.assertEqual(self.invocation_count(), 0)

    def test_worker_committed_before_response_loss(self):
        run_id = self.submit()
        original = self.worker.start
        def start(*args):
            original(*args)
            raise ConnectionError("worker response dropped")
        self.worker.start = start
        with self.assertRaises(ConnectionError):
            self.runs.execute(run_id, self.worker)
        self.assertIsNone(self.runs.view(run_id)["runner"])
        restarted = LocalRuns(self.work / "runs.sqlite")
        self.assertEqual(restarted.execute(run_id, self.worker)["reason"], "task_timeout")
        self.assertEqual(self.invocation_count(), 1)

    def test_partial_to_sealed_and_evaluated(self):
        run_id = self.submit()
        self.runs.execute(run_id, self.worker)
        original = self.worker.fetch_artifact
        self.worker.fetch_artifact = lambda run, name: None if name == "runner.json" else original(run, name)
        self.assertIsNone(self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS))
        pending = self.runs.view(run_id)
        self.assertEqual(pending["collection"], "partial")
        self.assertIsNone(pending["evidence_digest"])
        self.assertIsNone(pending["verdict"])
        for operation in (lambda: self.runs.replay(run_id), lambda: self.runs.evaluate(run_id, evaluate_fixture)):
            with self.assertRaisesRegex(RunError, "not sealed"):
                operation()

        self.worker.fetch_artifact = original
        restarted = LocalRuns(self.work / "runs.sqlite")
        manifest = restarted.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertEqual(restarted.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS), manifest)
        verdict = restarted.evaluate(run_id, evaluate_fixture)
        self.assertEqual(restarted.replay(run_id)["manifest"], manifest)
        self.assertEqual(restarted.view(run_id)["evidence_digest"], verdict["evidence_digest"])
        self.assertEqual(verdict["official"], "not_judged")
        self.assertEqual(verdict["intervention"], "not_triggered")
        self.assertEqual(verdict["mission"], "unknown")
        self.assertEqual(restarted.view(run_id)["runner"]["reason"], "task_timeout")

    def test_changed_listing_is_refused_after_partial_transfer(self):
        run_id = self.submit()
        self.runs.execute(run_id, self.worker)
        before = self.worker.list_artifacts(run_id)
        self.worker.fetch_artifact = lambda *_: None
        self.assertIsNone(self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS))
        changes = [dict(item) for item in before]
        changes[0]["sha256"] = hashlib.sha256(b"changed").hexdigest()
        self.worker.list_artifacts = lambda _: changes
        with self.assertRaisesRegex(RunError, "listing changed"):
            self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertIsNone(self.runs.view(run_id)["evidence_digest"])

    def test_unlisted_bytes_are_rejected(self):
        run_id = self.submit()
        self.runs.execute(run_id, self.worker)
        self.worker.fetch_artifact = lambda *_: b"unexpected file bytes"
        with self.assertRaisesRegex(RunError, "does not match listing"):
            self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertEqual(self.runs.view(run_id)["collection"], "pending")

    def test_worker_report_must_match_run_and_composition(self):
        run_id = self.submit()
        self.worker.start(run_id, self.spec)
        status = self.worker.status
        for field in ("run_id", "composition_digest"):
            with self.subTest(field=field):
                self.worker.status = lambda key: {**status(key), field: "different"}
                with self.assertRaisesRegex(RunError, "does not match run and composition"):
                    self.runs.execute(run_id, self.worker)
                self.assertIsNone(self.runs.view(run_id)["runner"])
        self.worker.status = status
        self.runs.execute(run_id, self.worker)
        self.worker.status = lambda key: {**status(key), "composition_digest": "different"}
        with self.assertRaisesRegex(RunError, "does not match run and composition"):
            self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertIsNone(self.runs.view(run_id)["evidence_digest"])

    def test_required_observation_must_be_present_before_sealing(self):
        run_id = self.submit()
        self.runs.execute(run_id, self.worker)
        listing = self.worker.list_artifacts
        self.worker.list_artifacts = lambda key: [row for row in listing(key) if row["path"] == "runner.json"]
        self.assertIsNone(self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS))
        self.assertIn("observations.json", self.runs.view(run_id)["collection_problem"])
        with self.assertRaisesRegex(RunError, "not sealed"):
            self.runs.evaluate(run_id, evaluate_fixture)
        self.worker.list_artifacts = listing
        manifest = self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertEqual(manifest["composition_digest"], self.spec["composition_digest"])
        self.assertIsNone(self.runs.view(run_id)["collection_problem"])

    def test_valid_but_different_task_is_not_executed_as_demo(self):
        assets = self.work / "assets"
        shutil.copytree(EXAMPLE, assets)
        data = b'{"goal":"a different task"}\n'
        (assets / "task.json").write_bytes(data)
        recipe = json.loads((assets / "recipe.json").read_text())
        recipe["case"]["task"]["sha256"] = hashlib.sha256(data).hexdigest()
        spec = plan(recipe, json.loads((assets / "lock.json").read_text()), artifact_root=assets)
        self.assertNotEqual(spec["composition_digest"], self.spec["composition_digest"])
        with self.assertRaisesRegex(ValueError, "only the packaged demo"):
            self.worker.start(self.submit(), spec)
        self.assertEqual(self.invocation_count(), 0)

    def test_audit_distinguishes_pending_verified_and_changed_records(self):
        run_id = self.submit()
        self.assertEqual(self.runs.audit(run_id)["integrity"], "pending")
        self.runs.execute(run_id, self.worker)
        self.runs.collect(run_id, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        verdict = self.runs.evaluate(run_id, evaluate_fixture)
        report = self.runs.audit(run_id)
        self.assertEqual((report["study"], report["slot"], report["integrity"]), ("study", "slot", "verified"))
        self.assertEqual(report["verdict_id"], verdict["verdict_id"])
        with closing(sqlite3.connect(self.work / "runs.sqlite")) as db, db:
            original = db.execute("SELECT manifest FROM runs WHERE id = ?", (run_id,)).fetchone()[0]
            tampered = {**json.loads(original), "evidence_digest": "different"}
            db.execute("UPDATE runs SET manifest = ? WHERE id = ?", (json.dumps(tampered), run_id))
        self.assertEqual(self.runs.audit(run_id)["integrity"], "failed")
        with self.assertRaisesRegex(RunError, "record digest mismatch"):
            self.runs.replay(run_id)
        with closing(sqlite3.connect(self.work / "runs.sqlite")) as db, db:
            db.execute("UPDATE runs SET manifest = ? WHERE id = ?", (original, run_id))
            db.execute("UPDATE artifacts SET contents = ? WHERE run_id = ? AND path = ?",
                       (b"changed", run_id, "observations.json"))
        self.assertIn("sealed artifact is missing or changed", self.runs.audit(run_id)["reason"])

    def test_command_line_runs_and_replays(self):
        def cli(*args):
            completed = subprocess.run([sys.executable, "-B", "-m", "autolab", *args],
                                       cwd=ROOT, capture_output=True, text=True, check=True)
            return json.loads(completed.stdout)

        flags = ("--work-dir", str(self.work))
        invocation = ("run", str(EXAMPLE / "recipe.json"), "--lock", str(EXAMPLE / "lock.json"),
                      "--study", "cli", "--slot", "1", *flags)
        first = cli(*invocation)
        self.assertEqual(cli(*invocation), first)
        self.assertEqual(cli("status", first["run_id"], *flags), first)
        self.assertEqual(cli("replay", first["run_id"], *flags)["evidence_digest"], first["evidence_digest"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
