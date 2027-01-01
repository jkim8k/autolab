"""autolab: the command line. Every command calls one autolab.pipeline function and prints JSON (I4).

MODULE_VERSION 1.7 (1.6: zero-sqlite empty-home; 1.7: review command & --request-id on run)
"""

import argparse
import importlib
import json
import os
import sys

from . import pipeline

MODULE_VERSION = "1.7"
_OPT_FLAGS = ("name", "version", "design", "tier", "evaluator", "metric", "supported-if", "not-supported-if")


def _add_cmd(sub, name, help_text, *args):
    parser = sub.add_parser(name, help=help_text)
    for flag, kw in args:
        parser.add_argument(flag, **kw)
    return parser


def launch(parser):
    parser.add_argument("exp", nargs="?", help="exp file (optional when pins and options are given)")
    for name in ("runtime", "executor", "benchmark"):
        parser.add_argument(f"--{name}", help=f"{name} pin name@version")
    parser.add_argument("--arm", action="append", default=[], help="A=PIN or A=none")
    for name in _OPT_FLAGS:
        parser.add_argument(f"--{name}")
    extra_flags = (
        ("--params", {}),
        ("--seeds", {}),
        ("--max-seconds", {"type": float}),
        ("--require-module", {"action": "append", "default": []}),
        ("--node", {}),
        ("--gpu", {}),
    )
    for flag, kw in extra_flags:
        parser.add_argument(flag, **kw)


_SIMPLE_CMDS = (
    ("register", "validate and pin specs", (("specs", {"nargs": "+"}),)),
    ("specs", "list registered pins", (("--kind", {}),)),
    (
        "list",
        "list experiments (read-only)",
        (
            ("--state", {"choices": ("running", "stopped", "done")}),
            ("--verdict", {}),
            ("--limit", {"type": int, "default": 50}),
        ),
    ),
    ("status", "experiment status", (("exp_id", {}), ("--wait", {"type": float, "default": 0}))),
    ("cancel", "stop an experiment or run", (("target", {}),)),
    ("compare", "compare arms from the ledger", (("exp_id", {}), ("--record", {"action": "store_true"}))),
    ("review", "canonical comparison review (autolab.review.v1)", (("exp_id", {}),)),
    ("trace", "trace experiment or run", (("target", {}),)),
    ("log", "read-only live or recorded log tail", (("run_id", {}), ("--tail", {"type": int, "default": 16384}))),
    (
        "artifact",
        "list sealed outputs or read one artifact",
        (("run_id", {}), ("path", {"nargs": "?"}), ("--max-bytes", {"type": int, "default": 32768})),
    ),
    ("backup", "backup ledger and artifacts", (("out", {}),)),
    ("verify", "verify a backup manifest", (("out", {}),)),
    (
        "ui",
        "read-only web view",
        (
            ("--host", {"default": "127.0.0.1"}),
            ("--port", {"type": int, "default": 0}),
            ("--refresh", {"type": int, "default": 0}),
            ("--lang", {"choices": ("en", "ko", "auto"), "default": "en"}),
            ("--quiet", {"action": "store_true"}),
        ),
    ),
)


