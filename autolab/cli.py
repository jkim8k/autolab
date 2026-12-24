"""autolab: the command line. Every command calls one autolab.pipeline function and prints its JSON answer (I4).

MODULE_VERSION 1.5 (1.1: module pins, target, --detach, specs; 1.2: ui; 1.3: list, per-experiment lock;
1.4: unified pipeline.start_detached, log, artifact; 1.5: capture runtime/cache, provision --from-python/--skip-hidden)
autolab [--home H] [--pool P] [--artifacts A] COMMAND
  register SPEC...                     IN spec files            OUT [{kind, pin, digest, files}]
  specs [--kind K]                     IN -                     OUT registered pins with summaries
  list [--state S] [--verdict V] [--limit N]  IN -              OUT experiments, newest first (read-only)
  plan [EXP] [LAUNCH]                  IN exp file and/or pins  OUT plan, exp document, digests, preview (no writes)
  run [EXP] [LAUNCH] --granted-by NAME [--plan-digest D] [--detach]
                                       OUT the recorded conclusion; --detach: {exp_id, plan_digest, pid, target,
                                           modules, log, started} once the child holds the experiment lock
  LAUNCH: --runtime/--executor/--benchmark PIN, --arm A=PIN|none, --name, --version, --design ab|before_after|single,
          --params k=v,..., --seeds 1,2, --tier, --evaluator, --metric, --supported-if, --not-supported-if,
          --max-seconds, --require-module m=v,..., --node NAME, --gpu UUID|INDEX|cpu0
  status EXP_ID [--wait S] | cancel ID | compare EXP_ID [--record] | trace ID | pool
  log RUN_ID [--tail N]                read-only live/recorded log tail + 5 axes
  artifact RUN_ID [PATH] [--max-bytes N]  list sealed outputs or read one SHA-256 verified artifact
  capture runtime --name N --python P --out DIR | capture cache --name N --ref R --from DIR [--out JSON]
  provision runtime RUNTIME@V --node N [--variant I] [--from-python P]
  provision cache RUNTIME@V NAME --node N --from DIR [--skip-hidden]
  backup OUT | verify OUT              ledger copy and manifest (with artifacts) / its check
  ui [--host 127.0.0.1] [--port 0] [--refresh S]
                                       read-only web view: execs `python -m autolab.ui` (the CLI imports
                                       pipeline only, I4; the UI opens the ledger mode=ro)
"""

import argparse
import json
import os
import sys

from . import pipeline

MODULE_VERSION = "1.5"


