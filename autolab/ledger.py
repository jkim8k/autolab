"""The ledger: one autolab.sqlite with six tables (docs/design.md, ledger). The only place that opens SQLite.

Schema version: PRAGMA user_version (1); every connection turns on foreign_keys = ON and journal_mode = WAL.
Writes are called by autolab.pipeline only (I4). Big bytes are in the store; rows hold addresses.
exp_lock(): one active run per experiment (flock on <home>/locks/<exp_id>.lock; kernel releases when holder dies).

MODULE_VERSION 1.1 (1.1: per-experiment ExpLock via exp_lock/exp_busy to allow parallel experiments)
  Ledger(home)                 IN home folder           OUT ledger (DDL at user_version 1, FK, WAL)
  exp_lock(exp_id)             IN exp_id                OUT ExpLock (LedgerError exp_busy when held)
  add_run / end_run            IN run_id, stage row, columns     OUT one runs row written (pipeline only)
  runs_of / run / reusable_exec IN exp_id / run_id / stage key, tier   OUT row dicts (JSON columns decoded)
  record_conclusion / conclusion IN exp_id, body       OUT aggregate digest / checked body (conclusion_tampered)
  backup(out, store) / verify(out)  IN folder           OUT manifest / {ok, problems}
"""

import fcntl
import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .digest import canonical, digest_of
from .store import Store, audit, file_sha256

MODULE_VERSION = "1.1"

DATABASE = "autolab.sqlite"
SCHEMA_VERSION = 1
BACKUP_SCHEMA = "autolab.backup.v1"
TIERS = ("real", "smoke", "dryrun", "test_double")          # strongest first
FINAL = ("ended", "refused", "residual", "cancelled")        # lost is retried once
DDL = """
CREATE TABLE specs (
  pin TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('runtime','executor','benchmark')),
  digest TEXT NOT NULL UNIQUE,
  body TEXT NOT NULL,
  files TEXT NOT NULL,
  registered_at REAL NOT NULL);
CREATE TABLE experiments (
  exp_id TEXT PRIMARY KEY,
  plan_digest TEXT NOT NULL UNIQUE,
  plan TEXT NOT NULL,
  granted_by TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('running','stopped','done')),
  created_at REAL NOT NULL);
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  exp_id TEXT NOT NULL REFERENCES experiments(exp_id),
  slot TEXT NOT NULL,
  stage TEXT NOT NULL CHECK (stage IN ('exec','eval')),
  evaluator TEXT NOT NULL DEFAULT '',
  phase TEXT NOT NULL DEFAULT '' CHECK (phase IN ('','before','after')),
  attempt INTEGER NOT NULL CHECK (attempt >= 1),
  stage_key TEXT NOT NULL,
  composition_digest TEXT NOT NULL,
  input_run TEXT REFERENCES runs(run_id),
  state TEXT NOT NULL CHECK (state IN ('running','ended','refused','lost','residual','cancelled')),
  refusal TEXT,
  binding TEXT,
  mode TEXT CHECK (mode IN ('real','test-double')),
  tier TEXT CHECK (tier IN ('real','smoke','dryrun','test_double')),
  job_digest TEXT,
  environment TEXT,
  exit_code INTEGER,
  timed_out INTEGER CHECK (timed_out IN (0,1)),
  outputs TEXT,
  evidence_digest TEXT,
  metrics TEXT,
  launch TEXT CHECK (launch IN ('refused','started','timeout','crashed')),
  collection TEXT CHECK (collection IN ('pending','partial','collected')),
  task TEXT CHECK (task IN ('success','failure','unknown')),
  official TEXT CHECK (official IN ('success','failure','uncertain','not_judged')),
  intervention TEXT CHECK (intervention IN ('armed','not_triggered','applied','observed','released')),
  started_at REAL NOT NULL,
  ended_at REAL,
  UNIQUE (exp_id, slot, stage, evaluator, phase, attempt));
CREATE INDEX runs_stage_key ON runs(stage_key);
CREATE TABLE artifacts (
  sha256 TEXT PRIMARY KEY,
  size INTEGER NOT NULL CHECK (size >= 0),
  run_id TEXT REFERENCES runs(run_id),
  created_at REAL NOT NULL);
CREATE TABLE conclusions (
  exp_id TEXT PRIMARY KEY REFERENCES experiments(exp_id),
  body TEXT NOT NULL,
  aggregate_digest TEXT NOT NULL,
  recorded_at REAL NOT NULL);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  actor TEXT NOT NULL,
  kind TEXT NOT NULL,
  exp_id TEXT REFERENCES experiments(exp_id),
  run_id TEXT REFERENCES runs(run_id),
  detail TEXT NOT NULL DEFAULT '{}');
"""
JSON_COLUMNS = ("binding", "environment", "outputs", "metrics")


