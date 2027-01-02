#!/usr/bin/env python3
"""Mechanical check of the AutoLab-P extension invariants (P1-P12).

INPUT:
  Repository root path (``--root``) passed to ``check(root)`` or the CLI entrypoint.
OUTPUT:
  ``autolab_p.invariants.v1`` JSON report covering all 12 extension invariants (P1-P12),
  violation details, module line counts, and test counts, with exit status 0 iff all pass.
GUARANTEES:
  Standard-library only, strictly read-only over the repository tree, AST-verified SQLite
  isolation (P1), layer DAG (P3), no silent error swallowing (P11), and doc/CI sync (P12).
"""
import ast
import json
import re
import sys
from pathlib import Path

_TOOLS = str(Path(__file__).resolve().parent)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

import check_core_invariants as core_inv  # noqa: E402

CORE, SCHEMAS = "autolab_p", "autolab_p/schemas"
MAX_MODULE_LINES, MAX_NON_UI_LINES, MAX_CORE_LINES = 1500, 35000, 50000
SURFACES = (
    "cli", "mcp", "resume", "project_import", "projects", "robodojo_spec", "robodojo_adapter",
    "migration", "certification", "verifier", "ui_common", "ui_charts", "ui_compare", "ui_detail",
    "ui_agent_view", "ui_v08", "ui_report", "ui_views", "ui_loader", "ui_http", "ui",
    "agent_backends", "agent_sandbox", "agent_ops", "agent_loop", "agent",
)
VERSIONED = (
    "env", "safety", "rollout", "room", "templates", "problems", "decisions", "decision_evidence",
    "scaffold", "adapters", "sim", "bootstrap", "pipeline", "verifier", "agent_backends", "agent_sandbox",
    "agent_ops", "agent_loop", "agent", "resume", "project_import", "projects", "robodojo_spec",
    "robodojo_adapter", "migration", "certification", "cli", "mcp", "ui_common", "ui_charts", "ui_compare",
    "ui_detail", "ui_agent_view", "ui_v08", "ui_report", "ui_views", "ui_loader", "ui_http", "ui",
)
FORBIDDEN_SCHEMA_FIELDS = {
    "host", "hostname", "node", "node_name", "gpu", "gpu_uuid", "target", "target_id",
    "local_path", "serial", "serial_number", "ip", "ip_address", "mac_address", "device_path", "usb_port",
}
LAYERS = {
    "autolab_p": set(),
    "autolab_p.env": set(),
    "autolab_p.safety": set(),
    "autolab_p.room": set(),
    "autolab_p.rollout": {"autolab_p.safety"},
    "autolab_p.templates": set(),
    "autolab_p.problems": {"autolab_p.templates"},
    "autolab_p.decisions": {"autolab_p.problems"},
    "autolab_p.decision_evidence": {"autolab_p.problems", "autolab_p.decisions"},
    "autolab_p.scaffold": {"autolab_p.env", "autolab_p.templates"},
    "autolab_p.adapters": {"autolab_p.scaffold"},
    "autolab_p.sim": {
        "autolab_p.env", "autolab_p.safety", "autolab_p.rollout",
        "autolab_p.scaffold", "autolab_p.adapters",
    },
    "autolab_p.bootstrap": {
        "autolab_p.env", "autolab_p.safety", "autolab_p.templates",
        "autolab_p.problems", "autolab_p.adapters", "autolab_p.sim",
    },
    "autolab_p.pipeline": {
        "autolab_p.env", "autolab_p.safety", "autolab_p.rollout", "autolab_p.room",
        "autolab_p.templates", "autolab_p.problems", "autolab_p.decisions", "autolab_p.decision_evidence",
        "autolab_p.scaffold", "autolab_p.adapters", "autolab_p.sim", "autolab_p.bootstrap",
    },
    "autolab_p.resume": {
        "autolab_p.pipeline", "autolab_p.decisions", "autolab_p.agent_backends",
        "autolab_p.agent_sandbox", "autolab_p.agent_loop",
    },
    "autolab_p.project_import": {"autolab_p.pipeline", "autolab_p.problems"},
    "autolab_p.projects": {"autolab_p.pipeline", "autolab_p.problems", "autolab_p.project_import"},
    "autolab_p.robodojo_spec": set(),
    "autolab_p.robodojo_adapter": {"autolab_p.pipeline", "autolab_p.problems", "autolab_p.robodojo_spec"},
    "autolab_p.migration": {"autolab_p.pipeline", "autolab_p.problems", "autolab_p.bootstrap"},
    "autolab_p.certification": {
        "autolab_p.pipeline", "autolab_p.agent_backends", "autolab_p.agent_sandbox", "autolab_p.agent_loop",
    },
    "autolab_p.verifier": {"autolab_p.pipeline", "autolab_p.agent_backends"},
    "autolab_p.cli": {
        "autolab_p.pipeline", "autolab_p.agent_sandbox", "autolab_p.agent_loop",
        "autolab_p.resume", "autolab_p.projects", "autolab_p.robodojo_adapter",
        "autolab_p.migration", "autolab_p.certification", "autolab_p.verifier",
        "autolab_p.ui_loader", "autolab_p.ui_report",
    },
    "autolab_p.mcp": {
        "autolab_p.pipeline", "autolab_p.agent_sandbox", "autolab_p.agent_loop",
        "autolab_p.resume", "autolab_p.projects", "autolab_p.robodojo_adapter", "autolab_p.verifier",
    },
    "autolab_p.agent_backends": set(),
    "autolab_p.agent_sandbox": {"autolab_p.agent_backends", "autolab_p.verifier"},
    "autolab_p.agent_ops": {
        "autolab_p.pipeline", "autolab_p.agent_backends", "autolab_p.agent_sandbox",
    },
    "autolab_p.agent_loop": {
        "autolab_p.pipeline", "autolab_p.agent_backends", "autolab_p.agent_sandbox", "autolab_p.agent_ops",
    },
    "autolab_p.agent": {
        "autolab_p.pipeline", "autolab_p.agent_backends", "autolab_p.agent_sandbox", "autolab_p.agent_loop",
    },
    "autolab_p.ui_common": set(),
    "autolab_p.ui_charts": {"autolab_p.ui_common"},
    "autolab_p.ui_report": set(),
    "autolab_p.ui_v08": {"autolab_p.ui_common"},
    "autolab_p.ui_compare": {"autolab_p.ui_common", "autolab_p.ui_v08"},
    "autolab_p.ui_detail": {"autolab_p.ui_common", "autolab_p.ui_charts"},
    "autolab_p.ui_agent_view": {"autolab_p.ui_common"},
    "autolab_p.ui_views": {
        "autolab_p.ui_common", "autolab_p.ui_charts", "autolab_p.ui_compare",
        "autolab_p.ui_detail", "autolab_p.ui_agent_view", "autolab_p.ui_v08",
    },
    "autolab_p.ui_loader": {
        "autolab_p.pipeline", "autolab_p.agent", "autolab_p.ui_common",
        "autolab_p.resume", "autolab_p.projects", "autolab_p.robodojo_adapter",
        "autolab_p.certification",
    },
    "autolab_p.ui_http": {
        "autolab_p.pipeline", "autolab_p.ui_common", "autolab_p.ui_loader", "autolab_p.ui_report",
    },
    "autolab_p.ui": {
        "autolab_p.pipeline", "autolab_p.agent", "autolab_p.ui_common",
        "autolab_p.ui_loader", "autolab_p.ui_views", "autolab_p.ui_http",
    },
}
TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".md", ".txt", ".toml", ".cfg", ".sh", ".css"}
SCRIPTED_AGENT_HACK_RE = re.compile(
    r"tangential-lidar-detour|two-stage-subgoal-verify|predictive-standoff-guard|"
    r"SWECodingHarness|swe-agent|robodojo|linear-ab|reach-safety|math-reasoning|"
    r"tool-use-agent|rag-qa-harness|embodied_brain|astra_harness",
    re.I,
)
NL_INTENT_ROUTER_RE = re.compile(
    r"def\s+_?(?:is_.*_intent|wants_direct_tool|classify_intent|route_intent)\b|"
    r"if\s+any\([^)]*\bin\s+(?:low|text|prompt|message)\b|"
    r"startswith\(\s*\(\s*[\"']가설:",
    re.I,
)


