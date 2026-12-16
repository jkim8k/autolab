"""Local run state and an atomic evidence seal for the CPU edition."""

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path, PurePosixPath

from .composition import canonical, digest_bytes


class RunError(RuntimeError):
    pass


def verify_digest(record, key):
    body = {name: value for name, value in record.items() if name != key}
    if record.get(key) != digest_bytes(canonical(body)):
        raise RunError(f"record digest mismatch: {key}")


class LocalRuns:
    def __init__(self, database, *, read_only=False):
        self.database = database
        self.read_only = read_only
        if read_only:
            return
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, study TEXT NOT NULL, slot TEXT NOT NULL,
                    spec BLOB NOT NULL, runner BLOB, listing BLOB, manifest BLOB, verdict BLOB,
                    UNIQUE(study, slot)
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL, path TEXT NOT NULL, contents BLOB NOT NULL,
                    PRIMARY KEY (run_id, path)
                );
                CREATE TABLE IF NOT EXISTS collection_issues (
                    run_id TEXT PRIMARY KEY, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_modes (
                    run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, adapter TEXT NOT NULL
                );
            """)

    def _connect(self):
        db = (sqlite3.connect(f"{Path(self.database).resolve().as_uri()}?mode=ro", uri=True)
              if self.read_only else sqlite3.connect(self.database))
        db.row_factory = sqlite3.Row
        return db

    def _run(self, db, run_id):
        row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise RunError("unknown run")
        return row

    def submit(self, study, slot, spec, *, mode="cpu", adapter="cpu-fixture"):
        """Bind (study, slot) to one composition and one execution mode in a single transaction.

        A request for a different composition or mode is refused and writes nothing. A run
        created before modes were recorded counts as cpu.
        """
        if not study or not slot:
            raise RunError("study and slot are required")
        data = canonical(spec)
        with closing(self._connect()) as db, db:
            run_id = str(uuid.uuid4())
            created = db.execute("INSERT OR IGNORE INTO runs(id, study, slot, spec) VALUES (?, ?, ?, ?)",
                                 (run_id, study, slot, data)).rowcount == 1
            if created:
                db.execute("INSERT INTO run_modes VALUES (?, ?, ?)", (run_id, mode, adapter))
            row = db.execute("SELECT id, spec FROM runs WHERE study = ? AND slot = ?", (study, slot)).fetchone()
            if row["spec"] != data:
                raise RunError("slot is already bound to a different composition")
            bound = self._mode(db, row["id"])
            if bound != (mode, adapter):
                raise RunError(f"run is bound to execution mode {bound[0]} ({bound[1]}), not {mode} ({adapter})")
            return row["id"]

    @staticmethod
    def _mode(db, run_id):
        try:
            row = db.execute("SELECT mode, adapter FROM run_modes WHERE run_id = ?", (run_id,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        return (row[0], row[1]) if row is not None else ("cpu", "cpu-fixture")

    def mode(self, run_id):
        with closing(self._connect()) as db:
            self._run(db, run_id)
            return self._mode(db, run_id)

    def require_mode(self, run_id, mode, adapter):
        bound = self.mode(run_id)
        if bound != (mode, adapter):
            raise RunError(f"run is bound to execution mode {bound[0]} ({bound[1]}), not {mode} ({adapter})")

    def execute(self, run_id, worker):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
        if row["runner"] is not None:
            return json.loads(row["runner"])
        report = worker.status(run_id)
        if report is None:
            report = worker.start(run_id, json.loads(row["spec"]))
        self._check_report(row, report)
        if report.get("state") != "ended":
            return report
        with closing(self._connect()) as db, db:
            db.execute("UPDATE runs SET runner = ? WHERE id = ? AND runner IS NULL", (canonical(report), run_id))
            return json.loads(self._run(db, run_id)["runner"])

    def _check_report(self, row, report):
        digest = json.loads(row["spec"])["composition_digest"]
        if not isinstance(report, dict) or report.get("run_id") != row["id"] or report.get("composition_digest") != digest:
            raise RunError("worker report does not match run and composition")

    def collect(self, run_id, worker, *, required_artifacts):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
        if row["manifest"] is not None:
            return json.loads(row["manifest"])
        if row["runner"] is None:
            raise RunError("worker has not reported an end")
        self._check_report(row, worker.status(run_id))
        files = sorted(worker.list_artifacts(run_id), key=lambda item: item["path"])
        names = [item["path"] for item in files]
        if not names or len(set(names)) != len(names) or any(
            PurePosixPath(name).as_posix() != name or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts or name == "." or "\\" in name
            for name in names
        ):
            raise RunError("invalid artifact listing")
        listing = canonical(files)
        with closing(self._connect()) as db, db:
            existing = self._run(db, run_id)["listing"]
            if existing is not None and existing != listing:
                raise RunError("artifact listing changed after collection began")
            missing = sorted(set(required_artifacts) - set(names))
            if missing:
                db.execute("""INSERT INTO collection_issues VALUES (?, ?)
                              ON CONFLICT(run_id) DO UPDATE SET reason = excluded.reason""",
                           (run_id, "required artifacts missing from listing: " + ", ".join(missing)))
                return None
            db.execute("UPDATE runs SET listing = ? WHERE id = ? AND listing IS NULL", (listing, run_id))
            if self._run(db, run_id)["listing"] != listing:
                raise RunError("artifact listing changed after collection began")
            db.execute("DELETE FROM collection_issues WHERE run_id = ?", (run_id,))

        for item in files:
            name = item["path"]
            with closing(self._connect()) as db, db:
                existing = db.execute("SELECT contents FROM artifacts WHERE run_id = ? AND path = ?",
                                      (run_id, name)).fetchone()
                contents = existing["contents"] if existing is not None else worker.fetch_artifact(run_id, name)
                if contents is None:
                    return None
                if len(contents) != item["size"] or digest_bytes(contents) != item["sha256"]:
                    raise RunError(f"artifact does not match listing: {name}")
                db.execute("INSERT OR IGNORE INTO artifacts VALUES (?, ?, ?)", (run_id, name, contents))
                if db.execute("SELECT contents FROM artifacts WHERE run_id = ? AND path = ?",
                              (run_id, name)).fetchone()["contents"] != contents:
                    raise RunError(f"artifact conflicted with existing bytes: {name}")

        with closing(self._connect()) as db, db:
            body = {"run_id": run_id, "composition_digest": json.loads(row["spec"])["composition_digest"],
                    "files": files}
            manifest = {**body, "evidence_digest": digest_bytes(canonical(body))}
            db.execute("UPDATE runs SET manifest = ? WHERE id = ? AND manifest IS NULL",
                       (canonical(manifest), run_id))
            if self._run(db, run_id)["manifest"] != canonical(manifest):
                raise RunError("seal conflicted with existing evidence")
        return manifest

    def replay(self, run_id):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
            if row["manifest"] is None:
                raise RunError("evidence is not sealed")
            manifest = json.loads(row["manifest"])
            verify_digest(manifest, "evidence_digest")
            if manifest.get("run_id") != run_id:
                raise RunError("evidence is bound to another run")
            if "composition_digest" in manifest:
                spec = json.loads(row["spec"])
                verify_digest(spec, "composition_digest")
                if manifest["composition_digest"] != spec["composition_digest"]:
                    raise RunError("evidence is bound to another composition")
            data = dict(db.execute("SELECT path, contents FROM artifacts WHERE run_id = ?", (run_id,)))
        files = {}
        for item in manifest["files"]:
            contents = data.get(item["path"])
            if contents is None or len(contents) != item["size"] or digest_bytes(contents) != item["sha256"]:
                raise RunError(f"sealed artifact is missing or changed: {item['path']}")
            files[item["path"]] = contents
        return {"manifest": manifest, "files": files}

    def evaluate(self, run_id, evaluator):
        bundle = self.replay(run_id)
        with closing(self._connect()) as db, db:
            row = self._run(db, run_id)
            if row["verdict"] is None:
                if bundle["manifest"].get("composition_digest") != json.loads(row["spec"])["composition_digest"]:
                    raise RunError("evidence is not bound to the composition")
                result = {**evaluator(bundle), "run_id": run_id,
                          "evidence_digest": bundle["manifest"]["evidence_digest"],
                          "evaluator_pin": json.loads(row["spec"])["modules"]["evaluator"]}
                result["verdict_id"] = digest_bytes(canonical(result))
                db.execute("UPDATE runs SET verdict = ? WHERE id = ? AND verdict IS NULL", (canonical(result), run_id))
            return json.loads(self._run(db, run_id)["verdict"])

    def spec(self, run_id):
        with closing(self._connect()) as db:
            spec = json.loads(self._run(db, run_id)["spec"])
        verify_digest(spec, "composition_digest")
        return spec

    def view(self, run_id):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
            count = db.execute("SELECT count(*) FROM artifacts WHERE run_id = ?", (run_id,)).fetchone()[0]
            issues_table = db.execute("SELECT name FROM sqlite_master WHERE name = 'collection_issues'").fetchone()
            issue = (db.execute("SELECT reason FROM collection_issues WHERE run_id = ?", (run_id,)).fetchone()
                     if issues_table else None)
        manifest = json.loads(row["manifest"]) if row["manifest"] is not None else None
        return {
            "run_id": run_id, "study": row["study"], "slot": row["slot"],
            "composition_digest": json.loads(row["spec"])["composition_digest"],
            "runner": json.loads(row["runner"]) if row["runner"] is not None else None,
            "collection": "collected" if manifest else "partial" if count or issue else "pending",
            "collection_problem": issue["reason"] if issue else None,
            "evidence_digest": manifest["evidence_digest"] if manifest else None,
            "verdict": json.loads(row["verdict"]) if row["verdict"] is not None else None,
        }

    def list_views(self):
        with closing(self._connect()) as db:
            ids = [row["id"] for row in db.execute("SELECT id FROM runs ORDER BY rowid DESC")]
        return [self.view(run_id) for run_id in ids]

    def history(self, study=None, limit=25):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RunError("history limit must be between 1 and 100")
        with closing(self._connect()) as db:
            ids = [row["id"] for row in db.execute(
                "SELECT id FROM runs WHERE (? IS NULL OR study = ?) ORDER BY rowid DESC LIMIT ?",
                (study, study, limit))]
        return [self.view(run_id) for run_id in ids]

    def audit(self, run_id):
        with closing(self._connect()) as db:
            row = self._run(db, run_id)
        report = {"run_id": run_id, "study": row["study"], "slot": row["slot"],
                  "composition_digest": None, "evidence_digest": None, "verdict_id": None,
                  "integrity": "pending", "reason": None}
        try:
            spec = json.loads(row["spec"])
            report["composition_digest"] = spec["composition_digest"]
            verify_digest(spec, "composition_digest")
            if row["manifest"] is None:
                if row["verdict"] is not None:
                    raise RunError("verdict exists without sealed evidence")
                report["reason"] = "evidence is not sealed"
                return report
            manifest = self.replay(run_id)["manifest"]
            report["evidence_digest"] = manifest["evidence_digest"]
            if row["verdict"] is None:
                report["reason"] = "verdict record is missing"
                return report
            verdict = json.loads(row["verdict"])
            verify_digest(verdict, "verdict_id")
            if (verdict.get("run_id") != run_id or verdict.get("evidence_digest") != manifest["evidence_digest"]
                    or verdict.get("evaluator_pin") != spec["modules"]["evaluator"]):
                raise RunError("verdict does not match this run, evidence, and evaluator")
            report["verdict_id"] = verdict["verdict_id"]
            if "composition_digest" not in manifest:
                report.update(integrity="legacy", reason="sealed record predates composition binding")
            else:
                report["integrity"] = "verified"
        except RunError as error:
            report.update(integrity="failed", reason=str(error))
        except (ValueError, KeyError, AttributeError, TypeError):
            report.update(integrity="failed", reason="invalid stored record")
        return report

    def latest_composition(self):
        with closing(self._connect()) as db:
            row = db.execute("SELECT id, spec FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()
        return (row["id"], json.loads(row["spec"])) if row is not None else (None, None)
