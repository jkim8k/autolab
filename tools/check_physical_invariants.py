#!/usr/bin/env python3
"""Mechanical check of the AutoLab-P physical extension invariants (P1-P6). Standard library only."""
import json, re, sys
from pathlib import Path

_TOOLS = str(Path(__file__).resolve().parent)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

import check_core_invariants as core_inv  # noqa: E402

CORE, SCHEMAS, SURFACES, MAX_NON_UI_LINES, MAX_CORE_LINES = (
    "autolab_p", "autolab_p/schemas", ("cli", "mcp", "ui", "agent"), 6500, 8700,
)
VERSIONED = (
    "env", "safety", "rollout", "room", "templates", "problems", "scaffold", "adapters", "sim",
    "pipeline", "agent", "cli", "mcp", "ui",
)
FORBIDDEN_SCHEMA_FIELDS = {
    "host", "hostname", "node", "node_name", "gpu", "gpu_uuid", "target", "target_id",
    "local_path", "serial", "serial_number", "ip", "ip_address", "mac_address", "device_path", "usb_port",
}
LAYERS = {
    "autolab_p": set(), "autolab_p.env": set(), "autolab_p.safety": set(), "autolab_p.room": set(),
    "autolab_p.rollout": {"autolab_p.safety"}, "autolab_p.templates": set(),
    "autolab_p.problems": {"autolab_p.templates"},
    "autolab_p.scaffold": {"autolab_p.env", "autolab_p.templates"},
    "autolab_p.adapters": {"autolab_p.scaffold"},
    "autolab_p.sim": {"autolab_p.env", "autolab_p.safety", "autolab_p.rollout", "autolab_p.scaffold", "autolab_p.adapters"},
    "autolab_p.pipeline": {
        "autolab_p.env", "autolab_p.safety", "autolab_p.rollout", "autolab_p.room",
        "autolab_p.templates", "autolab_p.problems", "autolab_p.scaffold", "autolab_p.adapters", "autolab_p.sim",
    },
    "autolab_p.cli": {"autolab_p.pipeline"}, "autolab_p.mcp": {"autolab_p.pipeline"},
    "autolab_p.agent": {"autolab_p.pipeline"},
    "autolab_p.ui": {"autolab_p.pipeline", "autolab_p.agent"},
}
TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".md", ".txt", ".toml", ".cfg", ".sh", ".css"}


def check(root):
    root = Path(root)
    core_py, core_all, result = core_inv.files(root, CORE, {".py"}), core_inv.files(root, CORE, TEXT_SUFFIXES), {}
    report = lambda name, v, **kw: result.__setitem__(name, {"ok": not v, "violations": v, **kw})

    p1 = []
    for path in core_py:
        rel = path.relative_to(root)
        p1 += [f"{rel}:{l} imports {n}" for n, l in core_inv.imports(root, path)
               if n.split(".")[0] == "sqlite3" or n.startswith("autolab.ledger")]
        if re.search(r"sqlite3\.connect|\.ledger\.", path.read_text(encoding="utf-8")):
            p1.append(f"{rel}: direct SQLite/ledger access")
    report("P1_no_direct_sqlite", p1)

    patterns = core_inv.banned_patterns(root, "banned-physical*.txt")
    report("P2_no_hardcoded_names", core_inv.scan_banned(root, core_all, patterns), patterns=len(patterns))

    p3 = []
    for path in core_py:
        rel = path.relative_to(root)
        pkg = ".".join(core_inv.module_of(root, path).split(".")[:2])
        if pkg not in LAYERS:
            p3.append(f"{rel}: undeclared layer {pkg}")
            continue
        for name, line in core_inv.imports(root, path):
            if name.split(".")[0] in ("tutorials", "examples", "plugins"):
                p3.append(f"{rel}:{line} imports {name}")
            if name.startswith("autolab_p.") and ".".join(name.split(".")[:2]) not in (pkg, *LAYERS[pkg]):
                p3.append(f"{rel}:{line} {pkg} imports {'.'.join(name.split('.')[:2])} against layer order")
            if rel.stem in SURFACES and name.startswith("autolab."):
                p3.append(f"{rel}:{line} surface imports {name} directly instead of autolab_p.pipeline")
    report("P3_import_direction", p3)

    p4 = core_inv.walk_schema_forbidden(root, SCHEMAS, FORBIDDEN_SCHEMA_FIELDS)
    for path in core_inv.files(root, SCHEMAS, {".json"}):
        sc = json.loads(path.read_text(encoding="utf-8"))
        if "schema" not in (sc.get("properties") or {}) or "schema" not in sc.get("required", []):
            p4.append(f"{path.relative_to(root)}: missing required 'schema' field")
    report("P4_machine_free_schema", p4)

    report("P5_module_versions", core_inv.check_module_versions(root, CORE, VERSIONED, [n for n in VERSIONED if n not in SURFACES]))
    report("P6_no_secrets", core_inv.scan_secrets(root, TEXT_SUFFIXES))

    lines = {str(p.relative_to(root)): len(p.read_text(encoding="utf-8").splitlines()) for p in core_py}
    ui_lines = sum(n for f, n in lines.items() if Path(f).stem == "ui")
    structure = {
        "core_lines": sum(lines.values()), "non_ui_lines": sum(lines.values()) - ui_lines, "ui_lines": ui_lines,
        "core_modules": len(lines), "lines_by_module": dict(sorted(lines.items())),
        "tests": len(core_inv.files(root, "tests", {".py"})),
        "test_cases": sum(len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"), re.M))
                          for p in core_inv.files(root, "tests", {".py"})),
    }
    return {"schema": "autolab_p.invariants.v1", "ok": all(v["ok"] for v in result.values()), "invariants": result, "structure": structure}


if __name__ == "__main__":
    sys.exit(core_inv.run_cli(check))