class LedgerError(RuntimeError):
    def __init__(self, reason, message=None):
        self.reason = reason
        super().__init__(f"{reason}: {message}" if message else reason)


def weakest(*tiers):
    return max((t for t in tiers if t), key=TIERS.index)


def connect(path, read_only=False, writer=True):
    """A connection with foreign_keys = ON; a writer also sets journal_mode = WAL (readers never take a lock)."""
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True) if read_only else \
        sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if writer and not read_only:
        db.execute("PRAGMA journal_mode = WAL")
    return db


class ExpLock:
    """flock on <home>/locks/<exp_id>.lock, held by one run of that experiment (in this thread or another)."""

    def __init__(self, home, exp_id):
        if not isinstance(exp_id, str) or not exp_id or "/" in exp_id or "\\" in exp_id or ".." in exp_id:
            raise LedgerError("bad_exp_id", repr(exp_id))
        self.exp_id, self.path, self.handle = exp_id, Path(home) / "locks" / f"{exp_id}.lock", None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            holder = handle.read().strip()
            handle.close()
            raise LedgerError("exp_busy", f"experiment {self.exp_id} is already running ({holder or 'unknown'})")
        except BaseException:
            handle.close()
            raise
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"pid": os.getpid(), "exp_id": self.exp_id, "started_at": time.time()}))
        handle.flush()
        self.handle = handle
        return self

    def release(self):
        if self.handle:
            self.handle.close()
            self.handle = None