def _check_honest_evidence_tier(root):
    violations = []
    tuts = root / "tutorials"
    if not tuts.is_dir():
        return violations
    bm_dir = tuts / "benchmarks"
    if bm_dir.is_dir():
        for tdir in sorted(p for p in bm_dir.iterdir() if p.is_dir()):
            env_default = tdir / "environment/env.yaml"
            if env_default.is_file():
                txt = env_default.read_text(encoding="utf-8")
                if re.search(r"(?m)^evidence_tier:\s*real\b", txt):
                    violations.append(f"{env_default.relative_to(root)}: default local benchmark env must be smoke")
            for exp_p in sorted(tdir.glob("exp*-ab.yaml")):
                txt = exp_p.read_text(encoding="utf-8")
                if re.search(r"(?m)^evidence_tier:\s*real\b", txt):
                    violations.append(f"{exp_p.relative_to(root)}: local fast micro-suite exp must be smoke")
            has_physx = False
            for env_p in sorted((tdir / "environment").glob("env*.yaml")) if (tdir / "environment").is_dir() else ():
                txt = env_p.read_text(encoding="utf-8")
                if re.search(r"physics_backend:\s*physx\b", txt):
                    has_physx = True
            if has_physx:
                run_files = sorted(tdir.glob("harness-*/run.py"))
                if not run_files:
                    violations.append(f"{tdir.relative_to(root)}: physx env declared without harness-*/run.py")
                for rf in run_files:
                    rtxt = rf.read_text(encoding="utf-8")
                    if "real_backend_required" not in rtxt:
                        violations.append(
                            f"{rf.relative_to(root)}: physx backend must fail closed with real_backend_required"
                        )
    return violations


