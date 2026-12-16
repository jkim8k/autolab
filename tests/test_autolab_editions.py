"""The basic AutoLab install unit on its own: no ECO, no RHUB, and the full CPU record lifecycle.

Every test runs a copy of the ``autolab`` package alone, with site-packages disabled, so it holds
whether or not the AutoLab-P extension is installed in the test environment.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
BASIC = "autolab/cpu-basic@1"
PHYSICAL = "autolab-p/cpu-synthetic@1"


class BasicEditionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        shutil.copytree(ROOT / "autolab", self.scratch / "autolab",
                        ignore=shutil.ignore_patterns("__pycache__"))

    def run_cli(self, *args, check=True, stdin=""):
        result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "autolab", *args], cwd=self.scratch,
                                input=stdin, capture_output=True, text=True, timeout=60)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def cli(self, *args):
        return json.loads(self.run_cli(*args).stdout)

    def test_extension_is_absent_and_physical_paths_refuse(self):
        self.assertEqual(subprocess.run([sys.executable, "-B", "-E", "-S", "-c", "import autolab_physical"],
                                        cwd=self.scratch, capture_output=True).returncode, 1)
        listed = {entry["id"]: entry for entry in self.cli("catalog")["recipes"]}
        self.assertTrue(listed[BASIC]["installed"])
        self.assertFalse(listed[PHYSICAL]["installed"])
        refused = self.run_cli("submit", "--work-dir", "w", "--study", "s", "--slot", "1", "--profile", PHYSICAL,
                               "--digest", "0" * 64, check=False)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("extension is not installed", refused.stderr)
        self.assertFalse((self.scratch / "w").exists())

        run = self.cli("demo", "--work-dir", "w")["run_id"]
        for robot in ("ranger_piper", "xarm"):
            eco = self.run_cli("eco-mcp", "--work-dir", "w", "--run-id", run, "--robot", robot, check=False)
            self.assertEqual(eco.returncode, 2)
            self.assertIn("AutoLab-P extension is not installed", eco.stderr)
            self.assertEqual(eco.stdout, "")
        self.assertFalse((self.scratch / "w" / "room.sqlite").exists())

        servers = self.cli("inventory", "--work-dir", "w")["mcp"]["servers"]
        self.assertEqual([server["server"] for server in servers], ["autolab-operations"])
        tools = [tool["name"] for tool in servers[0]["tools"]]
        self.assertFalse([name for name in tools if name.startswith("room_")], tools)

        probe = self.cli("mcp-probe", "--work-dir", "w", "--run-id", run)
        self.assertEqual(probe["cycle_state"], "verified")
        states = {check["name"]: (check["state"], check["problem"]) for check in probe["checks"]}
        self.assertEqual(states["autolab-operations"], ("verified", None))
        self.assertEqual(states["autolab-eco-skill:xarm"], ("not_applicable", "extension_missing"))
        self.assertEqual(states["autolab-eco-skill:ranger_piper"], ("not_applicable", "extension_missing"))

    def test_same_spec_seals_and_restores_without_the_extension(self):
        first = self.run_cli("demo", "--work-dir", "w").stdout
        self.assertEqual(self.run_cli("demo", "--work-dir", "w").stdout, first)
        run = json.loads(first)
        self.assertEqual(run["evidence_digest"], run["verdict"]["evidence_digest"])
        listed = {entry["id"]: entry for entry in self.cli("catalog")["recipes"]}
        self.assertEqual(run["composition_digest"], listed[BASIC]["composition_digest"])
        audit = self.cli("audit", run["run_id"], "--work-dir", "w")
        self.assertEqual(audit["integrity"], "verified")

        self.run_cli("backup", "--work-dir", "w", "--out", "backup.tar")
        self.run_cli("verify-backup", "backup.tar")
        self.run_cli("restore", "backup.tar", "--work-dir", "restored")
        restored = self.cli("audit", run["run_id"], "--work-dir", "restored")
        self.assertEqual(restored, audit)

    def test_mori_reads_the_basic_run(self):
        run = self.cli("demo", "--work-dir", "w")["run_id"]
        code = f"""
import json, threading
from pathlib import Path
from urllib.request import urlopen
from autolab.mori import make_server
server = make_server(Path("w/runs.sqlite").resolve())
thread = threading.Thread(target=server.serve_forever); thread.start()
base = "http://127.0.0.1:%d" % server.server_port
out = {{}}
try:
    for path in ("/replay/autolab/runs", "/replay/autolab/audit?run={run}", "/manage/status"):
        with urlopen(base + path, timeout=5) as response:
            out[path] = json.loads(response.read())
    for path in ("/manage", "/manage/inventory", "/record?run={run}"):
        with urlopen(base + path, timeout=5) as response:
            out[path] = response.read().decode()
finally:
    server.shutdown(); thread.join()
print(json.dumps(out))
"""
        out = json.loads(subprocess.check_output([sys.executable, "-B", "-E", "-S", "-c", code], cwd=self.scratch,
                                                 timeout=60))
        self.assertEqual([item["run_id"] for item in out["/replay/autolab/runs"]["runs"]], [run])
        self.assertEqual(out[f"/replay/autolab/audit?run={run}"]["integrity"], "verified")
        modules = {module["id"]: module["state"] for module in out["/manage/status"]["modules"]}
        self.assertEqual(modules["eco"], "missing")
        self.assertIn("검증", out[f"/record?run={run}"])
        self.assertNotIn("autolab-eco-skill", out["/manage/inventory"])

    def test_descriptive_command_names_run_the_same_commands(self):
        run = self.cli("demo", "--work-dir", "w")["run_id"]
        original = self.run_cli("eco-mcp", "--work-dir", "w", "--run-id", run, "--robot", "xarm", check=False)
        alias = self.run_cli("robot-mcp", "--work-dir", "w", "--run-id", run, "--robot", "xarm", check=False)
        self.assertEqual((alias.returncode, alias.stdout, alias.stderr),
                         (original.returncode, original.stdout, original.stderr))
        self.assertEqual(alias.returncode, 2)
        server = subprocess.Popen([sys.executable, "-B", "-E", "-S", "-m", "autolab", "view", "--work-dir", "w",
                                   "--port", "0"], cwd=self.scratch, stdout=subprocess.PIPE, text=True)
        try:
            url = server.stdout.readline().strip()
            with urlopen(url + "/replay/autolab/audit?run=" + run, timeout=5) as response:
                self.assertEqual(json.loads(response.read())["integrity"], "verified")
        finally:
            server.terminate()
            server.wait(timeout=10)
            server.stdout.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