class Ledger:
    def __init__(self, home, clock=time.time, read_only=False):
        self.home = Path(home)
        self.path = self.home / DATABASE
        self.clock, self.read_only = clock, read_only
        if read_only:
            self._check(connect(self.path, True))
            return
        self.home.mkdir(parents=True, exist_ok=True)
        db = connect(self.path)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0 and not db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                db.executescript(DDL)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._check(db)
        finally:
            db.close()

    @staticmethod
    def _check(db):
        found = db.execute("PRAGMA user_version").fetchone()[0]
        db.close()
        if found != SCHEMA_VERSION:
            raise LedgerError("schema_version", f"ledger schema_version {found}, this AutoLab knows {SCHEMA_VERSION}")

    @contextmanager
    def tx(self):
        db = connect(self.path, self.read_only)
        try:
            if not self.read_only:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if not self.read_only:
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @contextmanager
    def read(self):
        """A plain WAL read: no BEGIN IMMEDIATE, so a writer holding the lock never blocks it (docs/design.md, ledger)."""
        db = connect(self.path, self.read_only, writer=False)
        try:
            yield db
        finally:
            db.close()

    def rows(self, sql, args=()):
        with self.read() as db:
            return [_row(r) for r in db.execute(sql, args).fetchall()]

    def exp_lock(self, exp_id):
        return ExpLock(self.home, exp_id).acquire()

    # --- writes (pipeline only) ---------------------------------------------------------------------------
    def event(self, actor, kind, exp_id=None, run_id=None, **detail):
        with self.tx() as db:
            db.execute("INSERT INTO events (at, actor, kind, exp_id, run_id, detail) VALUES (?, ?, ?, ?, ?, ?)",
                       (self.clock(), actor, kind, exp_id, run_id, json.dumps(detail, sort_keys=True, default=str)))

    def put_spec(self, pin, kind, digest, body, files):
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO specs VALUES (?, ?, ?, ?, ?, ?)",
                       (pin, kind, digest, canonical(body).decode(), canonical(files).decode(), self.clock()))
            row = db.execute("SELECT digest FROM specs WHERE pin = ?", (pin,)).fetchone()
        if row["digest"] != digest:
            raise LedgerError("pin_conflict", f"{pin} is registered with other content; bump its version")

    def lock_experiment(self, exp_id, plan_digest, plan, granted_by):
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO experiments VALUES (?, ?, ?, ?, 'running', ?)",
                       (exp_id, plan_digest, canonical(plan).decode(), granted_by, self.clock()))
            db.execute("UPDATE experiments SET state = 'running' WHERE exp_id = ? AND state = 'stopped'", (exp_id,))

    def set_experiment(self, exp_id, state):
        with self.tx() as db:
            db.execute("UPDATE experiments SET state = ? WHERE exp_id = ? AND state != 'done'", (state, exp_id))

    def add_run(self, run_id, exp_id, stage, state, **fields):
        """A new runs row: running at the started line, or already final (refused)."""
        values = {"run_id": run_id, "exp_id": exp_id, "state": state, "started_at": self.clock(),
                  **{k: stage[k] for k in ("slot", "stage", "evaluator", "phase", "attempt", "stage_key",
                                           "composition_digest", "input_run")}, **fields}
        if state != "running":
            values.setdefault("ended_at", values["started_at"])
        self._insert(values)

    def end_run(self, run_id, **fields):
        fields.setdefault("ended_at", self.clock())
        names = sorted(fields)
        with self.tx() as db:
            done = db.execute(f"UPDATE runs SET {', '.join(f'{n} = ?' for n in names)} WHERE run_id = ? AND "
                              "state = 'running'", [_cell(n, fields[n]) for n in names] + [run_id]).rowcount
        if done != 1:
            raise LedgerError("not_running", f"run {run_id} is not running")

    def add_artifacts(self, run_id, items):
        with self.tx() as db:
            for item in items:
                db.execute("INSERT OR IGNORE INTO artifacts VALUES (?, ?, ?, ?)",
                           (item["sha256"], item["size"], run_id, self.clock()))

    def _insert(self, values):
        names = sorted(values)
        with self.tx() as db:
            db.execute(f"INSERT INTO runs ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                       [_cell(n, values[n]) for n in names])

    def record_conclusion(self, exp_id, body):
        aggregate = self._aggregate(exp_id, body)
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO conclusions VALUES (?, ?, ?, ?)",
                       (exp_id, canonical(body).decode(), aggregate, self.clock()))
            row = db.execute("SELECT aggregate_digest FROM conclusions WHERE exp_id = ?", (exp_id,)).fetchone()
            if row["aggregate_digest"] != aggregate:
                raise LedgerError("conclusion_exists", "the experiment already has another conclusion")
            db.execute("UPDATE experiments SET state = 'done' WHERE exp_id = ?", (exp_id,))
        return aggregate

    # --- reads --------------------------------------------------------------------------------------------
    def spec(self, pin):
        found = self.rows("SELECT * FROM specs WHERE pin = ?", (pin,))
        return found[0] if found else None

    def experiment(self, exp_id):
        found = self.rows("SELECT * FROM experiments WHERE exp_id = ?", (exp_id,))
        if not found:
            raise LedgerError("unknown_experiment", exp_id)
        return {**found[0], "plan": json.loads(found[0]["plan"])}

    def run(self, run_id):
        found = self.rows("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        if not found:
            raise LedgerError("unknown_run", run_id)
        return found[0]

    def runs_of(self, exp_id):
        return self.rows("SELECT * FROM runs WHERE exp_id = ? ORDER BY started_at, rowid", (exp_id,))

    def running(self):
        return self.rows("SELECT * FROM runs WHERE state = 'running'")

    def reusable_exec(self, stage_key, tier):
        """A sealed, clean exec of this stage key with at least this tier (the newest)."""
        rows = self.rows("SELECT * FROM runs WHERE stage = 'exec' AND stage_key = ? AND state = 'ended' AND "
                         "exit_code = 0 AND timed_out = 0 AND evidence_digest IS NOT NULL AND collection = "
                         "'collected' ORDER BY ended_at DESC", (stage_key,))
        return [r for r in rows if TIERS.index(r["tier"]) <= TIERS.index(tier)]

    def events(self, exp_id=None, run_id=None, limit=200):
        where, args = [], []
        for name, value in (("exp_id", exp_id), ("run_id", run_id)):
            if value:
                where.append(f"{name} = ?")
                args.append(value)
        sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "")
        return [{**e, "detail": json.loads(e["detail"])}
                for e in self.rows(sql + " ORDER BY seq DESC LIMIT ?", (*args, limit))][::-1]

    def _aggregate(self, exp_id, body):
        """Digest of the conclusion body and of what the runs it names say now (verdicts and evidence)."""
        names = sorted(body.get("run_ids") or [])
        found = {r["run_id"]: r for r in self.rows(
            f"SELECT run_id, official, evidence_digest, metrics FROM runs WHERE run_id IN "
            f"({', '.join('?' for _ in names)})", names)} if names else {}
        return digest_of({"body": body, "runs": [[n, *(lambda r: [r.get("official"), r.get("evidence_digest"),
                                                                   r.get("metrics")])(found.get(n, {}))]
                                                  for n in names]})

    def conclusion(self, exp_id):
        """The recorded conclusion, checked; a changed body or changed run verdicts raise conclusion_tampered."""
        found = self.rows("SELECT * FROM conclusions WHERE exp_id = ?", (exp_id,))
        if not found:
            return None
        try:
            body = json.loads(found[0]["body"])
        except ValueError:
            raise LedgerError("conclusion_tampered", f"conclusion of {exp_id} is not JSON")
        if body.get("exp_id") != exp_id or self._aggregate(exp_id, body) != found[0]["aggregate_digest"]:
            raise LedgerError("conclusion_tampered", f"conclusion of {exp_id} does not match its aggregate digest")
        return {**body, "aggregate_digest": found[0]["aggregate_digest"]}

    def conclusion_problems(self):
        problems = []
        for row in self.rows("SELECT exp_id FROM conclusions ORDER BY exp_id"):
            try:
                self.conclusion(row["exp_id"])
            except LedgerError as error:
                problems.append(str(error))
        return problems

    # --- backup and verify (r1: here, so SQLite is opened in this file only) -----------------------------
    def backup(self, out, store, with_artifacts=False):
        """A consistent copy of the ledger (SQLite backup API) and manifest.json listing every address the
        ledger refers to (run artifacts, outputs, spec files), read from the copy itself."""
        out = Path(out)
        out.mkdir(parents=True)                                  # refuses an existing directory
        source, copy = sqlite3.connect(self.path), sqlite3.connect(out / DATABASE)
        try:
            source.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
            addresses = {(r[0], r[1]) for r in copy.execute("SELECT sha256, size FROM artifacts")}
            for (files,) in copy.execute("SELECT files FROM specs"):
                addresses |= {(i["sha256"], i["size"]) for i in json.loads(files)}
            for (outputs,) in copy.execute("SELECT outputs FROM runs WHERE outputs IS NOT NULL"):
                addresses |= {(f["sha256"], f["size"]) for f in json.loads(outputs)["files"]}
        finally:
            copy.close()
            source.close()
        target = Store(out / "artifacts")
        entries = []
        for sha, size in sorted(addresses):
            if with_artifacts:
                if not store.verify(sha, size):
                    raise LedgerError("backup_incomplete", f"artifact {sha} is missing or changed")
                target.path(sha).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(store.path(sha), target.path(sha))
            entries.append({"sha256": sha, "size": size, "included": with_artifacts})
        body = {"schema": BACKUP_SCHEMA, "schema_version": SCHEMA_VERSION, "artifacts": entries,
                "ledger": {"sha256": file_sha256(out / DATABASE), "size": (out / DATABASE).stat().st_size}}
        manifest = {**body, "manifest_digest": digest_of(body)}
        (out / "manifest.json").write_bytes(canonical(manifest))
        return manifest