_CLAUDE_RECOMMEND_RE = re.compile(r"With\s+Claude\s+Code|~/\.claude|\.claude/skills|\bclaude\s+mcp\b", re.I)


def _check_installer_cli_contract(root):
    inst = root / "install.sh"
    if not inst.is_file():
        return ["install.sh: missing"]
    txt = inst.read_text(encoding="utf-8")
    violations = []
    if 'codex mcp add autolab-p -- "$MCP_BIN" --caller "$CALLER"' not in txt:
        violations.append("install.sh: missing '--' separator in codex mcp add")
    if 'gemini mcp add autolab-p -- "$MCP_BIN" --caller "$CALLER"' not in txt:
        violations.append("install.sh: missing '--' separator in gemini mcp add")
    if "if gemini mcp add autolab-p -- " not in txt:
        violations.append("install.sh: gemini mcp add must be guarded with non-fatal fallback")
    if "if codex mcp add autolab-p -- " not in txt:
        violations.append("install.sh: codex mcp add must be guarded with non-fatal fallback")
    if 'codex mcp add autolab-chimera -- "$CHIMERA_MCP_BIN" --caller "$CALLER"' not in txt:
        violations.append("install.sh: missing '--' separator in codex mcp add autolab-chimera")
    if 'gemini mcp add autolab-chimera -- "$CHIMERA_MCP_BIN" --caller "$CALLER"' not in txt:
        violations.append("install.sh: missing '--' separator in gemini mcp add autolab-chimera")
    if "if codex mcp add autolab-chimera -- " not in txt:
        violations.append("install.sh: codex mcp add autolab-chimera must be guarded with non-fatal fallback")
    if "if gemini mcp add autolab-chimera -- " not in txt:
        violations.append("install.sh: gemini mcp add autolab-chimera must be guarded with non-fatal fallback")
    tuts = root / "tutorials"
    if tuts.is_dir():
        for md in sorted(tuts.rglob("*.md")):
            m = _CLAUDE_RECOMMEND_RE.search(md.read_text(encoding="utf-8"))
            if m:
                violations.append(f"{md.relative_to(root)}: Claude Code recommendation forbidden ({m.group(0)!r})")
    return violations


def _is_silent_return_value(val):
    if val is None:
        return True
    if isinstance(val, ast.Constant) and val.value in (None, "", False, 0):
        return True
    if isinstance(val, ast.Dict):
        return not val.keys
    if isinstance(val, (ast.List, ast.Tuple, ast.Set)):
        return not val.elts
    return False


def _uses_name(nodes, name):
    if not name:
        return False
    return any(isinstance(n, ast.Name) and n.id == name for stmt in nodes for n in ast.walk(stmt))


def _has_raise(nodes):
    return any(isinstance(n, ast.Raise) for stmt in nodes for n in ast.walk(stmt))


def _exc_type_names(exc_type):
    if exc_type is None:
        return set()
    if isinstance(exc_type, ast.Tuple):
        out = set()
        for elt in exc_type.elts:
            out |= _exc_type_names(elt)
        return out
    if isinstance(exc_type, ast.Name):
        return {exc_type.id}
    if isinstance(exc_type, ast.Attribute):
        return {exc_type.attr}
    return set()


