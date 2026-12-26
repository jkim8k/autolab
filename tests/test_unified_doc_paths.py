"""Regression checks: zero stale pre-unification paths/URLs and complete 20-tool MCP superset."""

import re, unittest
from autolab import mcp as core_mcp
from autolab_p import mcp as phys_mcp
from support import ROOT

SKIP_DIRS = {".git", "__pycache__", "build", "dist", ".venv"}


class UnifiedDocAndSurfaceTests(unittest.TestCase):
    def test_zero_stale_tutorial_paths_and_urls_across_all_docs(self):
        unprefixed, old_p_dir, wrong_urls = [], [], []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".sh", ".toml"}: continue
            rel = path.relative_to(ROOT).as_posix()
            if SKIP_DIRS.intersection(path.relative_to(ROOT).parts) or rel.startswith("docs/promotion-"): continue
            text = path.read_text(encoding="utf-8")
            unprefixed.extend(f"{rel}: {h}" for h in re.findall(r"(?<!core/)(?<!physical/)tutorials/0[1-7]-[a-z0-9-]+", text))
            if "autolab-p-tutorials" in text: old_p_dir.append(rel)
            if ("jkim8k/autolab" + "-p") in text: wrong_urls.append(rel)
        self.assertEqual((unprefixed, old_p_dir, wrong_urls), ([], [], []))
        self.assertIn("https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("https://github.com/jkim8k/autolab.git", (ROOT / "install.sh").read_text(encoding="utf-8"))

    def test_unified_primary_mcp_is_complete_20_tool_superset(self):
        core_tools, phys_tools = set(core_mcp.TOOLS), set(phys_mcp.TOOLS)
        self.assertEqual(len(phys_tools), 20)
        self.assertTrue(core_tools.issubset(phys_tools), sorted(core_tools - phys_tools))


if __name__ == "__main__":
    unittest.main()
