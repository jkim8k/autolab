"""Mock GPU lane: approval scope, leases with fencing tokens, cancel, timeout and new attempts.

Everything here is a mock. No GPU, model or device is touched. Every slot, lease and report is
labelled ``mode: mock`` so it can never be read as a real resource. The rules are the ones a
real adapter must keep:

- a claim needs an approval that names the run, covers the slot and has not expired;
- a slot has at most one active lease, and each grant takes a new, higher fence on that slot;
- only the holder of the current fence may renew, report or end; a stale fence is refused;
- cancel and timeout end the attempt and free the slot; a new attempt needs a new claim;
- an expired lease (no renewal) frees the slot at the next claim and refuses its old holder.

State lives in lane.sqlite. Every transition runs inside one BEGIN IMMEDIATE transaction.
"""

import json
import math
import sqlite3
import time
import uuid
from contextlib import closing

MODE = "mock"
ADAPTER = "mock-gpu"
DEFAULT_SLOTS = ("mock-gpu0", "mock-gpu1")

SCHEMA = """
CREATE TABLE IF NOT EXISTS slots (
    slot_id TEXT PRIMARY KEY, adapter TEXT NOT NULL, mode TEXT NOT NULL, fence INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, slots TEXT NOT NULL,
    expires_at REAL NOT NULL, max_seconds REAL NOT NULL, granted_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leases (
    lease_id TEXT PRIMARY KEY, slot_id TEXT NOT NULL, run_id TEXT NOT NULL, attempt INTEGER NOT NULL,
    fence INTEGER NOT NULL, approval_id TEXT NOT NULL, granted_at REAL NOT NULL, renewed_at REAL NOT NULL,
    lease_seconds REAL NOT NULL, deadline REAL NOT NULL, state TEXT NOT NULL, reason TEXT,
    ended_at REAL, UNIQUE(run_id, attempt)
);
CREATE TABLE IF NOT EXISTS refusals (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, action TEXT NOT NULL,
    run_id TEXT, slot_id TEXT, fence INTEGER, reason TEXT NOT NULL
);
"""

ACTIVE = "active"
ENDED = ("completed", "cancelled", "timeout", "expired")


