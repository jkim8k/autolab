"""autolab-p: Unified CLI over autolab_p.pipeline + atomic research ops (observe/stage/run-candidate).

MODULE_VERSION 2.5 (2.4: setup + 50/50 templates; 2.5: atomic observe/stage/run-candidate + --agent-mode)
"""

import argparse
import importlib
import json
import os
import sys
from pathlib import Path

from . import agent_loop, agent_sandbox, pipeline

MODULE_VERSION = "2.5"
_OPT_FLAGS = ("name", "version", "design", "tier", "evaluator", "metric", "supported-if", "not-supported-if")


def _pairs(text, what):
    out = {}
    for item in [part for part in (text or "").split(",") if part.strip()]:
        if "=" not in item:
            raise ValueError(f"{what}: {item!r} is not key=value")
        key, val = item.split("=", 1)
        out[key.strip()] = val.strip()
    return out


def _json_or_text(val):
    try:
        return json.loads(val)
    except ValueError:
        return val


def _parse_clearance(raw):
    if not raw:
        return None
    path = Path(raw)
    return json.loads(path.read_text(encoding="utf-8") if path.is_file() else raw)


def _add_cmd(sub, name, help_text, *args):
    parser = sub.add_parser(name, help=help_text)
    for flags, kw in args:
        parser.add_argument(*(flags if isinstance(flags, tuple) else (flags,)), **kw)
    return parser


def _add_launch(parser):
    parser.add_argument("exp", nargs="?")
    parser.add_argument("--environment", "--env", dest="environment")
    for name in ("runtime", "executor", "benchmark", *_OPT_FLAGS):
        parser.add_argument(f"--{name}")
    for flag, kw in (
        ("--arm", {"action": "append", "default": []}),
        ("--params", {}),
        ("--seeds", {}),
        ("--max-seconds", {"type": float}),
        ("--require-module", {"action": "append", "default": []}),
        ("--node", {}),
        ("--gpu", {}),
    ):
        parser.add_argument(flag, **kw)


def _launch_request(args):
    modules = {key: getattr(args, key) for key in ("runtime", "executor", "benchmark") if getattr(args, key)}
    arms = {a: (None if p == "none" else p) for item in args.arm for a, p in _pairs(item, "--arm").items()}
    if arms:
        modules["arms"] = arms
    options = {
        f.replace("-", "_"): getattr(args, f.replace("-", "_"))
        for f in _OPT_FLAGS
        if getattr(args, f.replace("-", "_"))
    }
    if args.params:
        options["params"] = {k: _json_or_text(v) for k, v in _pairs(args.params, "--params").items()}
    if args.seeds:
        options["seeds"] = [int(s) for s in args.seeds.split(",") if s.strip()]
    if args.max_seconds is not None:
        options["max_seconds"] = args.max_seconds
    required = {k: v for item in args.require_module for k, v in _pairs(item, "--require-module").items()}
    target = {k: v for k, v in (("node", args.node), ("gpu", args.gpu)) if v is not None}
    env_arg = (
        (_pairs(args.environment, "--environment") if "=" in args.environment else args.environment.strip())
        if args.environment
        else None
    )
    return env_arg, modules or None, options or None, target or None, required or None


