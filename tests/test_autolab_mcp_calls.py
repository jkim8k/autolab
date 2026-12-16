"""MCP call log and connection probe."""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab import mcp_probe
from autolab.inventory import inventory
from autolab.mcp_calls import CALLS, connect, read_rows, usage
from autolab.mori import make_server

INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}

# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class CallLogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def demo(self, slot="1"):
        return json.loads(subprocess.check_output(
            [sys.executable, "-B", "-m", "autolab", "demo", "--work-dir", str(self.work), "--slot", slot, "--profile", "autolab-p/cpu-synthetic@1"],
            cwd=ROOT))["run_id"]

    def serve(self, lines, *extra):
        command = [sys.executable, "-B", "-m", "autolab", *extra]
        result = subprocess.run(command, cwd=ROOT, input="".join(lines), capture_output=True, text=True,
                                timeout=15, check=True)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def operator(self, frames):
        return self.serve([frame if isinstance(frame, str) else json.dumps(frame) + "\n" for frame in frames],
                          "operator-mcp", "--work-dir", str(self.work))

    def rows(self, kind=None):
        return [row for row in read_rows(self.work, "calls") if kind is None or row["kind"] == kind]

    def files(self):
        return {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.work.iterdir() if path.name != CALLS}

    def test_handshake_list_and_ping_record_nothing(self):
        replies = self.operator([INIT, READY, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                 {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        self.assertEqual(len(replies), 3)
        self.assertTrue(all("error" not in reply for reply in replies))
        self.assertEqual(self.rows(), [])

    def test_transport_errors_are_classified_apart_from_tools(self):
        self.operator([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},             # not_initialized
            INIT,
            "{not json\n",                                                      # parse_error
            {"jsonrpc": "1.0", "id": 2, "method": "ping"},                     # invalid_request
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"arguments": {}}},  # invalid_request
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},           # method_not_found
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "secret_tool_name"}},  # unknown_tool
        ])
        codes = [row["error_code"] for row in self.rows("transport")]
        self.assertEqual(codes, ["not_initialized", "parse_error", "invalid_request", "invalid_request",
                                 "method_not_found", "unknown_tool"])
        self.assertTrue(all(row["tool_name"] is None for row in self.rows("transport")))
        self.assertEqual(self.rows("tool"), [])
        servers = {s["server"] + str(s.get("robot")): s for s in inventory(self.work)["mcp"]["servers"]}
        operator = servers["autolab-operationsNone"]
        self.assertEqual(operator["transport_errors"]["count"], 6)
        self.assertTrue(all(tool["usage"]["state"] == "never_called" for tool in operator["tools"]))

    @needs_physical
    def test_tool_outcomes_codes_and_no_raw_content(self):
        run = self.demo()
        secret = "SECRET-TEXT-7731"
        call = lambda number, name, **arguments: {"jsonrpc": "2.0", "id": number, "method": "tools/call",
                                                  "params": {"name": name, "arguments": arguments}}
        self.operator([INIT, call(1, "run_status", run_id=run), call(2, "run_status", run_id="not-a-run"),
                       call(3, "run_status", run_id=7), call(4, "room_post", run_id=run, client_key=secret, text=secret)])
        rows = self.rows("tool")
        self.assertEqual([(r["tool_name"], r["outcome"], r["error_code"]) for r in rows],
                         [("run_status", "ok", None), ("run_status", "error", "run_error"),
                          ("run_status", "error", "invalid_arguments"), ("room_post", "ok", None)])
        self.assertEqual([r["run_id"] for r in rows], [run, None, None, run])
        self.assertEqual({r["origin"] for r in rows}, {"operation"})
        self.assertNotIn(secret.encode(), (self.work / CALLS).read_bytes())
        self.assertNotIn(b"not-a-run", (self.work / CALLS).read_bytes())

    @needs_physical
    def test_last_call_is_judged_by_sequence_within_the_same_second(self):
        run = self.demo()
        with closing(connect(self.work)) as db, db:
            for outcome, code in (("ok", None), ("error", "run_error")):
                db.execute("""INSERT INTO calls (kind, server_id, run_id, robot_id, tool_name, called_at, outcome,
                              error_code, origin) VALUES ('tool', 'autolab-operations', ?, NULL, 'run_audit',
                              '2026-12-15T00:00:00+00:00', ?, ?, 'operation')""", (run, outcome, code))
        tools, _, _ = usage(self.work)
        entry = tools[("autolab-operations", None, "run_audit")]
        self.assertEqual(entry["state"], "recent_error")
        self.assertEqual(entry["last_ok"]["at"], entry["last_error"]["at"])
        self.assertIsNotNone(entry["last_ok"])

    @needs_physical
    def test_probe_verifies_three_servers_and_changes_no_record(self):
        run = self.demo()
        before = self.files()
        self.assertNotIn("room.sqlite", before)
        status = mcp_probe.probe(self.work, run)
        self.assertTrue(status["complete"])
        self.assertEqual([(c["name"], c["state"], c["tools"], c["checked_tool"]) for c in status["checks"]],
                         [("autolab-operations", "verified", 14, "run_audit"),
                          ("autolab-eco-skill:ranger_piper", "verified", 3, "skill_observe"),
                          ("autolab-eco-skill:xarm", "verified", 3, "skill_observe")])
        self.assertEqual(self.files(), before)
        probe_rows = [r for r in self.rows("tool") if r["origin"] == "probe"]
        self.assertEqual(len(probe_rows), 3)
        self.assertEqual({r["probe_id"] for r in probe_rows}, {status["probe_id"]})
        later = datetime.fromisoformat(status["checked_at"]) + timedelta(seconds=121)
        self.assertTrue(all(c["state"] == "unchecked" and c["problem"] == "stale"
                            for c in mcp_probe.status(self.work, now=later)["checks"]))

    @needs_physical
    def test_probe_of_another_run_or_robot_is_unavailable(self):
        run = self.demo()
        other = "00000000-0000-0000-0000-000000000001"
        states = {c["name"]: (c["state"], c["problem"]) for c in mcp_probe.probe(self.work, other)["checks"]}
        self.assertEqual(states["autolab-operations"], ("unavailable", "call_error"))
        self.assertEqual(states["autolab-eco-skill:xarm"][0], "unavailable")

        def swapped(argv, tool, arguments, accept, probe_id):
            if "xarm" in argv:
                argv = [part if part != "xarm" else "ranger_piper" for part in argv]
            return mcp_probe.check_server(argv, tool, arguments, accept, probe_id)

        states = {c["name"]: (c["state"], c["problem"]) for c in mcp_probe.probe(self.work, run, check=swapped)["checks"]}
        self.assertEqual(states["autolab-eco-skill:xarm"], ("unavailable", "binding_mismatch"))
        self.assertEqual(states["autolab-eco-skill:ranger_piper"], ("verified", None))

    @needs_physical
    def test_interrupted_cycle_is_not_verified_and_hides_no_failure(self):
        run = self.demo()
        self.assertTrue(mcp_probe.probe(self.work, run)["complete"])
        code = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
