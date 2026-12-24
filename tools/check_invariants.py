#!/usr/bin/env python3
"""Mechanical check of the AutoLab architecture invariants (docs/design.md, invariants).

    python3 tools/check_invariants.py [--root DIR] [--workdir DIR ...] [--out FILE]

Prints one JSON document: every invariant with its violations, and the structure numbers a candidate reports
(lines, modules, stores, import graph, share of UI code). Exit status 1 if any invariant is violated.

--workdir: an AutoLab home left by a test run; it must hold exactly one SQLite database (I1, at run time).
Standard library only, so it runs before anything is installed.
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

CORE = "autolab"
LEDGER = ("autolab", "ledger.py")
SURFACES = ("cli", "mcp", "ui")
AGENT = Path("autolab/node.py")
SCHEMAS = "autolab/schemas"
# every main module declares MODULE_VERSION = "<major>.<minor>" (docs/design.md, module versions)
VERSIONED = ("digest", "store", "ledger", "spec", "pool", "node", "runner", "judge", "pipeline", "cli", "mcp", "ui")
UI_SHARE_MAX = 0.15                                          # docs/design.md, UI: the read-only UI stays small
FORBIDDEN_SPEC_FIELDS = {"target", "target_id", "host", "hostname", "gpu_uuid", "gpu", "node", "node_name"}
DEPENDENCIES = ["PyYAML>=6.0"]
# The layers inside the core, lowest first. A package may import only the packages listed for it; a package that
# is not listed is itself a violation (a new layer needs an ADR first).
LAYERS = {
    "autolab": set(),
    "autolab.digest": set(),
    "autolab.node": set(),                                   # stdlib only, sent to the node as source (I14)
    "autolab.store": {"autolab.digest"},
    "autolab.ledger": {"autolab.digest", "autolab.store"},
    "autolab.spec": {"autolab.digest"},
    "autolab.pool": set(),
    "autolab.runner": {"autolab.store"},
    "autolab.judge": {"autolab.digest", "autolab.ledger", "autolab.spec"},
    "autolab.pipeline": {"autolab.digest", "autolab.store", "autolab.ledger", "autolab.spec", "autolab.pool",
                         "autolab.node", "autolab.runner", "autolab.judge"},
    **{f"autolab.{surface}": {"autolab.pipeline"} for surface in SURFACES},
}
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bghp_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|"
                    r"\bAKIA[0-9A-Z]{16}\b|\bxox[bp]-[A-Za-z0-9-]{20,}|\bhf_[A-Za-z0-9]{30,}")
TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".md", ".txt", ".toml", ".cfg", ".sh", ".html", ".js", ".css"}
SKIP_DIRS = {".git", "__pycache__", ".venv", "build", "dist"}


def files(root, under=".", suffixes=TEXT_SUFFIXES):
    base = root / under
    if not base.exists():
        return []
    return sorted(p for p in base.rglob("*") if p.is_file() and p.suffix in suffixes
                  and not SKIP_DIRS.intersection(p.relative_to(root).parts))


def project_dependencies(text):
    """[project].dependencies of a pyproject.toml: tomllib on Python 3.11+, else a standard-library reading of
    that one array (TOML basic strings in a bracketed list are Python literals)."""
    try:
        import tomllib
    except ModuleNotFoundError:
        section = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
        found = section and re.search(r"^dependencies\s*=\s*(\[.*?\])", section.group(1), re.M | re.S)
        if not found:
            return []
        value = ast.literal_eval(re.sub(r"#[^\n]*", "", found.group(1)))
        return [str(item) for item in value]
    return tomllib.loads(text).get("project", {}).get("dependencies", [])


def module_of(root, path):
    parts = list(path.relative_to(root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(root, path):
    """Absolute module names a file imports (relative imports resolved against its package)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    package = module_of(root, path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - node.level + 1]
                name = ".".join(base + ([node.module] if node.module else []))
            else:
                name = node.module or ""
            found.append((name, node.lineno))
            found += [(f"{name}.{alias.name}", node.lineno) for alias in node.names if node.module is None]
    return found


def calls(path, dotted):
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    owner, attribute = dotted.rsplit(".", 1)
    return [node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attribute
            and isinstance(node.func.value, ast.Name) and node.func.value.id == owner]


def banned_patterns(root):
    """tools/invariants/banned*.txt: banned.txt, and any local list (banned-local.txt) beside it."""
    lines = [line for path in sorted((root / "tools/invariants").glob("banned*.txt"))
             for line in path.read_text(encoding="utf-8").splitlines()]
    return [re.compile(line.strip(), re.I) for line in lines if line.strip() and not line.lstrip().startswith("#")]


