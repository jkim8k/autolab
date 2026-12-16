"""Management console navigation: no results tab, recent runs open their records."""

import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autolab.mori import make_server


class ManageNavigationTests(unittest.TestCase):
    def test_recent_runs_link_to_records_without_results_tab(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            work = Path(scratch)

            def demo(slot):
                return json.loads(subprocess.check_output(
                    [sys.executable, "-B", "-m", "autolab", "demo", "--work-dir", str(work), "--slot", slot],
                    cwd=ROOT))["run_id"]

            first, repeated, second = demo("1"), demo("1"), demo("2")
            self.assertEqual(first, repeated)
            with make_server(work / "runs.sqlite") as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"

                def get(path):
                    with urlopen(base + path, timeout=5) as response:
                        return response.read().decode()
                try:
                    pages = {path: get(path) for path in ("/manage", "/manage/inventory", f"/record?run={first}")}
                    links = re.findall(r'class="record-link" href="/record\?run=([0-9a-f-]+)"', pages["/manage"])
                    records = {run: get(f"/record?run={run}") for run in links}
                    status = json.loads(get("/manage/status"))
                finally:
                    server.shutdown()
                    thread.join()
        for path, page in pages.items():
            header = page[page.index("<header>"):page.index("</header>")]
            self.assertNotIn("실험 결과", header, path)
            self.assertNotIn('href="/"', header, path)
        self.assertEqual(links, [second, first])
        self.assertEqual([row["run_id"] for row in status["recent_runs"]], [second, first])
        for run, page in records.items():
            self.assertIn("무결성 확인", page)
            self.assertIn(run, page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
