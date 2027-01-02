"""Autonomous research loop tests: parallel ExpLock execution, lock-aware orphan recovery, MCP 12-tool & CLI list."""

import json, os, signal, subprocess, sys, unittest
from autolab import mcp, pipeline
from autolab.ledger import LedgerError
from support import EX, ROOT, LabCase, local_node, mcp_call, pool_doc, synthetic, wait_for, write_yaml


class ParallelExperiments(LabCase):
    def _two_node_lab(self):
        p = write_yaml(self.tmp / "pool-two.yaml", pool_doc("two-node-cpu", [
            local_node(self.tmp / "node-a", "node-a", sys.executable),
            local_node(self.tmp / "node-b", "node-b", sys.executable)]))
        lab = pipeline.Lab(self.tmp / "home", p)
        self.examples(lab)
        return lab, p

    def test_two_distinct_experiments_run_in_parallel_and_duplicate_is_exp_busy_with_zero_writes(self):
        lab, _ = self._two_node_lab()
        fx_a, fx_b = synthetic(self.tmp / "fx-a", seconds=3, size=16, name="par-a"), synthetic(self.tmp / "fx-b", seconds=3, size=32, name="par-b")
        pipeline.register(lab, fx_a["specs"])
        sa = pipeline.start_background(lab, fx_a["exp"], None, "owner", actor="test", target={"node": "node-a"})
        sb = pipeline.start_background(lab, fx_b["exp"], None, "owner", actor="test", target={"node": "node-b"})
        self.assertNotEqual(sa["exp_id"], sb["exp_id"])
        self.assertTrue(wait_for(lambda: {r["exp_id"] for r in lab.ledger.running()} == {sa["exp_id"], sb["exp_id"]}, 30))
        evs = lambda: [e for e in lab.ledger.events(exp_id=sa["exp_id"]) if e["kind"] in ("run", "refused")]
        before = evs()
        with self.assertRaises(LedgerError) as caught:
            pipeline.run_experiment(lab, fx_a["exp"], sa["plan_digest"], "owner", target={"node": "node-a"})
        self.assertEqual((caught.exception.reason, evs()), ("exp_busy", before))
        lab.threads[sa["exp_id"]].join(60)
        lab.threads[sb["exp_id"]].join(60)
        self.assertEqual((lab.ledger.conclusion(sa["exp_id"])["verdict"], lab.ledger.conclusion(sb["exp_id"])["verdict"]), ("supported", "supported"))
        self.assertEqual({r["binding"]["node"] for r in lab.ledger.runs_of(sa["exp_id"])}, {"node-a"})
        self.assertEqual({r["binding"]["node"] for r in lab.ledger.runs_of(sb["exp_id"])}, {"node-b"})

    def test_recover_lost_cleans_dead_orphan_without_touching_live_parallel_experiment(self):
        lab, pool_path = self._two_node_lab()
        fx_dead, fx_live = synthetic(self.tmp / "fx-dead", seconds=10, size=16, name="dead-exp"), synthetic(self.tmp / "fx-live", seconds=3, size=24, name="live-exp")
        pipeline.register(lab, fx_dead["specs"])
        dead_id = pipeline.plan(lab, fx_dead["exp"])["exp_id"]
        node_a_root = self.tmp / "node-a"
        code = ("import sys; sys.path[:0] = [%r]; from autolab import pipeline; "
                "pipeline.run_experiment(pipeline.Lab(%r, %r), %r, None, 'owner', target={'node': 'node-a'})"
                % (str(ROOT), str(lab.home), str(pool_path), str(fx_dead["exp"])))
        child = subprocess.Popen([sys.executable, "-c", code])
        self.assertTrue(wait_for(
            lambda: any(
                r["exp_id"] == dead_id and r["stage"] == "exec"
                and (node_a_root / "runs" / r["run_id"] / "out" / "started").is_file()
                for r in lab.ledger.running()
            ),
            60,
        ))
        child.send_signal(signal.SIGKILL)
        child.wait(30)
        live = pipeline.start_background(lab, fx_live["exp"], None, "owner", actor="test", target={"node": "node-b"})
        self.assertTrue(wait_for(lambda: any(r["exp_id"] == live["exp_id"] for r in lab.ledger.running()), 60))
        pipeline.recover_lost(lab)
        self.assertFalse(any(r["state"] in ("lost", "residual") for r in lab.ledger.runs_of(live["exp_id"])))
        lab.threads[live["exp_id"]].join(120)
        self.assertEqual(lab.ledger.conclusion(live["exp_id"])["verdict"], "supported")
        self.assertTrue(any(r["state"] == "lost" for r in lab.ledger.runs_of(dead_id)))