def check(root, workdirs=()):
    core_py = files(root, CORE, {".py"})
    core_all = files(root, CORE)
    result = {}

    def report(name, violations, **extra):
        result[name] = {"ok": not violations, "violations": violations, **extra}

    # I1: one store. Only autolab/ledger opens SQLite; a run leaves exactly one database.
    opened = []
    for path in core_py:
        rel = path.relative_to(root)
        if tuple(rel.parts) == LEDGER:
            continue
        opened += [f"{rel}:{line} sqlite3.connect" for line in calls(path, "sqlite3.connect")]
        opened += [f"{rel}:{line} imports {name}" for name, line in imports(root, path) if name.split(".")[0] == "sqlite3"]
    stores = {}
    for workdir in workdirs:
        found = sorted(str(p.relative_to(workdir)) for p in Path(workdir).rglob("*")
                       if p.suffix in (".sqlite", ".db", ".sqlite3"))
        stores[str(workdir)] = found
        if len(found) != 1:
            opened.append(f"{workdir}: {len(found)} SQLite files {found} (expected exactly 1)")
    report("I1_single_store", opened, workdir_stores=stores)

    # I2: no task, model, device or host names in the core.
    patterns, named = banned_patterns(root), []
    for path in core_all:
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for pattern in patterns:
                if pattern.search(line):
                    named.append(f"{path.relative_to(root)}:{number} /{pattern.pattern}/")
    report("I2_core_names", named, patterns=len(patterns))

    # I3: the core never imports tutorials, plug-ins or examples, and its layers import only downward (LAYERS).
    upward = [f"{p.relative_to(root)}:{line} imports {name}" for p in core_py for name, line in imports(root, p)
              if name.split(".")[0] in ("plugins", "tutorials", "examples", "autolab_physical")]
    for path in core_py:
        package = ".".join(module_of(root, path).split(".")[:2])
        if package not in LAYERS:
            upward.append(f"{path.relative_to(root)}: package {package} is not a declared layer")
            continue
        for name, line in imports(root, path):
            target = ".".join(name.split(".")[:2])
            if name.startswith("autolab.") and target != package and target not in LAYERS[package]:
                upward.append(f"{path.relative_to(root)}:{line} {package} imports {target} against the layer order")
    report("I3_import_direction", upward)

    # I4: surfaces call the service only; they never touch the ledger or the engine.
    reach = []
    for path in core_py:
        rel = path.relative_to(root)
        if rel.parts[1].split(".")[0] in SURFACES:
            reach += [f"{rel}:{line} imports {name}" for name, line in imports(root, path)
                      if name.startswith("autolab.") and not name.startswith("autolab.pipeline")]
    ledger_file = root / "autolab/ledger.py"
    if ledger_file.exists():                 # the ledger's writes are called from the pipeline only
        writes = ("add_run", "end_run", "lock_experiment", "set_experiment", "record_conclusion", "put_spec",
                  "add_artifacts")
        for path in core_py:
            rel = path.relative_to(root)
            if rel.name in ("pipeline.py", "ledger.py"):
                continue
            text = path.read_text(encoding="utf-8")
            reach += [f"{rel}: calls ledger.{w}" for w in writes if re.search(rf"\.{w}\(", text)]
    report("I4_single_path", reach)

    # I5: no machine identity in any spec schema.
    fields = []
    for path in files(root, SCHEMAS, {".json"}):
        def walk(node, where):
            if isinstance(node, dict):
                for key in (node.get("properties") or {}):
                    if key.lower() in FORBIDDEN_SPEC_FIELDS:
                        fields.append(f"{path.relative_to(root)}: {where}.{key}")
                for key, value in node.items():
                    walk(value, f"{where}.{key}" if key != "properties" else where)
            elif isinstance(node, list):
                for value in node:
                    walk(value, where)
        walk(json.loads(path.read_text(encoding="utf-8")), path.stem)
    report("I5_requirements_not_machines", fields)

    # I11: no secrets anywhere in the tree.
    leaked = []
    for path in files(root):
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if SECRET.search(line) and path.relative_to(root) != Path("tools/check_invariants.py"):
                leaked.append(f"{path.relative_to(root)}:{number}")
    report("I11_no_secrets", leaked)

    # I12: versioned schemas: the ledger records schema_version; every spec schema pins its schema id.
    unversioned = []
    ledger_text = (root / "autolab/ledger.py").read_text(encoding="utf-8") if (root / "autolab/ledger.py").exists() else ""
    if core_py and not re.search(r"PRAGMA user_version", ledger_text):
        unversioned.append("autolab/ledger.py: no PRAGMA user_version (schema version)")
    for path in files(root, SCHEMAS, {".json"}):
        schema = json.loads(path.read_text(encoding="utf-8"))
        if "schema" not in (schema.get("properties") or {}) or "schema" not in schema.get("required", []):
            unversioned.append(f"{path.relative_to(root)}: no required 'schema' field")
    report("I12_versioned", unversioned)

    # I13: the ledger turns on foreign keys and WAL on every connection.
    pragmas = []
    if core_py and not re.search(r"foreign_keys\s*=\s*ON", ledger_text, re.I):
        pragmas.append("autolab/ledger: no PRAGMA foreign_keys = ON")
    if core_py and not re.search(r"journal_mode\s*=\s*WAL", ledger_text, re.I):
        pragmas.append("autolab/ledger: no PRAGMA journal_mode = WAL")
    report("I13_ledger_integrity", pragmas)

    # I14: one runtime dependency; the remote agent uses the standard library only.
    deps = []
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        declared = project_dependencies(pyproject.read_text(encoding="utf-8"))
        if declared != DEPENDENCIES:
            deps.append(f"pyproject.toml dependencies {declared} != {DEPENDENCIES}")
    else:
        deps.append("pyproject.toml missing")
    if (root / AGENT).exists():
        stdlib = set(sys.stdlib_module_names)
        deps += [f"{AGENT}:{line} imports {name}" for name, line in imports(root, root / AGENT)
                 if name and name.split(".")[0] not in stdlib]
    report("I14_dependencies", deps)

    # I15: every main module declares its version (MODULE_VERSION = "1.0") and the pipeline lists them.
    missing = []
    for name in VERSIONED:
        path = root / "autolab" / f"{name}.py"
        if not path.exists():
            missing.append(f"autolab/{name}.py missing")
            continue
        text = path.read_text(encoding="utf-8")
        if not re.search(r'^MODULE_VERSION = "[0-9]+\.[0-9]+"$', text, re.M) or "MODULE_VERSION " not in text.split('"""')[1]:
            missing.append(f"autolab/{name}.py: no MODULE_VERSION constant or no version in its docstring")
    pipeline_text = (root / "autolab/pipeline.py").read_text(encoding="utf-8") if (root / "autolab/pipeline.py").exists() else ""
    listed = re.search(r"MODULE_VERSIONS = \{(.*?)\}", pipeline_text, re.S)
    for name in VERSIONED[:9]:
        if not listed or f'"{name}"' not in listed.group(1):
            missing.append(f"autolab/pipeline.py: MODULE_VERSIONS does not list {name}")
    report("I15_module_versions", missing)

    # I16: the UI (autolab/ui.py) is at most UI_SHARE_MAX of the core's lines.
    sizes = {p.stem: len(p.read_text(encoding="utf-8").splitlines()) for p in core_py}
    share = sizes.get("ui", 0) / (sum(sizes.values()) or 1)
    report("I16_ui_share", [f"autolab/ui.py is {share:.4f} of the core (> {UI_SHARE_MAX})"] if share > UI_SHARE_MAX
           else [], share=round(share, 4), limit=UI_SHARE_MAX)

    # Structure numbers (constitution rule 9).
    graph, lines = {}, {}
    for path in core_py:
        module = module_of(root, path)
        lines[str(path.relative_to(root))] = len(path.read_text(encoding="utf-8").splitlines())
        targets = sorted({".".join(name.split(".")[:2]) for name, _ in imports(root, path)
                          if name.startswith("autolab.") and ".".join(name.split(".")[:2]) != ".".join(module.split(".")[:2])})
        package = ".".join(module.split(".")[:2])
        graph.setdefault(package, set()).update(targets)
    total = sum(lines.values())
    ui = sum(n for f, n in lines.items() if Path(f).stem == "ui")
    packages = {}
    for f, n in lines.items():
        key = "/".join(Path(f).parts[:2]) if len(Path(f).parts) > 2 else f
        packages[key] = packages.get(key, 0) + n
    structure = {"core_lines": total, "core_modules": len(lines), "lines_by_package": dict(sorted(packages.items())),
                 "sqlite_open_sites": sum(len(calls(p, "sqlite3.connect")) for p in core_py),
                 "import_graph": {k: sorted(v) for k, v in sorted(graph.items())},
                 "ui_share": round(ui / total, 4) if total else 0.0,
                 "tests": len(files(root, "tests", {".py"})),
                 "test_cases": sum(len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"), re.M))
                                   for p in files(root, "tests", {".py"}))}
    ok = all(entry["ok"] for entry in result.values())
    return {"schema": "autolab.invariants.v1", "ok": ok, "invariants": result, "structure": structure}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--workdir", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = check(args.root.resolve(), args.workdir)
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
