"""AutoLab command line."""

import argparse
import json
import sys
from pathlib import Path

from .local_runs import RunError
from .mori import make_server
from .service import (DEFAULT_PROFILE, catalog, collect_cpu, launch_cpu, open_runs, plan_files,
                      registered_plan, submit_reviewed_cpu)


# Descriptive names for two commands; each runs the same code as its original name.
ALIASES = {"view": "mori", "robot-mcp": "eco-mcp"}


def build_parser():
    parser = argparse.ArgumentParser(prog="autolab")
    commands = parser.add_subparsers(dest="command", required=True)
    compose = commands.add_parser("plan", help="resolve a recipe and release lock")
    run = commands.add_parser("run", help="run and collect the CPU fixture")
    demo = commands.add_parser("demo", help="run the packaged CPU example")
    for command in (run, demo):
        command.add_argument("--work-dir", required=True, type=Path)
        command.add_argument("--study", required=command is run, default="demo")
        command.add_argument("--slot", required=command is run, default="1")
    demo.add_argument("--profile", default=DEFAULT_PROFILE, help="registered profile to run")
    commands.add_parser("catalog", help="list registered profiles and their composition digests")
    submit = commands.add_parser("submit", help="run a registered profile at its reviewed digest")
    for name in ("--work-dir", "--study", "--slot", "--profile", "--digest"):
        submit.add_argument(name, required=True, type=Path if name == "--work-dir" else str)
    for command in (compose, run):
        command.add_argument("recipe", type=Path)
        command.add_argument("--lock", required=True, type=Path)
    for name in ("status", "replay", "collect", "audit"):
        read = commands.add_parser(name)
        read.add_argument("run_id")
        read.add_argument("--work-dir", required=True, type=Path)
    history = commands.add_parser("history", help="list experiments by study")
    history.add_argument("--work-dir", required=True, type=Path)
    history.add_argument("--study")
    history.add_argument("--limit", type=int, default=25)
    saving = commands.add_parser("backup", help="write a consistent, verifiable backup of the run stores")
    saving.add_argument("--work-dir", required=True, type=Path)
    saving.add_argument("--out", required=True, type=Path)
    checking = commands.add_parser("verify-backup", help="verify a backup without restoring it")
    checking.add_argument("backup", type=Path)
    restoring = commands.add_parser("restore", help="restore a verified backup into a new directory")
    restoring.add_argument("backup", type=Path)
    restoring.add_argument("--work-dir", required=True, type=Path)
    comparing = commands.add_parser("compare", help="compare the pinned composition and records of two runs")
    comparing.add_argument("run_a")
    comparing.add_argument("run_b")
    comparing.add_argument("--work-dir", required=True, type=Path)
    listing = commands.add_parser("inventory", help="print code, MCP tool and support inventory")
    listing.add_argument("--work-dir", required=True, type=Path)
    mori = commands.add_parser("mori", aliases=["view"], help="serve the local read-only results page")
    mori.add_argument("--work-dir", required=True, type=Path)
    mori.add_argument("--port", type=int, default=8765)
    mori.add_argument("--probe-interval", type=int, default=0,
                      help="seconds between MCP probes of the latest run (0: off)")
    operator = commands.add_parser("operator-mcp", help="serve CPU operations over MCP stdio")
    eco = commands.add_parser("eco-mcp", aliases=["robot-mcp"], help="serve one robot's synthetic skills and room tools")
    for command in (operator, eco):
        command.add_argument("--work-dir", required=True, type=Path)
        command.add_argument("--origin", choices=("operation", "probe"), default="operation")
        command.add_argument("--probe-id")
    grant = commands.add_parser("grant", help="caller grants for the MCP servers: init, issue, revoke, list")
    grant.add_argument("action", choices=("init", "issue", "revoke", "list"))
    grant.add_argument("--work-dir", required=True, type=Path)
    grant.add_argument("--caller")
    grant.add_argument("--tool", action="append", help="tool name, or * (repeat)")
    grant.add_argument("--study", action="append", help="study, or * (repeat)")
    grant.add_argument("--run", action="append", help="run id, or * (repeat)")
    grant.add_argument("--robot", action="append", help="robot, or * (repeat)")
    grant.add_argument("--ttl-seconds", type=float, default=3600.0)
    grant.add_argument("--grant-id")
    lane = commands.add_parser("lane", help="mock GPU lane: approve, claim, run, cancel, status (mock only)")
    lane.add_argument("action", choices=("submit", "approve", "claim", "run", "cancel", "status"))
    lane.add_argument("--work-dir", required=True, type=Path)
    lane.add_argument("--run-id")
    lane.add_argument("--study")
    lane.add_argument("--slot", help="run slot for submit")
    lane.add_argument("--profile")
    lane.add_argument("--digest")
    lane.add_argument("--gpu-slot", action="append", help="mock slot (repeat for approve)")
    lane.add_argument("--approval-id")
    lane.add_argument("--granted-by")
    lane.add_argument("--ttl-seconds", type=float, default=600.0)
    lane.add_argument("--max-seconds", type=float, default=300.0)
    lane.add_argument("--lease-seconds", type=float, default=30.0)
    checker = commands.add_parser("mcp-probe", help="check each MCP server once over stdio and record the result")
    checker.add_argument("--work-dir", required=True, type=Path)
    checker.add_argument("--run-id", required=True)
    eco.add_argument("--run-id", required=True)
    eco.add_argument("--robot", required=True, choices=("ranger_piper", "xarm"))
    return parser, commands