def build():
    parser = argparse.ArgumentParser(prog="autolab", description="AutoLab: plan, run and compare experiments",
        epilog="One linear pipeline (autolab/pipeline.py, steps [1]-[10]) over 11 modules, each with a MODULE_VERSION;"
               " every command calls one pipeline function and prints JSON.")
    parser.add_argument("--home", help="AutoLab home: ledger + artifacts (env AUTOLAB_HOME)", default=os.environ.get("AUTOLAB_HOME", str(pipeline.DEFAULT_HOME)))
    parser.add_argument("--pool", help="pool file: nodes and approval (env AUTOLAB_POOL)", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--artifacts", help="artifact store (env AUTOLAB_ARTIFACTS; default HOME/artifacts)", default=os.environ.get("AUTOLAB_ARTIFACTS"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("register", help="validate and pin runtime/executor/benchmark specs").add_argument("specs", nargs="+")
    commands.add_parser("specs", help="list registered runtime/executor/benchmark pins").add_argument("--kind")
    listed = commands.add_parser("list", help="list experiments, newest first (read-only)")
    listed.add_argument("--state", choices=("running", "stopped", "done"))
    listed.add_argument("--verdict")
    listed.add_argument("--limit", type=int, default=50)
    plan = commands.add_parser("plan", help="plan an experiment: digest, slots, placement preview (writes nothing)")
    launch(plan)
    run = commands.add_parser("run", help="run an approved plan to its recorded conclusion")
    launch(run)
    run.add_argument("--detach", action="store_true", help="return once a child process holds the experiment lock")
    run.add_argument("--ready-timeout", type=float, default=120)
    run.add_argument("--granted-by", required=True)
    run.add_argument("--plan-digest", help="the reviewed plan digest; refused if the plan has changed")
    run.add_argument("--wait-interval", type=float, default=30)
    run.add_argument("--max-wait", type=float, default=3600)
    status = commands.add_parser("status", help="slots, runs and conclusion of an experiment")
    status.add_argument("exp_id")
    status.add_argument("--wait", type=float, default=0)
    commands.add_parser("cancel", help="stop an experiment or a run").add_argument("target")
    compare = commands.add_parser("compare", help="compare the arms from the ledger (read-only unless --record)")
    compare.add_argument("exp_id")
    compare.add_argument("--record", action="store_true", help="record the conclusion (every slot final)")
    commands.add_parser("trace", help="specs, runs, evidence audit and module versions of an experiment or run").add_argument("target")
    log_cmd = commands.add_parser("log", help="read-only live or recorded log tail of a run")
    log_cmd.add_argument("run_id")
    log_cmd.add_argument("--tail", type=int, default=16384)
    art_cmd = commands.add_parser("artifact", help="list sealed outputs of a run or read one verified artifact")
    art_cmd.add_argument("run_id")
    art_cmd.add_argument("path", nargs="?")
    art_cmd.add_argument("--max-bytes", type=int, default=32768)
    commands.add_parser("pool", help="probe the pool nodes")
    commands.add_parser("backup", help="copy the ledger (and artifacts) with a manifest").add_argument("out")
    commands.add_parser("verify", help="check a backup against its manifest").add_argument("out")
    ui = commands.add_parser("ui", help="read-only web view of this home (GET/HEAD only, loopback by default)")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=0)
    ui.add_argument("--refresh", type=int, default=0)
    ui.add_argument("--quiet", action="store_true")
    capture = commands.add_parser("capture", help="capture an existing Python venv or model folder into pinned specs").add_subparsers(dest="what", required=True)
    cap_rt = capture.add_parser("runtime", help="generate machine-free runtime.yaml + requirements.lock from an existing Python")
    cap_rt.add_argument("--name", required=True)
    cap_rt.add_argument("--version", default="1")
    cap_rt.add_argument("--python", dest="python_path", required=True)
    cap_rt.add_argument("--out", required=True)
    cap_rt.add_argument("--accelerator", choices=("cpu", "nvidia"), default="cpu")
    cap_rt.add_argument("--arch", choices=("x86_64", "aarch64"), default=None)
    cap_rt.add_argument("--provide", action="append", default=[])
    cap_rt.add_argument("--tier", choices=("real", "smoke", "dryrun"), default="real")
    cap_ca = capture.add_parser("cache", help="compute pinned cache digest and optional manifest JSON from a folder")
    cap_ca.add_argument("--name", required=True)
    cap_ca.add_argument("--ref", required=True)
    cap_ca.add_argument("--from", dest="source", required=True)
    cap_ca.add_argument("--out", default=None)
    provision = commands.add_parser("provision", help="build a runtime venv or a model cache on a node").add_subparsers(dest="what", required=True)
    venv = provision.add_parser("runtime", help="venv from the runtime lock (offline pip index or --from-python adoption)")
    venv.add_argument("runtime")
    venv.add_argument("--node", required=True)
    venv.add_argument("--variant", type=int, default=None)
    venv.add_argument("--timeout", type=float, default=1800)
    venv.add_argument("--from-python", dest="from_python", default=None,
                      help="adopt an existing verified venv interpreter on the node (checked against lock and freeze_digest)")
    cache = provision.add_parser("cache", help="pinned cache (model files) from a local folder")
    cache.add_argument("runtime")
    cache.add_argument("name")
    cache.add_argument("--node", required=True)
    cache.add_argument("--from", dest="source", required=True)
    cache.add_argument("--skip-hidden", action="store_true",
                       help="skip hidden dot-files/directories (e.g. .gitattributes, .cache/)")
    return parser


