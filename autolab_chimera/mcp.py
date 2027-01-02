"""AutoLab Chimera MCP server: 12 fail-closed tools over stdio JSON-RPC 2.0 (ZERO direct SQLite).

MODULE_VERSION 1.1
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

from autolab import rpc
from autolab.pipeline import DEFAULT_HOME

from . import brief, collect, compete, components, ops, recombine, store

MODULE_VERSION = "1.4"
SERVER_NAME = "autolab-chimera-mcp"
SERVER_VERSION = "0.12.0"
PROTOCOL = rpc.PROTOCOL
ToolError = rpc.ToolError
strict_loads = rpc.strict_loads

_URL_RE = re.compile(r"\A(?:https?|git\+https?|ssh|git|inline)://", re.I)
_STR = {"type": "string"}
_PATH = {"type": "string", "minLength": 1}
_BOOL = {"type": "boolean"}
_INT = {"type": "integer"}
_OBJ = {"type": "object"}
_STR_ARR = {"type": "array", "items": _STR}
_PATH_ARR = {"type": "array", "items": _PATH}


def _d(rule: dict[str, Any], desc: str) -> dict[str, Any]:
    return {**rule, "description": desc}


_CHIMERA_HINTS: dict[str, str] = {
    "unknown_source": "Call chimera_list_sources to inspect registered source_id values or chimera_collect first.",
    "unknown_component": "Call chimera_list_components to inspect <slot>:<name>@<ver> pins or chimera_decompose first.",
    "unknown_combination": (
        "Call chimera_list_combinations or chimera_brief to inspect combo_id values, or chimera_recombine first."
    ),
    "unknown_tournament": "Call chimera_brief to inspect recorded tournament_id values or run chimera_compete first.",
    "unknown_problem": "Ensure problem_id exists in <home>/problems/ (create via autolab-p-mcp setup_problem).",
    "missing_inherited_pin": (
        "Pass explicit benchmark/runtime/baseline or ensure the Problem workspace has benchmark/runtime YAMLs "
        "and an approved baseline."
    ),
    "chimera_hardware_forbidden": (
        "Chimera competitions are dev/sim-only; hardware_in_loop, real_robot, and require_clearance=true are blocked."
    ),
    "private_split_forbidden": (
        "Paths inside <home> private subtrees or store_root are blocked; use a clean workspace or inline_files."
    ),
    "no_adoptable_winner": (
        "Check chimera_leaderboard for can_propose_adopt=true, constraints_ok=true, and complete dev runs first."
    ),
    "slot_conflict": "Each slot may appear at most once per combination; pass one <slot>:<name>@<ver> pin per slot.",
    "invalid_output_file": (
        "Pass a single relative filename (e.g. 'pred.json' or 'model.json') without '/', '\\\\', or '..'."
    ),
    "missing_source_file": "Call chimera_list_sources to inspect stored relative paths in the source_id snapshot.",
    "invalid_source_files": "Pass a non-empty list of relative file paths from the collected source_id snapshot.",
    "invalid_files_conflict": "Specify exactly one of files, inline_files, or source_files in chimera_decompose.",
    "anti_gaming_violation": "Remove forbidden eval/exec/dunder or private-split tokens from component/harness code.",
    "claude_prohibited": "MITNC-1.0 prohibits Claude/Anthropic identifiers or assets.",
}


def _chimera_hint(reason: str, _err: Any, _payload: dict[str, Any]) -> str | None:
    return _CHIMERA_HINTS.get(reason)


def _guard_paths(srv: Server, *paths: Any) -> None:
    for item in paths:
        if item is None:
            continue
        if isinstance(item, (list, tuple)):
            for sub in item:
                _guard_paths(srv, sub)
        elif isinstance(item, str):
            if not item.strip():
                raise store.ChimeraError("invalid_path", "Empty or whitespace-only path is forbidden")
            if _URL_RE.match(item.strip()):
                continue
            ops.assert_not_private_home_path(srv.home, item, store_root=srv.store_root)


def _h_collect(srv: Server, a: dict[str, Any]) -> dict[str, Any]:
    _guard_paths(srv, a.get("origin"), a.get("files"))
    return collect.collect_source(
        srv.home,
        source_id=a["source_id"],
        name=a["name"],
        origin=a["origin"],
        ref=a["ref"],
        license_spdx=a["license"],
        files=a.get("files") or (),
        inline_files=a.get("inline_files"),
        notes=a.get("notes", ""),
        trace_id=a.get("trace_id"),
        store_root=srv.store_root,
    )


def _h_decompose(srv: Server, a: dict[str, Any]) -> dict[str, Any]:
    _guard_paths(srv, a.get("files"))
    return components.decompose_component(
        srv.home,
        slot=a["slot"],
        name=a["name"],
        version=a["version"],
        source_id=a["source_id"],
        entrypoint=a["entrypoint"],
        files=a.get("files") or (),
        inline_files=a.get("inline_files"),
        source_files=a.get("source_files"),
        contract=a.get("contract"),
        notes=a.get("notes", ""),
        trace_id=a.get("trace_id"),
        store_root=srv.store_root,
    )


def _h_recombine(srv: Server, a: dict[str, Any]) -> Any:
    _guard_paths(srv, a.get("harness_path"), a.get("matrix_path"), a.get("executor_out"))
    if a.get("matrix_path"):
        combos = recombine.recombine_from_matrix(
            srv.home, a["matrix_path"], dry_run=a.get("dry_run") is True,
            trace_id=a.get("trace_id"), store_root=srv.store_root,
        )
        return {"combinations": combos}
    for req in ("combo_id", "components"):
        if not a.get(req):
            raise store.ChimeraError("missing_argument", f"chimera_recombine requires {req!r} (or matrix_path)")
    return recombine.recombine_components(
        srv.home,
        combo_id=a["combo_id"],
        component_pins=a["components"],
        harness_path=a.get("harness_path"),
        name=a.get("name"),
        executor_out=a.get("executor_out"),
        outputs=a.get("outputs"),
        output_file=a.get("output_file", "pred.json"),
        evidence_tier=a.get("evidence_tier", "smoke"),
        trace_id=a.get("trace_id"),
        dry_run=a.get("dry_run") is True,
        store_root=srv.store_root,
    )


def _h_compete(srv: Server, a: dict[str, Any]) -> dict[str, Any]:
    req_grant = a.get("granted_by")
    if req_grant is not None and str(req_grant).strip() != srv.caller:
        raise store.ChimeraError(
            "caller_mismatch",
            f"granted_by {req_grant!r} does not match authenticated MCP caller {srv.caller!r}",
        )
    return compete.run_competition(
        srv.home,
        tournament_id=a["tournament_id"],
        benchmark_pin=a.get("benchmark"),
        runtime_pin=a.get("runtime"),
        baseline=a.get("baseline"),
        combinations=a["combinations"],
        seeds=a["seeds"],
        strategy=a.get("strategy", "grid"),
        top_k=a.get("top_k", 2),
        higher_is_better=a.get("higher_is_better"),
        evaluator=a.get("evaluator"),
        metric=a.get("metric"),
        max_seconds_per_run=a.get("max_seconds_per_run", 60),
        granted_by=srv.caller,
        pool=srv.pool,
        artifacts=srv.store_root,
        problem_id=a.get("problem_id"),
        trace_id=a.get("trace_id"),
    )


def _h_brief(srv: Server, a: dict[str, Any]) -> dict[str, Any]:
    return brief.chimera_brief(
        srv.home,
        tournament_id=a.get("tournament_id"),
        problem_id=a.get("problem_id"),
        max_untried=a.get("max_untried", 16),
        store_root=srv.store_root,
    )


def _h_export_winner(srv: Server, a: dict[str, Any]) -> dict[str, Any]:
    _guard_paths(srv, a["out_dir"])
    return ops.export_winner(srv.home, a["tournament_id"], a["out_dir"], store_root=srv.store_root)


_SPEC: dict[str, tuple[str, dict[str, Any], list[str], Any]] = {
    "chimera_collect": (
        "Register an immutable source (disk files or inline_files) with SPDX license & read-only SHA-256 snapshot.",
        {
            "source_id": _d(_STR, "Unique source slug (e.g. 'src-bm25')."),
            "name": _d(_STR, "Human-readable source name."),
            "origin": _d(_PATH, "Local dir/file path or 'inline://<slug>' when using inline_files."),
            "ref": _d(_STR, "Version or commit reference (e.g. 'v1.0')."),
            "license": _d(_STR, "SPDX license ID (e.g. 'MIT', 'Apache-2.0', 'BSD-3-Clause')."),
            "files": _PATH_ARR,
            "inline_files": _d(_OBJ, "Inline map {rel_path: code_str}, e.g. {'scorer.py': 'def run(x): return x'}."),
            "notes": _STR, "trace_id": _STR,
        },
        ["source_id", "name", "origin", "ref", "license"],
        _h_collect,
    ),
    "chimera_list_sources": (
        "List registered Chimera sources. Read only (zero SQLite).",
        {},
        [],
        lambda s, a: {"sources": collect.list_sources(s.home)},
    ),
    "chimera_decompose": (
        "Extract and verify an immutable slot component (<slot>:<name>@<ver>) from source_files, files, or inline_files.",
        {
            "slot": _d(_STR, "Component slot name (e.g. 'retriever', 'scorer', 'verifier')."),
            "name": _d(_STR, "Component name within the slot (e.g. 'bm25')."),
            "version": _d({**_INT, "minimum": 1}, "Positive integer version (>= 1)."),
            "source_id": _d(_STR, "Registered parent source_id (from chimera_collect)."),
            "entrypoint": _d(_STR, "Callable spec '<rel_file>:<callable>', e.g. 'scorer.py:run'."),
            "source_files": _d(
                {**_STR_ARR, "minItems": 1},
                "Relative paths inside the already-collected source_id snapshot (avoids duplicating inline code).",
            ),
            "files": {**_PATH_ARR, "minItems": 1},
            "inline_files": _d(_OBJ, "Inline map {rel_path: code_str} (alternative to source_files or files)."),
            "contract": _OBJ, "notes": _STR, "trace_id": _STR,
        },
        ["slot", "name", "version", "source_id", "entrypoint"],
        _h_decompose,
    ),
    "chimera_list_components": (
        "List registered Chimera slot components (optional slot filter). Read only (zero SQLite).",
        {"slot": _STR},
        [],
        lambda s, a: {"components": components.list_components(s.home, slot=a.get("slot"))},
    ),
    "chimera_recombine": (
        "Recombine slot components into autolab.executor.v1. When harness_path is omitted, default_harness invokes "
        "each slot entrypoint(state: dict) -> dict sequentially in slot_order starting from "
        "state={'arm','params','seed'} and writes JSON to $AUTOLAB_OUTPUT/<output_file> (default 'pred.json').",
        {
            "combo_id": _d(_STR, "Unique combination ID (e.g. 'combo-hybrid-v1')."),
            "components": _d({**_STR_ARR, "minItems": 1}, "Ordered '<slot>:<name>@<ver>' pins (1 per slot)."),
            "harness_path": _d(
                _PATH,
                "Optional custom harness file/dir; omit for sequential default_harness(state={'arm','params','seed'}).",
            ),
            "output_file": _d(
                _STR,
                "Single relative filename written by default_harness under $AUTOLAB_OUTPUT "
                "(default 'pred.json', e.g. 'model.json'). No '/' or '..'.",
            ),
            "outputs": _d(
                {"type": "array", "items": _OBJ, "minItems": 1},
                "Optional explicit autolab.executor.v1 outputs list (overrides default output_file spec).",
            ),
            "matrix_path": _PATH, "name": _STR,
            "executor_out": _PATH, "evidence_tier": {"type": "string", "enum": ["real", "smoke", "dryrun"]},
            "dry_run": _BOOL, "trace_id": _STR,
        },
        [],
        _h_recombine,
    ),
    "chimera_list_combinations": (
        "List registered Chimera combinations with multi-parent lineage & licenses. Read only (zero SQLite).",
        {},
        [],
        lambda s, a: {"combinations": recombine.list_combinations(s.home)},
    ),
    "chimera_compete": (
        "Run fair dev-only competition (grid|tournament|ablation); inherits benchmark/runtime/baseline via problem_id.",
        {
            "tournament_id": _d(_STR, "Unique tournament ID (e.g. 'tour-r1')."),
            "benchmark": _d(_STR, "Pin without kind prefix, e.g. 'my-bench@1' (auto-inherited with problem_id)."),
            "runtime": _d(_STR, "Pin without kind prefix, e.g. 'my-runtime@1' (auto-inherited with problem_id)."),
            "baseline": _d(
                _STR,
                "Pin without kind prefix, e.g. 'my-exec@1' (inherits approved_baseline with problem_id; "
                "see chimera_brief suggested_baseline if unapproved).",
            ),
            "combinations": _d({**_STR_ARR, "minItems": 1}, "Candidate combo_id list to evaluate."),
            "seeds": _d(
                {"type": "array", "minItems": 1, "items": {**_INT, "minimum": 0}},
                "Unique non-negative integer seeds, e.g. [1, 2].",
            ),
            "strategy": _d(
                {"type": "string", "enum": list(compete.STRATEGIES)},
                "Competition strategy: grid, tournament, or ablation.",
            ),
            "top_k": {**_INT, "minimum": 1},
            "higher_is_better": _BOOL, "evaluator": _STR, "metric": _STR,
            "max_seconds_per_run": {**_INT, "minimum": 1, "maximum": 604800},
            "granted_by": _STR,
            "problem_id": _d(_STR, "Optional problem_id to auto-inherit benchmark, runtime, and approved_baseline."),
            "trace_id": _STR,
        },
        ["tournament_id", "combinations", "seeds"],
        _h_compete,
    ),
    "chimera_leaderboard": (
        "Read ranked Chimera tournament leaderboard & next_certify_command. Read only (zero SQLite).",
        {"tournament_id": _STR},
        ["tournament_id"],
        lambda s, a: compete.get_leaderboard(s.home, a["tournament_id"]),
    ),
    "chimera_ablation": (
        "Read ceteris-paribus per-component marginal_ablation_delta report. Read only (zero SQLite).",
        {"tournament_id": _STR},
        ["tournament_id"],
        lambda s, a: compete.get_ablation(s.home, a["tournament_id"]),
    ),
    "chimera_verify": (
        "Audit all Chimera JSON records, content digests, snapshots & causal message chains. Read only (zero SQLite).",
        {},
        [],
        lambda s, a: ops.verify_chimera_home(s.home),
    ),
    "chimera_export_winner": (
        "Export an eligible adoptable winner bundle + chimera_winner_manifest.json (fail-closed).",
        {"tournament_id": _STR, "out_dir": _PATH},
        ["tournament_id", "out_dir"],
        _h_export_winner,
    ),
    "chimera_brief": (
        "1-call LLM briefing: slot components, winner, ablation ranking, untried combinations & baseline (0-SQLite).",
        {
            "tournament_id": _STR, "problem_id": _STR,
            "max_untried": {**_INT, "minimum": 0, "maximum": brief.MAX_UNTRIED_LIMIT},
        },
        [],
        _h_brief,
    ),
}
TOOLS = {name: entry[:3] for name, entry in _SPEC.items()}


class Server:
    """Zero-SQLite stdio JSON-RPC 2.0 MCP server for AutoLab Chimera."""

    def __init__(
        self,
        home: Path | str,
        caller: str = "owner",
        *,
        pool: Path | str | dict[str, Any] | None = None,
        artifacts: Path | str | None = None,
    ) -> None:
        if not isinstance(caller, str) or not caller.strip():
            raise ValueError("the server needs a non-empty caller")
        store.assert_not_claude(caller, field="caller")
        self.home = Path(home)
        self.caller = caller.strip()
        self.pool = pool
        self.store_root = Path(artifacts) if artifacts is not None else None
        self._rpc = rpc.JsonRpcServer(
            server_name=SERVER_NAME,
            server_version=SERVER_VERSION,
            spec_map=_SPEC,
            context=self,
            hint_resolver=_chimera_hint,
        )

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        return self._rpc.call(name, arguments)

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        return self._rpc.handle(message)

    def serve(self, reader: Any = sys.stdin, writer: Any = sys.stdout) -> None:
        self._rpc.serve(reader, writer)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=SERVER_NAME)
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME") or str(DEFAULT_HOME))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--artifacts", default=os.environ.get("AUTOLAB_ARTIFACTS"))
    parser.add_argument("--caller", default="owner")
    args = parser.parse_args(argv)
    Server(args.home, args.caller, pool=args.pool, artifacts=args.artifacts).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