from autolab import mcp_probe
calls = []
def stop_on_second(*args):
    calls.append(1)
    if len(calls) == 2:
        os._exit(9)
    return mcp_probe.check_server(*args)
mcp_probe.probe({str(self.work)!r}, {run!r}, check=stop_on_second)
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 9)
        status = mcp_probe.status(self.work)
        self.assertFalse(status["complete"])
        self.assertEqual(status["cycle_state"], "incomplete")
        self.assertEqual([(c["state"], c["observed"], c["problem"]) for c in status["checks"]],
                         [("unavailable", "verified", "incomplete_cycle"), ("unavailable", None, "interrupted"),
                          ("unavailable", None, "interrupted")])

    @needs_physical
    def test_cycle_without_end_row_is_never_verified(self):
        run = self.demo()
        code = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
from autolab import mcp_probe
original = mcp_probe._row
def stop_before_end(db, probe_id, phase, *args, **kwargs):
    if phase == "end":
        db.commit()
        os._exit(9)
    return original(db, probe_id, phase, *args, **kwargs)
mcp_probe._row = stop_before_end
mcp_probe.probe({str(self.work)!r}, {run!r})
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 9)
        status = mcp_probe.status(self.work)
        self.assertEqual(status["cycle_state"], "incomplete")
        self.assertFalse(status["complete"])
        self.assertEqual([(c["state"], c["observed"]) for c in status["checks"]], [("unavailable", "verified")] * 3)
        self.assertNotIn("verified", {c["state"] for c in status["checks"]})

    @needs_physical
    def test_overlapping_probes_each_return_their_own_cycle(self):
        first, second = self.demo("1"), self.demo("2")
        results, started = {}, threading.Event()

        def slow(*args):
            started.set()
            time.sleep(0.4)
            return mcp_probe.check_server(*args)

        earlier = threading.Thread(target=lambda: results.update(a=mcp_probe.probe(self.work, first, check=slow)))
        earlier.start()
        started.wait(10)
        results["b"] = mcp_probe.probe(self.work, second)
        earlier.join()
        self.assertEqual(results["a"]["run_id"], first)
        self.assertEqual(results["b"]["run_id"], second)
        self.assertNotEqual(results["a"]["probe_id"], results["b"]["probe_id"])
        self.assertEqual(results["a"]["cycle_state"], "verified")
        self.assertEqual(mcp_probe.status(self.work)["probe_id"], results["b"]["probe_id"])  # UI: latest start

    @needs_physical
    def test_unreadable_call_log_keeps_the_experiment_console(self):
        run = self.demo()
        (self.work / CALLS).write_bytes(b"not a database" * 100)
        with make_server(self.work / "runs.sqlite") as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                status = json.loads(urlopen(base + "/manage/status").read())
                manage = urlopen(base + "/manage").read().decode()
                listing = json.loads(urlopen(base + "/manage/inventory.json").read())
                urlopen(base + "/manage/inventory").read()
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(status["latest_run"]["run_id"], run)
        self.assertEqual(status["mcp_recording"], "unreadable")
        self.assertEqual(status["mcp_probe"]["cycle_state"], "unavailable")
        self.assertEqual({c["problem"] for c in status["mcp_probe"]["checks"]}, {"log_unreadable"})
        self.assertIn("호출 기록 읽기 실패", manage)
        self.assertIn(run, manage)
        self.assertEqual({t["usage"]["state"] for s in listing["mcp"]["servers"] for t in s["tools"]}, {"log_unavailable"})

    @needs_physical
    def test_status_and_pages_show_probe_and_recording_failure(self):
        run = self.demo()
        mcp_probe.probe(self.work, run)
        (self.work / CALLS).rename(self.work / "calls.bak")
        (self.work / CALLS).mkdir()
        replies = self.operator([INIT, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": "run_status", "arguments": {"run_id": run}}}])
        self.assertFalse(replies[1]["result"].get("isError"))
        (self.work / CALLS).rmdir()
        (self.work / "calls.bak").rename(self.work / CALLS)
        with make_server(self.work / "runs.sqlite") as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                status = json.loads(urlopen(base + "/manage/status").read())
                manage = urlopen(base + "/manage").read().decode()
                page = urlopen(base + "/manage/inventory").read().decode()
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(status["mcp_recording"], "unwritable")
        self.assertEqual(set(status["mcp_probe"]), {"run_id", "probe_id", "checked_at", "complete", "cycle_state", "checks"})
        self.assertEqual(status["mcp_probe"]["cycle_state"], "verified")
        self.assertEqual({c["state"] for c in status["mcp_probe"]["checks"]}, {"verified"})
        self.assertIn('id="mcp-probe"', manage)
        self.assertIn("호출 기록 불가", manage)
        self.assertIn("최근 성공", page)
        self.assertIn("미호출", page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