_SIMPLE_CMDS = (
    (
        "setup",
        "one-shot AI/CLI setup: pool init -> template -> problem -> register -> optional baseline",
        (
            ("template_id", {"nargs": "?", "default": "benchmarks/01-swe-agent-harness"}),
            ("--title", {}),
            ("--goal", {}),
            ("--problem-id", {"dest": "problem_id"}),
            ("--description", {"default": ""}),
            ("--run-baseline", {"action": "store_true"}),
            ("--lang", {"choices": ("en", "ko"), "default": "en"}),
            ("--source", {}),
            ("--archive", {}),
            ("--ref", {"default": "main"}),
            ("--granted-by", {"default": "owner"}),
        ),
    ),
    (
        "init",
        "scaffold a MuJoCo/Isaac Sim/Isaac Lab project",
        (
            ("engine", {"choices": ("mujoco", "isaacsim", "isaaclab")}),
            ("out_dir", {}),
            ("--name", {}),
            ("--scene", {}),
            ("--dof", {"type": int, "default": 7}),
            ("--timestep", {"type": float, "dest": "timestep_s"}),
            ("--episodes", {"type": int, "default": 20}),
            ("--runtime", {"dest": "runtime_pin"}),
        ),
    ),
    ("inspect", "inspect rollout episodes, safety and interventions", (("target", {}),)),
    ("register", "register AutoLab runtime/executor/benchmark specs", (("specs", {"nargs": "+"}),)),
    ("specs", "list registered AutoLab specs", (("--kind", {}),)),
    (
        "list",
        "list experiments",
        (
            ("--state", {"choices": ("running", "stopped", "done")}),
            ("--verdict", {}),
            ("--limit", {"type": int, "default": 50}),
        ),
    ),
    ("status", "experiment status", (("exp_id", {}), ("--wait", {"type": float, "default": 0}))),
    ("cancel", "cancel an experiment or run", (("target", {}),)),
    ("compare", "compare arms", (("exp_id", {}), ("--record", {"action": "store_true"}))),
    ("trace", "trace an experiment or run", (("target", {}),)),
    ("log", "read-only live or recorded run log", (("run_id", {}), ("--tail", {"type": int, "default": 16384}))),
    (
        "artifact",
        "list or read verified sealed artifacts",
        (("run_id", {}), ("path", {"nargs": "?"}), ("--max-bytes", {"type": int, "default": 32768})),
    ),
    ("backup", "backup ledger, artifacts and environments", (("out", {}),)),
    ("verify", "verify backup ledger, artifacts and environments", (("out", {}),)),
    (
        "ui",
        "launch AutoLab Studio web UI (read-only by default; pass --agent for i-agent chat)",
        (
            ("--host", {"default": "127.0.0.1"}),
            ("--port", {"type": int, "default": 0}),
            ("--refresh", {"type": int, "default": 0}),
            ("--lang", {"choices": ("en", "ko", "auto"), "default": "en"}),
            ("--agent", {"action": "store_true"}),
            ("--agent-mode", {
                "choices": ("auto", "codex", "gemini", "openai", "command", "none"),
                "default": "auto",
            }),
            ("--agent-cmd", {}),
            ("--quiet", {"action": "store_true"}),
        ),
    ),
)


