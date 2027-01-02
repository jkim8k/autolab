#!/usr/bin/env python3
"""Mechanical check of the AutoLab core architecture invariants (I1-I16; docs/design.md).

INPUT:
  Repository root path (``--root``) and optional workdir paths (``--workdir``) passed to
  ``check(root, workdirs)`` or the CLI entrypoint.
OUTPUT:
  ``autolab.invariants.v1`` JSON report containing pass/fail status, violation lists for
  all 11 static core invariants (I1-I5, I11-I16), and package structure metrics.
GUARANTEES:
  Standard-library only, strictly read-only inspection of ``autolab/`` and ``pyproject.toml``,
  AST-verified import direction and SQLite isolation, and exit status 1 on any violation.
"""
import argparse, ast, json, re, sys
from pathlib import Path

CORE, LEDGER, SURFACES, AGENT, SCHEMAS = "autolab", ("autolab", "ledger.py"), ("cli", "mcp", "ui"), Path("autolab/node.py"), "autolab/schemas"
VERSIONED = (
    "digest", "envelope", "store", "ledger", "spec", "pool", "node", "runner", "judge", "review",
    "metrics_index", "rpc", "ops", "pipeline", "cli", "mcp", "ui",
)
UI_SHARE_MAX, DEPENDENCIES = 0.15, ["PyYAML>=6.0"]
FORBIDDEN_SPEC_FIELDS = {"target", "target_id", "host", "hostname", "gpu_uuid", "gpu", "node", "node_name"}
LAYERS = {
    "autolab": set(), "autolab.digest": set(), "autolab.envelope": {"autolab.digest"},
    "autolab.node": set(), "autolab.rpc": set(),
    "autolab.store": {"autolab.digest"}, "autolab.ledger": {"autolab.digest", "autolab.store"},
    "autolab.spec": {"autolab.digest"}, "autolab.pool": set(), "autolab.runner": {"autolab.store"},
    "autolab.judge": {"autolab.digest", "autolab.ledger", "autolab.spec"},
    "autolab.review": {"autolab.digest"},
    "autolab.metrics_index": {"autolab.digest", "autolab.store"},
    "autolab.ops": {"autolab.digest", "autolab.store", "autolab.ledger", "autolab.spec", "autolab.pool", "autolab.node"},
    "autolab.pipeline": {
        "autolab.digest", "autolab.envelope", "autolab.store", "autolab.ledger", "autolab.spec", "autolab.pool",
        "autolab.node", "autolab.runner", "autolab.judge", "autolab.review",
        "autolab.metrics_index", "autolab.rpc", "autolab.ops",
    },
    **{f"autolab.{s}": {"autolab.pipeline"} for s in SURFACES},
}
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bghp_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|"
                    r"\bAKIA[0-9A-Z]{16}\b|\bxox[bp]-[A-Za-z0-9-]{20,}|\bhf_[A-Za-z0-9]{30,}")
TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".md", ".txt", ".toml", ".cfg", ".sh", ".html", ".js", ".css"}
SKIP_DIRS = {".git", "__pycache__", ".venv", "build", "dist"}
CHECKER_FILES = {Path("tools/check_invariants.py"), Path("tools/check_core_invariants.py"),
                 Path("tools/check_physical_invariants.py")}


def files(root, under=".", suffixes=TEXT_SUFFIXES):
    base = root / under
    return [] if not base.exists() else sorted(
        p for p in base.rglob("*") if p.is_file() and p.suffix in suffixes and not SKIP_DIRS.intersection(p.relative_to(root).parts))


def project_dependencies(text):
    try:
        import tomllib
        return tomllib.loads(text).get("project", {}).get("dependencies", [])
    except ModuleNotFoundError:
        sec = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
        hit = sec and re.search(r"^dependencies\s*=\s*(\[.*?\])", sec.group(1), re.M | re.S)
        return [] if not hit else [str(i) for i in ast.literal_eval(re.sub(r"#[^\n]*", "", hit.group(1)))]


def module_of(root, path):
    parts = list(path.relative_to(root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(root, path):
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    pkg = module_of(root, path).split(".")
    if path.name != "__init__.py":
        pkg = pkg[:-1]
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            found += [(a.name, n.lineno) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            name = ".".join(pkg[:len(pkg) - n.level + 1] + ([n.module] if n.module else [])) if n.level else (n.module or "")
            found.append((name, n.lineno))
            if n.module is None:
                found += [(f"{name}.{a.name}", n.lineno) for a in n.names]
    return found


def calls(path, dotted):
    owner, attr = dotted.rsplit(".", 1)
    return [n.lineno for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path)))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr
            and isinstance(n.func.value, ast.Name) and n.func.value.id == owner]