def lane_command(args):
    from . import service
    from .lane import LaneRefused

    def need(*names):
        missing = [name for name in names if not getattr(args, name)]
        if missing:
            raise ValueError("lane " + args.action + " needs --" + ", --".join(n.replace("_", "-") for n in missing))

    try:
        if args.action == "submit":
            need("study", "slot", "profile", "digest")
            return service.lane_submit(args.work_dir, args.study, args.slot, args.profile, args.digest)
        if args.action == "approve":
            need("run_id", "gpu_slot", "granted_by")
            return service.lane_approve(args.work_dir, args.run_id, args.gpu_slot, args.ttl_seconds,
                                        args.max_seconds, args.granted_by)
        if args.action == "claim":
            need("run_id", "gpu_slot", "approval_id")
            if len(args.gpu_slot) != 1:
                raise ValueError("lane claim takes one --gpu-slot")
            return service.lane_claim(args.work_dir, args.run_id, args.gpu_slot[0], args.approval_id,
                                      args.lease_seconds)
        if args.action == "run":
            need("run_id")
            return service.lane_run(args.work_dir, args.run_id)
        if args.action == "cancel":
            need("run_id")
            return service.lane_cancel(args.work_dir, args.run_id)
        return service.lane_status(args.work_dir, args.run_id)
    except LaneRefused as error:
        raise ValueError(f"lane refused ({error.reason}): {error}")


def command_names():
    return sorted(build_parser()[1].choices)


def main(argv=None):
    parser, _ = build_parser()
    args = parser.parse_args(argv)
    args.command = ALIASES.get(args.command, args.command)
    try:
        if args.command == "catalog":
            result = catalog()
        if args.command == "submit":
            result = submit_reviewed_cpu(args.work_dir, args.study, args.slot, args.profile, args.digest)
        if args.command == "demo":
            result = registered_plan(args.profile)
        if args.command in ("plan", "run"):
            result = plan_files(args.recipe, args.lock)
        if args.command in ("run", "demo"):
            result = launch_cpu(args.work_dir, args.study, args.slot, result)
        if args.command == "collect":
            result = collect_cpu(args.work_dir, args.run_id)
        if args.command in ("backup", "verify-backup", "restore", "compare"):
            from . import records
            if args.command == "backup":
                result = records.backup(args.work_dir, args.out)
            elif args.command == "verify-backup":
                result = records.verify_backup(args.backup)
            elif args.command == "restore":
                result = records.restore(args.backup, args.work_dir)
            else:
                result = records.compare(open_runs(args.work_dir), args.run_a, args.run_b)
        if args.command == "grant":
            from . import access
            if args.action == "init":
                result = access.init(args.work_dir)
            elif args.action == "issue":
                result = access.issue(args.work_dir, args.caller, args.tool, args.study, args.run, args.robot,
                                      args.ttl_seconds)
            elif args.action == "revoke":
                if not args.grant_id:
                    raise ValueError("grant revoke needs --grant-id")
                result = access.revoke(args.work_dir, args.grant_id)
            else:
                result = access.listing(args.work_dir)
        if args.command == "lane":
            result = lane_command(args)
        if args.command == "mcp-probe":
            from .mcp_probe import probe
            result = probe(args.work_dir, args.run_id)
        if args.command == "inventory":
            from .inventory import inventory
            result = inventory(args.work_dir)
        if args.command == "history":
            result = {"runs": open_runs(args.work_dir).history(args.study, args.limit)}
        if args.command == "audit":
            result = open_runs(args.work_dir).audit(args.run_id)
        if args.command in ("status", "replay"):
            runs = open_runs(args.work_dir)
            result = (runs.view(args.run_id) if args.command == "status"
                      else runs.replay(args.run_id)["manifest"])
        if args.command == "mori":
            if args.probe_interval:
                from .mcp_probe import start_periodic
                start_periodic(args.work_dir, args.probe_interval)
            with make_server(args.work_dir / "runs.sqlite", args.port) as server:
                print(f"http://127.0.0.1:{server.server_port}", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return 0
        if args.command == "operator-mcp":
            from .integration import serve_operator
            serve_operator(args.work_dir, args.origin, args.probe_id)
            return 0
        if args.command == "eco-mcp":
            from .integration import serve_eco
            serve_eco(args.work_dir, args.run_id, args.robot, args.origin, args.probe_id)
            return 0
    except (OSError, UnicodeError, ValueError, RunError) as error:
        print(f"autolab: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
