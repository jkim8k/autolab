"""Public console: generic names, the public support scope and interface table, and probe evidence.

The page tests run a copy of the shipped packages only (no internal review files, site-packages
disabled), once as the basic edition and once with the AutoLab-P extension, the way a public
install sees them.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab import contracts  # noqa: E402
from autolab.management import probe_evidence  # noqa: E402
from autolab.management_page import render, render_inventory  # noqa: E402

# The extension may be absent; AUTOLAB_REQUIRE_PHYSICAL=1 demands it (the extension test environment).
SPEC = importlib.util.find_spec("autolab_physical")
HAS_PHYSICAL = SPEC is not None
if os.environ.get("AUTOLAB_REQUIRE_PHYSICAL") == "1" and not HAS_PHYSICAL:
    raise RuntimeError("AUTOLAB_REQUIRE_PHYSICAL=1 but autolab_physical is not importable")
needs_physical = unittest.skipUnless(HAS_PHYSICAL, "AutoLab-P extension is not installed")
PHYSICAL_SOURCE = Path(SPEC.origin).parent if HAS_PHYSICAL else None

# Files that only the internal build carries; a public install has none of them.
REVIEW_ONLY = ("interfaces.py", "interfaces_page.py", "data/interfaces.*.json", "data/support.json")
INTERNAL_NAMES = re.compile(r"\b(MORI|ECO|RHUB|ASCI)\b|I-Agent")

FETCH = """
import json, sys, threading
from pathlib import Path
from urllib.request import urlopen
from autolab.mori import make_server
server = make_server(Path("w/runs.sqlite").resolve())
thread = threading.Thread(target=server.serve_forever); thread.start()
base = "http://127.0.0.1:%d" % server.server_port
out = {}
try:
    for path in sys.argv[1:]:
        try:
            with urlopen(base + path, timeout=10) as response:
                out[path] = [response.status, response.read().decode()]
        except Exception as error:
            out[path] = [getattr(error, "code", None), ""]
finally:
    server.shutdown(); thread.join()
