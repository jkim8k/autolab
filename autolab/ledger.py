"""The ledger: one autolab.sqlite with six tables (only file that opens SQLite; pipeline-only writes, I4).

MODULE_VERSION 1.5 (1.4: atomic DDL tx, RO LOCK_SH; 1.5: refuse_if_stopped lock_experiment, RO backup source)
"""

import fcntl
import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .digest import canonical, check_sealed, digest_of
from .store import Store, StoreError, audit, file_sha256

MODULE_VERSION = "1.6"
DB_ERROR = sqlite3.Error
DATABASE = "autolab.sqlite"
SCHEMA_VERSION = 1
BACKUP_SCHEMA = "autolab.backup.v1"
TIERS = ("real", "smoke", "dryrun", "test_double")
FINAL = ("ended", "refused", "residual", "cancelled")
JSON_COLUMNS = ("binding", "environment", "outputs", "metrics")

DDL = """
CREATE TABLE specs (
  pin TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('runtime','executor','benchmark')),
  digest TEXT NOT NULL UNIQUE,
  body TEXT NOT NULL,
  files TEXT NOT NULL,
  registered_at REAL NOT NULL
);
CREATE TABLE experiments (
  exp_id TEXT PRIMARY KEY,
  plan_digest TEXT NOT NULL UNIQUE,
  plan TEXT NOT NULL,
  granted_by TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('running','stopped','done')),
  created_at REAL NOT NULL
);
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
  UNIQUE (exp_id, slot, stage, evaluator, phase, attempt)
);
CREATE INDEX runs_stage_key ON runs(stage_key);
CREATE TABLE artifacts (
  sha256 TEXT PRIMARY KEY,
  size INTEGER NOT NULL CHECK (size >= 0),
  run_id TEXT REFERENCES runs(run_id),
  created_at REAL NOT NULL
);
CREATE TABLE conclusions (
  exp_id TEXT PRIMARY KEY REFERENCES experiments(exp_id),
  body TEXT NOT NULL,
  aggregate_digest TEXT NOT NULL,
  recorded_at REAL NOT NULL
);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  actor TEXT NOT NULL,
  kind TEXT NOT NULL,
  exp_id TEXT REFERENCES experiments(exp_id),
  run_id TEXT REFERENCES runs(run_id),
  detail TEXT NOT NULL DEFAULT '{}'
);
"""


class LedgerError(RuntimeError):
    def __init__(self, reason, message=None):
        self.reason = reason
        super().__init__(f"{reason}: {message}" if message else reason)


def weakest(*tiers):
    return max((tier for tier in tiers if tier), key=TIERS.index)


def connect(path, read_only=False, writer=True):
    if read_only:
        db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    else:
        db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if writer and not read_only:
        db.execute("PRAGMA journal_mode = WAL")
    return db


