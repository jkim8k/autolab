#!/usr/bin/env python3
"""Unified mechanical check of AutoLab core (I1-I16) and AutoLab-P extension (P1-P12) invariants.

INPUT:
  Repository root path (``--root``), optional workdir paths (``--workdir``) for single-SQLite
  verification, and optional JSON report output path (``--out``).
OUTPUT:
  Structured ``autolab_p.unified_invariants.v1`` JSON report on stdout (and optional file)
  plus exit status 0 iff all 23 mechanical invariants pass (1 otherwise).
GUARANTEES:
  Standard-library only, read-only over the repository tree, deterministic across Python
  3.10 and 3.12, and fails closed whenever any core or extension invariant is violated.
"""
import sys
from pathlib import Path

_TOOLS = str(Path(__file__).resolve().parent)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

import check_core_invariants  # noqa: E402
import check_physical_invariants  # noqa: E402

project_dependencies = check_core_invariants.project_dependencies


def check(root, workdirs=()):
    root = Path(root).resolve()
    core = check_core_invariants.check(root, workdirs)
    if not (root / "autolab_p").is_dir():
        return core
    physical = check_physical_invariants.check(root)
    return {
        "schema": "autolab_p.unified_invariants.v1",
        "ok": bool(core["ok"] and physical["ok"]),
        "invariants": {**core["invariants"], **physical["invariants"]},
        "core_ok": core["ok"],
        "physical_ok": physical["ok"],
        "structure": {
            **core["structure"],
            "physical_core_lines": physical["structure"]["core_lines"],
            "physical_core_modules": physical["structure"]["core_modules"],
            "physical_lines_by_module": physical["structure"]["lines_by_module"],
        },
    }


if __name__ == "__main__":
    sys.exit(check_core_invariants.run_cli(check, with_workdir=True))