def build():
    parser = argparse.ArgumentParser(prog="autolab", description="AutoLab: plan, run and compare experiments")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME", str(pipeline.DEFAULT_HOME)))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--artifacts", default=os.environ.get("AUTOLAB_ARTIFACTS"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text, specs in _SIMPLE_CMDS:
        _add_cmd(sub, name, help_text, *specs)

    pool_sub = sub.add_parser("pool", help="probe pool nodes or initialize pool.yaml").add_subparsers(
        dest="pool_cmd", required=True,
    )
    _add_cmd(pool_sub, "status", "probe pool nodes")
    _add_cmd(
        pool_sub,
        "init",
        "auto-detect local CPUs/GPUs and write pool.yaml",
        ("--out", {}),
        ("--name", {"default": "local"}),
        ("--force", {"action": "store_true"}),
        ("--dry-run", {"action": "store_true"}),
    )

    launch(sub.add_parser("plan", help="plan an experiment (writes nothing)"))
    run_parser = _add_cmd(
        sub,
        "run",
        "run an approved plan",
        ("--detach", {"action": "store_true"}),
        ("--ready-timeout", {"type": float, "default": 120}),
        ("--granted-by", {"required": True}),
        ("--plan-digest", {}),
        ("--request-id", {}),
        ("--wait-interval", {"type": float, "default": 30}),
        ("--max-wait", {"type": float, "default": 3600}),
    )
    launch(run_parser)

    cap = sub.add_parser("capture", help="capture an existing Python venv or cache folder").add_subparsers(
        dest="what",
        required=True,
    )
    _add_cmd(
        cap,
        "runtime",
        "capture runtime.yaml + requirements.lock",
        ("--name", {"required": True}),
        ("--version", {"default": "1"}),
        ("--python", {"dest": "python_path", "required": True}),
        ("--out", {"required": True}),
        ("--accelerator", {"choices": ("cpu", "nvidia"), "default": "cpu"}),
        ("--arch", {"choices": ("x86_64", "aarch64"), "default": None}),
        ("--provide", {"action": "append", "default": []}),
        ("--tier", {"choices": ("real", "smoke", "dryrun"), "default": "real"}),
    )
    _add_cmd(
        cap,
        "cache",
        "capture cache digest and optional manifest",
        ("--name", {"required": True}),
        ("--ref", {"required": True}),
        ("--from", {"dest": "source", "required": True}),
        ("--out", {"default": None}),
    )

    prov = sub.add_parser("provision", help="provision a runtime venv or model cache").add_subparsers(
        dest="what",
        required=True,
    )
    _add_cmd(
        prov,
        "runtime",
        "provision or adopt a runtime venv",
        ("runtime", {}),
        ("--node", {"required": True}),
        ("--variant", {"type": int, "default": None}),
        ("--timeout", {"type": float, "default": 1800}),
        ("--from-python", {"dest": "from_python", "default": None}),
    )
    _add_cmd(
        prov,
        "cache",
        "provision a pinned cache",
        ("runtime", {}),
        ("name", {}),
        ("--node", {"required": True}),
        ("--from", {"dest": "source", "required": True}),
        ("--skip-hidden", {"action": "store_true"}),
    )
    return parser


def _pairs(text, what):
    out = {}
    for item in [part for part in (text or "").split(",") if part.strip()]:
        if "=" not in item:
            raise ValueError(f"{what}: {item!r} is not key=value")
        key, val = item.split("=", 1)
        out[key.strip()] = val.strip()
    return out


def _json_or_text(value):
    try:
        return json.loads(value)
    except ValueError:
        return value


def launch_request(args):
    modules = {key: getattr(args, key) for key in ("runtime", "executor", "benchmark") if getattr(args, key)}
    arms = {arm: (None if pin == "none" else pin) for item in args.arm for arm, pin in _pairs(item, "--arm").items()}
    if arms:
        modules["arms"] = arms
    options = {}
    for flag in _OPT_FLAGS:
        attr = flag.replace("-", "_")
        if getattr(args, attr):
            options[attr] = getattr(args, attr)
    if args.params:
        options["params"] = {key: _json_or_text(val) for key, val in _pairs(args.params, "--params").items()}
    if args.seeds:
        options["seeds"] = [int(seed) for seed in args.seeds.split(",") if seed.strip()]
    if args.max_seconds is not None:
        options["max_seconds"] = args.max_seconds
    required = {key: val for item in args.require_module for key, val in _pairs(item, "--require-module").items()}
    target = {key: val for key, val in (("node", args.node), ("gpu", args.gpu)) if val is not None}
    return modules or None, options or None, target or None, required or None


def _plan_cmd(lab, args):
    modules, options, target, required = launch_request(args)
    return pipeline.plan(lab, args.exp, modules=modules, options=options, target=target, require_modules=required)


def _run_cmd(lab, args):
    modules, options, target, required = launch_request(args)
    kw = {
        "modules": modules,
        "options": options,
        "target": target,
        "require_modules": required,
        "actor": "cli",
        "surface": f"cli {MODULE_VERSION}",
        "wait_interval": args.wait_interval,
        "max_wait": args.max_wait,
        "request_id": args.request_id,
    }
    if args.detach:
        return pipeline.start_detached(
            lab,
            args.exp,
            args.plan_digest,
            args.granted_by,
            ready_timeout=args.ready_timeout,
            **kw,
        )
    return pipeline.run_experiment(lab, args.exp, args.plan_digest, args.granted_by, **kw)


def _pool_cmd(lab, args):
    if args.pool_cmd == "init":
        return pipeline.pool_init(args.home, args.out, name=args.name, force=args.force, dry_run=args.dry_run)
    return pipeline.pool_status(lab)


def _capture_cmd(lab, args):
    if args.what == "runtime":
        return pipeline.capture_runtime(
            args.name,
            args.python_path,
            args.out,
            version=args.version,
            accelerator=args.accelerator,
            arch=args.arch,
            provides=args.provide,
            tier=args.tier,
        )
    return pipeline.capture_cache(args.name, args.ref, args.source, out=args.out)


def _provision_cmd(lab, args):
    if args.what == "runtime":
        return pipeline.provision_runtime(
            lab,
            args.runtime,
            args.node,
            args.variant,
            args.timeout,
            from_python=args.from_python,
        )
    return pipeline.provision_cache(
        lab, args.runtime, args.name, args.node, args.source, skip_hidden=args.skip_hidden
    )


_DISPATCH = {
    "register": lambda lab, args: pipeline.register(lab, args.specs),
    "specs": lambda lab, args: pipeline.specs(lab, args.kind),
    "list": lambda lab, args: pipeline.experiments(lab, state=args.state, verdict=args.verdict, limit=args.limit),
    "plan": _plan_cmd,
    "run": _run_cmd,
    "status": lambda lab, args: pipeline.status(lab, args.exp_id, args.wait),
    "cancel": lambda lab, args: pipeline.cancel(lab, args.target),
    "compare": lambda lab, args: pipeline.compare(lab, args.exp_id, record=args.record),
    "review": lambda lab, args: pipeline.review(lab, args.exp_id),
    "trace": lambda lab, args: pipeline.trace(lab, args.target),
    "log": lambda lab, args: pipeline.run_log(lab, args.run_id, tail_bytes=args.tail),
    "artifact": lambda lab, args: pipeline.artifact_read(
        lab,
        args.run_id,
        path=args.path,
        max_bytes=args.max_bytes,
    ),
    "backup": lambda lab, args: pipeline.backup(lab, args.out),
    "verify": lambda lab, args: pipeline.backup_verify(args.out),
    "pool": _pool_cmd,
    "capture": _capture_cmd,
    "provision": _provision_cmd,
}


def dispatch(lab, args, argv=()):
    return _DISPATCH[args.command](lab, args)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build().parse_args(argv)
    if args.command == "ui":
        ui_args = []
        for key in ("home", "pool", "artifacts", "host"):
            if getattr(args, key):
                ui_args += [f"--{key}", getattr(args, key)]
        ui_args += ["--port", str(args.port), "--refresh", str(args.refresh), "--lang", str(args.lang)]
        if args.quiet:
            ui_args.append("--quiet")
        return importlib.import_module(".ui", __package__).main(ui_args)

    try:
        no_lab = args.command in ("verify", "capture") or (args.command == "pool" and args.pool_cmd == "init")
        ro_cmd = (
            args.command in ("list", "specs", "plan", "status", "trace", "log", "artifact", "review", "backup")
            or (args.command == "compare" and not args.record)
            or (args.command == "pool" and args.pool_cmd in (None, "status"))
        )
        allow_missing = ro_cmd and args.command != "backup"
        lab = (
            None
            if no_lab
            else pipeline.Lab(args.home, args.pool, args.artifacts, read_only=ro_cmd, allow_missing=allow_missing)
        )
        answer = dispatch(lab, args, argv)
    except Exception as err:
        reason = getattr(err, "reason", None) or type(err).__name__
        extra = dict(getattr(err, "detail", None) or {})
        if getattr(err, "problems", None):
            extra["problems"] = err.problems
        print(json.dumps({"error": reason, "message": str(err), **extra}, default=str), file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=1, sort_keys=True, default=str))
    return 0 if not (args.command == "verify" and not answer["ok"]) else 1


if __name__ == "__main__":
    sys.exit(main())
