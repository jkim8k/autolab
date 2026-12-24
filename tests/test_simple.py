"""simple: the four examples end to end, CLI == MCP, and the new boundaries S-1..S-6 (docs/design.md, counterexamples)."""

import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from autolab import cli, judge, mcp, pipeline, runner
from autolab.ledger import LedgerError
from fakes import fake_docker
from support import EX, IMAGE, IMAGE_ID, ROOT, LabCase, box_runtime, dump, synthetic


def wait_for(predicate, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class Examples(LabCase):
    def test_four_examples_end_to_end_and_exec_reuse(self):
        lab = self.lab()
        self.examples(lab)
        ab = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        self.assertEqual((ab["verdict"], ab["tier"], ab["recorded"]), ("supported", "smoke", True), dump(ab))
        holdout = self.run_exp(lab, EX / "linear/exp-holdout.yaml")
        self.assertEqual(holdout["verdict"], "supported")
        self.assertEqual(len(pipeline.trace(lab, holdout["exp_id"])["reused"]), 3)      # the fit runs are reused
        self.assertFalse([r for r in self.rows(lab, holdout["exp_id"]) if r["stage"] == "exec"])
        for name, changed in (("threshold/exp-before-after.yaml", ["phase"]), ("threshold/exp-grid.yaml", ["params"])):
            result = self.run_exp(lab, EX / name)
            self.assertEqual((result["verdict"], result["changed"]), ("supported", changed), name)
        again = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        self.assertEqual(again["aggregate_digest"], ab["aggregate_digest"])            # a rerun changes nothing
        trace = pipeline.trace(lab, ab["exp_id"])
        self.assertEqual(trace["module_versions"]["runs"][0], pipeline.MODULE_VERSIONS)
        self.assertTrue(all(r["audit"] and r["label"] == "verified" for r in trace["runs"]))

    def test_cli_and_mcp_leave_the_same_ledger(self):
        homes = {}
        for surface in ("cli", "mcp"):
            lab = self.lab(home=surface)
            pool = str(self.tmp / f"pool-{surface}.yaml")
            homes[surface] = lab
            argv = ["--home", str(lab.home), "--pool", pool]
            out = io.StringIO()
            sys.stdout, saved = out, sys.stdout
            try:
                self.assertEqual(cli.main(argv + ["register"] + [str(p) for p in [
                    EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml",
                    EX / "linear/benchmark/benchmark.yaml"]]), 0)
            finally:
                sys.stdout = saved
            if surface == "cli":
                with self.subTest("cli run"):
                    sys.stdout = io.StringIO()
                    try:
                        self.assertEqual(cli.main(argv + ["run", str(EX / "linear/exp-ab.yaml"), "--granted-by",
                                                          "owner", "--wait-interval", "0.1"]), 0)
                    finally:
                        sys.stdout = saved
            else:
                server = mcp.Server(lab, "owner")
                digest = pipeline.plan(lab, EX / "linear/exp-ab.yaml")["plan_digest"]
                answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "exp_run", "arguments": {"exp": str(EX / "linear/exp-ab.yaml"), "plan_digest": digest}}})
                started = json.loads(answer["result"]["content"][0]["text"])
                lab.threads[started["exp_id"]].join(60)

        def normal(lab):
            exp_id = lab.ledger.rows("SELECT exp_id FROM experiments")[0]["exp_id"]
            rows = sorted((r["slot"], r["stage"], r["evaluator"], r["phase"], r["attempt"], r["state"], r["stage_key"],
                           json.dumps((r["outputs"] or {}).get("files")), json.dumps(r["metrics"], sort_keys=True), r["launch"], r["collection"],
                           r["official"], r["tier"]) for r in lab.ledger.runs_of(exp_id))
            conclusion = lab.ledger.conclusion(exp_id)
            return exp_id, rows, {k: v for k, v in conclusion.items() if k not in ("run_ids", "arms", "aggregate_digest",
                                                                               "rows_digest")}
        self.assertEqual(normal(homes["cli"]), normal(homes["mcp"]))