class ExpLock:
    def __init__(self, home, exp_id):
        if (
            not isinstance(exp_id, str)
            or not exp_id
            or "/" in exp_id
            or "\\" in exp_id
            or ".." in exp_id
            or "\x00" in exp_id
        ):
            raise LedgerError("bad_exp_id", repr(exp_id))
        self.exp_id = exp_id
        self.path = Path(home) / "locks" / f"{exp_id}.lock"
        self.handle = None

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
    def __init__(self, home, clock=time.time, read_only=False, allow_missing=False):
        self.home = Path(home)
        self.clock = clock
        self.read_only = read_only
        self.allow_missing = bool(allow_missing and read_only)
        self.path = self.home / DATABASE
        self._checked_ino = None
        if read_only:
            if self.allow_missing and not self.path.is_file():
                return
            self._ensure_ready()
            return
        self.home.mkdir(parents=True, exist_ok=True)
        db = connect(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                user_ver = db.execute("PRAGMA user_version").fetchone()[0]
                tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                if user_ver == 0 and not tables:
                    for stmt in DDL.split(";"):
                        if stmt.strip():
                            db.execute(stmt)
                    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            self._check(db)
        finally:
            db.close()

    def exists(self):
        return self.path.is_file()

    def _ensure_ready(self):
        ino = self.path.stat().st_ino if self.path.is_file() else None
        if ino is not None and self._checked_ino == ino:
            return
        self._check(connect(self.path, True))
        self._checked_ino = ino

    @staticmethod
    def _check(db):
        try:
            found = db.execute("PRAGMA user_version").fetchone()[0]
        finally:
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
        if self.read_only:
            self._ensure_ready()
        db = connect(self.path, self.read_only, writer=False)
        try:
            yield db
        finally:
            db.close()

    def rows(self, sql, args=()):
        if self.allow_missing and not self.path.is_file():
            self._checked_ino = None
            return []
        with self.read() as db:
            return [_row(row) for row in db.execute(sql, args).fetchall()]

    def _one(self, sql, args, missing_reason, ident):
        found = self.rows(sql, args)
        if not found:
            raise LedgerError(missing_reason, ident)
        return found[0]

    def exp_lock(self, exp_id):
        return ExpLock(self.home, exp_id).acquire()

    def exp_lock_holder(self, exp_id):
        if (
            not isinstance(exp_id, str)
            or not exp_id
            or "/" in exp_id
            or "\\" in exp_id
            or ".." in exp_id
            or "\x00" in exp_id
        ):
            return None
        path = self.home / "locks" / f"{exp_id}.lock"
        if not path.is_file():
            return None
        handle = open(path, "r", encoding="utf-8")
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                raw = handle.read().strip()
                try:
                    parsed = json.loads(raw) if raw else {}
                    if not isinstance(parsed, dict):
                        parsed = {"raw": raw}
                    return {**parsed, "locked": True, "alive": True}
                except ValueError:
                    return {"locked": True, "alive": True, "raw": raw}
            fcntl.flock(handle, fcntl.LOCK_UN)
            return None
        finally:
            handle.close()

    def spec(self, pin):
        found = self.rows("SELECT * FROM specs WHERE pin = ?", (pin,))
        return found[0] if found else None

    def run(self, run_id):
        return self._one("SELECT * FROM runs WHERE run_id = ?", (run_id,), "unknown_run", run_id)

    def runs_of(self, exp_id):
        return self.rows("SELECT * FROM runs WHERE exp_id = ? ORDER BY started_at, rowid", (exp_id,))

    def running(self):
        return self.rows("SELECT * FROM runs WHERE state = 'running'")

    def event(self, actor, kind, exp_id=None, run_id=None, **detail):
        sql = "INSERT INTO events (at, actor, kind, exp_id, run_id, detail) VALUES (?, ?, ?, ?, ?, ?)"
        payload = json.dumps(detail, sort_keys=True, default=str)
        with self.tx() as db:
            db.execute(sql, (self.clock(), actor, kind, exp_id, run_id, payload))

    def put_spec(self, pin, kind, digest, body, files):
        sql = "INSERT OR IGNORE INTO specs VALUES (?, ?, ?, ?, ?, ?)"
        with self.tx() as db:
            db.execute(sql, (pin, kind, digest, canonical(body).decode(), canonical(files).decode(), self.clock()))
            row = db.execute("SELECT digest FROM specs WHERE pin = ?", (pin,)).fetchone()
        if row["digest"] != digest:
            raise LedgerError("pin_conflict", f"{pin} is registered with other content; bump its version")

    def lock_experiment(self, exp_id, plan_digest, plan, granted_by, *, refuse_if_stopped=False):
        with self.tx() as db:
            if refuse_if_stopped:
                row = db.execute("SELECT state FROM experiments WHERE exp_id = ?", (exp_id,)).fetchone()
                if row is not None and row["state"] == "stopped":
                    raise LedgerError("experiment_stopped", f"experiment {exp_id} was explicitly stopped")
            db.execute(
                "INSERT OR IGNORE INTO experiments VALUES (?, ?, ?, ?, 'running', ?)",
                (exp_id, plan_digest, canonical(plan).decode(), granted_by, self.clock()),
            )
            if not refuse_if_stopped:
                db.execute("UPDATE experiments SET state = 'running' WHERE exp_id = ? AND state = 'stopped'", (exp_id,))

    def set_experiment(self, exp_id, state):
        with self.tx() as db:
            db.execute("UPDATE experiments SET state = ? WHERE exp_id = ? AND state != 'done'", (state, exp_id))

    def add_run(self, run_id, exp_id, stage, state, **fields):
        stage_keys = (
            "slot",
            "stage",
            "evaluator",
            "phase",
            "attempt",
            "stage_key",
            "composition_digest",
            "input_run",
        )
        vals = {
            "run_id": run_id,
            "exp_id": exp_id,
            "state": state,
            "started_at": self.clock(),
            **{key: stage[key] for key in stage_keys},
            **fields,
        }
        if state != "running":
            vals.setdefault("ended_at", vals["started_at"])
        names = sorted(vals)
        placeholders = ", ".join("?" for _ in names)
        sql = f"INSERT INTO runs ({', '.join(names)}) VALUES ({placeholders})"
        with self.tx() as db:
            db.execute(sql, [_cell(name, vals[name]) for name in names])

    def end_run(self, run_id, **fields):
        fields.setdefault("ended_at", self.clock())
        names = sorted(fields)
        assignments = ", ".join(f"{name} = ?" for name in names)
        sql = f"UPDATE runs SET {assignments} WHERE run_id = ? AND state = 'running'"
        with self.tx() as db:
            done = db.execute(sql, [_cell(name, fields[name]) for name in names] + [run_id]).rowcount
        if done != 1:
            raise LedgerError("not_running", f"run {run_id} is not running")

    def add_artifacts(self, run_id, items):
        with self.tx() as db:
            for item in items:
                db.execute(
                    "INSERT OR IGNORE INTO artifacts VALUES (?, ?, ?, ?)",
                    (item["sha256"], item["size"], run_id, self.clock()),
                )

    def record_conclusion(self, exp_id, body):
        aggregate = self._aggregate(exp_id, body)
        with self.tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO conclusions VALUES (?, ?, ?, ?)",
                (exp_id, canonical(body).decode(), aggregate, self.clock()),
            )
            saved = db.execute("SELECT aggregate_digest FROM conclusions WHERE exp_id = ?", (exp_id,)).fetchone()
            if saved["aggregate_digest"] != aggregate:
                raise LedgerError("conclusion_exists", "the experiment already has another conclusion")
            db.execute("UPDATE experiments SET state = 'done' WHERE exp_id = ?", (exp_id,))
        return aggregate

    def experiment(self, exp_id):
        row = self._one("SELECT * FROM experiments WHERE exp_id = ?", (exp_id,), "unknown_experiment", exp_id)
        return {**row, "plan": json.loads(row["plan"])}

    def reusable_exec(self, stage_key, tier):
        sql = (
            "SELECT * FROM runs WHERE stage = 'exec' AND stage_key = ? AND state = 'ended' "
            "AND exit_code = 0 AND timed_out = 0 AND evidence_digest IS NOT NULL "
            "AND collection = 'collected' ORDER BY ended_at DESC"
        )
        rows = self.rows(sql, (stage_key,))
        return [row for row in rows if TIERS.index(row["tier"]) <= TIERS.index(tier)]

    def events(self, exp_id=None, run_id=None, limit=200):
        pairs = [(key, val) for key, val in (("exp_id", exp_id), ("run_id", run_id)) if val]
        where = " WHERE " + " AND ".join(f"{key} = ?" for key, _ in pairs) if pairs else ""
        sql = f"SELECT * FROM events{where} ORDER BY seq DESC LIMIT ?"
        args = (*[val for _, val in pairs], limit)
        return [{**event, "detail": json.loads(event["detail"])} for event in self.rows(sql, args)][::-1]

    def events_all(self, exp_id=None, run_id=None, kind=None, after_seq=0):
        clauses, args = ["seq > ?"], [int(after_seq or 0)]
        for key, val in (("exp_id", exp_id), ("run_id", run_id), ("kind", kind)):
            if val is not None:
                clauses.append(f"{key} = ?")
                args.append(val)
        sql = f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY seq ASC"
        return [{**event, "detail": json.loads(event["detail"])} for event in self.rows(sql, args)]

    def find_request(self, request_id):
        if not request_id:
            return None
        found = None
        for ev in self.events_all(kind="request_submitted"):
            if ev["detail"].get("request_id") == request_id:
                found = {**ev["detail"], "exp_id": ev["exp_id"] or ev["detail"].get("exp_id"), "seq": ev["seq"]}
                break
        if found is None:
            return None
        job_id = found.get("job_id")
        for kind in ("request_started", "job_finished"):
            for ev in self.events_all(kind=kind):
                det = ev["detail"]
                if det.get("request_id") == request_id or (job_id and det.get("job_id") == job_id):
                    found.update({k: v for k, v in det.items() if v is not None})
                    if kind == "job_finished":
                        found["finished"] = True
        return found

    def claim_request(self, request_id, actor, exp_id, detail):
        sql_sel = "SELECT seq, exp_id, detail FROM events WHERE kind = 'request_submitted' ORDER BY seq ASC"
        sql_ins = "INSERT INTO events (at, actor, kind, exp_id, run_id, detail) VALUES (?, ?, ?, ?, ?, ?)"
        merged = {**(detail or {}), "request_id": request_id, "exp_id": exp_id}
        with self.tx() as db:
            for row in db.execute(sql_sel).fetchall():
                doc = json.loads(row["detail"])
                if doc.get("request_id") == request_id:
                    return {**doc, "exp_id": row["exp_id"] or doc.get("exp_id"), "seq": row["seq"]}, True
            has_exp = bool(exp_id and db.execute("SELECT 1 FROM experiments WHERE exp_id = ?", (exp_id,)).fetchone())
            cur = db.execute(
                sql_ins,
                (
                    self.clock(), actor, "request_submitted", exp_id if has_exp else None, None,
                    json.dumps(merged, sort_keys=True, default=str),
                ),
            )
            return {**merged, "seq": cur.lastrowid}, False

    def record_job_finished(self, job_id, actor, exp_id, detail):
        sql_sel = "SELECT seq, detail FROM events WHERE kind = 'job_finished' ORDER BY seq ASC"
        sql_ins = "INSERT INTO events (at, actor, kind, exp_id, run_id, detail) VALUES (?, ?, ?, ?, ?, ?)"
        payload = {**(detail or {}), "job_id": job_id, "exp_id": exp_id}
        with self.tx() as db:
            for row in db.execute(sql_sel).fetchall():
                doc = json.loads(row["detail"])
                if doc.get("job_id") == job_id:
                    return False
            has_exp = bool(exp_id and db.execute("SELECT 1 FROM experiments WHERE exp_id = ?", (exp_id,)).fetchone())
            db.execute(
                sql_ins,
                (
                    self.clock(), actor, "job_finished", exp_id if has_exp else None, None,
                    json.dumps(payload, sort_keys=True, default=str),
                ),
            )
            return True

    def _aggregate(self, exp_id, body):
        cols = (
            "run_id, stage, state, tier, input_run, stage_key, composition_digest, "
            "exit_code, timed_out, collection, official, intervention, evidence_digest, metrics"
        )
        names = sorted(body.get("run_ids") or [])
        found = {}
        if names:
            placeholders = ", ".join("?" for _ in names)
            for row in self.rows(f"SELECT {cols} FROM runs WHERE run_id IN ({placeholders})", names):
                found[row["run_id"]] = row
            upstream = sorted({
                r["input_run"] for r in found.values() if r.get("input_run") and r["input_run"] not in found
            })
            if upstream:
                up_ph = ", ".join("?" for _ in upstream)
                for row in self.rows(f"SELECT {cols} FROM runs WHERE run_id IN ({up_ph})", upstream):
                    found[row["run_id"]] = row
        all_ids = sorted(set(names) | set(found))
        run_tuples = [
            [
                rid,
                found.get(rid, {}).get("stage"),
                found.get(rid, {}).get("state"),
                found.get(rid, {}).get("tier"),
                found.get(rid, {}).get("input_run"),
                found.get(rid, {}).get("stage_key"),
                found.get(rid, {}).get("composition_digest"),
                found.get(rid, {}).get("exit_code"),
                found.get(rid, {}).get("timed_out"),
                found.get(rid, {}).get("collection"),
                found.get(rid, {}).get("official"),
                found.get(rid, {}).get("intervention"),
                found.get(rid, {}).get("evidence_digest"),
                found.get(rid, {}).get("metrics"),
            ]
            for rid in all_ids
        ]
        return digest_of({"body": body, "runs": run_tuples})

    def conclusion(self, exp_id):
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
            except LedgerError as err:
                problems.append(str(err))
        return problems

    def backup(self, out, store, with_artifacts=False):
        if not self.path.is_file():
            raise LedgerError("missing_ledger", f"ledger not found: {self.path}")
        out = Path(out)
        out.mkdir(parents=True)
        try:
            source = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
            copy = sqlite3.connect(out / DATABASE)
            try:
                source.backup(copy)
                copy.execute("PRAGMA journal_mode = DELETE")
                addresses = {(row[0], row[1]) for row in copy.execute("SELECT sha256, size FROM artifacts")}
                for (files_json,) in copy.execute("SELECT files FROM specs"):
                    addresses |= {(item["sha256"], item["size"]) for item in json.loads(files_json)}
                for (outputs_json,) in copy.execute("SELECT outputs FROM runs WHERE outputs IS NOT NULL"):
                    addresses |= {(item["sha256"], item["size"]) for item in json.loads(outputs_json)["files"]}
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
            db_copy = out / DATABASE
            body = {
                "schema": BACKUP_SCHEMA,
                "schema_version": SCHEMA_VERSION,
                "artifacts": entries,
                "ledger": {"sha256": file_sha256(db_copy), "size": db_copy.stat().st_size},
            }
            manifest = {**body, "manifest_digest": digest_of(body)}
            (out / "manifest.json").write_bytes(canonical(manifest))
            return manifest
        except BaseException:
            shutil.rmtree(out, ignore_errors=True)
            raise