def build():
    parser = argparse.ArgumentParser(prog="autolab-p", description="AutoLab-P: Physical AI experiments over AutoLab")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME", str(pipeline.DEFAULT_HOME)))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--artifacts", default=os.environ.get("AUTOLAB_ARTIFACTS"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text, specs in _SIMPLE_CMDS:
        _add_cmd(sub, name, help_text, *specs)
    pool_sub = sub.add_parser("pool", help="probe compute pool or initialize pool.yaml").add_subparsers(
        dest="pool_cmd"
    )
    _add_cmd(pool_sub, "status", "probe compute pool")
    _add_cmd(
        pool_sub,
        "init",
        "auto-detect local CPUs/GPUs and write pool.yaml",
        ("--out", {}),
        ("--name", {"default": "local"}),
        ("--force", {"action": "store_true"}),
        ("--dry-run", {"action": "store_true"}),
    )
    tpl_sub = sub.add_parser("template", help="list, install, or copy modular templates").add_subparsers(
        dest="tpl_cmd", required=True
    )
    _add_cmd(
        tpl_sub,
        "list",
        "list modular project templates (installed + catalog)",
        ("--category", {"choices": ("starters", "benchmarks")}),
        ("--domain", {"choices": ("non_physical", "physical")}),
        ("--installed-only", {"action": "store_true"}),
        ("--source", {}),
    )
    _add_cmd(
        tpl_sub,
        "install",
        "install selected template(s) on demand into <home>/tutorials",
        ("targets", {"nargs": "+"}),
        ("--source", {}),
        ("--archive", {}),
        ("--ref", {"default": "main"}),
        ("--force", {"action": "store_true"}),
    )
    _add_cmd(
        tpl_sub,
        "copy",
        "copy an installed project template into a standalone directory",
        ("template_id", {}),
        ("dest_dir", {}),
        ("--name", {}),
        ("--force", {"action": "store_true"}),
        ("--source", {}),
    )
    env_sub = sub.add_parser("env", help="register, list, or sync assets of environment@v pins").add_subparsers(
        dest="env_cmd", required=True
    )
    _add_cmd(env_sub, "register", "pin environment.yaml specs", ("paths", {"nargs": "+"}))
    _add_cmd(env_sub, "list", "list registered environment@v pins")
    _add_cmd(env_sub, "sync-assets", "recompute local assets[].digest SHA-256 in env.yaml", ("path", {}))
    sim_sub = sub.add_parser("sim", help="probe or onboard simulator runtimes").add_subparsers(
        dest="sim_cmd", required=True
    )
    _add_cmd(
        sim_sub,
        "probe",
        "inspect Python or container image",
        ("--engine", {"choices": ("auto", "mujoco", "isaacsim", "isaaclab"), "default": "auto"}),
        ("--python", {"dest": "python_path"}),
        ("--image", {}),
    )
    _add_cmd(
        sim_sub,
        "onboard",
        "capture venv or write pinned @sha256: container runtime",
        ("--engine", {"choices": ("mujoco", "isaacsim", "isaaclab"), "required": True}),
        ("--name", {"required": True}),
        ("--out", {"dest": "out_dir", "required": True}),
        ("--python", {"dest": "python_path"}),
        ("--image", {}),
        ("--version", {"default": "1"}),
        ("--accelerator", {"choices": ("auto", "cpu", "nvidia"), "default": "auto"}),
        ("--arch", {"choices": ("x86_64", "aarch64")}),
        ("--gpu-access", {"choices": ("gpus", "cdi", "none")}),
        ("--provide", {"action": "append", "default": [], "dest": "provides"}),
        ("--tier", {"choices": ("real", "smoke", "dryrun"), "default": "real"}),
        ("--register", {"action": "store_true"}),
        ("--provision-node", {}),
    )
    _add_launch(sub.add_parser("plan", help="plan an experiment with bound environment@v"))
    _add_launch(
        _add_cmd(
            sub,
            "run",
            "run an approved physical experiment",
            ("--granted-by", {"required": True}),
            ("--plan-digest", {}),
            ("--detach", {"action": "store_true"}),
            ("--hardware-clearance", {}),
            ("--ready-timeout", {"type": float, "default": 120}),
        )
    )
    _add_cmd(
        sub, "observe", "atomic op 1 (read-only): observe a Problem workspace & recent metrics",
        ("problem_id", {}), ("--goal", {"default": ""}),
    )
    _add_cmd(
        sub, "stage", "atomic op 2: validate & stage cand-v<N+1>/ in 0-write fail-closed sandbox",
        ("problem_id", {}), ("--hypothesis", {"default": ""}),
        ("--files-json", {"default": "{}"}), ("--params-json", {"default": "{}"}),
    )
    _add_cmd(
        sub, "run-candidate", "atomic op 3: register, run, verify benchmark@v SHA-256, and record overview",
        ("problem_id", {}), ("--cand-yaml", {"required": True}), ("--exp-yaml", {"required": True}),
        ("--prev-pin", {"default": ""}), ("--new-pin", {"default": ""}),
        ("--edit-summary", {"default": ""}), ("--code-diff", {"default": ""}),
        ("--granted-by", {"default": "owner"}), ("--lang", {"choices": ("en", "ko"), "default": "en"}),
    )
    cap = sub.add_parser("capture", help="capture an existing Python venv or cache folder").add_subparsers(
        dest="what", required=True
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
        "capture cache digest and manifest",
        ("--name", {"required": True}),
        ("--ref", {"required": True}),
        ("--from", {"dest": "source", "required": True}),
        ("--out", {"default": None}),
    )
    prov = sub.add_parser("provision", help="provision a runtime venv or model cache").add_subparsers(
        dest="what", required=True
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


def _plan_cmd(lab, args):
    env_arg, modules, options, target, required = _launch_request(args)
    return pipeline.plan_physical(
        lab, args.exp, environment=env_arg, modules=modules, options=options, target=target, require_modules=required
    )


def _run_cmd(lab, args):
    env_arg, modules, options, target, required = _launch_request(args)
    extra = {"ready_timeout": args.ready_timeout} if args.detach else {}
    return pipeline.run_physical(
        lab,
        args.exp,
        args.plan_digest,
        args.granted_by,
        environment=env_arg,
        modules=modules,
        options=options,
        target=target,
        require_modules=required,
        hardware_clearance=_parse_clearance(args.hardware_clearance),
        detach=args.detach,
        actor="cli:autolab-p",
        surface=f"autolab-p cli {MODULE_VERSION}",
        **extra,
    )


def _sim_cmd(lab, args):
    if args.sim_cmd == "probe":
        return pipeline.probe_sim(engine=args.engine, python_path=args.python_path, image=args.image)
    return pipeline.onboard_sim(
        lab,
        engine=args.engine,
        name=args.name,
        out_dir=args.out_dir,
        python_path=args.python_path,
        image=args.image,
        version=args.version,
        accelerator=args.accelerator,
        arch=args.arch,
        gpu_access=args.gpu_access,
        provides=args.provides or None,
        tier=args.tier,
        register=args.register,
        provision_node=args.provision_node,
    )


def _tpl_cmd(lab, args):
    if args.tpl_cmd == "list":
        return pipeline.list_templates(
            category=args.category, domain=args.domain, installed_only=args.installed_only,
            source=args.source, home=args.home,
        )
    if args.tpl_cmd == "install":
        return pipeline.install_templates(
            args.targets, source=args.source, archive=args.archive, ref=args.ref, force=args.force, home=args.home
        )
    return pipeline.copy_template(
        args.template_id, args.dest_dir, name=args.name, force=args.force, source=args.source, home=args.home
    )


def _env_cmd(lab, args):
    if args.env_cmd == "register":
        return pipeline.register_env(lab, args.paths)
    if args.env_cmd == "sync-assets":
        return pipeline.sync_env_assets(args.path)
    return pipeline.list_envs(lab)


def _stage_cmd(lab, args):
    obs = agent_loop.observe_problem(lab, args.problem_id)
    files_map = json.loads(args.files_json or "{}")
    params_map = json.loads(args.params_json or "{}")
    st = agent_sandbox.stage_candidate(
        obs.workspace, obs.specs, files=files_map, param_updates=params_map, hypothesis=args.hypothesis,
    )
    return {
        "problem_id": obs.problem_id, "cand_dir": str(st.cand_dir), "cand_yaml": str(st.cand_yaml),
        "exp_yaml": str(st.exp_yaml), "prev_pin": st.prev_pin, "new_pin": st.new_pin,
        "version": st.version, "edit_summary": st.edit_summary, "code_diff": st.code_diff,
    }


def _run_cand_cmd(lab, args):
    staged = {
        "cand_yaml": args.cand_yaml, "exp_yaml": args.exp_yaml,
        "prev_pin": args.prev_pin, "new_pin": args.new_pin,
        "edit_summary": args.edit_summary, "code_diff": args.code_diff,
    }
    return agent_loop.run_candidate(
        lab, staged, args.problem_id, lang=args.lang, granted_by=args.granted_by,
        actor="cli:autolab-p", surface=f"autolab-p cli {MODULE_VERSION}", author="cli:autolab-p",
    ).to_dict()


_DISPATCH = {
    "observe": lambda l, a: agent_loop.observe_problem(l, a.problem_id, goal_or_hypothesis=a.goal).context,
    "stage": _stage_cmd,
    "run-candidate": _run_cand_cmd,
    "setup": lambda l, a: pipeline.setup_problem(
        l,
        template_id=a.template_id,
        title=a.title,
        goal=a.goal,
        problem_id=a.problem_id,
        description=a.description,
        run_baseline=a.run_baseline,
        lang=a.lang,
        source=a.source,
        archive=a.archive,
        ref=a.ref,
        granted_by=a.granted_by,
        actor="cli:autolab-p",
        surface=f"autolab-p cli {MODULE_VERSION}",
    ),
    "init": lambda l, a: pipeline.init_project(
        a.engine,
        a.out_dir,
        name=a.name,
        scene=a.scene,
        dof=a.dof,
        timestep_s=a.timestep_s,
        episodes=a.episodes,
        runtime_pin=a.runtime_pin,
    ),
    "sim": _sim_cmd,
    "env": _env_cmd,
    "plan": _plan_cmd,
    "run": _run_cmd,
    "inspect": lambda l, a: pipeline.inspect_physical(l, a.target),
    "register": lambda l, a: pipeline.register(l, a.specs),
    "specs": lambda l, a: pipeline.specs(l, a.kind),
    "list": lambda l, a: pipeline.experiments(l, state=a.state, verdict=a.verdict, limit=a.limit),
    "status": lambda l, a: pipeline.status(l, a.exp_id, a.wait),
    "cancel": lambda l, a: pipeline.cancel(l, a.target),
    "compare": lambda l, a: pipeline.compare(l, a.exp_id, record=a.record),
    "trace": lambda l, a: pipeline.trace(l, a.target),
    "log": lambda l, a: pipeline.run_log(l, a.run_id, tail_bytes=a.tail),
    "artifact": lambda l, a: pipeline.artifact_read(l, a.run_id, path=a.path, max_bytes=a.max_bytes),
    "backup": lambda l, a: pipeline.backup(l, a.out),
    "verify": lambda l, a: pipeline.verify(a.out),
    "pool": lambda l, a: (
        pipeline.pool_init(a.home, a.out, name=a.name, force=a.force, dry_run=a.dry_run)
        if a.pool_cmd == "init"
        else pipeline.pool_status(l)
    ),
    "template": _tpl_cmd,
    "capture": lambda l, a: (
        pipeline.capture_runtime(
            a.name,
            a.python_path,
            a.out,
            version=a.version,
            accelerator=a.accelerator,
            arch=a.arch,
            provides=a.provide or None,
            tier=a.tier,
        )
        if a.what == "runtime"
        else pipeline.capture_cache(a.name, a.ref, a.source, out=a.out)
    ),
    "provision": lambda l, a: (
        pipeline.provision_runtime(
            l, a.runtime, a.node, variant=a.variant, timeout=a.timeout, from_python=a.from_python
        )
        if a.what == "runtime"
        else pipeline.provision_cache(l, a.runtime, a.name, a.node, a.source, skip_hidden=a.skip_hidden)
    ),
}


def dispatch(lab, args):
    return _DISPATCH[args.command](lab, args)


def main(argv=None):
    args = build().parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "ui":
        ui_args = [
            flag
            for k in ("home", "pool", "artifacts", "host")
            if getattr(args, k)
            for flag in (f"--{k}", getattr(args, k))
        ]
        ui_args += [
            "--port",
            str(args.port),
            "--refresh",
            str(args.refresh),
            "--lang",
            str(args.lang),
            *(["--agent"] if args.agent else []),
            *(["--agent-mode", str(args.agent_mode)] if args.agent_mode else []),
            *(["--agent-cmd", str(args.agent_cmd)] if args.agent_cmd else []),
            *(["--quiet"] if args.quiet else []),
        ]
        return importlib.import_module(".ui", __package__).main(ui_args)
    try:
        needs_lab = not (
            args.command in ("init", "verify", "capture", "template")
            or (args.command == "pool" and args.pool_cmd == "init")
            or (args.command == "env" and args.env_cmd == "sync-assets")
            or (args.command == "sim" and args.sim_cmd == "probe")
            or (args.command == "sim" and args.sim_cmd == "onboard" and not args.register and not args.provision_node)
        )
        ro_cmd = (
            args.command in ("list", "specs", "status", "trace", "log", "artifact", "inspect", "env", "observe")
            or (args.command == "compare" and not args.record)
            or (args.command == "pool" and args.pool_cmd == "status")
        )
        lab = (
            pipeline.PhysLab(args.home, args.pool, args.artifacts, read_only=ro_cmd, allow_missing=ro_cmd)
            if needs_lab
            else None
        )
        answer = dispatch(lab, args)
    except Exception as err:
        reason = getattr(err, "reason", None) or type(err).__name__
        extra = dict(getattr(err, "detail", None) or {})
        if getattr(err, "problems", None):
            extra["problems"] = err.problems
        print(json.dumps({"error": reason, "message": str(err), **extra}, default=str), file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=1, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
