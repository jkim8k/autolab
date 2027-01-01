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

MODULE_VERSION = "1.2"
SERVER_NAME = "autolab-chimera-mcp"
SERVER_VERSION = "0.10.0"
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
            "source_id": _STR, "name": _STR, "origin": _PATH, "ref": _STR, "license": _STR,
            "files": _PATH_ARR, "inline_files": _OBJ, "notes": _STR, "trace_id": _STR,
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
        "Extract and verify an immutable slot component (<slot>:<name>@<ver>) from files or inline_files.",
        {
            "slot": _STR, "name": _STR, "version": {**_INT, "minimum": 1},
            "source_id": _STR, "entrypoint": _STR,
            "files": {**_PATH_ARR, "minItems": 1}, "inline_files": _OBJ,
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
        "Declaratively recombine slot components (optional harness_path -> default_harness) into autolab.executor.v1.",
        {
            "combo_id": _STR, "components": {**_STR_ARR, "minItems": 1},
            "harness_path": _PATH, "matrix_path": _PATH, "name": _STR,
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
            "tournament_id": _STR, "benchmark": _STR, "runtime": _STR, "baseline": _STR,
            "combinations": {**_STR_ARR, "minItems": 1},
            "seeds": {"type": "array", "minItems": 1, "items": {**_INT, "minimum": 0}},
            "strategy": {"type": "string", "enum": list(compete.STRATEGIES)},
            "top_k": {**_INT, "minimum": 1},
            "higher_is_better": _BOOL, "evaluator": _STR, "metric": _STR,
            "max_seconds_per_run": {**_INT, "minimum": 1, "maximum": 604800},
            "granted_by": _STR, "problem_id": _STR, "trace_id": _STR,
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
