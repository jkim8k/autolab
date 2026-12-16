"""Basic edition without ECO/RHUB, caller grants by tool/study/run/robot, refusals change no record."""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab import access
from autolab.integration import operator_scope, operator_server_tools
from autolab.mcp_calls import read_rows
from autolab.mcp_transport import serve

BASIC, PHYSICAL = "autolab/cpu-basic@1", "autolab-p/cpu-synthetic@1"
OPS, ECOS = "autolab-operations", "autolab-eco-skill"
OP, ECO = OPS + ":", ECOS + ":"
EXPERIMENT = ("runs.sqlite", "worker.sqlite", "room.sqlite", "lane.sqlite", "mock-worker.sqlite")
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}

# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class AccessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def autolab(self, *args, token=None, check=True, stdin=None):
        env = {key: value for key, value in os.environ.items() if key != access.TOKEN_ENV}
        if token:
            env[access.TOKEN_ENV] = token
        result = subprocess.run([sys.executable, "-B", "-m", "autolab", *args], cwd=ROOT, env=env, input=stdin,
                                capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def demo(self, profile, study="demo", slot="1"):
        return json.loads(self.autolab("demo", "--work-dir", str(self.work), "--profile", profile,
                                       "--study", study, "--slot", slot).stdout)["run_id"]

    def mcp(self, role, calls, token=None, run=None, robot=None, check=True):
        args = [role, "--work-dir", str(self.work)] + (["--run-id", run, "--robot", robot] if run else [])
        lines = [INIT] + [{"jsonrpc": "2.0", "id": n, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}}
                          for n, (name, arguments) in enumerate(calls, 1)]
        result = self.autolab(*args, token=token, check=check, stdin="".join(json.dumps(l) + "\n" for l in lines))
        if not check:
            return result
        return [json.loads(line)["result"] for line in result.stdout.splitlines()][1:]

    def records(self):
        return {name: hashlib.sha256((self.work / name).read_bytes()).hexdigest()
                for name in EXPERIMENT if (self.work / name).is_file()}

    def denied(self, reply, reason):
        self.assertTrue(reply.get("isError"), reply)
        self.assertIn(f"denied ({reason})", reply["content"][0]["text"])

    # --- basic edition --------------------------------------------------------------------
    @needs_physical
    def test_basic_edition_run_never_reaches_eco_or_room(self):
        basic = self.demo(BASIC)
        before = self.records()
        for robot in ("ranger_piper", "xarm"):
            result = self.mcp("eco-mcp", [("skill_observe", {})], run=basic, robot=robot, check=False)
            self.assertEqual(result.returncode, 2)
            self.assertIn("basic edition", result.stderr)
            self.assertEqual(result.stdout, "")
        replies = self.mcp("operator-mcp", [("room_post", {"run_id": basic, "client_key": "k", "text": "hi"}),
                                            ("room_read", {"run_id": basic})])
        for reply in replies:
            self.assertTrue(reply["isError"])
            self.assertIn("basic edition", reply["content"][0]["text"])
        self.assertEqual(self.records(), before)
        self.assertFalse((self.work / "room.sqlite").exists())

        physical = self.demo(PHYSICAL, slot="2")
        observed = self.mcp("eco-mcp", [("skill_observe", {})], run=physical, robot="xarm")
        self.assertEqual(json.loads(observed[0]["content"][0]["text"])["run_id"], physical)

    def test_basic_install_serves_operator_without_room_tools(self):
        copy = self.work / "pkg"
        shutil.copytree(ROOT / "autolab", copy / "autolab")
        names = json.loads(subprocess.check_output([sys.executable, "-B", "-E", "-S", "-c", """
import json, sys
from pathlib import Path
from autolab.integration import operator_server_tools
print(json.dumps(sorted(operator_server_tools(Path("w")))))
"""], cwd=copy))
        self.assertIn("run_submit", names)
        self.assertFalse({"room_post", "room_read"} & set(names))
        result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "autolab", "eco-mcp", "--work-dir", "w",
                                 "--run-id", "x", "--robot", "xarm"], cwd=copy, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("extension is not installed", result.stderr)

    # --- caller grants --------------------------------------------------------------------
    def grant(self, **scope):
        return access.issue(self.work, scope.pop("caller", "tester"), scope.pop("tools"), scope.pop("studies", []),
                            scope.pop("runs", []), scope.pop("robots", []), scope.pop("ttl", 600))

    @needs_physical
    def test_enforced_work_dir_needs_a_valid_token_to_start(self):
        run = self.demo(PHYSICAL)
        self.assertEqual(json.loads(self.autolab("grant", "init", "--work-dir", str(self.work)).stdout)["policy"],
                         "enforced")
        before = self.records()
        for token in (None, "not-a-token"):
            for role, extra in (("operator-mcp", {}), ("eco-mcp", {"run": run, "robot": "xarm"})):
                result = self.mcp(role, [("run_status", {"run_id": run})], token=token, check=False, **extra)
                self.assertEqual(result.returncode, 2)
                self.assertIn("token", result.stderr)
        revoked = self.grant(tools=["*"], runs=["*"], robots=["*"])
        access.revoke(self.work, revoked["grant_id"])
        result = self.mcp("operator-mcp", [], token=revoked["token"], check=False)
        self.assertIn("revoked", result.stderr)
        self.assertEqual(self.records(), before)

    @needs_physical
    def test_scope_limits_tool_study_run_and_robot_and_refusals_change_no_record(self):
        run = self.demo(PHYSICAL, study="alpha")
        other = self.demo(PHYSICAL, study="beta")
        access.init(self.work)
        reader = self.grant(caller="reader", tools=[OP + t for t in ("run_status", "run_audit", "run_compare", "run_history",
                                                                     "ui_status", "run_submit", "room_post")], runs=[run])
        before = self.records()
        replies = self.mcp("operator-mcp", [
            ("run_status", {"run_id": run}),
            ("run_status", {"run_id": other}),
            ("run_collect", {"run_id": run}),
            ("run_compare", {"run_a": run, "run_b": other}),
            ("run_history", {}),
            ("run_history", {"study": "alpha"}),
            ("ui_status", {}),
            ("run_submit", {"study": "alpha", "slot": "9", "recipe_id": BASIC, "composition_digest": "x"}),
            ("room_post", {"run_id": other, "client_key": "k", "text": "hi"}),
        ], token=reader["token"])
        self.assertFalse(replies[0].get("isError"))
        self.denied(replies[1], "run_out_of_scope")
        self.denied(replies[2], "tool_out_of_scope")
        self.denied(replies[3], "run_out_of_scope")
        self.denied(replies[4], "run_out_of_scope")
        self.denied(replies[5], "study_out_of_scope")
        self.denied(replies[6], "run_out_of_scope")
        self.denied(replies[7], "study_out_of_scope")
        self.denied(replies[8], "run_out_of_scope")
        self.assertEqual(self.records(), before)
        self.assertFalse((self.work / "room.sqlite").exists())
        rows = [row for row in read_rows(self.work, "calls") if row["kind"] == "tool"]
        self.assertEqual([row["error_code"] for row in rows], [None] + ["denied"] * 8)

        creator = self.grant(caller="creator", tools=[OP + "run_submit"], studies=["alpha"])
        digest = json.loads(self.autolab("catalog").stdout)["recipes"][0]["composition_digest"]
        made = self.mcp("operator-mcp", [
            ("run_submit", {"study": "alpha", "slot": "2", "recipe_id": BASIC, "composition_digest": digest}),
            ("run_submit", {"study": "beta", "slot": "2", "recipe_id": BASIC, "composition_digest": digest}),
        ], token=creator["token"])
        self.assertFalse(made[0].get("isError"), made[0])
        self.denied(made[1], "study_out_of_scope")
        with sqlite3.connect(self.work / "runs.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM runs WHERE study = 'beta'").fetchone()[0], 1)

    @needs_physical
    def test_eco_is_bound_to_granted_run_and_robot(self):
        run = self.demo(PHYSICAL, study="alpha")
        other = self.demo(PHYSICAL, study="alpha", slot="2")
        access.init(self.work)
        arm = self.grant(caller="xarm-agent", tools=[ECO + t for t in ("skill_observe", "room_post", "room_read")], runs=[run],
                         robots=["xarm"])
        before = self.records()
        for run_id, robot in ((run, "ranger_piper"), (other, "xarm")):
            result = self.mcp("eco-mcp", [("skill_observe", {})], token=arm["token"], run=run_id, robot=robot,
                              check=False)
            self.assertEqual(result.returncode, 2)
            self.assertIn("may not", result.stderr)
        self.assertEqual(self.records(), before)
        replies = self.mcp("eco-mcp", [("skill_observe", {}), ("room_post", {"client_key": "k", "text": "hi"})],
                           token=arm["token"], run=run, robot="xarm")
        self.assertFalse(any(reply.get("isError") for reply in replies), replies)
        limited = self.grant(caller="observer", tools=[ECO + "skill_observe"], runs=[run], robots=["xarm"])
        before = self.records()
        replies = self.mcp("eco-mcp", [("room_post", {"client_key": "k2", "text": "no"})],
                           token=limited["token"], run=run, robot="xarm")
        self.denied(replies[0], "tool_out_of_scope")
        self.assertEqual(self.records(), before)

    @needs_physical
    def test_revocation_and_expiry_apply_to_a_running_server(self):
        run = self.demo(PHYSICAL)
        access.init(self.work)
        grant = self.grant(tools=[OP + "run_status"], runs=[run], ttl=600)
        clock = [__import__("time").time()]
        gate = access.Gate(self.work, OPS, grant["token"], operator_scope(self.work), clock=lambda: clock[0])
        call = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "run_status", "arguments": {"run_id": run}}}

        def lines():
            yield json.dumps(INIT) + "\n"
            yield json.dumps({**call, "id": 1}) + "\n"
            access.revoke(self.work, grant["grant_id"])
            yield json.dumps({**call, "id": 2}) + "\n"

        sink = io.StringIO()
        serve("t", operator_server_tools(self.work), source=lines(), sink=sink, gate=gate)
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertFalse(replies[1]["result"].get("isError"))
        self.assertIn("denied (revoked)", replies[2]["result"]["content"][0]["text"])

        fresh = self.grant(tools=[OP + "run_status"], runs=[run], ttl=60)
        gate = access.Gate(self.work, OPS, fresh["token"], operator_scope(self.work), clock=lambda: clock[0])
        self.assertEqual(gate.check("run_status", {"run_id": run}), "tester")
        clock[0] += 61
        with self.assertRaises(access.Denied) as caught:
            gate.check("run_status", {"run_id": run})
        self.assertEqual(caught.exception.reason, "expired")

    def test_grants_store_only_token_hashes_and_need_explicit_scope(self):
        with self.assertRaises(ValueError):
            access.issue(self.work, "x", ["*"], ["*"], [], [], 60)  # not enforced yet
        access.init(self.work)
        for bad in (dict(tools=[]), dict(tools=[OP + "run_status"]),
                    dict(tools=[OP + "run_status"], runs=["r"], ttl=float("inf")),
                    dict(tools=[OP + "run_status"], runs=["r"], ttl=0),
                    dict(tools=["run_status"], runs=["r"]), dict(tools=["other:run_status"], runs=["r"])):
            with self.assertRaises(ValueError):
                self.grant(**bad)
        issued = self.grant(tools=[OP + "run_status"], runs=["r"])
        stored = (self.work / "access.sqlite").read_bytes()
        self.assertNotIn(issued["token"].encode(), stored)
        self.assertIn(hashlib.sha256(issued["token"].encode()).hexdigest().encode(), stored)
        listed = json.loads(self.autolab("grant", "list", "--work-dir", str(self.work)).stdout)
        self.assertNotIn(issued["token"], json.dumps(listed))
        self.assertEqual([g["state"] for g in listed["grants"]], ["active"])
        self.assertNotIn("--token", self.autolab("operator-mcp", "--help").stdout)

    @needs_physical
    def test_console_shows_policy_and_grants_without_tokens(self):
        from autolab.management import snapshot
        from autolab.management_page import render
        self.demo(PHYSICAL)
        self.assertIn("호출자 검사 없음", render(snapshot(self.work / "runs.sqlite")))
        access.init(self.work)
        issued = self.grant(caller="reader", tools=[OP + "run_status"], studies=["demo"])
        page = render(snapshot(self.work / "runs.sqlite"))
        self.assertIn("호출자 검사 적용", page)
        self.assertIn("reader", page)
        self.assertNotIn(issued["token"], page)


    @needs_physical
    def test_probe_in_enforced_work_dir_uses_the_callers_token(self):
        from unittest import mock
        from autolab import mcp_probe
        run = self.demo(PHYSICAL)
        access.init(self.work)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(access.TOKEN_ENV, None)
            result = mcp_probe.probe(self.work, run)
        self.assertNotEqual(result["cycle_state"], "verified")
        self.assertEqual({check["state"] for check in result["checks"]}, {"unavailable"})
        probe = self.grant(caller="probe", tools=[OP + "run_audit", ECO + "skill_observe"], runs=[run], robots=["*"])
        with mock.patch.dict(os.environ, {access.TOKEN_ENV: probe["token"]}):
            result = mcp_probe.probe(self.work, run)
        self.assertEqual(result["cycle_state"], "verified")


    # --- policy reload, per-server grants, backup and probe ---------------------------------
    @needs_physical
    def test_backup_and_restore_keep_the_work_dir_enforced(self):
        run = self.demo(PHYSICAL)
        self.autolab("grant", "init", "--work-dir", str(self.work))
        issued = self.grant(tools=[OP + "run_status"], runs=[run])
        out = self.work.parent / (self.work.name + "-access.tar")
        self.addCleanup(lambda: out.unlink() if out.exists() else None)
        saved = json.loads(self.autolab("backup", "--work-dir", str(self.work), "--out", str(out)).stdout)
        self.assertIn("access.sqlite", saved["files"])
        target = self.work / "restored"
        self.autolab("restore", str(out), "--work-dir", str(target))
        self.assertEqual(access.policy(target), "enforced")
        refused = self.autolab("operator-mcp", "--work-dir", str(target), check=False, stdin=json.dumps(INIT) + "\n")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("token", refused.stderr)
        self.work, original = target, self.work
        try:
            replies = self.mcp("operator-mcp", [("run_status", {"run_id": run})], token=issued["token"])
        finally:
            self.work = original
        self.assertFalse(replies[0].get("isError"), replies)

    @needs_physical
    def test_policy_is_read_on_every_call_and_never_lapses_in_a_session(self):
        run = self.demo(PHYSICAL)
        gate = access.Gate(self.work, OPS, None, operator_scope(self.work))
        self.assertIsNone(gate.check("run_status", {"run_id": run}))
        access.init(self.work)
        with self.assertRaises(access.Denied) as caught:
            gate.check("run_status", {"run_id": run})
        self.assertEqual(caught.exception.reason, "no_token")

        issued = self.grant(tools=[OP + "run_status"], runs=[run])
        call = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "run_status", "arguments": {"run_id": run}}}
        before = self.records()

        def lines():
            yield json.dumps(INIT) + "\n"
            yield json.dumps({**call, "id": 1}) + "\n"
            (self.work / "access.sqlite").rename(self.work / "access.moved")
            yield json.dumps({**call, "id": 2}) + "\n"

        sink = io.StringIO()
        serve("t", operator_server_tools(self.work), source=lines(), sink=sink,
              gate=access.Gate(self.work, OPS, issued["token"], operator_scope(self.work)))
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertFalse(replies[1]["result"].get("isError"))
        self.assertIn("denied (policy_changed)", replies[2]["result"]["content"][0]["text"])
        self.assertEqual(self.records(), before)

        # An open stdio server already running picks up `grant init` on its next call.
        (self.work / "access.moved").unlink()
        source = [json.dumps(INIT) + "\n", json.dumps({**call, "id": 1}) + "\n"]

        def opening():
            yield source[0]
            yield source[1]
            access.init(self.work)
            yield json.dumps({**call, "id": 2}) + "\n"

        sink = io.StringIO()
        serve("t", operator_server_tools(self.work), source=opening(), sink=sink,
              gate=access.Gate(self.work, OPS, None, operator_scope(self.work)))
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertFalse(replies[1]["result"].get("isError"))
        self.assertIn("denied (no_token)", replies[2]["result"]["content"][0]["text"])

    @needs_physical
    def test_room_tools_are_granted_per_server(self):
        run = self.demo(PHYSICAL)
        access.init(self.work)
        operator_only = self.grant(caller="human-ui", tools=[OP + "room_post"], runs=[run], robots=["xarm"])
        eco_only = self.grant(caller="xarm-agent", tools=[ECO + "room_post", ECO + "skill_observe"], runs=[run],
                              robots=["xarm"])
        before = self.records()
        replies = self.mcp("eco-mcp", [("room_post", {"client_key": "a", "text": "x"})], token=operator_only["token"],
                           run=run, robot="xarm", check=False)
        self.assertEqual(replies.returncode, 2)  # cannot even start ECO: skill_observe is not granted there
        replies = self.mcp("operator-mcp", [("room_post", {"run_id": run, "client_key": "b", "text": "y"})],
                           token=eco_only["token"])
        self.denied(replies[0], "tool_out_of_scope")
        self.assertEqual(self.records(), before)
        posted = self.mcp("operator-mcp", [("room_post", {"run_id": run, "client_key": "c", "text": "z"})],
                          token=operator_only["token"])
        self.assertEqual(json.loads(posted[0]["content"][0]["text"])["actor"], "human")
        posted = self.mcp("eco-mcp", [("room_post", {"client_key": "d", "text": "w"})], token=eco_only["token"],
                          run=run, robot="xarm")
        self.assertEqual(json.loads(posted[0]["content"][0]["text"])["actor"], "xarm")

    @needs_physical
    def test_probe_marks_disabled_eco_not_applicable_and_keeps_real_failures(self):
        from autolab import mcp_probe
        basic = self.demo(BASIC)
        result = mcp_probe.probe(self.work, basic)
        states = {check["name"]: (check["state"], check["problem"]) for check in result["checks"]}
        self.assertEqual(states, {OPS: ("verified", None), ECOS + ":ranger_piper": ("not_applicable", "basic_edition"),
                                  ECOS + ":xarm": ("not_applicable", "basic_edition")})
        self.assertEqual(result["cycle_state"], "verified")

        physical = self.demo(PHYSICAL, slot="2")

        def broken_eco(argv, tool, arguments, accept, probe_id):
            if argv[0] == "eco-mcp":
                return "unavailable", None, "exited"
            return mcp_probe.check_server(argv, tool, arguments, accept, probe_id)

        result = mcp_probe.probe(self.work, physical, check=broken_eco)
        self.assertEqual(result["cycle_state"], "failed")
        self.assertEqual({c["problem"] for c in result["checks"] if c["name"] != OPS}, {"exited"})

        copy = self.work / "pkg"
        shutil.copytree(ROOT / "autolab", copy / "autolab")
        out = json.loads(subprocess.check_output([sys.executable, "-B", "-E", "-S", "-c", f"""
import json
from autolab import mcp_probe
print(json.dumps(mcp_probe.probe({str(self.work)!r}, {basic!r})))
"""], cwd=copy))
        self.assertEqual(out["cycle_state"], "verified")
        self.assertEqual({c["problem"] for c in out["checks"] if c["name"] != OPS}, {"extension_missing"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