class LaneRefused(RuntimeError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def duration(name, value):
    """A lane time limit must be a finite, positive number of seconds; anything else is refused."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number of seconds")
    return float(value)


class Lane:
    def __init__(self, database, slots=DEFAULT_SLOTS, clock=time.time):
        self.database = database
        self.clock = clock
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript(SCHEMA)
            db.executemany("INSERT OR IGNORE INTO slots VALUES (?, ?, ?, 0)",
                           [(slot, ADAPTER, MODE) for slot in slots])

    def _tx(self):
        """Take the write lock, then read the clock: every decision uses a time from inside the lock."""
        db = sqlite3.connect(self.database, isolation_level=None, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        return db, self.clock()

    def _refuse(self, db, now, action, reason, message, run_id=None, slot_id=None, fence=None):
        db.execute("INSERT INTO refusals(at, action, run_id, slot_id, fence, reason) VALUES (?, ?, ?, ?, ?, ?)",
                   (now, action, run_id, slot_id, fence, reason))
        db.execute("COMMIT")
        raise LaneRefused(reason, message)

    def _sweep(self, db, now):
        """End leases whose run time ran out (timeout) or whose holder stopped renewing (expired)."""
        db.execute("UPDATE leases SET state = 'timeout', reason = 'max_seconds', ended_at = ? "
                   "WHERE state = 'active' AND deadline <= ?", (now, now))
        db.execute("UPDATE leases SET state = 'expired', reason = 'not_renewed', ended_at = ? "
                   "WHERE state = 'active' AND renewed_at + lease_seconds <= ?", (now, now))

    # --- approval ---------------------------------------------------------------------------
    def approve(self, run_id, slots, *, ttl_seconds, max_seconds, granted_by):
        if not slots or not granted_by:
            raise ValueError("approval needs slots and who granted it")
        ttl_seconds, max_seconds = duration("ttl_seconds", ttl_seconds), duration("max_seconds", max_seconds)
        approval_id = str(uuid.uuid4())
        db, now = self._tx()
        with closing(db):
            known = {row[0] for row in db.execute("SELECT slot_id FROM slots")}
            unknown = sorted(set(slots) - known)
            if unknown:
                db.execute("ROLLBACK")
                raise ValueError("unknown slots: " + ", ".join(unknown))
            db.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?)",
                       (approval_id, run_id, json.dumps(sorted(set(slots))), now + ttl_seconds, max_seconds,
                        granted_by))
            db.execute("COMMIT")
        return {"approval_id": approval_id, "run_id": run_id, "slots": sorted(set(slots)),
                "expires_at": now + ttl_seconds, "max_seconds": max_seconds, "mode": MODE}

    # --- lease lifecycle --------------------------------------------------------------------
    def claim(self, run_id, slot_id, approval_id, *, lease_seconds=30.0):
        lease_seconds = duration("lease_seconds", lease_seconds)
        db, now = self._tx()
        with closing(db):
            self._sweep(db, now)
            approval = db.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            if approval is None:
                self._refuse(db, now, "claim", "no_approval", "approval does not exist", run_id, slot_id)
            if approval["run_id"] != run_id:
                self._refuse(db, now, "claim", "approval_other_run", "approval names a different run", run_id, slot_id)
            if slot_id not in json.loads(approval["slots"]):
                self._refuse(db, now, "claim", "slot_out_of_scope", "slot is outside the approval", run_id, slot_id)
            if approval["expires_at"] <= now:
                self._refuse(db, now, "claim", "approval_expired", "approval has expired", run_id, slot_id)
            if db.execute("SELECT 1 FROM slots WHERE slot_id = ?", (slot_id,)).fetchone() is None:
                self._refuse(db, now, "claim", "unknown_slot", "slot does not exist", run_id, slot_id)
            held = db.execute("SELECT run_id FROM leases WHERE slot_id = ? AND state = 'active'",
                              (slot_id,)).fetchone()
            if held is not None:
                self._refuse(db, now, "claim", "slot_busy", "slot already has an active lease", run_id, slot_id)
            if db.execute("SELECT 1 FROM leases WHERE run_id = ? AND state = 'active'", (run_id,)).fetchone():
                self._refuse(db, now, "claim", "run_busy", "run already holds an active lease", run_id, slot_id)
            if db.execute("SELECT 1 FROM leases WHERE run_id = ? AND state = 'completed'", (run_id,)).fetchone():
                self._refuse(db, now, "claim", "run_completed", "run already completed", run_id, slot_id)
            fence = db.execute("SELECT fence FROM slots WHERE slot_id = ?", (slot_id,)).fetchone()[0] + 1
            attempt = db.execute("SELECT COALESCE(MAX(attempt), 0) + 1 FROM leases WHERE run_id = ?",
                                 (run_id,)).fetchone()[0]
            lease_id = str(uuid.uuid4())
            db.execute("UPDATE slots SET fence = ? WHERE slot_id = ?", (fence, slot_id))
            db.execute("INSERT INTO leases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL, NULL)",
                       (lease_id, slot_id, run_id, attempt, fence, approval_id, now, now, lease_seconds,
                        now + approval["max_seconds"]))
            db.execute("COMMIT")
        return self.lease(lease_id)

    def _holder(self, db, now, action, lease_id, fence):
        self._sweep(db, now)
        row = db.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        if row is None:
            self._refuse(db, now, action, "unknown_lease", "lease does not exist", fence=fence)
        current = db.execute("SELECT fence FROM slots WHERE slot_id = ?", (row["slot_id"],)).fetchone()[0]
        if fence != row["fence"] or fence != current:
            self._refuse(db, now, action, "stale_fence", "fence is not the slot's current fence",
                         row["run_id"], row["slot_id"], fence)
        if row["state"] != ACTIVE:
            self._refuse(db, now, action, "lease_" + row["state"], f"lease is {row['state']}",
                         row["run_id"], row["slot_id"], fence)
        return row

    def renew(self, lease_id, fence):
        db, now = self._tx()
        with closing(db):
            self._holder(db, now, "renew", lease_id, fence)
            db.execute("UPDATE leases SET renewed_at = ? WHERE lease_id = ?", (now, lease_id))
            db.execute("COMMIT")
        return self.lease(lease_id)

    def complete(self, lease_id, fence):
        """The holder of the current fence ends its attempt; the slot is freed."""
        db, now = self._tx()
        with closing(db):
            self._holder(db, now, "complete", lease_id, fence)
            db.execute("UPDATE leases SET state = 'completed', reason = 'ended', ended_at = ? WHERE lease_id = ?",
                       (now, lease_id))
            db.execute("COMMIT")
        return self.lease(lease_id)

    def cancel(self, run_id, reason="operator_cancel"):
        """Cancel the run's active attempt. Idempotent: no active lease means nothing to cancel."""
        db, now = self._tx()
        with closing(db):
            self._sweep(db, now)
            row = db.execute("SELECT lease_id FROM leases WHERE run_id = ? AND state = 'active'",
                             (run_id,)).fetchone()
            if row is not None:
                db.execute("UPDATE leases SET state = 'cancelled', reason = ?, ended_at = ? WHERE lease_id = ?",
                           (reason, now, row["lease_id"]))
            db.execute("COMMIT")
        return self.lease(row["lease_id"]) if row is not None else None

    # --- reading ----------------------------------------------------------------------------
    def _read(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        return db

    def lease(self, lease_id):
        with closing(self._read()) as db:
            row = db.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        return {**dict(row), "mode": MODE, "adapter": ADAPTER} if row else None

    def attempts(self, run_id):
        with closing(self._read()) as db:
            rows = db.execute("SELECT * FROM leases WHERE run_id = ? ORDER BY attempt", (run_id,)).fetchall()
        return [{**dict(row), "mode": MODE, "adapter": ADAPTER} for row in rows]

    def status(self):
        """Slots and their current holder after sweeping ended leases (a write: it settles timeouts)."""
        db, now = self._tx()
        with closing(db):
            self._sweep(db, now)
            db.execute("COMMIT")
        with closing(self._read()) as db:
            slots = []
            for slot in db.execute("SELECT * FROM slots ORDER BY slot_id"):
                held = db.execute("SELECT run_id, attempt, fence, lease_id FROM leases "
                                  "WHERE slot_id = ? AND state = 'active'", (slot["slot_id"],)).fetchone()
                slots.append({**dict(slot), "holder": dict(held) if held else None})
            refusals = [dict(row) for row in db.execute("SELECT * FROM refusals ORDER BY seq DESC LIMIT 20")]
        return {"mode": MODE, "adapter": ADAPTER, "slots": slots, "recent_refusals": refusals}


def read_snapshot(database, now=None, limit=10):
    """Read-only view for MORI: no sweep is written; overdue leases are shown as they would settle."""
    from pathlib import Path
    path = Path(database)
    if not path.is_file():
        return None
    now = time.time() if now is None else now
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    with closing(db):
        slots = [dict(row) for row in db.execute("SELECT * FROM slots ORDER BY slot_id")]
        # Current holders come from every active lease, never from the bounded recent list.
        active = [dict(row) for row in db.execute("SELECT * FROM leases WHERE state = 'active'")]
        leases = [dict(row) for row in db.execute("SELECT * FROM leases ORDER BY granted_at DESC, rowid DESC LIMIT ?",
                                                  (limit,))]
        refusals = [dict(row) for row in db.execute("SELECT * FROM refusals ORDER BY seq DESC LIMIT ?", (limit,))]

    def settle(lease):
        if lease["state"] == ACTIVE and lease["deadline"] <= now:
            lease["state"], lease["reason"], lease["settled"] = "timeout", "max_seconds", False
        elif lease["state"] == ACTIVE and lease["renewed_at"] + lease["lease_seconds"] <= now:
            lease["state"], lease["reason"], lease["settled"] = "expired", "not_renewed", False
        return lease

    leases = [settle(lease) for lease in leases]
    holders = {lease["slot_id"]: lease for lease in map(settle, active) if lease["state"] == ACTIVE}
    for slot in slots:
        held = holders.get(slot["slot_id"])
        slot["holder"] = {key: held[key] for key in ("run_id", "attempt", "fence", "lease_id")} if held else None
    return {"mode": MODE, "adapter": ADAPTER, "slots": slots, "recent_leases": leases, "recent_refusals": refusals}
