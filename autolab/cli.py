"""autolab: the command line. Every command calls one autolab.pipeline function and prints JSON (I4).

MODULE_VERSION 1.5 (1.1: pins/target/--detach; 1.2: ui; 1.3: list/exp_lock; 1.4: start_detached/log/artifact; 1.5: capture/adopt)
"""

import argparse, json, os, sys
from . import pipeline

MODULE_VERSION = "1.5"
_OPT_FLAGS = ("name", "version", "design", "tier", "evaluator", "metric", "supported-if", "not-supported-if")

def _add_cmd(sub, name, help_text, *args):
    p = sub.add_parser(name, help=help_text)
    for flag, kw in args:
        p.add_argument(flag, **kw)
    return p

def launch(parser):
    parser.add_argument("exp", nargs="?", help="exp file (optional when pins and options are given)")
    for name in ("runtime", "executor", "benchmark"):
        parser.add_argument(f"--{name}", help=f"{name} pin name@version")
    parser.add_argument("--arm", action="append", default=[], help="A=PIN or A=none")
    for name in _OPT_FLAGS:
        parser.add_argument(f"--{name}")
    for flag, kw in (("--params", {}), ("--seeds", {}), ("--max-seconds", {"type": float}),
                     ("--require-module", {"action": "append", "default": []}), ("--node", {}), ("--gpu", {})):
        parser.add_argument(flag, **kw)