def launch(parser):
    parser.add_argument("exp", nargs="?", help="exp file (optional when the pins and options are given)")
    for name in ("runtime", "executor", "benchmark"):
        parser.add_argument(f"--{name}", help=f"{name} pin name@version")
    parser.add_argument("--arm", action="append", default=[], help="A=PIN or A=none: the executor of arm A")
    for name in ("name", "version", "design", "tier", "evaluator", "metric", "supported-if", "not-supported-if"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--params", help="k=v,... (values read as JSON when they parse)")
    parser.add_argument("--seeds", help="1,2,3")
    parser.add_argument("--max-seconds", type=float)
    parser.add_argument("--require-module", action="append", default=[], help="module=version,...")
    parser.add_argument("--node", help="launch target node")
    parser.add_argument("--gpu", help="launch target device: GPU uuid, nvidia-smi index or cpu0")


def _pairs(text, what):
    out = {}
    for item in [i for i in (text or "").split(",") if i.strip()]:
        if "=" not in item:
            raise ValueError(f"{what}: {item!r} is not key=value")
        key, value = item.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def _json_or_text(value):
    try:
        return json.loads(value)
    except ValueError:
        return value


def launch_request(args):
    """(modules, options, target, require_modules) from the command line; None where nothing was given."""
    modules = {k: getattr(args, k) for k in ("runtime", "executor", "benchmark") if getattr(args, k)}
    arms = {}
    for item in args.arm:
        arms.update({a: (None if p == "none" else p) for a, p in _pairs(item, "--arm").items()})
    if arms:
        modules["arms"] = arms
    options = {k.replace("-", "_"): getattr(args, k.replace("-", "_")) for k in (
        "name", "version", "design", "tier", "evaluator", "metric", "supported-if", "not-supported-if")
        if getattr(args, k.replace("-", "_"))}
    if args.params:
        options["params"] = {k: _json_or_text(v) for k, v in _pairs(args.params, "--params").items()}
    if args.seeds:
        options["seeds"] = [int(s) for s in args.seeds.split(",") if s.strip()]
    if args.max_seconds is not None:
        options["max_seconds"] = args.max_seconds
    required = {}
    for item in args.require_module:
        required.update(_pairs(item, "--require-module"))
    target = {k: v for k, v in (("node", args.node), ("gpu", args.gpu)) if v is not None}
    return modules or None, options or None, target or None, required or None


def dispatch(lab, args, argv=()):
    if args.command == "register":
        return pipeline.register(lab, args.specs)
    if args.command == "specs":
        return pipeline.specs(lab, args.kind)
    if args.command == "list":
        return pipeline.experiments(lab, state=args.state, verdict=args.verdict, limit=args.limit)
    if args.command == "plan":
        modules, options, target, required = launch_request(args)
        return pipeline.plan(lab, args.exp, modules=modules, options=options, target=target,
                             require_modules=required)
    if args.command == "run" and args.detach:
        modules, options, target, required = launch_request(args)   # malformed CLI refused before any fork
        return pipeline.start_detached(
            lab, args.exp, args.plan_digest, args.granted_by, modules=modules, options=options,
            target=target, require_modules=required, actor="cli", surface=f"cli {MODULE_VERSION}",
            ready_timeout=args.ready_timeout, wait_interval=args.wait_interval, max_wait=args.max_wait,
        )
    if args.command == "run":
        modules, options, target, required = launch_request(args)
        return pipeline.run_experiment(
            lab, args.exp, args.plan_digest, args.granted_by, modules=modules, options=options,
            target=target, require_modules=required, actor="cli", surface=f"cli {MODULE_VERSION}",
            wait_interval=args.wait_interval, max_wait=args.max_wait,
        )
    if args.command == "status":
        return pipeline.status(lab, args.exp_id, args.wait)
    if args.command == "cancel":
        return pipeline.cancel(lab, args.target)
    if args.command == "compare":
        return pipeline.compare(lab, args.exp_id, record=args.record)
    if args.command == "trace":
        return pipeline.trace(lab, args.target)
    if args.command == "log":
        return pipeline.run_log(lab, args.run_id, tail_bytes=args.tail)
    if args.command == "artifact":
        return pipeline.artifact_read(lab, args.run_id, path=args.path, max_bytes=args.max_bytes)
    if args.command == "backup":
        return pipeline.backup(lab, args.out)
    if args.command == "verify":
        return pipeline.backup_verify(args.out)
    if args.command == "capture" and args.what == "runtime":
        return pipeline.capture_runtime(args.name, args.python_path, args.out, version=args.version,
                                        accelerator=args.accelerator, arch=args.arch, provides=args.provide,
                                        tier=args.tier)
    if args.command == "capture":
        return pipeline.capture_cache(args.name, args.ref, args.source, out=args.out)
    if args.command == "provision" and args.what == "runtime":
        return pipeline.provision_runtime(lab, args.runtime, args.node, args.variant, args.timeout,
                                          from_python=args.from_python)
    if args.command == "provision":
        return pipeline.provision_cache(lab, args.runtime, args.name, args.node, args.source,
                                        skip_hidden=args.skip_hidden)
    return pipeline.pool_status(lab)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build().parse_args(argv)
    if args.command == "ui":                         # its own process and a read-only Lab; never a writer ledger
        flags = [f for k in ("home", "pool", "artifacts", "host") if getattr(args, k)
                 for f in (f"--{k}", getattr(args, k))]
        os.execv(sys.executable, [sys.executable, "-m", "autolab.ui", *flags, "--port", str(args.port),
                                  "--refresh", str(args.refresh), *(["--quiet"] if args.quiet else [])])
    try:
        answer = dispatch(pipeline.Lab(args.home, args.pool, args.artifacts), args, argv)
    except Exception as error:                       # every refusal carries its reason
        reason = getattr(error, "reason", None) or type(error).__name__
        extra = {**(getattr(error, "detail", None) or {}),
                 **({"problems": error.problems} if getattr(error, "problems", None) else {})}
        print(json.dumps({"error": reason, "message": str(error), **extra}, default=str), file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=1, sort_keys=True, default=str))
    return 0 if not (args.command == "verify" and not answer["ok"]) else 1


if __name__ == "__main__":
    sys.exit(main())
