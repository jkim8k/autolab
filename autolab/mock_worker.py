"""Mock GPU worker on the mock lane: the worker side of the run contract under a lease and fence.

It runs only the packaged demo compositions and touches no GPU. Its runner report names the
lane mode (mock), the adapter, the slot, the attempt and the fence it held. A report becomes
visible to collection only after its lease completed with that same fence. A writer whose
fence went stale cannot leave a report that collection would read.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .composition import canonical, digest_bytes
from .cpu_worker import check_fixture
from .lane import ADAPTER, MODE, LaneRefused


class MockGpuWorker:
    def __init__(self, database, lane):
        self.database = database
        self.lane = lane
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS reports (
                run_id TEXT NOT NULL, attempt INTEGER NOT NULL, fence INTEGER NOT NULL,
                digest TEXT NOT NULL, report BLOB NOT NULL, PRIMARY KEY (run_id, attempt)
            )""")

    def _active(self, run_id):
        active = [lease for lease in self.lane.attempts(run_id) if lease["state"] == "active"]
        if not active:
            raise LaneRefused("no_lease", "run holds no active lease")
        return active[0]

    def report(self, lease, composition):
        """Write the attempt's report as the holder of ``lease`` and end the lease."""
        check_fixture(composition)
        self.lane.renew(lease["lease_id"], lease["fence"])  # refuses a stale fence before any write
        report = {"run_id": lease["run_id"], "composition_digest": composition["composition_digest"],
                  "state": "ended", "reason": "task_timeout", "mode": MODE, "adapter": ADAPTER,
                  "slot": lease["slot_id"], "attempt": lease["attempt"], "fence": lease["fence"],
                  "worker_code_sha256": digest_bytes(Path(__file__).read_bytes())}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?, ?, ?)",
                       (lease["run_id"], lease["attempt"], lease["fence"], report["composition_digest"],
                        canonical(report)))
        self.lane.complete(lease["lease_id"], lease["fence"])
        return self.status(lease["run_id"])

    def start(self, run_id, composition):
        return self.report(self._active(run_id), composition)

    def _completed(self, run_id):
        """The report of the attempt whose lease completed, written under that lease's fence."""
        done = [lease for lease in self.lane.attempts(run_id) if lease["state"] == "completed"]
        if not done:
            return None
        lease = done[-1]
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT fence, report FROM reports WHERE run_id = ? AND attempt = ?",
                             (run_id, lease["attempt"])).fetchone()
        if row is None or row[0] != lease["fence"]:
            return None
        return row[1]

    def status(self, run_id):
        data = self._completed(run_id)
        return json.loads(data) if data is not None else None

    def _files(self, run_id):
        data = self._completed(run_id)
        if data is None:
            raise ValueError("worker run has no completed attempt")
        return {"runner.json": data,
                "observations.json": canonical({"terminal_bundle": None, "intervention": "not_triggered"})}

    def list_artifacts(self, run_id):
        return [{"path": name, "sha256": digest_bytes(data), "size": len(data)}
                for name, data in sorted(self._files(run_id).items())]

    def fetch_artifact(self, run_id, name):
        return self._files(run_id)[name]
