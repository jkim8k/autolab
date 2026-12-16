"""The inventory page must equal what the product serves and what its tests prove."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab.inventory import inventory
from autolab.mori import make_server


def served_tools(command):
    requests = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    ]
    result = subprocess.run([sys.executable, "-B", "-m", "autolab", *command], cwd=ROOT, check=True,
                            input="".join(json.dumps(row) + "\n" for row in requests),
                            capture_output=True, text=True, timeout=10)
    reply = json.loads(result.stdout.splitlines()[1])
    return {tool["name"]: sorted(tool["inputSchema"]["required"]) for tool in reply["result"]["tools"]}


# AutoLab-P is a separate install unit. Without it these tests skip, unless
# AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
HAS_PHYSICAL = importlib.util.find_spec("autolab_physical") is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")


class InventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    @needs_physical
    def test_listed_tools_equal_served_tools(self):
        run = json.loads(subprocess.check_output(
            [sys.executable, "-B", "-m", "autolab", "demo", "--work-dir", str(self.work), "--profile", "autolab-p/cpu-synthetic@1"], cwd=ROOT))["run_id"]
        listed = inventory(self.work)["mcp"]["servers"]
        self.assertEqual(len(listed), 3)
        for server in listed:
            command = (["eco-mcp", "--work-dir", str(self.work), "--run-id", run, "--robot", server["robot"]]
                       if server.get("robot") else ["operator-mcp", "--work-dir", str(self.work)])
            self.assertEqual({tool["name"]: sorted(tool["required"]) for tool in server["tools"]},
                             served_tools(command), server["server"])
            for tool in server["tools"]:
                self.assertNotEqual(tool["kind"], "unknown", tool["name"])
                self.assertTrue(tool["description"], tool["name"])

    def test_code_structure_and_boundary(self):
        code = inventory(self.work)["code"]
        self.assertEqual(code["boundary"]["violations"], [])
        modules = {m["module"] for p in code["packages"] for m in p["modules"]}
        packages = {p: Path(importlib.util.find_spec(p).origin).parent
                    for p in ("autolab", "autolab_physical") if importlib.util.find_spec(p)}
        on_disk = {f"{p}.{f.stem}" if f.stem != "__init__" else p
                   for p, folder in packages.items() for f in folder.glob("*.py")}
        self.assertEqual(modules, on_disk)

    def test_page_shows_everything_and_writes_nothing(self):
        with make_server(self.work / "runs.sqlite") as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with urlopen(base + "/manage/inventory", timeout=5) as response:
                    page = response.read().decode()
                with urlopen(base + "/manage/inventory.json", timeout=5) as response:
                    data = json.loads(response.read())
                with urlopen(base + "/manage", timeout=5) as response:
                    self.assertIn('href="/manage/inventory"', response.read().decode())
            finally:
                server.shutdown()
                thread.join()
        for item in data["support"]["items"]:
            self.assertIn(f'id="{item["id"]}"', page)
        for server in data["mcp"]["servers"]:
            for tool in server["tools"]:
                self.assertIn(f"<code>{tool['name']}</code>", page)
        self.assertIn("미지원", page)
        jump = page.index('class="jump"')
        self.assertLess(jump, page.index('id="support"'))
        for anchor in ("code", "mcp", "support"):
            self.assertIn(f'href="#{anchor}"', page[jump:page.index("</nav>", jump)])
            self.assertIn(f'id="{anchor}"', page)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_source_tracks_no_generated_cache(self):
        if not (ROOT / ".git").exists():
            self.skipTest("not a git checkout; the build script checks the archive")
        tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        self.assertEqual([p for p in tracked if "__pycache__/" in p or p.endswith((".pyc", ".pyo"))], [])

    def test_inventory_without_physical_framework(self):
        shutil.copytree(ROOT / "autolab", self.work / "autolab")
        result = json.loads(subprocess.check_output(
            [sys.executable, "-B", "-E", "-S", "-S", "-m", "autolab", "inventory", "--work-dir", "runs"], cwd=self.work))
        servers = result["mcp"]["servers"]
        self.assertEqual([server["server"] for server in servers], ["autolab-operations"])
        names = {tool["name"] for tool in servers[0]["tools"]}
        self.assertFalse(names & {"room_post", "room_read", "skill_observe"})
        self.assertIn("run_submit", names)
        self.assertEqual([p["package"] for p in result["code"]["packages"]], ["autolab"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