def _check_no_silent_error_swallowing(root):
    """P11: forbid bare except:, silent error swallowing, truncation-to-None & max(arm_means) masking."""
    violations = []
    scan_dirs = ("autolab", CORE, "tutorials")
    trunc_mask_re = re.compile(r"return\s+None\s+if\b[^\n]*truncated|if\b[^\n]*truncated[^\n]*:\s*return\s+None")
    max_arm_re = re.compile(r"\bscore\s*=\s*max\(\s*arm_means\s*\)")
    for sub in scan_dirs:
        for path in core_inv.files(root, sub, {".py"}):
            rel = path.relative_to(root)
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                if node.type is None:
                    violations.append(f"{rel}:{node.lineno}: bare except: is forbidden")
                    continue
                names = _exc_type_names(node.type)
                body = node.body
                has_raise = _has_raise(body)
                uses_err = _uses_name(body, node.name)
                only_noop = all(
                    isinstance(s, (ast.Pass, ast.Continue, ast.Break))
                    or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis)
                    for s in body
                )
                only_silent_ret = (
                    len(body) == 1 and isinstance(body[0], ast.Return) and _is_silent_return_value(body[0].value)
                )
                if names & {"Exception", "BaseException"}:
                    if has_raise:
                        continue
                    if only_noop:
                        violations.append(
                            f"{rel}:{node.lineno}: broad except silently swallows error ({ast.unparse(node.type)})"
                        )
                        continue
                    if only_silent_ret:
                        violations.append(
                            f"{rel}:{node.lineno}: broad except silently returns empty/None ({ast.unparse(node.type)})"
                        )
                        continue
                    if not uses_err:
                        violations.append(
                            f"{rel}:{node.lineno}: broad except ignores caught exception without raise or error reporting"
                        )
                        continue
                elif names & {"OSError", "YAMLError"}:
                    if not has_raise and (only_noop or only_silent_ret):
                        violations.append(
                            f"{rel}:{node.lineno}: I/O or YAML except silently swallows failure ({ast.unparse(node.type)})"
                        )
            if sub == CORE:
                for idx, line in enumerate(text.splitlines(), 1):
                    if trunc_mask_re.search(line):
                        violations.append(f"{rel}:{idx}: silent truncation-to-None masking is forbidden")
                    if path.name == "agent_loop.py" and max_arm_re.search(line):
                        violations.append(f"{rel}:{idx}: max(arm_means) candidate score masking is forbidden")
    return violations


def _count_mcp_tools(root, rel_path):
    p = root / rel_path
    if not p.is_file():
        return 0
    tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            if any(isinstance(t, ast.Name) and t.id == "_SPEC" for t in node.targets):
                return len(node.value.keys)
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "_SPEC"
            and isinstance(node.value, ast.Dict)
        ):
            return len(node.value.keys)
    return 0


def _check_docs_tool_count_sync(root):
    """P12: README, SKILLs, install.sh, agent.py, i18n & CI workflow tool counts must match actual MCP servers."""
    violations = []
    core_n = _count_mcp_tools(root, "autolab/mcp.py")
    phys_n = _count_mcp_tools(root, "autolab_p/mcp.py")
    chim_n = _count_mcp_tools(root, "autolab_chimera/mcp.py")
    stale_re = re.compile(r"\b(?:29|32|39|41)[\s-]tools?\b|\b(?:29|32|39|41)(?:개|도구)\b", re.I)
    doc_files = (
        "README.md", "skills/autolab/SKILL.md", "skills/autolab-p/SKILL.md",
        "install.sh", "autolab_p/agent.py", "autolab_p/ui_assets/i18n.json",
    )
    for rel in doc_files:
        p = root / rel
        if not p.is_file():
            violations.append(f"{rel}: missing required documentation/surface file")
            continue
        txt = p.read_text(encoding="utf-8")
        m = stale_re.search(txt)
        if m:
            violations.append(f"{rel}: stale tool count {m.group(0)!r} (actual autolab-p-mcp tools={phys_n})")
        toks = (
            f"{phys_n}-tool", f"{phys_n} tools", f"{phys_n} Tools",
            f"{phys_n} `autolab-p-mcp`", f"{phys_n}개", f"{phys_n}도구",
        )
        if not any(tok in txt for tok in toks):
            violations.append(f"{rel}: missing actual autolab-p-mcp tool count ({phys_n})")
        need_core = rel in ("README.md", "skills/autolab/SKILL.md")
        if need_core and f"{core_n} tools" not in txt and f"{core_n} Tools" not in txt:
            violations.append(f"{rel}: missing actual autolab-mcp core tool count ({core_n})")
        if "explicit declared-param edits only" in txt:
            violations.append(f"{rel}: stale disconnected UI 'explicit declared-param edits only' claim")
    ci_path = root / ".github/workflows/ci.yml"
    if not ci_path.is_file():
        violations.append(".github/workflows/ci.yml: missing CI workflow file")
    else:
        ci_txt = ci_path.read_text(encoding="utf-8")
        for label, pat, actual in (
            ("phys_mcp.TOOLS", r"len\(phys_mcp\.TOOLS\)\s*==\s*(\d+)", phys_n),
            ("core_mcp.TOOLS", r"len\(core_mcp\.TOOLS\)\s*==\s*(\d+)", core_n),
            ("chimera_mcp.TOOLS", r"len\(chimera_mcp\.TOOLS\)\s*==\s*(\d+)", chim_n),
        ):
            m_ci = re.search(pat, ci_txt)
            if not m_ci:
                violations.append(f".github/workflows/ci.yml: missing len({label}) == {actual} assertion")
            elif int(m_ci.group(1)) != actual:
                violations.append(
                    f".github/workflows/ci.yml: stale len({label}) == {m_ci.group(1)} (actual={actual})"
                )
    return violations


