"""Durable CPU fixture implementing the worker side of the run contract."""

import json
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from .composition import canonical, digest_bytes, plan

DEMO_ASSETS = Path(__file__).resolve().parent / "data" / "cpu"
REQUIRED_ARTIFACTS = frozenset({"observations.json", "runner.json"})


# Recipes this CPU fixture can execute: the registered profiles and the first-edition demo.
FIXTURE_RECIPES = ("recipe-basic.json", "recipe-physical.json", "recipe.json")


@lru_cache(maxsize=1)
def fixture_specs():
    lock = json.loads((DEMO_ASSETS / "lock.json").read_text(encoding="utf-8"))
    return frozenset(
        canonical(plan(json.loads((DEMO_ASSETS / name).read_text(encoding="utf-8")), lock, artifact_root=DEMO_ASSETS))
        for name in FIXTURE_RECIPES)


def check_fixture(composition):
    if canonical(composition) not in fixture_specs():
        raise ValueError("CPU worker supports only the packaged demo compositions")


class CpuWorker:
    def __init__(self, database):
        self.database = database
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS invocations (
                run_id TEXT PRIMARY KEY, digest TEXT NOT NULL, report BLOB NOT NULL
            )""")

    def start(self, run_id, composition):
        check_fixture(composition)
        digest = composition["composition_digest"]
        report = {"run_id": run_id, "composition_digest": digest,
                  "state": "ended", "reason": "task_timeout",
                  "worker_code_sha256": digest_bytes(Path(__file__).read_bytes())}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT OR IGNORE INTO invocations VALUES (?, ?, ?)", (run_id, digest, canonical(report)))
            saved = db.execute("SELECT digest, report FROM invocations WHERE run_id = ?", (run_id,)).fetchone()
            if saved[0] != digest:
                raise ValueError("worker run is bound to a different composition")
            return json.loads(saved[1])

    def _invocation(self, run_id):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT digest, report FROM invocations WHERE run_id = ?", (run_id,)).fetchone()

    def status(self, run_id):
        row = self._invocation(run_id)
        if row is None:
            return None
        # The durable invocation row also binds runs written before reports carried these fields.
        report = json.loads(row[1])
        return {"run_id": run_id, "composition_digest": row[0], **report}

    def _files(self, run_id):
        row = self._invocation(run_id)
        if row is None:
            raise ValueError("worker run does not exist")
        return {
            "runner.json": row[1],
            "observations.json": canonical({"terminal_bundle": None, "intervention": "not_triggered"}),
        }

    def list_artifacts(self, run_id):
        return [{"path": name, "sha256": digest_bytes(data), "size": len(data)}
                for name, data in sorted(self._files(run_id).items())]

    def fetch_artifact(self, run_id, name):
        return self._files(run_id)[name]


def evaluate_fixture(bundle):
    """Read sealed fixture evidence without consulting live worker state."""
    observations = json.loads(bundle["files"]["observations.json"])
    if observations["terminal_bundle"] is not None:
        raise ValueError("unsupported CPU fixture observation")
    return {"mission": "unknown", "official": "not_judged", "reason": "no_terminal_bundle",
            "intervention": observations["intervention"]}
