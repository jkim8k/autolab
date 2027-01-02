"""simple: the four examples end to end, CLI == MCP, and the new boundaries S-1..S-6 (docs/design.md, counterexamples)."""

import io, json, signal, sqlite3, subprocess, sys, unittest
from pathlib import Path

from autolab import cli, mcp, pipeline, runner
from autolab.ledger import LedgerError
from fakes import fake_docker
from support import EX, IMAGE, IMAGE_ID, ROOT, WORK, LabCase, box_runtime, dump, synthetic, wait_for


class Examples(LabCase):
    def test_four_examples_end_to_end_and_exec_reuse(self):
        lab = self.lab()
        self.examples(lab)
        ab = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        self.assertEqual((ab["verdict"], ab["tier"], ab["recorded"]), ("supported", "smoke", True), dump(ab))
        holdout = self.run_exp(lab, EX / "linear/exp-holdout.yaml")
        self.assertEqual((holdout["verdict"], len(pipeline.trace(lab, holdout["exp_id"])["reused"])), ("supported", 3))
        self.assertFalse([r for r in self.rows(lab, holdout["exp_id"]) if r["stage"] == "exec"])
        for name, changed in (("threshold/exp-before-after.yaml", ["phase"]), ("threshold/exp-grid.yaml", ["params"])):
            res = self.run_exp(lab, EX / name)
            self.assertEqual((res["verdict"], res["changed"]), ("supported", changed), name)
        self.assertEqual(self.run_exp(lab, EX / "linear/exp-ab.yaml")["aggregate_digest"], ab["aggregate_digest"])
        trace = pipeline.trace(lab, ab["exp_id"])
        self.assertEqual(trace["module_versions"]["runs"][0], pipeline.MODULE_VERSIONS)
        self.assertTrue(all(r["audit"] and r["label"] == "verified" for r in trace["runs"]))

    def test_cli_and_mcp_leave_the_same_ledger(self):
        homes = {}
        for surface in ("cli", "mcp"):
            lab = self.lab(home=surface)
            homes[surface] = lab
            argv = ["--home", str(lab.home), "--pool", str(self.tmp / f"pool-{surface}.yaml")]
            sys.stdout, saved = io.StringIO(), sys.stdout
            try:
                self.assertEqual(cli.main(argv + ["register", str(EX / "runtime/cpu-python.yaml"),
                                                  str(EX / "linear/executor/executor.yaml"), str(EX / "linear/benchmark/benchmark.yaml")]), 0)
                if surface == "cli":
                    self.assertEqual(cli.main(argv + ["run", str(EX / "linear/exp-ab.yaml"), "--granted-by", "owner", "--wait-interval", "0.1"]), 0)
            finally:
                sys.stdout = saved
            if surface == "mcp":
                srv = mcp.Server(lab, "owner")
                dg = pipeline.plan(lab, EX / "linear/exp-ab.yaml")["plan_digest"]
                ans = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "exp_run", "arguments": {"exp": str(EX / "linear/exp-ab.yaml"), "plan_digest": dg}}})
                lab.threads[json.loads(ans["result"]["content"][0]["text"])["exp_id"]].join(60)
        def normal(l):
            eid = l.ledger.rows("SELECT exp_id FROM experiments")[0]["exp_id"]
            rows = sorted((r["slot"], r["stage"], r["evaluator"], r["phase"], r["attempt"], r["state"], r["stage_key"],
                           json.dumps((r["outputs"] or {}).get("files")), json.dumps(r["metrics"], sort_keys=True),
                           r["launch"], r["collection"], r["official"], r["tier"]) for r in l.ledger.runs_of(eid))
            con = {k: v for k, v in l.ledger.conclusion(eid).items() if k not in ("run_ids", "arms", "aggregate_digest", "rows_digest")}
            return eid, rows, con
        self.assertEqual(normal(homes["cli"]), normal(homes["mcp"]))