def check(root):
    root = Path(root)
    core_py = core_inv.files(root, CORE, {".py"})
    core_all = core_inv.files(root, CORE, TEXT_SUFFIXES)
    result = {}

    def report(name, v, **kw):
        result[name] = {"ok": not v, "violations": v, **kw}

    p1 = []
    for path in core_py:
        rel = path.relative_to(root)
        p1 += [
            f"{rel}:{line} imports {name}"
            for name, line in core_inv.imports(root, path)
            if name.split(".")[0] == "sqlite3" or name.startswith("autolab.ledger")
        ]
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

    report(
        "P5_module_versions",
        core_inv.check_module_versions(root, CORE, VERSIONED, [n for n in VERSIONED if n not in SURFACES]),
    )
    report("P6_no_secrets", core_inv.scan_secrets(root, TEXT_SUFFIXES))

    lines = {str(p.relative_to(root)): len(p.read_text(encoding="utf-8").splitlines()) for p in core_py}
    p7 = [
        f"{rel}: {cnt} lines exceeds {MAX_MODULE_LINES}-line cap"
        for rel, cnt in sorted(lines.items())
        if cnt > MAX_MODULE_LINES
    ]
    report("P7_module_size_cap", p7, max_module_lines=MAX_MODULE_LINES)

    p8 = []
    for path in sorted((root / CORE).glob("agent*.py")):
        rel = path.relative_to(root)
        for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = SCRIPTED_AGENT_HACK_RE.search(line)
            if m:
                p8.append(f"{rel}:{idx}: hardcoded scripted tutorial/benchmark marker {m.group(0)!r}")
            m2 = NL_INTENT_ROUTER_RE.search(line)
            if m2:
                p8.append(f"{rel}:{idx}: natural-language intent classifier/keyword router forbidden ({m2.group(0)!r})")
    report("P8_no_scripted_agent_hacks", p8)

    report("P9_honest_evidence_tier", _check_honest_evidence_tier(root))
    report("P10_installer_cli_contract", _check_installer_cli_contract(root))
    report("P11_no_silent_error_swallowing", _check_no_silent_error_swallowing(root))
    report("P12_docs_tool_count_sync", _check_docs_tool_count_sync(root))

    ui_lines = sum(n for f, n in lines.items() if Path(f).stem.startswith("ui"))
    structure = {
        "core_lines": sum(lines.values()),
        "non_ui_lines": sum(lines.values()) - ui_lines,
        "ui_lines": ui_lines,
        "core_modules": len(lines),
        "lines_by_module": dict(sorted(lines.items())),
        "tests": len(core_inv.files(root, "tests", {".py"})),
        "test_cases": sum(
            len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"), re.M))
            for p in core_inv.files(root, "tests", {".py"})
        ),
    }
    return {
        "schema": "autolab_p.invariants.v1",
        "ok": all(v["ok"] for v in result.values()),
        "invariants": result,
        "structure": structure,
    }


if __name__ == "__main__":
    sys.exit(core_inv.run_cli(check))