def _reject_constant(name):
    raise ValueError(f"non-standard JSON constant {name!r}")


def verify(out):
    out = Path(out)
    problems = []
    try:
        manifest = json.loads((out / "manifest.json").read_bytes(), parse_constant=_reject_constant)
    except (OSError, ValueError):
        return {"ok": False, "problems": ["manifest.json is missing or unreadable"]}
    if not isinstance(manifest, dict):
        return {"ok": False, "problems": ["manifest.json must be a JSON object"]}
    unsigned = {key: val for key, val in manifest.items() if key != "manifest_digest"}
    if manifest.get("schema") != BACKUP_SCHEMA or manifest.get("manifest_digest") != digest_of(unsigned):
        problems.append("manifest digest mismatch")
    ledger_meta = manifest.get("ledger")
    copy = out / DATABASE
    if not isinstance(ledger_meta, dict) or not copy.is_file() or file_sha256(copy) != ledger_meta.get("sha256"):
        return {"ok": False, "problems": problems + ["ledger copy does not match the manifest"]}
    raw_arts = manifest.get("artifacts")
    if not isinstance(raw_arts, list):
        return {"ok": False, "problems": problems + ["manifest.artifacts must be a list"]}
    included = []
    for idx, entry in enumerate(raw_arts):
        if not isinstance(entry, dict):
            return {"ok": False, "problems": problems + [f"manifest.artifacts[{idx}] must be an object"]}
        if entry.get("included"):
            sha, sz = entry.get("sha256"), entry.get("size")
            if not isinstance(sha, str) or isinstance(sz, bool) or not isinstance(sz, int) or sz < 0:
                return {"ok": False, "problems": problems + [f"manifest.artifacts[{idx}] invalid sha256/size"]}
            included.append(entry)
    try:
        db = connect(copy, read_only=True)
        try:
            integrity_ok = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
            if not integrity_ok or fk_errors:
                problems.append("ledger copy fails integrity or foreign key checks")
        finally:
            db.close()
        ledger = Ledger(out, read_only=True)
        store = Store(out / "artifacts")
        problems += ledger.conclusion_problems()
        problems += [
            f"artifact {entry['sha256']} does not match"
            for entry in included
            if not store.verify(entry["sha256"], entry["size"])
        ]
        for row in ledger.rows("SELECT run_id, outputs, evidence_digest FROM runs WHERE outputs IS NOT NULL"):
            out_doc = row["outputs"]
            if (
                not isinstance(out_doc, dict)
                or not check_sealed(out_doc, "evidence_digest")
                or out_doc.get("run_id") != row["run_id"]
                or out_doc.get("evidence_digest") != row["evidence_digest"]
            ):
                problems.append(f"run {row['run_id']}: outputs seal mismatch")
            elif included and not audit(store, out_doc):
                problems.append(f"run {row['run_id']}: evidence does not audit")
    except (sqlite3.Error, LedgerError, StoreError, ValueError, KeyError, TypeError) as err:
        problems.append(f"ledger verification failed: {err}")
    return {"ok": not problems, "problems": problems, "artifacts_included": len(included)}


def _cell(name, value):
    if name in JSON_COLUMNS and value is not None:
        return canonical(value).decode()
    return value


def _row(row):
    out = dict(row)
    for name in JSON_COLUMNS:
        if out.get(name) is not None:
            out[name] = json.loads(out[name])
    return out