class Boundaries(LabCase):
    def test_S1_exp_lock_refuses_a_second_run_of_the_same_exp_at_once(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "s1", seconds=3)
        pipeline.register(lab, fx["specs"])
        started = pipeline.start_background(lab, fx["exp"], None, "owner", actor="test")
        self.assertTrue(wait_for(lambda: lab.ledger.running()))
        with self.assertRaises(LedgerError) as caught:
            self.run_exp(lab, fx["exp"])
        self.assertEqual(caught.exception.reason, "exp_busy")
        rep = mcp.Server(lab, "owner")._tool("exp_run", {"exp": str(fx["exp"]), "plan_digest": started["plan_digest"]})
        self.assertTrue(rep["isError"] and "exp_busy" in rep["content"][0]["text"])
        lab.threads[started["exp_id"]].join(120)
        self.assertEqual(pipeline.status(lab, started["exp_id"])["conclusion"], "supported")

    def test_S2_a_killed_controller_leaves_a_running_row_that_the_next_run_records_lost_and_retries(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "s2", seconds=5)
        pipeline.register(lab, fx["specs"])
        node_root = Path(lab.pool["nodes"][0]["root"])
        code = ("import sys; sys.path[:0] = [%r]; from autolab import pipeline; "
                "pipeline.run_experiment(pipeline.Lab(%r, %r), %r, None, 'owner')"
                % (str(ROOT), str(lab.home), str(self.tmp / "pool-home.yaml"), str(fx["exp"])))
        child = subprocess.Popen([sys.executable, "-c", code])
        self.assertTrue(wait_for(
            lambda: any(
                r["stage"] == "exec" and (node_root / "runs" / r["run_id"] / "out" / "started").is_file()
                for r in lab.ledger.running()
            ),
            60,
        ))
        child.send_signal(signal.SIGKILL)
        child.wait(30)
        res = self.run_exp(lab, fx["exp"])
        execs = [r for r in self.rows(lab, res["exp_id"]) if r["stage"] == "exec"]
        self.assertEqual([(r["attempt"], r["state"]) for r in execs], [(1, "lost"), (2, "ended")])
        self.assertEqual((execs[0]["launch"], execs[0]["official"], res["verdict"]), ("crashed", "not_judged", "supported"))

    def _node_run(self, node, run_id, device, seconds=60):
        req = {**runner.base(node), "op": "run", "run": run_id, "device": device, "gpu_uuid": None, "entry": "work.py",
               "max_seconds": seconds, "runtime": "host", "limits": {"max_input_bytes": 1 << 30, "max_output_bytes": 1 << 30}}
        proc = subprocess.Popen(runner.argv(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        proc.stdin.write(json.dumps(req).encode() + b"\n")
        proc.stdin.close()
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(), proc.stdout.close()))
        return proc

    def _prepare(self, lab, node, run_id, seconds):
        cfg = json.dumps({"params": {"seconds": seconds, "size": 1, "extra": "", "exit": 0}}).encode()
        env = json.dumps({"AUTOLAB_CONFIG": "autolab-config.json", "AUTOLAB_SEED": "1"}).encode()
        files = {n: {"sha256": lab.store.put_bytes(d), "size": len(d)} for n, d in (("work.py", WORK), ("autolab-config.json", cfg), ("autolab-env.json", env))}
        runner.push(node, lab.store, files.values())
        self.assertTrue(runner.call(node, "prepare", run=run_id, files=files, entry="work.py", limits={"max_input_bytes": 1 << 30, "max_output_bytes": 1 << 30})["ok"])

    def test_S3_the_device_lock_lives_as_long_as_the_host_job(self):
        lab = self.lab()
        node = lab.pool["nodes"][0]
        for rid in ("r1", "r-busy", "r2"): self._prepare(lab, node, rid, 30)
        first = self._node_run(node, "r1", "cpu0")
        self.assertIn(b"started", first.stdout.readline())
        self.assertTrue(wait_for(lambda: (Path(node["root"]) / "runs/r1/out/started").exists(), 60))
        # While node.py is alive, a concurrent run waits with 'busy' and its prepared run_dir is cleaned up
        busy = self._node_run(node, "r-busy", "cpu0")
        self.assertIn("busy", json.loads(busy.stdout.read().splitlines()[-1]).get("wait", ""))
        self.assertFalse((Path(node["root"]) / "runs/r-busy").exists())
        # If node.py is killed while host job survives, host job holds no RW lock fd and residual_present blocks r2
        first.kill()
        first.wait()
        second = self._node_run(node, "r2", "cpu0")
        self.assertIn("residual_present", json.loads(second.stdout.read().splitlines()[-1]).get("refused", ""))
        self.assertEqual(runner.clean(node, "r1", "cpu0"), [])
        third = self._node_run(node, "r2", "cpu0", seconds=5)
        self.assertIn(b"started", third.stdout.readline())
        third.wait(60)

    def test_S4_a_container_ends_itself_and_a_leftover_container_blocks_the_device(self):
        docker = fake_docker(self.tmp, images={IMAGE: {"Id": IMAGE_ID, "RepoDigests": [IMAGE], "Architecture": "amd64"}})
        lab = self.lab([self.node(runtimes=["container"], test_double={"docker": docker})])
        fx = synthetic(self.tmp / "s4", runtime="box@1")
        pipeline.register(lab, [box_runtime(self.tmp), *fx["specs"]])
        res = self.run_exp(lab, fx["exp"])
        self.assertEqual((res["verdict"], res["tier"]), ("inconclusive", "test_double"))
        self.assertIn("weaker_evidence", " ".join(res["problems"]))
        argv = next(json.loads(l) for l in (self.tmp / "docker.log").read_text().splitlines() if l.startswith('["run"'))
        at = argv.index("--entrypoint")
        self.assertEqual((argv[at + 1:at + 3], argv[at + 3:at + 6]), (["timeout", IMAGE_ID], ["-k", "10", "60"]))
        for tok in ("--pull=never", "--network", "--cap-drop", "--label", "autolab.device=cpu0"): self.assertIn(tok, argv)
        (self.tmp / "docker-state/autolab-left.json").write_text(json.dumps({
            "name": "autolab-left", "labels": {"autolab.device": "cpu0", "autolab.run": "left"}, "pid": None, "exit_code": None, "image_id": IMAGE_ID}))
        second = self.run_exp(lab, synthetic(self.tmp / "s4b", runtime="box@1", name="second", size=17)["exp"])
        refused = [r for r in self.rows(lab, second["exp_id"]) if r["state"] == "refused"]
        self.assertTrue(refused and refused[0]["refusal"].startswith("residual_present"))

    def test_S5_six_tables_five_axis_checks_and_user_version(self):
        lab = self.lab()
        db = sqlite3.connect(lab.ledger.path)
        self.assertEqual(sorted(r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")),
                         ["artifacts", "conclusions", "events", "experiments", "runs", "specs"])
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("INSERT INTO experiments VALUES ('e', 'd', '{}', 'owner', 'running', 0)")
        base = "INSERT INTO runs (run_id, exp_id, slot, stage, attempt, stage_key, composition_digest, state, started_at, {0}) VALUES ('r', 'e', 's', 'exec', 1, 'k', 'c', 'running', 0, ?)"
        for col in ("launch", "collection", "task", "official", "intervention", "tier", "mode"):
            with self.subTest(col), self.assertRaises(sqlite3.IntegrityError): db.execute(base.format(col), ("bogus",))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO runs (run_id, exp_id, slot, stage, attempt, stage_key, composition_digest, state, started_at) VALUES ('r', 'nope', 's', 'exec', 1, 'k', 'c', 'running', 0)")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO specs VALUES ('pool:x@1', 'pool', 'd', '{}', '[]', 0)")
        db.close()
        sqlite3.connect(lab.ledger.path).execute("PRAGMA user_version = 7").connection.commit()
        with self.assertRaises(LedgerError): pipeline.Lab(lab.home, None)

    def test_S6_changed_sealed_bytes_make_the_comparison_inconclusive(self):
        lab = self.lab()
        self.examples(lab)
        res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        row = next(r for r in self.rows(lab, res["exp_id"]) if r["stage"] == "exec")
        p = lab.store.path(row["outputs"]["files"][0]["sha256"])
        p.chmod(0o644)
        p.write_bytes(b'{"a": 9, "b": 9}')
        again = pipeline.compare(lab, res["exp_id"])
        self.assertEqual((again["verdict"], pipeline.trace(lab, row["run_id"])["run"]["label"]), ("inconclusive", "unverified"))
        self.assertIn("integrity_failed", dump(again["arms"]))


if __name__ == "__main__":
    unittest.main()