def banned_patterns(root, glob_pat="banned-core*.txt"):
    lines = [l for p in sorted((root / "tools/invariants").glob(glob_pat)) for l in p.read_text(encoding="utf-8").splitlines()]
    return [re.compile(l.strip(), re.I) for l in lines if l.strip() and not l.lstrip().startswith("#")]


def scan_banned(root, paths, patterns):
    return [f"{p.relative_to(root)}:{i} /{pat.pattern}/" for p in paths
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            for pat in patterns if pat.search(line)]


def scan_secrets(root, suffixes=TEXT_SUFFIXES):
    return [f"{p.relative_to(root)}:{i}" for p in files(root, ".", suffixes) if p.relative_to(root) not in CHECKER_FILES
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if SECRET.search(line)]


def walk_schema_forbidden(root, schema_dir, forbidden):
    out = []
    for path in files(root, schema_dir, {".json"}):
        def walk(node, where):
            if isinstance(node, dict):
                out.extend(f"{path.relative_to(root)}: {where}.{k}" for k in (node.get("properties") or {}) if k.lower() in forbidden)
                for k, v in node.items():
                    walk(v, f"{where}.{k}" if k != "properties" else where)
            elif isinstance(node, list):
                for v in node:
                    walk(v, where)
        walk(json.loads(path.read_text(encoding="utf-8")), path.stem)
    return out


def check_module_versions(root, pkg, versioned, listed_names):
    bad = []
    for name in versioned:
        path = root / pkg / f"{name}.py"
        if not path.exists():
            bad.append(f"{pkg}/{name}.py missing")
            continue
        text = path.read_text(encoding="utf-8")
        if not re.search(r'^MODULE_VERSION = "[0-9]+\.[0-9]+"$', text, re.M) or "MODULE_VERSION " not in text.split('"""')[1]:
            bad.append(f"{pkg}/{name}.py: no MODULE_VERSION constant or no version in its docstring")
    ptext = (root / pkg / "pipeline.py").read_text(encoding="utf-8") if (root / pkg / "pipeline.py").exists() else ""
    listed = re.search(r"MODULE_VERSIONS = \{(.*?)\}", ptext, re.S)
    bad += [f"{pkg}/pipeline.py: MODULE_VERSIONS does not list {n}" for n in listed_names if not listed or f'"{n}"' not in listed.group(1)]
    return bad


def run_cli(check_fn, with_workdir=False):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    if with_workdir:
        ap.add_argument("--workdir", type=Path, action="append", default=[])
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    report = check_fn(args.root.resolve(), args.workdir) if with_workdir else check_fn(args.root.resolve())
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


