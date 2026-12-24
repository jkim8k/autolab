"""Autonomous research loop tests: parallel multi-experiment execution with per-experiment locks,
lock-aware orphan recovery, MCP 10-tool interface (spec_register, exp_list), and CLI `autolab list`."""

import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

from support import EX, ROOT, LabCase, synthetic, write_yaml

from autolab import mcp, pipeline
from autolab.ledger import LedgerError


def wait_for(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def _two_node_pool(tmp):
    return {
        "schema": "autolab.pool.v1",
        "name": "two-node-cpu",
        "version": "1",
        "nodes": [
            {
                "name": "node-a",
                "transport": "local",
                "accelerators": ["cpu"],
                "runtimes": ["host"],
                "root": str(tmp / "node-a"),
                "python": sys.executable,
            },
            {
                "name": "node-b",
                "transport": "local",
                "accelerators": ["cpu"],
                "runtimes": ["host"],
                "root": str(tmp / "node-b"),
                "python": sys.executable,
            },
        ],
        "approval": {"default": "owner"},
    }


class ParallelExperiments(LabCase):
    def _two_node_lab(self):
        pool_path = write_yaml(self.tmp / "pool-two.yaml", _two_node_pool(self.tmp))
        lab = pipeline.Lab(self.tmp / "home", pool_path)
        self.examples(lab)
        return lab, pool_path

    def test_two_distinct_experiments_run_in_parallel_and_duplicate_is_exp_busy_with_zero_writes(self):
        lab, _ = self._two_node_lab()
        fx_a = synthetic(self.tmp / "fx-a", seconds=3, size=16, name="par-a")
        fx_b = synthetic(self.tmp / "fx-b", seconds=3, size=32, name="par-b")
        pipeline.register(lab, fx_a["specs"])
        # fx_b uses distinct exp name; register its runtime/executor/benchmark if different or reuse
        exp_a = fx_a["exp"]
        exp_b = fx_b["exp"]

        started_a = pipeline.start_background(lab, exp_a, None, "owner", actor="test", target={"node": "node-a"})
        started_b = pipeline.start_background(lab, exp_b, None, "owner", actor="test", target={"node": "node-b"})
        self.assertNotEqual(started_a["exp_id"], started_b["exp_id"])

        # Both distinct experiments are actively running concurrently on separate nodes
        self.assertTrue(
            wait_for(lambda: {r["exp_id"] for r in lab.ledger.running()} == {started_a["exp_id"], started_b["exp_id"]},
                     seconds=30),
            f"expected both experiments running concurrently; saw {lab.ledger.running()}",
        )

        # Duplicate launch of exp_a while it runs is refused with exp_busy and writes nothing
        before_run_events = [e for e in lab.ledger.events(exp_id=started_a["exp_id"]) if e["kind"] in ("run", "refused")]
        with self.assertRaises(LedgerError) as caught:
            pipeline.run_experiment(lab, exp_a, started_a["plan_digest"], "owner", target={"node": "node-a"})
        self.assertEqual(caught.exception.reason, "exp_busy")
        after_run_events = [e for e in lab.ledger.events(exp_id=started_a["exp_id"]) if e["kind"] in ("run", "refused")]
        self.assertEqual(after_run_events, before_run_events)

        lab.threads[started_a["exp_id"]].join(60)
        lab.threads[started_b["exp_id"]].join(60)

        con_a = lab.ledger.conclusion(started_a["exp_id"])
        con_b = lab.ledger.conclusion(started_b["exp_id"])
        self.assertEqual(con_a["verdict"], "supported")
        self.assertEqual(con_b["verdict"], "supported")
        self.assertEqual({r["binding"]["node"] for r in lab.ledger.runs_of(started_a["exp_id"])}, {"node-a"})
        self.assertEqual({r["binding"]["node"] for r in lab.ledger.runs_of(started_b["exp_id"])}, {"node-b"})

    def test_recover_lost_cleans_dead_orphan_without_touching_live_parallel_experiment(self):
        lab, pool_path = self._two_node_lab()
        fx_dead = synthetic(self.tmp / "fx-dead", seconds=5, size=16, name="dead-exp")
        fx_live = synthetic(self.tmp / "fx-live", seconds=3, size=24, name="live-exp")
        pipeline.register(lab, fx_dead["specs"])

        # Start dead-exp in a child process targeting node-a, then SIGKILL it mid-exec
        code = (
            "import sys; sys.path[:0] = [%r]; from autolab import pipeline; "
            "lab = pipeline.Lab(%r, %r); "
            "pipeline.run_experiment(lab, %r, None, 'owner', target={'node': 'node-a'})"
            % (str(ROOT), str(lab.home), str(pool_path), str(fx_dead["exp"]))
        )
        dead_id = pipeline.plan(lab, fx_dead["exp"])["exp_id"]
        child = subprocess.Popen([sys.executable, "-c", code])
        self.assertTrue(wait_for(lambda: any(r["exp_id"] == dead_id and r["stage"] == "exec"
                                             for r in lab.ledger.running()), 30))
        time.sleep(0.3)
        child.send_signal(signal.SIGKILL)
        child.wait()

        # Start live-exp on node-b; its startup recover_lost cleans dead-exp while live-exp starts cleanly
        started_live = pipeline.start_background(lab, fx_live["exp"], None, "owner", actor="test",
                                                 target={"node": "node-b"})
        self.assertTrue(wait_for(lambda: any(r["exp_id"] == started_live["exp_id"]
                                             for r in lab.ledger.running()), 30))

        # Calling recover_lost again while live-exp holds its exp_lock must NOT touch live-exp
        pipeline.recover_lost(lab)
        live_rows_mid = lab.ledger.runs_of(started_live["exp_id"])
        self.assertFalse(any(r["state"] in ("lost", "residual") for r in live_rows_mid), live_rows_mid)

        lab.threads[started_live["exp_id"]].join(60)
        self.assertEqual(lab.ledger.conclusion(started_live["exp_id"])["verdict"], "supported")
        dead_rows = lab.ledger.runs_of(dead_id)
        self.assertTrue(dead_rows and any(r["state"] == "lost" for r in dead_rows), dead_rows)


class AutonomousMcpAndCli(LabCase):
    def _call(self, server, tool, arguments=None):
        reply = server.handle({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}},
        })
        res = reply["result"]
        return res["isError"], json.loads(res["content"][0]["text"])

    def test_mcp_ten_tools_spec_register_exp_list_and_cli_list(self):
        lab = self.lab()
        server = mcp.Server(lab, "owner")

        # 1. tools/list exposes all 12 tools
        listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        names = {t["name"] for t in listed}
        self.assertEqual(len(names), 12)
        self.assertEqual(names, {
            "pool_status", "spec_list", "spec_register", "exp_list", "exp_plan",
            "exp_run", "exp_status", "exp_cancel", "exp_compare", "exp_trace",
            "run_log", "run_artifact",
        })

        # 2. spec_register validates arguments and pins specs
        failed, payload = self._call(server, "spec_register", {"paths": []})
        self.assertTrue(failed)
        self.assertEqual(payload["error"], "bad_arguments")
        failed, payload = self._call(server, "spec_register", {"paths": [123]})
        self.assertTrue(failed)
        self.assertEqual(payload["error"], "bad_arguments")

        failed, registered = self._call(server, "spec_register", {
            "paths": [
                str(EX / "runtime/cpu-python.yaml"),
                str(EX / "linear/executor/executor.yaml"),
                str(EX / "linear/benchmark/benchmark.yaml"),
            ]
        })
        self.assertFalse(failed, registered)
        self.assertEqual(len(registered), 3)

        # Pin conflict refused cleanly via spec_register
        conflict_dir = self.tmp / "conflict"
        conflict_dir.mkdir()
        (conflict_dir / "fit.py").write_text("print('changed')\n", encoding="utf-8")
        (conflict_dir / "executor.yaml").write_text(
            (EX / "linear/executor/executor.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        failed, conflict = self._call(server, "spec_register", {"paths": [str(conflict_dir / "executor.yaml")]})
        self.assertTrue(failed)
        self.assertEqual(conflict["error"], "pin_conflict")

        # 3. Full autonomous MCP loop: exp_plan -> exp_run -> exp_list (filtered) -> exp_compare -> exp_trace
        failed, planned = self._call(server, "exp_plan", {"exp": str(EX / "linear/exp-ab.yaml")})
        self.assertFalse(failed, planned)
        failed, started = self._call(server, "exp_run", {
            "exp": str(EX / "linear/exp-ab.yaml"),
            "plan_digest": planned["plan_digest"],
        })
        self.assertFalse(failed, started)
        lab.threads[started["exp_id"]].join(60)

        # Second experiment (not_supported / inconclusive) to test verdict filter and limit
        failed, planned2 = self._call(server, "exp_plan", {
            "modules": {"runtime": "cpu-python@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"},
            "options": {
                "name": "list-filter-check",
                "seeds": [1],
                "tier": "smoke",
                "supported_if": ">= 0.9999",
                "not_supported_if": "< 0.0",
                "params": {"steps": 1, "lr": 0.001},
            },
        })
        self.assertFalse(failed, planned2)
        failed, started2 = self._call(server, "exp_run", {
            "modules": {"runtime": "cpu-python@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"},
            "options": {
                "name": "list-filter-check",
                "seeds": [1],
                "tier": "smoke",
                "supported_if": ">= 0.9999",
                "not_supported_if": "< 0.0",
                "params": {"steps": 1, "lr": 0.001},
            },
            "plan_digest": planned2["plan_digest"],
        })
        self.assertFalse(failed, started2)
        lab.threads[started2["exp_id"]].join(60)

        failed, all_exps = self._call(server, "exp_list", {})
        self.assertFalse(failed, all_exps)
        self.assertEqual(len(all_exps), 2)

        failed, only_sup = self._call(server, "exp_list", {"state": "done", "verdict": "supported"})
        self.assertFalse(failed, only_sup)
        self.assertEqual([e["exp_id"] for e in only_sup], [started["exp_id"]])

        failed, limited = self._call(server, "exp_list", {"limit": 1})
        self.assertFalse(failed, limited)
        self.assertEqual(len(limited), 1)

        failed, bad_state = self._call(server, "exp_list", {"state": "bogus"})
        self.assertTrue(failed)
        self.assertEqual(bad_state["error"], "bad_arguments")

        failed, bad_limit = self._call(server, "exp_list", {"limit": 0})
        self.assertTrue(failed)
        self.assertEqual(bad_limit["error"], "bad_arguments")

        # 4. CLI `autolab list` matches MCP `exp_list`
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool",
             str(self.tmp / "pool-home.yaml"), "list", "--state", "done", "--verdict", "supported", "--limit", "10"],
            capture_output=True, text=True, timeout=30, cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_rows = json.loads(proc.stdout)
        self.assertEqual([e["exp_id"] for e in cli_rows], [started["exp_id"]])


if __name__ == "__main__":
    unittest.main()
