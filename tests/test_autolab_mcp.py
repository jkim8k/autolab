"""CPU transport and authorization checks through the two stdio entrypoints."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class McpContractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = directory.name

    def cli_run(self, slot="1", profile="autolab-p/cpu-synthetic@1"):
        result = subprocess.check_output(
            [sys.executable, "-B", "-m", "autolab", "demo", "--work-dir", self.work, "--slot", slot, "--profile", profile],
            cwd=ROOT,
        )
        return json.loads(result)

    def invoke(self, role, calls, run_id=None, robot=None):
        command = [sys.executable, "-B", "-m", "autolab", role, "--work-dir", self.work]
        if run_id:
            command.extend(["--run-id", run_id, "--robot", robot])
        requests = [
            {"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        for number, (method, params) in enumerate(calls, 1):
            requests.append({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        result = subprocess.run(command, cwd=ROOT, input="".join(json.dumps(row) + "\n" for row in requests),
                                capture_output=True, text=True, check=True, timeout=10)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(replies), 1 + len(calls))
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2024-11-05")
        return replies[1:]

    def tool(self, name, **arguments):
        return "tools/call", {"name": name, "arguments": arguments}

    def content(self, reply):
        self.assertFalse(reply["result"].get("isError"), reply)
        return json.loads(reply["result"]["content"][0]["text"])

    def test_operator_and_cli_share_asci_and_cannot_use_robot_skill(self):
        expected = self.cli_run(profile="autolab/cpu-basic@1")  # run_launch is the basic example path
        replies = self.invoke("operator-mcp", [
            ("tools/list", {}),
            self.tool("run_launch", study="demo", slot="1"),
            self.tool("run_status", run_id=expected["run_id"]),
            self.tool("run_collect", run_id=expected["run_id"]),
            self.tool("skill_observe"),
        ])
        available = {tool["name"] for tool in replies[0]["result"]["tools"]}
        self.assertIn("run_launch", available)
        self.assertNotIn("skill_observe", available)
        self.assertEqual(self.content(replies[1]), expected)
        self.assertEqual(self.content(replies[2]), expected)
        self.assertEqual(self.content(replies[3]), expected)
        self.assertEqual(replies[4]["error"]["code"], -32602)

    @needs_physical
    def test_operator_submits_exactly_the_reviewed_registered_composition(self):
        spec_id = "autolab/cpu-basic@1"
        listed, planned, unknown, mismatch = self.invoke("operator-mcp", [
            self.tool("recipe_catalog"),
            self.tool("run_plan", recipe_id=spec_id),
            self.tool("run_plan", recipe_id="not-registered"),
            self.tool("run_submit", study="demo", slot="1", recipe_id=spec_id, composition_digest="different"),
        ])
        self.assertTrue(unknown["result"]["isError"])
        self.assertTrue(mismatch["result"]["isError"])
        self.assertEqual([p.name for p in Path(self.work).iterdir()], ["mcp-calls.sqlite"])  # only the call log
        plan = self.content(planned)
        self.assertEqual({r["id"]: r["modules"] for r in self.content(listed)["recipes"]}[spec_id], plan["modules"])
        request = self.tool("run_submit", study="demo", slot="1", recipe_id=spec_id,
                            composition_digest=plan["composition_digest"])
        first, retried = self.invoke("operator-mcp", [request, request])
        run = self.content(first)
        self.assertEqual(run["composition_digest"], plan["composition_digest"])
        self.assertEqual(self.content(retried), run)

    @needs_physical
    def test_operator_can_plan_and_inspect_ui_without_altering_runs(self):
        replies = self.invoke("operator-mcp", [
            self.tool("ui_plan", port=18765),
            self.tool("ui_status"),
            self.tool("ui_plan", port=22),
        ])
        plan = self.content(replies[0])
        self.assertEqual(plan["state"], "planned")
        self.assertEqual(plan["urls"]["management"], "http://127.0.0.1:18765/manage")
        self.assertEqual(plan["argv"], ["autolab", "mori", "--work-dir", self.work, "--port", "18765"])
        status = self.content(replies[1])
        self.assertEqual({module["id"]: module["state"] for module in status["modules"]}["mori"], "unchecked")
        self.assertTrue(replies[2]["result"]["isError"])
        self.assertEqual([p.name for p in Path(self.work).iterdir()], ["mcp-calls.sqlite"])  # only the call log

        run_id = self.cli_run()["run_id"]
        blocked = self.invoke("eco-mcp", [self.tool("ui_plan"), self.tool("ui_status")], run_id, "xarm")
        self.assertTrue(all(reply["error"]["code"] == -32602 for reply in blocked))

    @needs_physical
    def test_operator_history_and_audit_are_read_only(self):
        run = self.cli_run()
        database = Path(self.work) / "runs.sqlite"
        previous = database.read_bytes()
        replies = self.invoke("operator-mcp", [
            self.tool("run_history", study="demo", limit=1),
            self.tool("run_history", study="missing"),
            self.tool("run_audit", run_id=run["run_id"]),
            self.tool("run_history", limit=101),
        ])
        self.assertEqual(self.content(replies[0]), {"runs": [run]})
        self.assertEqual(self.content(replies[1]), {"runs": []})
        self.assertEqual(self.content(replies[2])["integrity"], "verified")
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(database.read_bytes(), previous)

    @needs_physical
    def test_room_restarts_and_filters_actor_recipient_and_run(self):
        run_id = self.cli_run()["run_id"]
        other = self.cli_run("2")["run_id"]
        sent = self.invoke("operator-mcp", [
            self.tool("room_post", run_id=run_id, client_key="one", text="Check the book"),
            self.tool("room_post", run_id=run_id, client_key="private", text="For Ranger", audience="ranger_piper"),
            self.tool("room_post", run_id=other, client_key="one", text="Other run"),
        ])
        self.assertEqual(self.content(sent[0])["actor"], "human")
        ranger = self.invoke("eco-mcp", [
            self.tool("room_read"),
            self.tool("room_post", client_key="ready", text="Ready", audience="xarm"),
        ], run_id, "ranger_piper")
        self.assertEqual([row["text"] for row in self.content(ranger[0])["messages"]], ["Check the book", "For Ranger"])
        duplicate = self.invoke("eco-mcp", [
            self.tool("room_post", client_key="ready", text="Ready", audience="xarm"),
        ], run_id, "ranger_piper")
        self.assertEqual(self.content(ranger[1]), self.content(duplicate[0]))
        xarm = self.invoke("eco-mcp", [
            self.tool("room_read"),
            self.tool("room_read", after=self.content(duplicate[0])["seq"]),
            self.tool("room_read", run_id=other),
            self.tool("run_launch", study="demo", slot="3"),
            self.tool("skill_observe"),
            self.tool("skill_observe", robot="ranger_piper"),
        ], run_id, "xarm")
        self.assertEqual([row["text"] for row in self.content(xarm[0])["messages"]], ["Check the book", "Ready"])
        self.assertEqual(self.content(xarm[1])["messages"], [])
        for reply in (xarm[2], xarm[3], xarm[5]):
            self.assertEqual(reply["error"]["code"], -32602)
        observed = self.content(xarm[4])
        self.assertEqual(observed["robot"], "xarm")
        self.assertEqual(observed["run_id"], run_id)
        self.assertEqual(observed["observation"], {"kind": "synthetic", "visible_object": "book"})

    @needs_physical
    def test_physical_framework_runs_without_experiment_engine(self):
        workspace = Path(self.work)
        shutil.copytree(Path(importlib.util.find_spec("autolab_physical").origin).parent, workspace / "autolab_physical")
        code = """
from pathlib import Path
from autolab_physical.eco import eco_tools, human_tools
assert not Path('autolab').exists()
db = Path('room.sqlite')
human = human_tools(db, lambda run_id: None)
human['room_post'][0]('r1', 'one', 'Ready?')
eco = eco_tools(db, 'r1', 'xarm', lambda run, robot: {'run': run, 'robot': robot})
assert eco['room_read'][0]()['messages'][0]['text'] == 'Ready?'
assert eco['skill_observe'][0]()['observation'] == {'run': 'r1', 'robot': 'xarm'}
"""
        subprocess.run([sys.executable, "-B", "-E", "-S", "-S", "-c", code], cwd=workspace, check=True)

    def test_experiment_cli_runs_without_physical_framework(self):
        workspace = Path(self.work)
        shutil.copytree(ROOT / "autolab", workspace / "autolab")
        result = subprocess.check_output(
            [sys.executable, "-B", "-E", "-S", "-S", "-m", "autolab", "demo", "--work-dir", "experiment"],
            cwd=workspace,
        )
        self.assertEqual(json.loads(result)["collection"], "collected")


if __name__ == "__main__":
    unittest.main(verbosity=2)
