"""Mock GPU lane: approval scope, lease and fence, cancel, timeout, new attempt. All mock."""

import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab.cpu_worker import REQUIRED_ARTIFACTS, evaluate_fixture
from autolab import records, service
from autolab.lane import Lane, LaneRefused, read_snapshot
from autolab.local_runs import LocalRuns, RunError
from autolab.mock_worker import MockGpuWorker
from autolab.mori import make_server
from autolab.service import plan_demo


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LaneTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.clock = Clock()
        self.lane = Lane(self.work / "lane.sqlite", clock=self.clock)
        self.runs = LocalRuns(self.work / "runs.sqlite")
        self.worker = MockGpuWorker(self.work / "mock-worker.sqlite", self.lane)
        self.spec = plan_demo()

    def submit(self, slot="s1"):
        return self.runs.submit("study", slot, self.spec)

    def approve(self, run, slots=("mock-gpu0",), ttl=600, max_seconds=300):
        return self.lane.approve(run, list(slots), ttl_seconds=ttl, max_seconds=max_seconds, granted_by="test")

    def refused(self, reason, call, *args, **kwargs):
        with self.assertRaises(LaneRefused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)

    def test_claim_needs_matching_unexpired_approval_in_scope(self):
        run, other = self.submit("a"), self.submit("b")
        approval = self.approve(run)
        self.refused("no_approval", self.lane.claim, run, "mock-gpu0", "missing")
        self.refused("approval_other_run", self.lane.claim, other, "mock-gpu0", approval["approval_id"])
        self.refused("slot_out_of_scope", self.lane.claim, run, "mock-gpu1", approval["approval_id"])
        self.clock.now += 601
        self.refused("approval_expired", self.lane.claim, run, "mock-gpu0", approval["approval_id"])
        self.assertEqual(self.lane.attempts(run), [])
        self.assertTrue(all(slot["holder"] is None and slot["fence"] == 0 for slot in self.lane.status()["slots"]))
        reasons = [row["reason"] for row in self.lane.status()["recent_refusals"]]
        self.assertEqual(reasons, ["approval_expired", "slot_out_of_scope", "approval_other_run", "no_approval"])

    def test_one_lease_per_slot_and_fence_rises_per_grant(self):
        run, other = self.submit("a"), self.submit("b")
        first = self.lane.claim(run, "mock-gpu0", self.approve(run)["approval_id"])
        self.assertEqual((first["fence"], first["attempt"], first["mode"]), (1, 1, "mock"))
        self.refused("slot_busy", self.lane.claim, other, "mock-gpu0", self.approve(other)["approval_id"])
        self.refused("run_busy", self.lane.claim, run, "mock-gpu1", self.approve(run, ("mock-gpu1",))["approval_id"])
        self.lane.cancel(run)
        second = self.lane.claim(other, "mock-gpu0", self.approve(other)["approval_id"])
        self.assertEqual(second["fence"], 2)

    def test_simultaneous_claims_grant_one_lease(self):
        runs = [self.submit(f"r{n}") for n in range(6)]
        approvals = {run: self.approve(run)["approval_id"] for run in runs}
        granted, refused, barrier = [], [], threading.Barrier(len(runs))

        def claim(run):
            barrier.wait()
            try:
                granted.append(Lane(self.work / "lane.sqlite", clock=self.clock).claim(run, "mock-gpu0", approvals[run]))
            except LaneRefused as error:
                refused.append(error.reason)

        threads = [threading.Thread(target=claim, args=(run,)) for run in runs]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(granted), 1)
        self.assertEqual(refused, ["slot_busy"] * 5)
        self.assertEqual(granted[0]["fence"], 1)

    def test_expired_lease_frees_slot_and_refuses_stale_holder(self):
        run, other = self.submit("a"), self.submit("b")
        old = self.lane.claim(run, "mock-gpu0", self.approve(run)["approval_id"], lease_seconds=30)
        self.clock.now += 20
        self.lane.renew(old["lease_id"], old["fence"])
        self.clock.now += 31
        new = self.lane.claim(other, "mock-gpu0", self.approve(other)["approval_id"])
        self.assertEqual(self.lane.lease(old["lease_id"])["state"], "expired")
        self.assertEqual(new["fence"], 2)
        self.refused("stale_fence", self.lane.renew, old["lease_id"], old["fence"])
        self.refused("stale_fence", self.worker.report, old, self.spec)
        self.refused("stale_fence", self.lane.renew, new["lease_id"], old["fence"])
        self.assertIsNone(self.worker.status(run))

    def test_cancel_and_timeout_free_slot_then_new_attempt_completes_and_seals(self):
        run = self.submit()
        first = self.lane.claim(run, "mock-gpu0", self.approve(run)["approval_id"])
        cancelled = self.lane.cancel(run)
        self.assertEqual((cancelled["state"], cancelled["reason"]), ("cancelled", "operator_cancel"))
        self.assertIsNone(self.lane.cancel(run))
        self.refused("lease_cancelled", self.worker.report, first, self.spec)
        with self.assertRaises(RunError):
            self.runs.collect(run, self.worker, required_artifacts=REQUIRED_ARTIFACTS)

        second = self.lane.claim(run, "mock-gpu1", self.approve(run, ("mock-gpu1",), max_seconds=60)["approval_id"],
                                 lease_seconds=120)
        self.clock.now += 61
        self.assertEqual(self.lane.status()["slots"][1]["holder"], None)
        self.assertEqual(self.lane.lease(second["lease_id"])["state"], "timeout")
        self.refused("lease_timeout", self.worker.report, second, self.spec)

        third = self.lane.claim(run, "mock-gpu0", self.approve(run)["approval_id"])
        self.assertEqual((third["attempt"], third["fence"]), (3, 2))
        report = self.runs.execute(run, self.worker)
        self.assertEqual((report["mode"], report["attempt"], report["fence"], report["slot"]),
                         ("mock", 3, 2, "mock-gpu0"))
        manifest = self.runs.collect(run, self.worker, required_artifacts=REQUIRED_ARTIFACTS)
        self.assertIsNotNone(manifest)
        self.runs.evaluate(run, evaluate_fixture)
        self.assertEqual(self.runs.audit(run)["integrity"], "verified")
        self.assertEqual([(a["attempt"], a["state"]) for a in self.lane.attempts(run)],
                         [(1, "cancelled"), (2, "timeout"), (3, "completed")])
        self.refused("run_completed", self.lane.claim, run, "mock-gpu0", self.approve(run)["approval_id"])
        self.assertTrue(all(slot["holder"] is None for slot in self.lane.status()["slots"]))

    def test_report_written_then_lease_lost_is_never_collected(self):
        run, other = self.submit("a"), self.submit("b")
        lease = self.lane.claim(run, "mock-gpu0", self.approve(run)["approval_id"], lease_seconds=30)
        complete = self.lane.complete

        def lose_lease(lease_id, fence):
            self.clock.now += 31
            self.lane.claim(other, "mock-gpu0", self.approve(other)["approval_id"])
            return complete(lease_id, fence)

        self.lane.complete = lose_lease
        self.refused("stale_fence", self.worker.report, lease, self.spec)
        self.lane.complete = complete
        self.assertIsNone(self.worker.status(run))
        with self.assertRaises(ValueError):
            self.worker.list_artifacts(run)


    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, "-B", "-m", "autolab", "lane", *args, "--work-dir", str(self.work)],
                                cwd=ROOT, capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def page(self):
        with make_server(self.work / "runs.sqlite") as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                return (urlopen(base + "/manage").read().decode(),
                        json.loads(urlopen(base + "/manage/status").read()))
            finally:
                server.shutdown()
                thread.join()

    def test_cli_lifecycle_and_console_are_mock_and_read_only(self):
        catalog = json.loads(subprocess.check_output([sys.executable, "-B", "-m", "autolab", "catalog"], cwd=ROOT))
        digest = catalog["recipes"][0]["composition_digest"]
        refused = self.cli("submit", "--study", "c", "--slot", "1", "--profile", catalog["recipes"][0]["id"],
                           "--digest", "0" * 64, check=False)
        self.assertEqual(refused.returncode, 2)
        run = self.cli("submit", "--study", "c", "--slot", "1", "--profile", catalog["recipes"][0]["id"],
                       "--digest", digest)["run_id"]
        approval = self.cli("approve", "--run-id", run, "--gpu-slot", "mock-gpu0", "--granted-by", "tester")
        self.assertEqual(approval["mode"], "mock")
        outside = self.cli("claim", "--run-id", run, "--gpu-slot", "mock-gpu1", "--approval-id",
                           approval["approval_id"], check=False)
        self.assertEqual(outside.returncode, 2)
        self.assertIn("slot_out_of_scope", outside.stderr)
        self.cli("claim", "--run-id", run, "--gpu-slot", "mock-gpu0", "--approval-id", approval["approval_id"])
        self.assertEqual(self.cli("cancel", "--run-id", run)["cancelled"]["state"], "cancelled")
        self.cli("claim", "--run-id", run, "--gpu-slot", "mock-gpu0", "--approval-id", approval["approval_id"])
        done = self.cli("run", "--run-id", run)
        self.assertEqual(done["runner"]["mode"], "mock")
        self.assertEqual([(a["attempt"], a["state"], a["fence"]) for a in done["attempts"]],
                         [(1, "cancelled", 1), (2, "completed", 2)])
        self.assertIsNotNone(done["evidence_digest"])

        files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in self.work.iterdir()}
        html, status = self.page()
        self.assertEqual({path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in self.work.iterdir()},
                         files)
        self.assertIn('id="lane-mode"', html)
        self.assertIn("실제 GPU 아님", html)
        self.assertIn("Mock GPU Worker (mock)", html)
        worker = next(m for m in status["modules"] if m["id"] == "worker")
        self.assertEqual(worker["state"], "verified")
        self.assertEqual([(l["attempt"], l["state"]) for l in status["mock_lane"]["recent_leases"]],
                         [(2, "completed"), (1, "cancelled")])
        self.assertIn("slot_out_of_scope", [r["reason"] for r in status["mock_lane"]["recent_refusals"]])

    def test_console_shows_overdue_lease_without_writing_and_survives_bad_lane_db(self):
        run = self.submit()
        self.lane.claim(run, "mock-gpu0", self.approve(run, max_seconds=1)["approval_id"])
        time_before = (self.work / "lane.sqlite").read_bytes()
        self.clock.now = 10 ** 10
        from autolab.lane import read_snapshot
        view = read_snapshot(self.work / "lane.sqlite", now=self.clock.now)
        self.assertEqual((view["recent_leases"][0]["state"], view["recent_leases"][0]["settled"]), ("timeout", False))
        self.assertIsNone(view["slots"][0]["holder"])
        self.assertEqual((self.work / "lane.sqlite").read_bytes(), time_before)
        (self.work / "lane.sqlite").write_bytes(b"not a database")
        html, status = self.page()
        self.assertTrue(status["mock_lane"]["unreadable"])
        self.assertIn("레인 기록 읽기 실패", html)


    # --- backup, mode binding, clock under lock, holders, finite limits ---------------------
    def mock_run(self, study="m", slot="1", cancel_first=True):
        run = service.lane_submit(self.work, study, slot, "autolab/cpu-basic@1", self.spec["composition_digest"])["run_id"]
        approval = service.lane_approve(self.work, run, ["mock-gpu0"], 600, 300, "tester")["approval_id"]
        service.lane_claim(self.work, run, "mock-gpu0", approval, 30)
        if cancel_first:
            service.lane_cancel(self.work, run)
            service.lane_claim(self.work, run, "mock-gpu0", approval, 30)
        return run, service.lane_run(self.work, run)

    def test_backup_and_restore_keep_cpu_and_mock_runs_with_their_lease_binding(self):
        cpu = service.launch_cpu(self.work, "c", "1", self.spec)["run_id"]
        mock, done = self.mock_run()
        out = self.work.parent / (self.work.name + "-backup.tar")
        self.addCleanup(lambda: out.unlink() if out.exists() else None)
        saved = records.backup(self.work, out)
        self.assertEqual(set(saved["files"]), {"runs.sqlite", "worker.sqlite", "lane.sqlite", "mock-worker.sqlite"})
        self.assertEqual(records.verify_backup(out)["state"], "verified")
        target = self.work / "restored"
        restored = {r["run_id"]: r for r in records.restore(out, target)["runs"]}
        self.assertEqual((restored[cpu]["mode"], restored[cpu]["lease"]), ("cpu", None))
        self.assertEqual((restored[mock]["mode"], restored[mock]["adapter"]), ("mock", "mock-gpu"))
        self.assertEqual(restored[mock]["lease"], {"slot": "mock-gpu0", "attempt": 2, "fence": 2})
        self.assertEqual(restored[mock]["integrity"], "verified")
        again = Lane(target / "lane.sqlite")
        self.assertEqual([(a["attempt"], a["state"], a["fence"]) for a in again.attempts(mock)],
                         [(1, "cancelled", 1), (2, "completed", 2)])
        self.assertEqual(MockGpuWorker(target / "mock-worker.sqlite", again).status(mock), done["runner"])

    def test_backup_refuses_a_mock_run_without_its_lane_evidence(self):
        self.mock_run(cancel_first=False)
        (self.work / "mock-worker.sqlite").unlink()
        with self.assertRaises(RunError) as caught:
            records.backup(self.work, self.work.parent / (self.work.name + "-missing.tar"))
        self.assertIn("mock lane store is missing", str(caught.exception))
        self.assertFalse((self.work.parent / (self.work.name + "-missing.tar")).exists())

    def snapshot_files(self):
        return {p.name: p.read_bytes() for p in self.work.iterdir() if p.is_file()}

    def test_run_is_bound_to_one_mode_and_other_mode_is_refused_before_any_change(self):
        digest = self.spec["composition_digest"]
        mock = service.lane_submit(self.work, "x", "1", "autolab/cpu-basic@1", digest)["run_id"]
        before = self.snapshot_files()
        for call in (lambda: service.submit_reviewed_cpu(self.work, "x", "1", "autolab/cpu-basic@1", digest),
                     lambda: service.launch_cpu(self.work, "x", "1", self.spec),
                     lambda: service.collect_cpu(self.work, mock)):
            with self.assertRaises(RunError) as caught:
                call()
            self.assertIn("execution mode mock", str(caught.exception))
        self.assertEqual(self.snapshot_files(), before)

        cpu = service.launch_cpu(self.work, "y", "1", self.spec)["run_id"]
        with self.assertRaises(RunError):
            service.lane_submit(self.work, "y", "1", "autolab/cpu-basic@1", digest)
        approval = self.approve(cpu)["approval_id"]  # the library itself still records; the service refuses first
        before = self.snapshot_files()
        for call in (lambda: service.lane_approve(self.work, cpu, ["mock-gpu0"], 600, 300, "t"),
                     lambda: service.lane_claim(self.work, cpu, "mock-gpu0", approval, 30),
                     lambda: service.lane_run(self.work, cpu),
                     lambda: service.lane_cancel(self.work, cpu)):
            with self.assertRaises(RunError) as caught:
                call()
            self.assertIn("execution mode cpu", str(caught.exception))
        self.assertEqual(self.snapshot_files(), before)
        self.assertEqual(self.lane.attempts(cpu), [])

    def test_claim_decides_with_the_time_after_the_lock_is_held(self):
        run = self.submit()
        approval = self.approve(run, ttl=10)["approval_id"]
        waiting = Lane(self.work / "lane.sqlite", clock=self.clock)  # opened before the lock is taken
        blocker = __import__("sqlite3").connect(self.work / "lane.sqlite", isolation_level=None)
        blocker.execute("BEGIN IMMEDIATE")
        outcome = []

        def claim():
            try:
                outcome.append(waiting.claim(run, "mock-gpu0", approval))
            except LaneRefused as error:
                outcome.append(error.reason)

        thread = threading.Thread(target=claim)
        thread.start()
        __import__("time").sleep(0.5)  # the claim is now waiting for the lock
        self.clock.now += 11           # the approval expires while it waits
        blocker.execute("ROLLBACK")
        blocker.close()
        thread.join()
        self.assertEqual(outcome, ["approval_expired"])
        self.assertEqual(self.lane.attempts(run), [])

    def test_expiry_boundaries_are_exclusive_of_the_deadline(self):
        run = self.submit()
        approval = self.approve(run, ttl=10, max_seconds=5)["approval_id"]
        self.clock.now += 10
        self.refused("approval_expired", self.lane.claim, run, "mock-gpu0", approval)
        approval = self.approve(run, ttl=10, max_seconds=5)["approval_id"]
        self.clock.now += 9.999
        lease = self.lane.claim(run, "mock-gpu0", approval, lease_seconds=3)
        self.clock.now += 2.999
        self.lane.renew(lease["lease_id"], lease["fence"])
        self.clock.now += 2.001  # deadline = granted + 5 reached exactly
        self.refused("lease_timeout", self.lane.renew, lease["lease_id"], lease["fence"])

    def test_current_holder_is_independent_of_the_recent_list(self):
        holder = self.submit("holder")
        self.lane.claim(holder, "mock-gpu0", self.approve(holder, max_seconds=10 ** 6)["approval_id"],
                        lease_seconds=10 ** 6)
        for n in range(11):
            run = self.submit(f"r{n}")
            self.lane.claim(run, "mock-gpu1", self.approve(run, ("mock-gpu1",))["approval_id"])
            self.lane.cancel(run)
        view = read_snapshot(self.work / "lane.sqlite", now=self.clock.now)
        self.assertNotIn(holder, [lease["run_id"] for lease in view["recent_leases"]])
        self.assertEqual(view["slots"][0]["holder"]["run_id"], holder)
        self.assertEqual(view["slots"][0]["holder"], {k: self.lane.status()["slots"][0]["holder"][k]
                                                      for k in ("run_id", "attempt", "fence", "lease_id")})
        self.assertIsNone(view["slots"][1]["holder"])


    def test_time_limits_must_be_finite_positive_before_any_write(self):
        run = self.submit()
        bad = (float("inf"), float("-inf"), float("nan"), 0, 0.0, -1, -0.5, True, "30", None)
        before = self.snapshot_files()
        for value in bad:
            for kwargs in ({"ttl_seconds": value, "max_seconds": 300}, {"ttl_seconds": 600, "max_seconds": value}):
                with self.assertRaises(ValueError):
                    self.lane.approve(run, ["mock-gpu0"], granted_by="t", **kwargs)
        approval = self.approve(run)["approval_id"]
        before = self.snapshot_files()
        for value in bad:
            with self.assertRaises(ValueError):
                self.lane.claim(run, "mock-gpu0", approval, lease_seconds=value)
        self.assertEqual(self.snapshot_files(), before)
        self.assertEqual(self.lane.attempts(run), [])
        with __import__("sqlite3").connect(self.work / "lane.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM approvals").fetchone()[0], 1)

        mock = service.lane_submit(self.work, "f", "1", "autolab/cpu-basic@1", self.spec["composition_digest"])["run_id"]
        for flag, value in (("--ttl-seconds", "inf"), ("--max-seconds", "nan"), ("--max-seconds", "0"),
                            ("--ttl-seconds", "-5")):
            result = subprocess.run([sys.executable, "-B", "-m", "autolab", "lane", "approve", "--work-dir",
                                     str(self.work), "--run-id", mock, "--gpu-slot", "mock-gpu0", "--granted-by", "t",
                                     flag, value], cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 2)
            self.assertIn("finite positive", result.stderr)
        with __import__("sqlite3").connect(self.work / "lane.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM approvals WHERE run_id = ?", (mock,)).fetchone()[0], 0)
        ok = service.lane_approve(self.work, mock, ["mock-gpu0"], 600, 300, "t")["approval_id"]
        result = subprocess.run([sys.executable, "-B", "-m", "autolab", "lane", "claim", "--work-dir", str(self.work),
                                 "--run-id", mock, "--gpu-slot", "mock-gpu0", "--approval-id", ok,
                                 "--lease-seconds", "inf"], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("finite positive", result.stderr)
        self.assertEqual(self.lane.attempts(mock), [])


    def test_invalid_limits_on_a_fresh_work_dir_create_no_lane_files(self):
        fresh = self.work / "fresh"
        mock = service.lane_submit(fresh, "f", "1", "autolab/cpu-basic@1", self.spec["composition_digest"])["run_id"]
        before = sorted(path.name for path in fresh.iterdir())
        for call in (lambda: service.lane_approve(fresh, mock, ["mock-gpu0"], float("inf"), 300, "t"),
                     lambda: service.lane_approve(fresh, mock, ["mock-gpu0"], 600, 0, "t"),
                     lambda: service.lane_claim(fresh, mock, "mock-gpu0", "any", float("nan"))):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(sorted(path.name for path in fresh.iterdir()), before)
        self.assertEqual(before, ["runs.sqlite"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
