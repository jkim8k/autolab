"""Mechanical documentation coverage, docstring completeness, and relative link integrity tests."""

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DIRECTORY_READMES = (
    "autolab/README.md",
    "autolab/schemas/README.md",
    "autolab_chimera/README.md",
    "autolab_p/README.md",
    "autolab_p/schemas/README.md",
    "autolab_p/ui_assets/README.md",
    "tools/README.md",
    "tests/README.md",
    "docs/README.md",
    "skills/README.md",
)

REQUIRED_DOCS = (
    "AGENTS.md",
    "docs/agent-development-guide.md",
    *DIRECTORY_READMES,
)

MODULE_PACKAGES = (
    ("autolab", "autolab/README.md", 18),
    ("autolab_chimera", "autolab_chimera/README.md", 13),
    ("autolab_p", "autolab_p/README.md", 40),
    ("tools", "tools/README.md", 3),
)

ENRICHED_DOCSTRING_MODULES = (
    "autolab/__init__.py",
    "autolab_chimera/__init__.py",
    "autolab_p/__init__.py",
    "tools/check_invariants.py",
    "tools/check_core_invariants.py",
    "tools/check_physical_invariants.py",
)

FENCED_CODE_RE = re.compile(r"```.*?```", re.S)
INLINE_CODE_RE = re.compile(r"`[^`]*`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _strip_code(text: str) -> str:
    return INLINE_CODE_RE.sub("", FENCED_CODE_RE.sub("", text))


class DocCoverageTests(unittest.TestCase):
    def test_required_doc_files_exist_and_nonempty(self):
        missing = []
        empty = []
        for rel in REQUIRED_DOCS:
            path = ROOT / rel
            if not path.is_file():
                missing.append(rel)
            elif not path.read_text(encoding="utf-8").strip():
                empty.append(rel)
        self.assertEqual(missing, [], f"Missing required documentation files: {missing}")
        self.assertEqual(empty, [], f"Empty required documentation files: {empty}")

    def test_all_modules_listed_in_directory_readmes_and_dev_guide(self):
        dev_guide_text = (ROOT / "docs/agent-development-guide.md").read_text(encoding="utf-8")
        total_modules = 0
        missing_from_readme = []
        missing_from_guide = []

        for pkg, readme_rel, min_count in MODULE_PACKAGES:
            readme_text = (ROOT / readme_rel).read_text(encoding="utf-8")
            py_files = sorted((ROOT / pkg).glob("*.py"))
            self.assertGreaterEqual(
                len(py_files),
                min_count,
                f"Expected at least {min_count} modules in {pkg}/, found {len(py_files)}",
            )
            for py_path in py_files:
                total_modules += 1
                fname = py_path.name
                rel_mod = f"{pkg}/{fname}"
                if f"`{fname}`" not in readme_text and f"({fname})" not in readme_text:
                    missing_from_readme.append(f"{rel_mod} not listed in {readme_rel}")
                if f"`{rel_mod}`" not in dev_guide_text:
                    missing_from_guide.append(f"{rel_mod} not listed in docs/agent-development-guide.md")

        self.assertGreaterEqual(total_modules, 74)
        self.assertEqual(missing_from_readme, [], f"Modules missing from folder READMEs: {missing_from_readme}")
        self.assertEqual(
            missing_from_guide,
            [],
            f"Modules missing from docs/agent-development-guide.md: {missing_from_guide}",
        )

    def test_all_python_modules_have_docstrings_and_enriched_headers(self):
        missing_docstrings = []
        weak_enriched = []

        for pkg, _, _ in MODULE_PACKAGES:
            for py_path in sorted((ROOT / pkg).glob("*.py")):
                rel = str(py_path.relative_to(ROOT))
                tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
                doc = ast.get_docstring(tree)
                if not doc or not doc.strip():
                    missing_docstrings.append(rel)
                    continue
                if rel in ENRICHED_DOCSTRING_MODULES:
                    non_empty_lines = [line for line in doc.splitlines() if line.strip()]
                    if len(non_empty_lines) < 3:
                        weak_enriched.append(f"{rel}: only {len(non_empty_lines)} non-empty docstring lines")
                    for token in ("INPUT:", "OUTPUT:", "GUARANTEES:"):
                        if token not in doc:
                            weak_enriched.append(f"{rel}: missing {token} section in docstring")

        self.assertEqual(missing_docstrings, [], f"Modules missing docstrings: {missing_docstrings}")
        self.assertEqual(weak_enriched, [], f"Enriched docstrings incomplete: {weak_enriched}")

    def test_no_broken_relative_markdown_links(self):
        md_files = [
            ROOT / "README.md",
            ROOT / "AGENTS.md",
            *sorted((ROOT / "docs").glob("*.md")),
            *(ROOT / rel for rel in DIRECTORY_READMES),
        ]
        broken = []
        for md_path in md_files:
            cleaned = _strip_code(md_path.read_text(encoding="utf-8"))
            for match in MD_LINK_RE.finditer(cleaned):
                raw_target = match.group(1).strip()
                if not raw_target:
                    continue
                url = raw_target.split()[0].strip("<>")
                if url.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path_part = url.split("#", 1)[0]
                if not path_part:
                    continue
                resolved = (md_path.parent / path_part).resolve()
                if not resolved.exists():
                    broken.append(f"{md_path.relative_to(ROOT)} -> {url}")

        self.assertEqual(broken, [], f"Broken relative Markdown links: {broken}")

    def test_schemas_and_tests_listed_in_directory_readmes(self):
        missing = []
        for schema_dir in ("autolab/schemas", "autolab_p/schemas"):
            readme_text = (ROOT / schema_dir / "README.md").read_text(encoding="utf-8")
            for schema_path in sorted((ROOT / schema_dir).glob("*.json")):
                if f"`{schema_path.name}`" not in readme_text and f"({schema_path.name})" not in readme_text:
                    missing.append(f"{schema_dir}/{schema_path.name} missing from {schema_dir}/README.md")

        tests_readme = (ROOT / "tests/README.md").read_text(encoding="utf-8")
        for test_path in sorted((ROOT / "tests").glob("*.py")):
            if f"`{test_path.name}`" not in tests_readme and f"({test_path.name})" not in tests_readme:
                missing.append(f"tests/{test_path.name} missing from tests/README.md")

        self.assertEqual(missing, [], f"Undocumented schema or test files: {missing}")


if __name__ == "__main__":
    unittest.main()