class Boundaries(LabCase):
    def test_S1_exp_lock_refuses_a_second_run_of_the_same_exp_at_once(self):
        lab = self.lab()
        self.examples(lab)
        fixture = synthetic(self.tmp / "s1", seconds=3)
        pipeline.register(lab, fixture["specs"])
        started = pipeline.start_background(lab, fixture["exp"], None, "owner", actor="test")
        self.assertTrue(wait_for(lambda: lab.ledger.running()))
        with self.assertRaises(LedgerError) as caught:
            self.run_exp(lab, fixture["exp"])
        self.assertEqual(caught.exception.reason, "exp_busy")
        server = mcp.Server(lab, "owner")
        reply = server._tool("exp_run", {"exp": str(fixture["exp"]), "plan_digest": started["plan_digest"]})
        self.assertTrue(reply["isError"])
        self.assertIn("exp_busy", reply["content"][0]["text"])
        lab.threads[started["exp_id"]].join(60)
        self.assertEqual(pipeline.status(lab, started["exp_id"])["conclusion"], "supported")

    def test_S2_a_killed_controller_leaves_a_running_row_that_the_next_run_records_lost_and_retries(self):
        lab = self.lab()
        self.examples(lab)
        fixture = synthetic(self.tmp / "s2", seconds=4)
        pipeline.register(lab, fixture["specs"])
        code = ("import sys; sys.path[:0] = [%r]; from autolab import pipeline; lab = pipeline.Lab(%r, %r); "
                "pipeline.run_experiment(lab, %r, None, 'owner')" % (str(ROOT), str(lab.home),
                                                                     str(self.tmp / "pool-home.yaml"),
                                                                     str(fixture["exp"])))
        child = subprocess.Popen([sys.executable, "-c", code])
        self.assertTrue(wait_for(lambda: any(r["stage"] == "exec" for r in lab.ledger.running()), 30))
        time.sleep(0.5)                                            # the job itself has started
        child.send_signal(signal.SIGKILL)
        child.wait()
        quick = synthetic(self.tmp / "s2", seconds=4)                     # same exp bytes: the plan is the same
        result = self.run_exp(lab, quick["exp"])
        exec_rows = [r for r in self.rows(lab, result["exp_id"]) if r["stage"] == "exec"]
        self.assertEqual([(r["attempt"], r["state"]) for r in exec_rows], [(1, "lost"), (2, "ended")], dump(exec_rows))
        self.assertEqual((exec_rows[0]["launch"], exec_rows[0]["official"]), ("crashed", "not_judged"))
        self.assertEqual(result["verdict"], "supported")

    def _node_run(self, node, run_id, device, seconds=60):
        request = {**runner.base(node), "op": "run", "run": run_id, "device": device, "gpu_uuid": None,
                   "entry": "work.py", "max_seconds": seconds, "runtime": "host", "limits": {
                       "max_input_bytes": 1 << 30, "max_output_bytes": 1 << 30}}
        process = subprocess.Popen(runner.argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        process.stdin.write(json.dumps(request).encode() + b"\n")
        process.stdin.close()
        self.addCleanup(self._reap, process)
        return process

    @staticmethod
    def _reap(process):
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()

    def _prepare(self, lab, node, run_id, seconds):
        from support import WORK
        config = json.dumps({"params": {"seconds": seconds, "size": 1, "extra": "", "exit": 0}}).encode()
        env = json.dumps({"AUTOLAB_CONFIG": "autolab-config.json", "AUTOLAB_SEED": "1"}).encode()
        files = {}
        for name, data in (("work.py", WORK), ("autolab-config.json", config), ("autolab-env.json", env)):
            files[name] = {"sha256": lab.store.put_bytes(data), "size": len(data)}
        runner.push(node, lab.store, files.values())
        answer = runner.call(node, "prepare", run=run_id, files=files, entry="work.py",
                             limits={"max_input_bytes": 1 << 30, "max_output_bytes": 1 << 30})
        self.assertTrue(answer["ok"], answer)

    def test_S3_the_device_lock_lives_as_long_as_the_host_job(self):
        lab = self.lab()
        node = lab.pool["nodes"][0]
        for run_id in ("r1", "r2"):
            self._prepare(lab, node, run_id, 30)
        first = self._node_run(node, "r1", "cpu0")
        self.assertIn(b"started", first.stdout.readline())
        self.assertTrue(wait_for(lambda: (Path(node["root"]) / "runs/r1/out/started").exists()))
        first.kill()                                               # the node script dies; the job keeps the lock
        first.wait()
        second = self._node_run(node, "r2", "cpu0")
        answer = json.loads(second.stdout.read().splitlines()[-1])
        self.assertIn("busy", answer.get("wait", ""), answer)
        self.assertEqual(runner.clean(node, "r1", "cpu0"), [])
        third = self._node_run(node, "r2", "cpu0", seconds=5)
        self.assertIn(b"started", third.stdout.readline())
        third.wait(30)

    def test_S4_a_container_ends_itself_and_a_leftover_container_blocks_the_device(self):
        docker = fake_docker(self.tmp, images={IMAGE: {"Id": IMAGE_ID, "RepoDigests": [IMAGE],
                                                       "Architecture": "amd64"}})
        lab = self.lab([self.node(runtimes=["container"], test_double={"docker": docker})])
        fixture = synthetic(self.tmp / "s4", runtime="box@1")
        pipeline.register(lab, [box_runtime(self.tmp), *fixture["specs"]])
        result = self.run_exp(lab, fixture["exp"])
        self.assertEqual((result["verdict"], result["tier"]), ("inconclusive", "test_double"), dump(result))
        self.assertIn("weaker_evidence", " ".join(result["problems"]))
        runs = [json.loads(l) for l in (self.tmp / "docker.log").read_text().splitlines() if l.startswith('["run"')]
        argv = runs[0]
        at = argv.index("--entrypoint")
        self.assertEqual(argv[at + 1:at + 3], ["timeout", IMAGE_ID])
        self.assertEqual(argv[at + 3:at + 6], ["-k", "10", "60"])
        for flag in ("--pull=never", "--network", "--cap-drop", "--label"):
            self.assertIn(flag, argv)
        self.assertIn("autolab.device=cpu0", argv)
        state = self.tmp / "docker-state"                           # a container left by a dead docker client
        (state / "autolab-left.json").write_text(json.dumps({"name": "autolab-left", "labels": {
            "autolab.device": "cpu0", "autolab.run": "left"}, "pid": None, "exit_code": None, "image_id": IMAGE_ID}))
        again = synthetic(self.tmp / "s4b", runtime="box@1", name="second", size=17)
        pipeline.register(lab, again["specs"][:0])
        second = self.run_exp(lab, again["exp"])
        refused = [r for r in self.rows(lab, second["exp_id"]) if r["state"] == "refused"]
        self.assertTrue(refused and refused[0]["refusal"].startswith("residual_present"), dump(refused))

    def test_S5_six_tables_five_axis_checks_and_user_version(self):
        lab = self.lab()
        db = sqlite3.connect(lab.ledger.path)
        tables = sorted(r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT "
                                                  "LIKE 'sqlite_%'"))
        self.assertEqual(tables, ["artifacts", "conclusions", "events", "experiments", "runs", "specs"])
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("INSERT INTO experiments VALUES ('e', 'd', '{}', 'owner', 'running', 0)")
        base = "INSERT INTO runs (run_id, exp_id, slot, stage, attempt, stage_key, composition_digest, state, " \
               "started_at, {0}) VALUES ('r', 'e', 's', 'exec', 1, 'k', 'c', 'running', 0, ?)"
        for column in ("launch", "collection", "task", "official", "intervention", "tier", "mode"):
            with self.subTest(column), self.assertRaises(sqlite3.IntegrityError):
                db.execute(base.format(column), ("bogus",))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO runs (run_id, exp_id, slot, stage, attempt, stage_key, composition_digest, state, "
                       "started_at) VALUES ('r', 'nope', 's', 'exec', 1, 'k', 'c', 'running', 0)")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO specs VALUES ('pool:x@1', 'pool', 'd', '{}', '[]', 0)")   # r1: kind 3
        db.close()
        sqlite3.connect(lab.ledger.path).execute("PRAGMA user_version = 7").connection.commit()
        with self.assertRaises(LedgerError):
            pipeline.Lab(lab.home, None)

    def test_S6_changed_sealed_bytes_make_the_comparison_inconclusive(self):
        lab = self.lab()
        self.examples(lab)
        result = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        row = next(r for r in self.rows(lab, result["exp_id"]) if r["stage"] == "exec")
        path = lab.store.path(row["outputs"]["files"][0]["sha256"])
        path.chmod(0o644)
        path.write_bytes(b'{"a": 9, "b": 9}')
        again = pipeline.compare(lab, result["exp_id"])
        self.assertEqual(again["verdict"], "inconclusive")
        self.assertIn("integrity_failed", dump(again["arms"]))
        self.assertEqual(pipeline.trace(lab, row["run_id"])["run"]["label"], "unverified")


if __name__ == "__main__":
    import unittest
    unittest.main()
