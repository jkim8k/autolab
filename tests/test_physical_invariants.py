"""Tests for AutoLab-P invariants checker (P1-P11), including adversarial negative checks."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from support import ROOT, load_mod

CHECKER = load_mod("check_invariants_p", ROOT / "tools/check_physical_invariants.py")


class InvariantTests(unittest.TestCase):
    def test_repo_passes_all_invariants_and_line_budget(self):
        rep = CHECKER.check(ROOT)
        self.assertTrue(rep["ok"], json.dumps(rep, indent=2))
        self.assertEqual(CHECKER.MAX_MODULE_LINES, 1500)
        self.assertEqual(CHECKER.MAX_NON_UI_LINES, 35000)
        self.assertEqual(CHECKER.MAX_CORE_LINES, 50000)
        self.assertLessEqual(rep["structure"]["non_ui_lines"], CHECKER.MAX_NON_UI_LINES)
        self.assertLessEqual(rep["structure"]["core_lines"], CHECKER.MAX_CORE_LINES)
        for mod_name, lines in rep["structure"]["lines_by_module"].items():
            self.assertLessEqual(lines, CHECKER.MAX_MODULE_LINES, mod_name)
        for inv in (
            "P7_module_size_cap", "P8_no_scripted_agent_hacks", "P9_honest_evidence_tier",
            "P10_installer_cli_contract", "P11_no_silent_error_swallowing", "P12_docs_tool_count_sync",
        ):
            self.assertTrue(rep["invariants"][inv]["ok"], inv)

    def test_adversarial_mutations_are_caught(self):
        def mutate_check(rel, fn, inv):
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "repo"
                shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
                fn(copy / rel)
                res = CHECKER.check(copy)["invariants"][inv]
                self.assertFalse(res["ok"], f"{inv} should fail after mutating {rel}: {res}")

        mutate_check(
            "autolab_p/env.py",
            lambda p: p.write_text("import sqlite3\n" + p.read_text(encoding="utf-8"), encoding="utf-8"),
            "P1_no_direct_sqlite",
        )
        mutate_check(
            "autolab_p/room.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\n# ranger_piper\n", encoding="utf-8"),
            "P2_no_hardcoded_names",
        )

        def add_host(p):
            doc = json.loads(p.read_text(encoding="utf-8"))
            doc["properties"]["hostname"] = {"type": "string"}
            p.write_text(json.dumps(doc), encoding="utf-8")

        mutate_check("autolab_p/schemas/environment.json", add_host, "P4_machine_free_schema")

        # P7: module exceeding 1500 lines fails
        mutate_check(
            "autolab_p/room.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\n# pad\n" * 800, encoding="utf-8"),
            "P7_module_size_cap",
        )
        # P8: hardcoded tutorial/benchmark marker OR NL intent classifier inside agent*.py fails
        mutate_check(
            "autolab_p/agent.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\n# SWECodingHarness hack\n", encoding="utf-8"),
            "P8_no_scripted_agent_hacks",
        )
        mutate_check(
            "autolab_p/agent.py",
            lambda p: p.write_text(
                p.read_text(encoding="utf-8") + "\ndef _is_hypothesis_intent(low):\n    return 'a' in low\n",
                encoding="utf-8",
            ),
            "P8_no_scripted_agent_hacks",
        )
        # P9: removing real_backend_required from physx run.py OR declaring evidence_tier: real on smoke micro-suite fails
        mutate_check(
            "tutorials/benchmarks/05-astra-robodojo-isaac-bench/harness-verified/run.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("real_backend_required", "fallback_2d"), encoding="utf-8"),
            "P9_honest_evidence_tier",
        )
        mutate_check(
            "tutorials/benchmarks/01-swe-agent-harness/exp-swe-ab.yaml",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("evidence_tier: smoke", "evidence_tier: real"), encoding="utf-8"),
            "P9_honest_evidence_tier",
        )
        # P10: missing '--' separator in gemini mcp add OR Claude Code recommendation in tutorials/ fails
        mutate_check(
            "install.sh",
            lambda p: p.write_text(
                p.read_text(encoding="utf-8").replace('gemini mcp add autolab-p -- ', 'gemini mcp add autolab-p '),
                encoding="utf-8",
            ),
            "P10_installer_cli_contract",
        )
        mutate_check(
            "tutorials/starters/01-linear-ab/README.md",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\n### With Claude Code\n", encoding="utf-8"),
            "P10_installer_cli_contract",
        )
        # P11: bare except, broad silent pass/return/assign, and silent OSError/YAML swallowing all fail
        for snippet in (
            "\ndef _bad_bare():\n    try:\n        return 1\n    except:\n        return 0\n",
            "\ndef _bad_pass():\n    try:\n        return 1\n    except Exception:\n        pass\n",
            "\ndef _bad_ret():\n    try:\n        return 1\n    except Exception:\n        return {}\n",
            "\ndef _bad_assign():\n    x = 1\n    try:\n        x = 2\n    except Exception:\n        x = None\n    return x\n",
            "\ndef _bad_io():\n    try:\n        return open('x').read()\n    except (OSError, ValueError):\n        return None\n",
        ):
            mutate_check(
                "autolab_p/room.py",
                lambda p, s=snippet: p.write_text(p.read_text(encoding="utf-8") + s, encoding="utf-8"),
                "P11_no_silent_error_swallowing",
            )
        # P11 expanded: catches silent error swallowing in autolab/ and tutorials/, truncation-to-None, & max(arm_means)
        mutate_check(
            "autolab/ops.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\ndef _bad():\n    try:\n        return 1\n    except Exception:\n        pass\n", encoding="utf-8"),
            "P11_no_silent_error_swallowing",
        )
        mutate_check(
            "tutorials/benchmarks/01-swe-agent-harness/benchmark/score.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\ndef _bad():\n    try:\n        return 1\n    except Exception:\n        pass\n", encoding="utf-8"),
            "P11_no_silent_error_swallowing",
        )
        mutate_check(
            "autolab_p/pipeline.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\ndef _bad_t(art):\n    return None if art['truncated'] else art['text']\n", encoding="utf-8"),
            "P11_no_silent_error_swallowing",
        )
        mutate_check(
            "autolab_p/agent_loop.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\ndef _bad_m(arm_means):\n    score = max(arm_means)\n    return score\n", encoding="utf-8"),
            "P11_no_silent_error_swallowing",
        )
        # P12: stale tool count or stale disconnected UI claim in README/SKILL/install.sh/agent.py fails
        mutate_check(
            "README.md",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("43-tool", "29-tool"), encoding="utf-8"),
            "P12_docs_tool_count_sync",
        )
        mutate_check(
            "install.sh",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("43 tools", "32 tools"), encoding="utf-8"),
            "P12_docs_tool_count_sync",
        )
        mutate_check(
            "autolab_p/agent.py",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("43 `autolab-p-mcp`", "39 tools"), encoding="utf-8"),
            "P12_docs_tool_count_sync",
        )
        mutate_check(
            "README.md",
            lambda p: p.write_text(p.read_text(encoding="utf-8") + "\nexplicit declared-param edits only\n", encoding="utf-8"),
            "P12_docs_tool_count_sync",
        )
        mutate_check(
            ".github/workflows/ci.yml",
            lambda p: p.write_text(p.read_text(encoding="utf-8").replace("len(phys_mcp.TOOLS) == 43", "len(phys_mcp.TOOLS) == 41"), encoding="utf-8"),
            "P12_docs_tool_count_sync",
        )


if __name__ == "__main__":
    unittest.main()