def verify(out):
    """Every digest of a backup matches; the copy passes integrity and FK checks, its conclusions are intact and
    (with artifacts) every sealed run of the copy audits against the copied bytes."""
    out, problems = Path(out), []
    try:
        manifest = json.loads((out / "manifest.json").read_bytes())
    except (OSError, ValueError):
        return {"ok": False, "problems": ["manifest.json is missing or unreadable"]}
    body = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    if manifest.get("schema") != BACKUP_SCHEMA or manifest.get("manifest_digest") != digest_of(body):
        problems.append("manifest digest mismatch")
    copy = out / DATABASE
    if not copy.is_file() or file_sha256(copy) != manifest.get("ledger", {}).get("sha256"):
        return {"ok": False, "problems": problems + ["ledger copy does not match the manifest"]}
    db = connect(copy, read_only=True)
    try:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute(
                "PRAGMA foreign_key_check").fetchall():
            problems.append("ledger copy fails integrity or foreign key checks")
    finally:
        db.close()
    ledger, store = Ledger(out, read_only=True), Store(out / "artifacts")
    problems += ledger.conclusion_problems()
    included = [e for e in manifest.get("artifacts", []) if e.get("included")]
    problems += [f"artifact {e['sha256']} does not match" for e in included if not store.verify(e["sha256"], e["size"])]
    if included and not problems:
        for row in ledger.rows("SELECT run_id, outputs FROM runs WHERE outputs IS NOT NULL"):
            if not audit(store, row["outputs"]):
                problems.append(f"run {row['run_id']}: evidence does not audit")
    return {"ok": not problems, "problems": problems, "artifacts_included": len(included)}


def _cell(name, value):
    return canonical(value).decode() if name in JSON_COLUMNS and value is not None else value


def _row(row):
    out = dict(row)
    for name in JSON_COLUMNS:
        if out.get(name) is not None:
            out[name] = json.loads(out[name])
    return out