def check(root, workdirs=()):
    core_py, core_all, result = files(root, CORE, {".py"}), files(root, CORE), {}
    report = lambda name, v, **kw: result.__setitem__(name, {"ok": not v, "violations": v, **kw})

    opened, stores = [], {}
    for p in core_py:
        rel = p.relative_to(root)
        if tuple(rel.parts) != LEDGER:
            opened += [f"{rel}:{l} sqlite3.connect" for l in calls(p, "sqlite3.connect")]
            opened += [f"{rel}:{l} imports {n}" for n, l in imports(root, p) if n.split(".")[0] == "sqlite3"]
    for wd in workdirs:
        found = sorted(str(p.relative_to(wd)) for p in Path(wd).rglob("*") if p.suffix in (".sqlite", ".db", ".sqlite3"))
        stores[str(wd)] = found
        if len(found) != 1:
            opened.append(f"{wd}: {len(found)} SQLite files {found} (expected exactly 1)")
    report("I1_single_store", opened, workdir_stores=stores)

    patterns = banned_patterns(root)
    report("I2_core_names", scan_banned(root, core_all, patterns), patterns=len(patterns))

    upward = [f"{p.relative_to(root)}:{l} imports {n}" for p in core_py for n, l in imports(root, p)
              if n.split(".")[0] in ("plugins", "tutorials", "examples", "autolab_physical", "autolab_p", "autolab_chimera")]
    for p in core_py:
        pkg = ".".join(module_of(root, p).split(".")[:2])
        if pkg not in LAYERS:
            upward.append(f"{p.relative_to(root)}: package {pkg} is not a declared layer")
        else:
            upward += [f"{p.relative_to(root)}:{l} {pkg} imports {'.'.join(n.split('.')[:2])} against the layer order"
                       for n, l in imports(root, p)
                       if n.startswith("autolab.") and ".".join(n.split(".")[:2]) not in (pkg, *LAYERS[pkg])]
    report("I3_import_direction", upward)

    reach = [f"{p.relative_to(root)}:{l} imports {n}" for p in core_py if p.relative_to(root).parts[1].split(".")[0] in SURFACES
             for n, l in imports(root, p) if n.startswith("autolab.") and not n.startswith("autolab.pipeline")]
    if (root / "autolab/ledger.py").exists():
        writes = ("add_run", "end_run", "lock_experiment", "set_experiment", "record_conclusion", "put_spec", "add_artifacts")
        reach += [f"{p.relative_to(root)}: calls ledger.{w}" for p in core_py if p.name not in ("pipeline.py", "ledger.py")
                  for w in writes if re.search(rf"\.{w}\(", p.read_text(encoding="utf-8"))]
    report("I4_single_path", reach)

    report("I5_requirements_not_machines", walk_schema_forbidden(root, SCHEMAS, FORBIDDEN_SPEC_FIELDS))
    report("I11_no_secrets", scan_secrets(root))

    ltext = (root / "autolab/ledger.py").read_text(encoding="utf-8") if (root / "autolab/ledger.py").exists() else ""
    unver = (["autolab/ledger.py: no PRAGMA user_version (schema version)"] if core_py and not re.search(r"PRAGMA user_version", ltext) else [])
    for p in files(root, SCHEMAS, {".json"}):
        sc = json.loads(p.read_text(encoding="utf-8"))
        if "schema" not in (sc.get("properties") or {}) or "schema" not in sc.get("required", []):
            unver.append(f"{p.relative_to(root)}: no required 'schema' field")
    report("I12_versioned", unver)

    pragmas = ([m for pat, m in ((r"foreign_keys\s*=\s*ON", "autolab/ledger: no PRAGMA foreign_keys = ON"),
                                 (r"journal_mode\s*=\s*WAL", "autolab/ledger: no PRAGMA journal_mode = WAL"))
                if core_py and not re.search(pat, ltext, re.I)])
    report("I13_ledger_integrity", pragmas)

    deps = []
    if (root / "pyproject.toml").exists():
        decl = project_dependencies((root / "pyproject.toml").read_text(encoding="utf-8"))
        if decl != DEPENDENCIES:
            deps.append(f"pyproject.toml dependencies {decl} != {DEPENDENCIES}")
    else:
        deps.append("pyproject.toml missing")
    if (root / AGENT).exists():
        stdlib = set(sys.stdlib_module_names)
        deps += [f"{AGENT}:{l} imports {n}" for n, l in imports(root, root / AGENT) if n and n.split(".")[0] not in stdlib]
    report("I14_dependencies", deps)

    report("I15_module_versions", check_module_versions(root, CORE, VERSIONED, [n for n in VERSIONED if n not in SURFACES]))

    sizes = {p.stem: len(p.read_text(encoding="utf-8").splitlines()) for p in core_py}
    share = sizes.get("ui", 0) / (sum(sizes.values()) or 1)
    report("I16_ui_share", [f"autolab/ui.py is {share:.4f} of the core (> {UI_SHARE_MAX})"] if share > UI_SHARE_MAX else [],
           share=round(share, 4), limit=UI_SHARE_MAX)

    graph, lines = {}, {}
    for p in core_py:
        pkg = ".".join(module_of(root, p).split(".")[:2])
        lines[str(p.relative_to(root))] = len(p.read_text(encoding="utf-8").splitlines())
        graph.setdefault(pkg, set()).update(".".join(n.split(".")[:2]) for n, _ in imports(root, p)
                                            if n.startswith("autolab.") and ".".join(n.split(".")[:2]) != pkg)
    total, ui_n, pkgs = sum(lines.values()), sum(n for f, n in lines.items() if Path(f).stem == "ui"), {}
    for f, n in lines.items():
        k = "/".join(Path(f).parts[:2]) if len(Path(f).parts) > 2 else f
        pkgs[k] = pkgs.get(k, 0) + n
    structure = {"core_lines": total, "core_modules": len(lines), "lines_by_package": dict(sorted(pkgs.items())),
                 "sqlite_open_sites": sum(len(calls(p, "sqlite3.connect")) for p in core_py),
                 "import_graph": {k: sorted(v) for k, v in sorted(graph.items())},
                 "ui_share": round(ui_n / total, 4) if total else 0.0,
                 "tests": len(files(root, "tests", {".py"})),
                 "test_cases": sum(len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"), re.M)) for p in files(root, "tests", {".py"}))}
    return {"schema": "autolab.invariants.v1", "ok": all(e["ok"] for e in result.values()), "invariants": result, "structure": structure}


if __name__ == "__main__":
    sys.exit(run_cli(check, with_workdir=True))