print(json.dumps(out))
"""


def visible(html):
    """Text a reader sees outside code identifiers: tags and <code> contents removed."""
    html = re.sub(r"<style>.*?</style>", " ", html, flags=re.S)
    html = re.sub(r"<code>.*?</code>", " ", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


class PublicInstall:
    def __init__(self, case, physical):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        case.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / "autolab", self.root / "autolab", ignore=shutil.ignore_patterns("__pycache__"))
        for pattern in REVIEW_ONLY:
            for path in (self.root / "autolab").glob(pattern):
                path.unlink()
        if physical:
            shutil.copytree(PHYSICAL_SOURCE, self.root / "autolab_physical",
                            ignore=shutil.ignore_patterns("__pycache__"))
        self.case = case

    def run(self, *args, stdin=""):
        result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "autolab", *args], cwd=self.root,
                                input=stdin, capture_output=True, text=True, timeout=120)
        self.case.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def json(self, *args):
        return json.loads(self.run(*args))

    def pages(self, *paths):
        return json.loads(subprocess.check_output([sys.executable, "-B", "-E", "-S", "-c", FETCH, *paths],
                                                  cwd=self.root, timeout=120))


class ReferenceTests(unittest.TestCase):
    def test_every_code_and_test_reference_resolves(self):
        table = contracts.load()
        ids = {row["id"] for row in table["interfaces"]}
        for row in table["interfaces"]:
            for key in ("unit", "from", "to", "input", "output", "ledger", "code", "tests"):
                self.assertIn(key, row, row["id"])
            self.assertIn(row["unit"], table["units"])
            self.assertTrue(row["code"] and row["tests"], row["id"])
            for ref in row["code"]:
                extension = ref.startswith("autolab_physical")
                expected = "extension_missing" if extension and not HAS_PHYSICAL else "found"
                self.assertEqual(contracts.code_state(ref), expected, ref)
            for ref in row["tests"]:
                self.assertEqual(contracts.test_state(ref, Path(__file__).parent), "found", ref)
        states = {item["state"] for item in table["scope"]}
        self.assertEqual(states, set(contracts.STATES))
        for item in table["scope"]:
            self.assertLessEqual(set(item["interfaces"]), ids, item["id"])
            if item["state"] != "unsupported":
                self.assertTrue(item["interfaces"], item["id"])
        self.assertIsNone(INTERNAL_NAMES.search(contracts.DATA.read_text(encoding="utf-8")))

    def test_broken_references_are_reported_not_hidden(self):
        self.assertEqual(contracts.code_state("autolab.service:no_such_function"), "missing")
        self.assertEqual(contracts.code_state("autolab.no_such_module:thing"), "missing")
        self.assertEqual(contracts.code_state("autolab_absent_extension.x:y"), "extension_missing")
        here = Path(__file__).parent
        self.assertEqual(contracts.test_state("tests/test_autolab_contracts.py::ReferenceTests::nope", here), "missing")
        self.assertEqual(contracts.test_state("tests/no_such_file.py::A::b", here), "missing")
        self.assertEqual(contracts.test_state("tests/test_autolab_contracts.py::A::b", None), "not_shipped")

    def test_empty_support_table_shows_no_zero_counts(self):
        inventory = {"version": "x", "generated_at": "t", "code": {"packages": [], "boundary": {"violations": [], "rule": ""}},
                     "mcp": {"servers": [], "skills": [], "recording": "ok", "unsupported_skills_note": ""},
                     "support": {"bundled": False, "items": [], "counts": {}}}
        page = render_inventory(inventory)
        self.assertNotIn("구현됨</span> 0", page)
        self.assertIn("지원 현황표가 포함되어 있지 않습니다", page)


class ProbeEvidenceTests(unittest.TestCase):
    STATUS = {"run_id": "run-a", "probe_id": "p1", "checked_at": "2026-01-01T00:00:00+00:00", "complete": True,
              "cycle_state": "verified",
              "checks": [{"name": "autolab-operations", "state": "verified"},
                         {"name": "autolab-eco-skill:one", "state": "not_applicable"},
                         {"name": "autolab-eco-skill:two", "state": "not_applicable"}]}

    def test_only_a_fresh_probe_of_the_same_run_changes_the_connection(self):
        self.assertEqual(probe_evidence(self.STATUS, "run-a", "autolab-operations")["state"], "probe_verified")
        self.assertEqual(probe_evidence(self.STATUS, "run-a", "autolab-eco-skill")["state"], "not_applicable")
        self.assertIsNone(probe_evidence(self.STATUS, "run-b", "autolab-operations"))
        self.assertIsNone(probe_evidence(self.STATUS, None, "autolab-operations"))
        self.assertIsNone(probe_evidence(None, "run-a", "autolab-operations"))
        stale = {**self.STATUS, "cycle_state": "unchecked",
                 "checks": [{**c, "state": "unchecked"} for c in self.STATUS["checks"]]}
        self.assertIsNone(probe_evidence(stale, "run-a", "autolab-operations"))
        failed = {**self.STATUS, "cycle_state": "failed",
                  "checks": [{"name": "autolab-operations", "state": "unavailable"}] + self.STATUS["checks"][1:]}
        self.assertEqual(probe_evidence(failed, "run-a", "autolab-operations")["state"], "probe_failed")
        incomplete = {**self.STATUS, "cycle_state": "incomplete",
                      "checks": [{**c, "state": "unavailable"} for c in self.STATUS["checks"]]}
        self.assertEqual(probe_evidence(incomplete, "run-a", "autolab-operations")["state"], "probe_failed")


class PublicPageTests(unittest.TestCase):
    PAGES = ("/", "/manage", "/manage/status", "/manage/inventory", "/manage/inventory.json",
             "/manage/interfaces", "/manage/interfaces.json", "/manage/contracts")

    def check_install(self, physical):
        install = PublicInstall(self, physical)
        run = install.json("demo", "--work-dir", "w")["run_id"]
        before = install.pages("/manage/status", "/manage", "/manage/interfaces.json")
        links = {(c["from"], c["to"]): c for c in json.loads(before["/manage/status"][1])["connections"]}
        operator = links[("operator-mcp", "asci")]
        self.assertEqual(operator["state"], "unchecked")
        self.assertIsNone(operator["evidence"])
        self.assertGreater(operator["usage"]["registered"], 0)
        # Readable log, no calls yet: zero, not unknown; registration is not a call.
        self.assertEqual(operator["usage"]["recording"], "ok")
        self.assertEqual(operator["usage"]["calls"], {"operation": 0, "probe": 0}, "registration is not a call")
        self.assertIn("호출 운영 0회 · 점검 0회", before["/manage"][1])
        self.assertNotIn("호출 수 미확인", before["/manage"][1])
        rows = {row["id"]: row for row in json.loads(before["/manage/interfaces.json"][1])["rows"]}
        self.assertEqual(rows["IF-01"]["observed"]["calls"], {"operation": 0, "probe": 0})

        install.json("mcp-probe", "--work-dir", str(install.root / "w"), "--run-id", run)
        install.run("operator-mcp", "--work-dir", str(install.root / "w"), stdin="\n".join(json.dumps(frame) for frame in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "run_status", "arguments": {"run_id": run}}},
        )) + "\n")
        out = install.pages(*self.PAGES)
        for path in self.PAGES:
            self.assertEqual(out[path][0], 200, path)
        status = json.loads(out["/manage/status"][1])
        links = {(c["from"], c["to"]): c for c in status["connections"]}
        modules = {m["id"]: m for m in status["modules"]}
        operator = links[("operator-mcp", "asci")]
        self.assertEqual(operator["state"], "probe_verified")
        self.assertEqual(modules["operator-mcp"]["state"], "probe_verified")
        self.assertEqual(operator["evidence"]["run_id"], run)
        self.assertEqual(operator["evidence"]["probe_id"], status["mcp_probe"]["probe_id"])
        self.assertEqual(operator["usage"]["calls"]["operation"], 1)
        self.assertGreaterEqual(operator["usage"]["calls"]["probe"], 1)
        self.assertEqual(operator["usage"]["recording"], "ok")
        robot = links[("eco-mcp", "eco")]
        if physical:
            self.assertEqual(robot["state"], "not_applicable")  # a basic-edition run never reaches the robot MCP
        else:
            self.assertEqual(robot["state"], "missing")
            self.assertNotIn("usage", robot)

        manage = out["/manage"][1]
        self.assertIn('href="#mcp-probe"', manage)
        self.assertIn("점검 근거", manage)
        self.assertIn("호출 운영 1회", manage)
        for path in ("/", "/manage", "/manage/inventory", "/manage/interfaces"):
            self.assertIsNone(INTERNAL_NAMES.search(visible(out[path][1])), path)

        inventory = json.loads(out["/manage/inventory.json"][1])
        support = inventory["support"]
        self.assertEqual(support["kind"], "public")
        scope = contracts.load()["scope"]
        self.assertEqual(len(support["items"]), len(scope))
        for state in contracts.STATES:
            expected = sum(item["state"] == state for item in scope)
            self.assertGreater(expected, 0)
            self.assertEqual(support["counts"][state], expected)
            self.assertIn(f"</span> {expected}", out["/manage/inventory"][1])
        self.assertTrue(all(not item["code_missing"] for item in support["items"]))
        self.assertIn('href="/manage/interfaces#IF-01"', out["/manage/inventory"][1])

        table = json.loads(out["/manage/interfaces.json"][1])
        self.assertEqual(len(table["rows"]), len(contracts.load()["interfaces"]))
        self.assertFalse(table["tests_shipped"])
        for row in table["rows"]:
            for ref, state in row["code_state"].items():
                expected = "found" if physical or not ref.startswith("autolab_physical") else "extension_missing"
                self.assertEqual(state, expected, ref)
            self.assertEqual(set(row["test_state"].values()), {"not_shipped"})
        by_id = {row["id"]: row for row in table["rows"]}
        self.assertEqual(by_id["IF-10"]["observed"]["state"], "verified")
        self.assertEqual(by_id["IF-04"]["observed"]["calls"]["probe"], 1)
        skills = by_id["IF-11"]["observed"]["registered"]["skill_observe"]
        self.assertEqual(skills > 0, physical)
        page = out["/manage/interfaces"][1]
        for row in table["rows"]:
            self.assertIn(f'<tr id="{row["id"]}">', page)
        self.assertIn("등록은 호출이 아님", page)
        self.assertEqual(out["/manage/contracts"][1].count("<tr id="), len(table["rows"]))

    def test_unreadable_call_log_gives_no_call_counts_but_keeps_registrations(self):
        install = PublicInstall(self, HAS_PHYSICAL)
        install.json("demo", "--work-dir", "w")
        (install.root / "w" / "mcp-calls.sqlite").write_bytes(b"not a database" * 100)
        out = install.pages("/manage/status", "/manage", "/manage/interfaces.json", "/manage/interfaces")
        status = json.loads(out["/manage/status"][1])
        self.assertEqual(status["mcp_recording"], "unreadable")
        for link in status["connections"]:
            if "usage" in link:
                self.assertIsNone(link["usage"]["calls"], link)
                self.assertEqual(link["usage"]["recording"], "unreadable")
                self.assertGreater(link["usage"]["registered"], 0)
                self.assertNotEqual(link["state"], "probe_verified")
        manage = out["/manage"][1]
        self.assertIn("호출 수 미확인", manage)
        self.assertIn("호출 기록 읽기 실패", manage)
        self.assertNotIn("호출 운영 0회", manage)
        table = json.loads(out["/manage/interfaces.json"][1])
        self.assertEqual(table["recording"], "unreadable")
        mcp_rows = [row for row in table["rows"] if (row["observed"] or {}).get("kind") == "mcp"]
        self.assertTrue(mcp_rows)
        for row in mcp_rows:
            self.assertIsNone(row["observed"]["calls"], row["id"])
            self.assertEqual(row["observed"]["recording"], "unreadable")
        self.assertGreater(sum(mcp_rows[0]["observed"]["registered"].values()), 0)
        page = out["/manage/interfaces"][1]
        self.assertIn("호출 수 미확인", page)
        self.assertNotIn("호출 운영 0회", page)
        probe_row = next(row for row in table["rows"] if row["id"] == "IF-10")
        self.assertEqual(probe_row["observed"]["state"], "unavailable")

    def test_basic_edition_public_pages(self):
        self.check_install(physical=False)

    @needs_physical
    def test_extension_public_pages(self):
        self.check_install(physical=True)


class RenderTests(unittest.TestCase):
    def test_failed_probe_is_shown_bad_and_linked(self):
        snapshot = {"version": "x", "checked_at": "t", "latest_run": None, "recent_runs": [], "pins": [],
                    "latest_room_messages": None, "mcp_probe": None, "mcp_recording": "ok", "access": None,
                    "mock_lane": None,
                    "modules": [{"id": key, "name": key, "version": None, "state": "unchecked", "description": ""}
                                for key in ("operator-mcp", "asci", "worker", "evidence", "mori", "eco-mcp", "eco", "rhub")],
                    "connections": [{"from": "operator-mcp", "to": "asci", "contract": "c", "state": "probe_failed",
                                     "usage": {"registered": 3, "recording": "ok", "calls": {"operation": 0, "probe": 2}},
                                     "evidence": {"state": "probe_failed", "checked_at": "t", "anchor": "#mcp-probe",
                                                  "checks": ["autolab-operations"], "probe_id": "p", "run_id": "r"}}]}
        page = render(snapshot)
        self.assertIn('<span class="badge bad">점검 실패</span>', page)
        self.assertIn('href="#mcp-probe"', page)
        self.assertIn("등록 도구 3개 · 호출 운영 0회 · 점검 2회", page)

    def test_every_public_page_style_draws_a_keyboard_focus_ring(self):
        from autolab.contracts_page import render_contracts
        from autolab.management_page import render_compare, render_record
        from autolab.mori import render_runs

        pages = {"runs": render_runs({"runs": []}), "record": render_record({}),
                 "compare": render_compare({"error": "x"}),
                 "contracts": render_contracts({"units": {}, "rows": [], "generated_at": "t", "sha256": "s",
                                                "basis": "b", "tests_shipped": False})}
        ring = re.compile(r"([^{}]*):focus[^{}]*\{[^}]*outline:\s*[2-9]px solid")
        for name, page in pages.items():
            rules = [match.group(0) for match in ring.finditer(page)]
            self.assertTrue(rules, name)
            selectors = " ".join(rules)
            for element in ("a:focus", "summary:focus", "button:focus", "input:focus"):
                self.assertIn(element, selectors, name)
            self.assertNotIn("outline:none", page.replace(" ", ""), name)
            self.assertNotIn("outline:0", page.replace(" ", ""), name)
        self.assertIn(".records:focus", pages["runs"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