class AutonomousMcpAndCli(LabCase):
    def test_mcp_ten_tools_spec_register_exp_list_and_cli_list(self):
        lab = self.lab()
        srv = mcp.Server(lab, "owner")
        names = {t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        self.assertEqual(names, {"pool_status", "spec_list", "spec_register", "exp_list", "exp_plan", "exp_run",
                                 "exp_status", "exp_cancel", "exp_compare", "exp_trace", "run_log", "run_artifact"})
        for bad in ({"paths": []}, {"paths": [123]}):
            err, pay = mcp_call(srv, "spec_register", bad)
            self.assertEqual((err, pay["error"]), (True, "bad_arguments"))
        err, reg = mcp_call(srv, "spec_register", {"paths": [str(EX / "runtime/cpu-python.yaml"), str(EX / "linear/executor/executor.yaml"), str(EX / "linear/benchmark/benchmark.yaml")]})
        self.assertEqual((err, len(reg)), (False, 3))
        cdir = self.tmp / "conflict"
        cdir.mkdir()
        (cdir / "fit.py").write_text("print('changed')\n", encoding="utf-8")
        (cdir / "executor.yaml").write_text((EX / "linear/executor/executor.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        err, conf = mcp_call(srv, "spec_register", {"paths": [str(cdir / "executor.yaml")]})
        self.assertEqual((err, conf["error"]), (True, "pin_conflict"))
        err, pl = mcp_call(srv, "exp_plan", {"exp": str(EX / "linear/exp-ab.yaml")})
        self.assertFalse(err, pl)
        err, st1 = mcp_call(srv, "exp_run", {"exp": str(EX / "linear/exp-ab.yaml"), "plan_digest": pl["plan_digest"]})
        self.assertFalse(err, st1)
        lab.threads[st1["exp_id"]].join(60)
        args2 = {"modules": {"runtime": "cpu-python@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"},
                 "options": {"name": "list-filter-check", "seeds": [1], "tier": "smoke", "supported_if": ">= 0.9999",
                             "not_supported_if": "< 0.0", "params": {"steps": 1, "lr": 0.001}}}
        err, pl2 = mcp_call(srv, "exp_plan", args2)
        self.assertFalse(err, pl2)
        err, st2 = mcp_call(srv, "exp_run", {**args2, "plan_digest": pl2["plan_digest"]})
        self.assertFalse(err, st2)
        lab.threads[st2["exp_id"]].join(60)
        self.assertEqual((mcp_call(srv, "exp_list")[0], len(mcp_call(srv, "exp_list")[1])), (False, 2))
        err, sup = mcp_call(srv, "exp_list", {"state": "done", "verdict": "supported"})
        self.assertEqual((err, [e["exp_id"] for e in sup]), (False, [st1["exp_id"]]))
        self.assertEqual((mcp_call(srv, "exp_list", {"limit": 1})[0], len(mcp_call(srv, "exp_list", {"limit": 1})[1])), (False, 1))
        for bad in ({"state": "bogus"}, {"limit": 0}):
            err, pay = mcp_call(srv, "exp_list", bad)
            self.assertEqual((err, pay["error"]), (True, "bad_arguments"))
        proc = subprocess.run([sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool", str(self.tmp / "pool-home.yaml"),
                               "list", "--state", "done", "--verdict", "supported", "--limit", "10"],
                              capture_output=True, text=True, timeout=30, cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertEqual((proc.returncode, [e["exp_id"] for e in json.loads(proc.stdout)]), (0, [st1["exp_id"]]))


if __name__ == "__main__":
    unittest.main()
