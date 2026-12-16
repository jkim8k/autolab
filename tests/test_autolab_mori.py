"""Check the real HTTP projection and its sealed evidence boundary."""

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab.composition import plan
from autolab.cpu_worker import REQUIRED_ARTIFACTS, CpuWorker, evaluate_fixture
from autolab.local_runs import LocalRuns
from autolab.mori import make_server
from autolab.management import snapshot


# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")
if HAS_PHYSICAL:
    from autolab_physical.rhub import Room


@needs_physical
class MoriReadTests(unittest.TestCase):
    def test_partial_then_sealed_in_http_and_page(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            workspace = Path(scratch)
            database = workspace / "runs.sqlite"
            empty = snapshot(database)
            self.assertIsNone(empty["latest_run"])
            self.assertEqual(empty["modules"][0]["state"], "missing")
            self.assertFalse(database.exists())
            runs = LocalRuns(database)
            worker = CpuWorker(workspace / "worker.sqlite")
            inputs = ROOT / "autolab/data/cpu"
            spec = plan(json.loads((inputs / "recipe.json").read_text()),
                        json.loads((inputs / "lock.json").read_text()), artifact_root=inputs)
            run_id = runs.submit("mori", "1", spec)
            runs.execute(run_id, worker)
            fetch = worker.fetch_artifact
            worker.fetch_artifact = lambda run, name: None if name == "runner.json" else fetch(run, name)
            self.assertIsNone(runs.collect(run_id, worker, required_artifacts=REQUIRED_ARTIFACTS))
            with make_server(database) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                host = f"http://127.0.0.1:{server.server_port}"
                def get(path):
                    with urlopen(host + path, timeout=2) as response:
                        return response.read()
                status = f"/replay/autolab/status?run={run_id}"
                evidence = f"/replay/autolab/evidence?run={run_id}"
                try:
                    self.assertEqual(json.loads(get(status))["collection"], "partial")
                    with self.assertRaises(HTTPError) as blocked:
                        get(evidence)
                    self.assertEqual(blocked.exception.code, 409)
                    self.assertIn("partial", get("/").decode())
                    management = json.loads(get("/manage/status"))
                    modules = {row["id"]: row for row in management["modules"]}
                    self.assertEqual(modules["evidence"]["state"], "waiting")
                    self.assertEqual(modules["operator-mcp"]["state"], "unchecked")
                    self.assertEqual(management["latest_run"]["run_id"], run_id)
                    self.assertIn('href="/manage"', get("/").decode())
                    with self.assertRaises(HTTPError) as bad:
                        get("/replay/autolab/status?run=bad")
                    self.assertEqual(bad.exception.code, 400)

                    worker.fetch_artifact = fetch
                    manifest = runs.collect(run_id, worker, required_artifacts=REQUIRED_ARTIFACTS)
                    verdict = runs.evaluate(run_id, evaluate_fixture)
                    self.assertEqual(json.loads(get(evidence)), manifest)
                    fetched = json.loads(get(status))
                    self.assertEqual(fetched["evidence_digest"], verdict["evidence_digest"])
                    page = get("/").decode()
                    for expected in (run_id, manifest["evidence_digest"], "not_judged", "not_triggered"):
                        self.assertIn(expected, page)
                    Room(workspace / "room.sqlite", run_id, "human").post("request", "Ready?")
                    after = json.loads(get("/manage/status"))
                    self.assertEqual(after["schema"], "autolab.management.v1")
                    self.assertTrue(after["version"])
                    self.assertEqual(after["latest_room_messages"], 1)
                    self.assertEqual({mod["id"]: mod["state"] for mod in after["modules"]}["evidence"], "verified")
                    self.assertEqual(after["latest_run"]["evidence_digest"], verdict["evidence_digest"])
                    self.assertEqual(len(after["pins"]), 4)
                    self.assertIn("autolab_physical.eco", get("/manage").decode())
                    self.assertEqual(json.loads(get("/replay/autolab/runs?study=missing"))["runs"], [])
                    self.assertIn(run_id, get("/?study=mori").decode())
                    audit = json.loads(get(f"/replay/autolab/audit?run={run_id}"))
                    self.assertEqual(audit["verdict_id"], verdict["verdict_id"])
                    self.assertEqual(audit["integrity"], "verified")
                    self.assertIn("무결성 확인", get(f"/record?run={run_id}").decode())
                    self.assertIn(f'href="/record?run={run_id}"', get("/manage").decode())
                    with sqlite3.connect(workspace / "worker.sqlite") as db:
                        db.execute("UPDATE invocations SET digest = ? WHERE run_id = ?", ("other", run_id))
                    mismatched = json.loads(get("/manage/status"))
                    self.assertEqual({mod["id"]: mod["state"] for mod in mismatched["modules"]}["worker"], "mismatch")
                finally:
                    server.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