_SIMPLE_CMDS = (
    ("register", "validate and pin specs", (("specs", {"nargs": "+"}),)),
    ("specs", "list registered pins", (("--kind", {}),)),
    ("list", "list experiments (read-only)", (("--state", {"choices": ("running", "stopped", "done")}), ("--verdict", {}), ("--limit", {"type": int, "default": 50}))),
    ("status", "experiment status", (("exp_id", {}), ("--wait", {"type": float, "default": 0}))),
    ("cancel", "stop an experiment or run", (("target", {}),)),
    ("compare", "compare arms from the ledger", (("exp_id", {}), ("--record", {"action": "store_true"}))),
    ("trace", "trace experiment or run", (("target", {}),)),
    ("log", "read-only live or recorded log tail", (("run_id", {}), ("--tail", {"type": int, "default": 16384}))),
    ("artifact", "list sealed outputs or read one artifact", (("run_id", {}), ("path", {"nargs": "?"}), ("--max-bytes", {"type": int, "default": 32768}))),
    ("backup", "backup ledger and artifacts", (("out", {}),)),
    ("verify", "verify a backup manifest", (("out", {}),)),
    ("ui", "read-only web view", (("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 0}), ("--refresh", {"type": int, "default": 0}), ("--quiet", {"action": "store_true"}))),
)

def build():
    parser = argparse.ArgumentParser(prog="autolab", description="AutoLab: plan, run and compare experiments")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME", str(pipeline.DEFAULT_HOME)))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--artifacts", default=os.environ.get("AUTOLAB_ARTIFACTS"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text, specs in _SIMPLE_CMDS:
        _add_cmd(sub, name, help_text, *specs)
    pool_sub = sub.add_parser("pool", help="probe pool nodes or initialize pool.yaml").add_subparsers(dest="pool_cmd")
    _add_cmd(pool_sub, "status", "probe pool nodes")
    _add_cmd(pool_sub, "init", "auto-detect local CPUs/GPUs and write pool.yaml", ("--out", {}), ("--name", {"default": "local"}),
             ("--force", {"action": "store_true"}), ("--dry-run", {"action": "store_true"}))
    launch(sub.add_parser("plan", help="plan an experiment (writes nothing)"))
    launch(_add_cmd(sub, "run", "run an approved plan", ("--detach", {"action": "store_true"}), ("--ready-timeout", {"type": float, "default": 120}),
                    ("--granted-by", {"required": True}), ("--plan-digest", {}), ("--wait-interval", {"type": float, "default": 30}), ("--max-wait", {"type": float, "default": 3600})))
    cap = sub.add_parser("capture", help="capture an existing Python venv or cache folder").add_subparsers(dest="what", required=True)
    _add_cmd(cap, "runtime", "capture runtime.yaml + requirements.lock", ("--name", {"required": True}), ("--version", {"default": "1"}),
             ("--python", {"dest": "python_path", "required": True}), ("--out", {"required": True}), ("--accelerator", {"choices": ("cpu", "nvidia"), "default": "cpu"}),
             ("--arch", {"choices": ("x86_64", "aarch64"), "default": None}), ("--provide", {"action": "append", "default": []}), ("--tier", {"choices": ("real", "smoke", "dryrun"), "default": "real"}))
    _add_cmd(cap, "cache", "capture cache digest and optional manifest", ("--name", {"required": True}), ("--ref", {"required": True}), ("--from", {"dest": "source", "required": True}), ("--out", {"default": None}))
    prov = sub.add_parser("provision", help="provision a runtime venv or model cache").add_subparsers(dest="what", required=True)
    _add_cmd(prov, "runtime", "provision or adopt a runtime venv", ("runtime", {}), ("--node", {"required": True}), ("--variant", {"type": int, "default": None}),
             ("--timeout", {"type": float, "default": 1800}), ("--from-python", {"dest": "from_python", "default": None}))
    _add_cmd(prov, "cache", "provision a pinned cache", ("runtime", {}), ("name", {}), ("--node", {"required": True}), ("--from", {"dest": "source", "required": True}), ("--skip-hidden", {"action": "store_true"}))
    return parser

def _pairs(text, what):
    out = {}
    for item in [i for i in (text or "").split(",") if i.strip()]:
        if "=" not in item:
            raise ValueError(f"{what}: {item!r} is not key=value")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out

def _json_or_text(value):
    try: return json.loads(value)
    except ValueError: return value

def launch_request(args):
    modules = {k: getattr(args, k) for k in ("runtime", "executor", "benchmark") if getattr(args, k)}
    arms = {a: (None if p == "none" else p) for item in args.arm for a, p in _pairs(item, "--arm").items()}
    if arms: modules["arms"] = arms
    options = {k.replace("-", "_"): getattr(args, k.replace("-", "_")) for k in _OPT_FLAGS if getattr(args, k.replace("-", "_"))}
    if args.params: options["params"] = {k: _json_or_text(v) for k, v in _pairs(args.params, "--params").items()}
    if args.seeds: options["seeds"] = [int(s) for s in args.seeds.split(",") if s.strip()]
    if args.max_seconds is not None: options["max_seconds"] = args.max_seconds
    required = {k: v for item in args.require_module for k, v in _pairs(item, "--require-module").items()}
    target = {k: v for k, v in (("node", args.node), ("gpu", args.gpu)) if v is not None}
    return modules or None, options or None, target or None, required or None

def _run_cmd(lab, args):
    modules, options, target, required = launch_request(args)
    kw = dict(modules=modules, options=options, target=target, require_modules=required, actor="cli", surface=f"cli {MODULE_VERSION}", wait_interval=args.wait_interval, max_wait=args.max_wait)
    return (pipeline.start_detached(lab, args.exp, args.plan_digest, args.granted_by, ready_timeout=args.ready_timeout, **kw) if args.detach
            else pipeline.run_experiment(lab, args.exp, args.plan_digest, args.granted_by, **kw))

_DISPATCH = {
    "register": lambda l, a: pipeline.register(l, a.specs), "specs": lambda l, a: pipeline.specs(l, a.kind),
    "list": lambda l, a: pipeline.experiments(l, state=a.state, verdict=a.verdict, limit=a.limit),
    "plan": lambda l, a: (lambda m, o, t, r: pipeline.plan(l, a.exp, modules=m, options=o, target=t, require_modules=r))(*launch_request(a)),
    "run": _run_cmd, "status": lambda l, a: pipeline.status(l, a.exp_id, a.wait), "cancel": lambda l, a: pipeline.cancel(l, a.target),
    "compare": lambda l, a: pipeline.compare(l, a.exp_id, record=a.record), "trace": lambda l, a: pipeline.trace(l, a.target),
    "log": lambda l, a: pipeline.run_log(l, a.run_id, tail_bytes=a.tail), "artifact": lambda l, a: pipeline.artifact_read(l, a.run_id, path=a.path, max_bytes=a.max_bytes),
    "backup": lambda l, a: pipeline.backup(l, a.out), "verify": lambda l, a: pipeline.backup_verify(a.out),
    "pool": lambda l, a: (pipeline.pool_init(a.home, a.out, name=a.name, force=a.force, dry_run=a.dry_run)
                          if a.pool_cmd == "init" else pipeline.pool_status(l)),
    "capture": lambda l, a: (pipeline.capture_runtime(a.name, a.python_path, a.out, version=a.version, accelerator=a.accelerator, arch=a.arch, provides=a.provide, tier=a.tier)
                             if a.what == "runtime" else pipeline.capture_cache(a.name, a.ref, a.source, out=a.out)),
    "provision": lambda l, a: (pipeline.provision_runtime(l, a.runtime, a.node, a.variant, a.timeout, from_python=a.from_python)
                               if a.what == "runtime" else pipeline.provision_cache(l, a.runtime, a.name, a.node, a.source, skip_hidden=a.skip_hidden)),
}

def dispatch(lab, args, argv=()): return _DISPATCH[args.command](lab, args)

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build().parse_args(argv)
    if args.command == "ui":
        flags = [f for k in ("home", "pool", "artifacts", "host") if getattr(args, k) for f in (f"--{k}", getattr(args, k))]
        os.execv(sys.executable, [sys.executable, "-m", "autolab.ui", *flags, "--port", str(args.port), "--refresh", str(args.refresh), *(["--quiet"] if args.quiet else [])])
    try:
        no_lab = args.command in ("verify", "capture") or (args.command == "pool" and args.pool_cmd == "init")
        answer = dispatch(None if no_lab else pipeline.Lab(args.home, args.pool, args.artifacts), args, argv)
    except Exception as err:
        reason = getattr(err, "reason", None) or type(err).__name__
        extra = {**(getattr(err, "detail", None) or {}), **({"problems": err.problems} if getattr(err, "problems", None) else {})}
        print(json.dumps({"error": reason, "message": str(err), **extra}, default=str), file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=1, sort_keys=True, default=str))
    return 0 if not (args.command == "verify" and not answer["ok"]) else 1

if __name__ == "__main__": sys.exit(main())
