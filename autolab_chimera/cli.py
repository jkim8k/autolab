"""Command-line interface for AutoLab Chimera (`autolab-chimera`, 14 subcommands).

Subcommands: collect, list-sources, decompose, list-components, recombine, list-combinations,
compete, leaderboard, ablation, verify, export-winner, export-report, demo, brief.
MODULE_VERSION 1.3
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from autolab.pipeline import (
    DEFAULT_HOME, EnvelopeError, LedgerError, PipelineError, StoreError,
)
from autolab.pool import NoPlacement
from autolab.runner import NodeError
from autolab.spec import SpecError

from . import brief, collect, compete, components, demo, ops, recombine, store

MODULE_VERSION = "1.5"
_CAUGHT_ERRORS = (
    store.ChimeraError, PipelineError, SpecError, EnvelopeError,
    LedgerError, StoreError, NodeError, NoPlacement, OSError,
)


def _emit(obj: Any, stream: Any = None) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, default=str), file=stream or sys.stdout)


def _reject_nul(val: Any, label: str) -> None:
    if isinstance(val, str) and "\x00" in val:
        raise store.ChimeraError("invalid_path", f"NUL byte forbidden in {label}")
    if isinstance(val, (list, tuple)):
        for item in val:
            _reject_nul(item, label)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="autolab-chimera",
        description="AutoLab Chimera: collect -> decompose -> recombine -> fair dev competition & ablation",
    )
    p.add_argument("--home", default=str(DEFAULT_HOME), help="AutoLab home directory")
    p.add_argument("--pool", default=None, help="Optional pool.yaml path")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", help="Register an immutable source with SPDX license & SHA-256 snapshot")
    c.add_argument("--id", dest="source_id", required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--origin", required=True)
    c.add_argument("--ref", required=True)
    c.add_argument("--license", dest="license_spdx", required=True)
    c.add_argument("--file", dest="files", action="append", default=[])
    c.add_argument("--inline-json", dest="inline_json", default=None)
    c.add_argument("--notes", default="")
    c.add_argument("--trace-id", dest="trace_id", default=None)

    sub.add_parser("list-sources", help="List registered Chimera sources")

    d = sub.add_parser("decompose", help="Extract a verified immutable slot component (<slot>:<name>@<ver>)")
    d.add_argument("--spec", default=None, help="Component YAML spec path")
    d.add_argument("--slot", default=None)
    d.add_argument("--name", default=None)
    d.add_argument("--version", type=int, default=None)
    d.add_argument("--source", dest="source_id", default=None)
    d.add_argument("--entrypoint", default=None)
    d.add_argument("--file", dest="files", action="append", default=[])
    d.add_argument("--source-file", dest="source_files", action="append", default=None)
    d.add_argument("--inline-json", dest="inline_json", default=None)
    d.add_argument("--contract-json", dest="contract_json", default=None)
    d.add_argument("--notes", default="")
    d.add_argument("--trace-id", dest="trace_id", default=None)

    lc = sub.add_parser("list-components", help="List registered Chimera components")
    lc.add_argument("--slot", default=None)

    r = sub.add_parser("recombine", help="Recombine verified slot components into a staged autolab.executor.v1")
    r.add_argument("--spec", default=None, help="Declarative matrix YAML spec path")
    r.add_argument("--id", dest="combo_id", default=None)
    r.add_argument("--components", nargs="+", default=None)
    r.add_argument("--harness", default=None)
    r.add_argument("--output-file", dest="output_file", default="pred.json")
    r.add_argument("--name", default=None)
    r.add_argument("--executor-out", dest="executor_out", default=None)
    r.add_argument("--tier", dest="evidence_tier", default="smoke")
    r.add_argument("--dry-run", dest="dry_run", action="store_true")
    r.add_argument("--trace-id", dest="trace_id", default=None)

    sub.add_parser("list-combinations", help="List registered Chimera combinations")

    cp = sub.add_parser("compete", help="Run fair dev-only competition (grid|tournament|ablation)")
    cp.add_argument("--id", dest="tournament_id", required=True)
    cp.add_argument("--benchmark", dest="benchmark_pin", default=None)
    cp.add_argument("--runtime", dest="runtime_pin", default=None)
    cp.add_argument("--baseline", default=None)
    cp.add_argument("--combinations", nargs="+", required=True)
    cp.add_argument("--seeds", nargs="+", type=int, required=True)
    cp.add_argument("--strategy", choices=compete.STRATEGIES, default="grid")
    cp.add_argument("--top-k", dest="top_k", type=int, default=2)
    dir_grp = cp.add_mutually_exclusive_group()
    dir_grp.add_argument("--higher-is-better", dest="higher_is_better", action="store_true", default=None)
    dir_grp.add_argument("--lower-is-better", dest="higher_is_better", action="store_false")
    cp.add_argument("--evaluator", default=None)
    cp.add_argument("--metric", default=None)
    cp.add_argument("--max-seconds", dest="max_seconds", type=int, default=60)
    cp.add_argument("--granted-by", dest="granted_by", required=True)
    cp.add_argument("--problem-id", dest="problem_id", default=None)
    cp.add_argument("--trace-id", dest="trace_id", default=None)

    lb = sub.add_parser("leaderboard", help="Display ranked competition leaderboard")
    lb.add_argument("tournament_id")

    ab = sub.add_parser("ablation", help="Display per-component marginal_ablation_delta report")
    ab.add_argument("tournament_id")

    sub.add_parser("verify", help="Verify all Chimera records, digests, snapshots & causal message chains")

    ew = sub.add_parser("export-winner", help="Export an adoptable tournament winner bundle (fail-closed)")
    ew.add_argument("tournament_id")
    ew.add_argument("--out", required=True, help="Destination directory (must not already exist)")

    er = sub.add_parser("export-report", help="Export tournament report as self-contained HTML, CSV, or JSON")
    er.add_argument("tournament_id")
    er.add_argument("--format", dest="fmt", choices=("html", "csv", "json"), default="html")
    er.add_argument("--lang", choices=("en", "ko"), default="en")
    er.add_argument("--out", default=None, help="Optional output file path (prints to stdout if omitted)")

    dm = sub.add_parser("demo", help="Run the offline 2x2 Hybrid Chimera Demo end-to-end")
    dm.add_argument("--id", dest="tournament_id", default="chimera-demo")
    dm.add_argument("--strategy", choices=compete.STRATEGIES, default="grid")
    dm.add_argument("--seeds", nargs="+", type=int, default=[1, 2])

    br = sub.add_parser("brief", help="1-call LLM briefing: slots, ablation ranking, untried combinations & baseline")
    br.add_argument("--tournament", dest="tournament_id", default=None)
    br.add_argument("--problem-id", dest="problem_id", default=None)
    br.add_argument("--max-untried", dest="max_untried", type=int, default=16)

    return p


def _dispatch(args: argparse.Namespace) -> tuple[Any, int, bool]:
    """Return (payload, exit_code, raw_text_flag)."""
    _reject_nul(args.home, "--home")
    _reject_nul(args.pool, "--pool")
    home = Path(args.home)
    cmd = args.command
    if cmd == "collect":
        _reject_nul(args.origin, "--origin")
        _reject_nul(args.files, "--file")
        inline_f = None
        if args.inline_json:
            try:
                inline_f = json.loads(args.inline_json)
            except ValueError as err:
                raise store.ChimeraError("invalid_inline_files", f"bad --inline-json: {err}") from err
        return collect.collect_source(
            home, source_id=args.source_id, name=args.name, origin=args.origin, ref=args.ref,
            license_spdx=args.license_spdx, files=args.files, inline_files=inline_f,
            notes=args.notes, trace_id=args.trace_id,
        ), 0, False
    if cmd == "list-sources":
        return {"sources": collect.list_sources(home)}, 0, False
    if cmd == "decompose":
        _reject_nul(args.spec, "--spec")
        _reject_nul(args.files, "--file")
        if args.spec:
            return components.decompose_from_spec(home, args.spec, trace_id=args.trace_id), 0, False
        for req in ("slot", "name", "version", "source_id", "entrypoint"):
            if getattr(args, req) is None:
                flag = req.replace("_", "-")
                raise store.ChimeraError("missing_argument", f"decompose requires --{flag} (or --spec)")
        contract = None
        if args.contract_json:
            try:
                contract = json.loads(args.contract_json)
            except ValueError as err:
                raise store.ChimeraError("invalid_contract_json", f"bad --contract-json: {err}") from err
        inline_f = None
        if args.inline_json:
            try:
                inline_f = json.loads(args.inline_json)
            except ValueError as err:
                raise store.ChimeraError("invalid_inline_files", f"bad --inline-json: {err}") from err
        return components.decompose_component(
            home, slot=args.slot, name=args.name, version=args.version, source_id=args.source_id,
            entrypoint=args.entrypoint, files=args.files, inline_files=inline_f, source_files=args.source_files,
            contract=contract, notes=args.notes, trace_id=args.trace_id,
        ), 0, False
    if cmd == "list-components":
        return {"components": components.list_components(home, slot=args.slot)}, 0, False
    if cmd == "recombine":
        _reject_nul(args.spec, "--spec")
        _reject_nul(args.harness, "--harness")
        _reject_nul(args.executor_out, "--executor-out")
        if args.spec:
            combos = recombine.recombine_from_matrix(home, args.spec, dry_run=args.dry_run, trace_id=args.trace_id)
            return {"combinations": combos}, 0, False
        for req in ("combo_id", "components"):
            if not getattr(args, req):
                flag = req.replace("_", "-")
                raise store.ChimeraError("missing_argument", f"recombine requires --{flag} (or --spec)")
        return recombine.recombine_components(
            home, combo_id=args.combo_id, component_pins=args.components, harness_path=args.harness,
            name=args.name, executor_out=args.executor_out, output_file=args.output_file,
            evidence_tier=args.evidence_tier, trace_id=args.trace_id, dry_run=args.dry_run,
        ), 0, False
    if cmd == "list-combinations":
        return {"combinations": recombine.list_combinations(home)}, 0, False
    if cmd == "compete":
        return compete.run_competition(
            home, tournament_id=args.tournament_id, benchmark_pin=args.benchmark_pin,
            runtime_pin=args.runtime_pin, baseline=args.baseline, combinations=args.combinations,
            seeds=args.seeds, strategy=args.strategy, top_k=args.top_k,
            higher_is_better=args.higher_is_better, evaluator=args.evaluator, metric=args.metric,
            max_seconds_per_run=args.max_seconds, granted_by=args.granted_by,
            pool=args.pool, problem_id=args.problem_id, trace_id=args.trace_id,
        ), 0, False
    if cmd == "leaderboard":
        return compete.get_leaderboard(home, args.tournament_id), 0, False
    if cmd == "ablation":
        return compete.get_ablation(home, args.tournament_id), 0, False
    if cmd == "verify":
        res = ops.verify_chimera_home(home)
        return res, (0 if res["ok"] else 1), False
    if cmd == "export-winner":
        _reject_nul(args.out, "--out")
        return ops.export_winner(home, args.tournament_id, args.out), 0, False
    if cmd == "export-report":
        _reject_nul(args.out, "--out")
        res = ops.export_tournament_report(home, args.tournament_id, fmt=args.fmt, lang=args.lang, out_path=args.out)
        if args.out:
            return res, 0, False
        return res["content"], 0, True
    if cmd == "demo":
        return demo.run_demo(
            home, tournament_id=args.tournament_id, strategy=args.strategy, seeds=args.seeds, pool=args.pool,
        ), 0, False
    if cmd == "brief":
        return brief.chimera_brief(
            home, tournament_id=args.tournament_id, problem_id=args.problem_id, max_untried=args.max_untried,
        ), 0, False
    raise store.ChimeraError("unknown_command", f"unknown command: {cmd!r}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result, rc, is_raw = _dispatch(args)
    except _CAUGHT_ERRORS as err:
        doc = {"error": getattr(err, "reason", None) or type(err).__name__, "message": str(err)}
        detail = getattr(err, "detail", None)
        if detail:
            doc["detail"] = detail
        _emit(doc, stream=sys.stderr)
        return 1
    if is_raw:
        sys.stdout.write(str(result))
    else:
        _emit(result)
    return rc


if __name__ == "__main__":
    sys.exit(main())
