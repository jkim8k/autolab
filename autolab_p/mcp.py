"""AutoLab-P MCP server: 43 tools over stdio JSON-RPC 2.0 via autolab_p.pipeline, atomic ops, verifier & adapters (P3).

MODULE_VERSION 2.12 (2.11: cert firewall; 2.12: 43 tools, exp_failures, replay_check, param descriptions & DX hints)
"""

import argparse
import os
import sys

from . import (
    agent_loop, agent_sandbox, pipeline, projects as projects_module,
    resume as resume_module, robodojo_adapter, verifier as verifier_module,
)

MODULE_VERSION = "2.13"
SERVER_VERSION = "0.11.0"
PROTOCOL = pipeline.rpc.PROTOCOL
ToolError = pipeline.rpc.ToolError
strict_loads = pipeline.rpc.strict_loads

MCP_PROFILES = ("core", "full")
CORE_PROFILE_TOOLS = frozenset({
    "setup_problem",
    "problem_list",
    "problem_observe",
    "candidate_stage",
    "candidate_run",
    "exp_review",
    "exp_failures",
    "replay_check",
    "decision_list",
    "decision_draft",
    "research_resume",
    "message_trace",
    "pool_status",
    "template_list",
    "exp_list",
    "exp_status",
    "run_log",
    "run_artifact",
})

_STR, _OBJ, _BOOL = {"type": "string"}, {"type": "object"}, {"type": "boolean"}
_ENG = {"type": "string", "enum": ["mujoco", "isaacsim", "isaaclab"]}


def _d(rule, desc):
    return {**rule, "description": desc}


TARGET = _d(_STR, "Experiment ID or run ID (e.g. 'swe-ab-1a2b3c4d').")
CORE_LAUNCH = {
    "exp": _d({"type": ["string", "object"]}, "Path to exp.yaml or inline autolab.exp.v1 document."),
    "modules": _OBJ, "options": _OBJ, "require_modules": _OBJ, "target": _OBJ,
}
PHYS_LAUNCH = {**CORE_LAUNCH, "environment": _d({"type": ["string", "object"]}, "environment@v pin or spec object.")}
_CORE_KEYS = ("modules", "options", "target", "require_modules")
_PHYS_KEYS = ("environment", "modules", "options", "target", "require_modules")

_PHYS_HINTS = {
    "unknown_problem": "Call problem_list to inspect valid problem_id values or setup_problem to bootstrap one.",
    "template_not_installed": "Call template_install with targets='default' (or the template_id) before template_copy.",
    "unknown_environment": "Call env_list to view registered environment@v pins or env_register first.",
    "hardware_clearance_required": "Obtain explicit human hardware_clearance for hardware_in_loop or real_robot runs.",
    "auto_mode_hardware_forbidden": "Autonomous loops are restricted to mode='sim' environments only.",
    "private_split_forbidden": "Held-out/certification artifacts are blocked during dev search; use autolab-p certify.",
    "sandbox_path_violation": "All candidate paths must stay inside the problem workspace without '..' or symlinks.",
    "patch_not_found": "Call problem_observe(include_sources=true) to read exact current file text before patching.",
    "patch_ambiguous": "Include more surrounding lines in patch 'old' so it matches exactly once.",
    "unknown_stage_id": "Call candidate_stage first and pass the returned stage_id verbatim to candidate_run.",
    "missing_stage_target": "Pass stage_id (from candidate_stage) or both cand_yaml and exp_yaml to candidate_run.",
    "unknown_executor_pin": "Call problem_observe to view available_pins in the workspace.",
    "invalid_evaluation_scope": "candidate_run allows evaluation_scope='development' only; use autolab-p certify.",
    "baseline_conflict": "Call decision_list or problem_list to verify approved_baseline before recording decisions.",
    "ai_backend_required": "Restart Studio with --agent-mode codex|gemini|openai or drive directly via autolab-p-mcp.",
    "claude_code_prohibited": "MITNC-1.0 prohibits Claude/Anthropic; use Codex CLI, Gemini CLI, or OpenAI APIs.",
}


def _phys_hint(reason, _err, _payload):
    return _PHYS_HINTS.get(reason)


def _pick(args, keys):
    return {key: args.get(key) for key in keys}


def _stage_mcp(srv, args):
    obs = agent_loop.observe_problem(srv.lab, args["problem_id"])
    staged = agent_sandbox.stage_candidate(
        obs.workspace,
        obs.specs,
        files=args.get("files") or {},
        patches=args.get("patches") or {},
        param_updates=args.get("param_updates") or {},
        hypothesis=args.get("hypothesis") or "",
        parent_pin=args.get("parent_pin") or obs.context["next_parent"],
        baseline_pin=args.get("baseline_pin"),
        approved_baseline=obs.problem.get("approved_baseline"),
        existing_versions=agent_loop.ledger_executor_versions(srv.lab, obs.specs),
        excluded_pins=obs.context["rejected_pins"],
    )
    stage_env = agent_loop.record_stage_message(srv.lab, obs.problem_id, staged, parent_msg_id=obs.msg_id)
    return {
        "problem_id": obs.problem_id,
        "stage_id": staged.stage_id,
        "stage_manifest": str(staged.stage_manifest) if staged.stage_manifest else None,
        "cand_dir": str(staged.cand_dir),
        "cand_yaml": str(staged.cand_yaml),
        "exp_yaml": str(staged.exp_yaml),
        "approved_baseline": obs.context["approved_baseline"],
        "best_dev_candidate": obs.context["best_dev_candidate"],
        "next_parent": obs.context["next_parent"],
        "prev_pin": staged.prev_pin,
        "new_pin": staged.new_pin,
        "code_parent": staged.code_parent,
        "baseline_pin": staged.baseline_pin,
        "candidate_pin": staged.candidate_pin,
        "version": staged.version,
        "edit_summary": staged.edit_summary,
        "code_diff": staged.code_diff,
        "is_physical": staged.is_physical,
        "msg_id": stage_env["msg_id"],
        "trace_id": stage_env["trace_id"],
    }


def _safe_run_artifact(srv, args):
    return agent_loop.safe_mcp_artifact(srv.lab, args["run_id"], args.get("path"), args.get("max_bytes", 32768))


def _exp_list_mcp(srv, args):
    rows = pipeline.experiments(srv.lab, state=args.get("state"), verdict=args.get("verdict"), limit=None)
    return agent_loop.filter_non_cert_experiments(srv.lab, rows)[: int(args.get("limit", 50))]


def _guard_cert(lab, target, fn):
    agent_loop.assert_not_cert_target(lab, target)
    return fn()


def _strip_cert_trace(trace_doc):
    msgs = [m for m in (trace_doc.get("messages") or []) if m.get("kind") != "certification"]
    seen = {m["msg_id"] for m in msgs if isinstance(m.get("msg_id"), str)}
    ref_p = {m["parent_msg_id"] for m in msgs if isinstance(m.get("parent_msg_id"), str) and m["parent_msg_id"] in seen}
    roots = [m["msg_id"] for m in msgs if isinstance(m.get("msg_id"), str) and m.get("parent_msg_id") not in seen]
    heads = [m["msg_id"] for m in msgs if isinstance(m.get("msg_id"), str) and m["msg_id"] not in ref_p]
    return {**trace_doc, "messages": msgs, "count": len(msgs), "roots": roots, "heads": heads}


def _guard_private_paths(lab, *paths):
    for p in paths:
        projects_module.assert_not_private_home_path(lab, p)


def _message_trace_mcp(srv, args):
    target = str(args["target"]).strip()
    if target.startswith("msg-"):
        found = pipeline.find_message(srv.lab.home, target)
        if found is None:
            raise pipeline.EnvelopeError("unknown_msg_id", f"message {target!r} not found")
        if found.get("kind") == "certification":
            raise agent_loop.AutoModeError("private_split_forbidden", "Certification envelopes blocked from agents.")
        tr = _strip_cert_trace(pipeline.verify_message_chain(srv.lab.home, found["trace_id"]))
        return {"message": found, "trace": tr}
    if target.startswith("cert-"):
        raise agent_loop.AutoModeError("private_split_forbidden", "Certification traces blocked from agent tools.")
    agent_loop.assert_not_cert_target(srv.lab, target)
    return _strip_cert_trace(pipeline.verify_message_chain(srv.lab.home, target))


def _run_cand_mcp(srv, args):
    staged_payload = {
        "stage_id": args.get("stage_id", ""),
        "cand_yaml": args.get("cand_yaml", ""),
        "exp_yaml": args.get("exp_yaml", ""),
        "prev_pin": args.get("prev_pin", ""),
        "new_pin": args.get("new_pin", ""),
        "code_parent": args.get("code_parent", ""),
        "baseline_pin": args.get("baseline_pin", ""),
        "edit_summary": args.get("edit_summary", ""),
        "code_diff": args.get("code_diff", ""),
    }
    res = agent_loop.run_candidate(
        srv.lab,
        staged_payload,
        args["problem_id"],
        lang=args.get("lang", "en"),
        granted_by=srv.caller,
        actor=f"mcp:{srv.caller}",
        surface=f"autolab-p mcp {MODULE_VERSION}",
        author=f"mcp:{srv.caller}",
        detach=args.get("detach") is True,
        request_id=args.get("request_id"),
        evaluation_scope=args.get("evaluation_scope") or "development",
    )
    return res.to_dict() if hasattr(res, "to_dict") else res


_SPEC = {
    "env_list": (
        "List registered Physical AI environment@v pins. Read only.", {}, [],
        lambda s, a: pipeline.list_envs(s.lab),
    ),
    "env_register": (
        "Validate and pin immutable autolab_p.environment.v1 spec files.",
        {"paths": {"type": "array", "minItems": 1, "items": _STR}}, ["paths"],
        lambda s, a: pipeline.register_env(s.lab, a["paths"]),
    ),
    "env_sync_assets": (
        "Recompute local assets[].digest SHA-256 entries in an environment.yaml file.",
        {"path": _STR}, ["path"], lambda s, a: pipeline.sync_env_assets(a["path"]),
    ),
    "pool_init": (
        "Auto-detect local CPUs/GPUs and write pool.yaml (hot-reloaded with no MCP restart).",
        {"out": _STR, "name": _STR, "force": _BOOL, "dry_run": _BOOL}, [],
        lambda s, a: pipeline.pool_init(
            s.lab.home, a.get("out"), name=a.get("name", "local"),
            force=a.get("force") is True, dry_run=a.get("dry_run") is True,
        ),
    ),
    "setup_problem": (
        "One-shot AI onboarding: auto pool init, install template, create problem, register specs, optional baseline.",
        {
            "template_id": _d(_STR, "Template ID, e.g. 'benchmarks/01-swe-agent-harness'."),
            "title": _d(_STR, "Human-readable problem title."),
            "goal": _d(_STR, "Research goal statement."),
            "problem_id": _d(_STR, "Optional slug ID (e.g. 'swe-opt-1')."),
            "description": _STR,
            "run_baseline": _d(_BOOL, "Set true to execute baseline dev experiment and save initial overview."),
            "lang": _d({"type": "string", "enum": ["en", "ko"]}, "Overview language ('en' or 'ko')."),
            "source": _STR, "archive": _STR, "ref": _STR,
        },
        [],
        lambda s, a: pipeline.setup_problem(
            s.lab, template_id=a.get("template_id") or "benchmarks/01-swe-agent-harness",
            title=a.get("title"), goal=a.get("goal"), problem_id=a.get("problem_id"),
            description=a.get("description", ""), run_baseline=a.get("run_baseline") is True,
            lang=a.get("lang", "en"), source=a.get("source"), archive=a.get("archive"),
            ref=a.get("ref", "main"), granted_by=s.caller, actor=f"mcp:{s.caller}",
            surface=f"autolab-p mcp {MODULE_VERSION}",
        ),
    ),
    "template_list": (
        "List the 10-entry 50/50 template catalog (5 starters + 5 famous benchmark harnesses) and install state.",
        {
            "category": {"type": "string", "enum": ["starters", "benchmarks"]},
            "domain": {"type": "string", "enum": ["non_physical", "physical"]},
            "installed_only": _BOOL, "source": _STR,
        },
        [],
        lambda s, a: pipeline.list_templates(
            category=a.get("category"), domain=a.get("domain"),
            installed_only=a.get("installed_only") is True, source=a.get("source"), home=s.lab.home,
        ),
    ),
    "template_install": (
        "Install selected template(s) (default, all, category, or IDs) into <home>/tutorials.",
        {"targets": {"type": ["string", "array"], "items": _STR}, "source": _STR,
         "archive": _STR, "ref": _STR, "force": _BOOL},
        ["targets"],
        lambda s, a: pipeline.install_templates(
            a["targets"], source=a.get("source"), archive=a.get("archive"),
            ref=a.get("ref", "main"), force=a.get("force") is True, home=s.lab.home,
        ),
    ),
    "template_copy": (
        "Copy an installed template to dest_dir, optionally namespacing specs & pins with name.",
        {"template_id": _STR, "dest_dir": _STR, "name": _STR, "force": _BOOL, "source": _STR},
        ["template_id", "dest_dir"],
        lambda s, a: pipeline.copy_template(
            a["template_id"], a["dest_dir"], name=a.get("name"),
            force=a.get("force") is True, source=a.get("source"), home=s.lab.home,
        ),
    ),
    "phys_plan": (
        "Plan a Physical AI experiment with bound environment@v. Read only.", PHYS_LAUNCH, [],
        lambda s, a: pipeline.plan_physical(s.lab, a.get("exp"), **_pick(a, _PHYS_KEYS)),
    ),
    "phys_run": (
        "Run an approved Physical AI plan in a detached setsid session (fail-closed hardware_clearance).",
        {**PHYS_LAUNCH, "plan_digest": _STR, "hardware_clearance": _OBJ, "request_id": _STR}, ["plan_digest"],
        lambda s, a: pipeline.run_physical(
            s.lab, a.get("exp"), a["plan_digest"], s.caller,
            hardware_clearance=a.get("hardware_clearance"), detach=True, request_id=a.get("request_id"),
            actor=f"mcp:{s.caller}", surface=f"autolab-p mcp {MODULE_VERSION}", **_pick(a, _PHYS_KEYS),
        ),
    ),
    "phys_inspect": (
        "Inspect sealed Physical AI evidence (episodes, safety, trajectory, room, intervention). Read only.",
        {"target": TARGET}, ["target"],
        lambda s, a: _guard_cert(s.lab, a["target"], lambda: pipeline.inspect_physical(s.lab, a["target"])),
    ),
    "sim_probe": (
        "Inspect a Python venv/conda/python.sh or container image for simulator readiness. Read only.",
        {"engine": {"type": "string", "enum": ["auto", "mujoco", "isaacsim", "isaaclab"]},
         "python_path": _STR, "image": _STR},
        [],
        lambda s, a: pipeline.probe_sim(
            engine=a.get("engine", "auto"), python_path=a.get("python_path"), image=a.get("image")
        ),
    ),
    "sim_init": (
        "Scaffold a MuJoCo, Isaac Sim, or Isaac Lab project.",
        {
            "engine": _ENG, "out_dir": _STR, "name": _STR, "scene": _STR,
            "dof": {"type": "integer", "minimum": 1, "maximum": 128},
            "timestep_s": {"type": "number", "minimum": 1e-6, "maximum": 10.0},
            "episodes": {"type": "integer", "minimum": 1, "maximum": 10000}, "runtime_pin": _STR,
        },
        ["engine", "out_dir"],
        lambda s, a: pipeline.init_project(
            a["engine"], a["out_dir"], name=a.get("name"), scene=a.get("scene"), dof=a.get("dof", 7),
            timestep_s=a.get("timestep_s"), episodes=a.get("episodes", 20), runtime_pin=a.get("runtime_pin"),
        ),
    ),
    "sim_onboard": (
        "Capture a simulator Python venv or create a pinned @sha256: container runtime spec.",
        {
            "engine": _ENG, "name": _STR, "out_dir": _STR, "python_path": _STR, "image": _STR, "version": _STR,
            "accelerator": {"type": "string", "enum": ["auto", "cpu", "nvidia"]},
            "arch": {"type": "string", "enum": ["x86_64", "aarch64"]},
            "gpu_access": {"type": "string", "enum": ["gpus", "cdi", "none"]},
            "provides": {"type": "array", "items": _STR},
            "tier": {"type": "string", "enum": ["real", "smoke", "dryrun"]},
            "register": _BOOL, "provision_node": _STR,
        },
        ["engine", "name", "out_dir"],
        lambda s, a: pipeline.onboard_sim(
            s.lab, engine=a["engine"], name=a["name"], out_dir=a["out_dir"], python_path=a.get("python_path"),
            image=a.get("image"), version=a.get("version", "1"), accelerator=a.get("accelerator", "auto"),
            arch=a.get("arch"), gpu_access=a.get("gpu_access"), provides=a.get("provides"),
            tier=a.get("tier", "real"), register=a.get("register") is True, provision_node=a.get("provision_node"),
        ),
    ),
    "pool_status": (
        "Probe compute pool nodes, devices, venvs, caches and quiet policy.", {}, [],
        lambda s, a: pipeline.pool_status(s.lab),
    ),
    "spec_list": (
        "List registered AutoLab runtime/executor/benchmark pins. Read only.", {"kind": _STR}, [],
        lambda s, a: pipeline.specs(s.lab, a.get("kind")),
    ),
    "spec_register": (
        "Validate and pin AutoLab runtime, executor or benchmark spec files.",
        {"paths": {"type": "array", "minItems": 1, "items": _STR}}, ["paths"],
        lambda s, a: pipeline.register(s.lab, a["paths"]),
    ),
    "exp_plan": (
        "Plan a core AutoLab experiment without physical environment binding. Read only.", CORE_LAUNCH, [],
        lambda s, a: pipeline.core_plan(s.lab, a.get("exp"), **_pick(a, _CORE_KEYS)),
    ),
    "exp_run": (
        "Launch an approved core AutoLab plan in an independent detached setsid session.",
        {**CORE_LAUNCH, "plan_digest": _STR, "request_id": _STR}, ["plan_digest"],
        lambda s, a: pipeline.core_run(
            s.lab, a.get("exp"), a["plan_digest"], s.caller, detach=True, request_id=a.get("request_id"),
            actor=f"mcp:{s.caller}", surface=f"autolab-p mcp {MODULE_VERSION}", **_pick(a, _CORE_KEYS),
        ),
    ),
    "exp_list": (
        "List experiments, newest first. Read only.",
        {"state": {"type": "string", "enum": ["running", "stopped", "done"]},
         "verdict": _STR, "limit": {"type": "integer", "minimum": 1, "maximum": 500}},
        [], _exp_list_mcp,
    ),
    "exp_status": (
        "States and progress of every slot and run; wait_seconds optional.",
        {"exp_id": _STR, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 300}}, ["exp_id"],
        lambda s, a: _guard_cert(
            s.lab, a["exp_id"], lambda: pipeline.status(s.lab, a["exp_id"], a.get("wait_seconds", 0)),
        ),
    ),
    "exp_cancel": (
        "Stop a running experiment or run.", {"target": TARGET}, ["target"],
        lambda s, a: _guard_cert(s.lab, a["target"], lambda: pipeline.cancel(s.lab, a["target"])),
    ),
    "exp_compare": (
        "Compare arms and verdict (read only unless record_conclusion=true).",
        {"exp_id": _STR, "record_conclusion": _BOOL}, ["exp_id"],
        lambda s, a: _guard_cert(
            s.lab, a["exp_id"], lambda: pipeline.compare(s.lab, a["exp_id"], record=a.get("record_conclusion") is True),
        ),
    ),
    "exp_review": (
        "Single-source read-only review (autolab.review.v1) with direction, comparability, isolation & constraints.",
        {"exp_id": _STR, "problem_id": _STR}, ["exp_id"],
        lambda s, a: _guard_cert(
            s.lab, a["exp_id"], lambda: pipeline.review(s.lab, a["exp_id"], problem_id=a.get("problem_id")),
        ),
    ),
    "exp_failures": (
        "Structured dev-only per-case failures & regression diff (eval_report.json or episodes.jsonl). Read only.",
        {
            "exp_id": _d(_STR, "Experiment ID to inspect (must not be a certification experiment)."),
            "baseline_exp_id": _d(_STR, "Optional baseline exp_id for cross-experiment regression/improvement diff."),
            "max_cases": _d({"type": "integer", "minimum": 1, "maximum": 200}, "Max cases (1..200, default 50)."),
        },
        ["exp_id"],
        lambda s, a: agent_loop.inspect_exp_failures(
            s.lab, a["exp_id"], baseline_exp_id=a.get("baseline_exp_id"), max_cases=int(a.get("max_cases", 50)),
        ),
    ),
    "replay_check": (
        "Verify experiment reproducibility via digest check or exact same-seed rerun (Axis 7 & regression gate).",
        {
            "exp_id": _d(_STR, "Experiment ID to verify (certification experiments blocked)."),
            "rerun": _d(_BOOL, "Default false (digest check); set true for exact same-seed re-execution on dev."),
            "max_drift_tol": _d({"type": "number", "minimum": 0}, "Max allowed metric drift (default 1e-6)."),
        },
        ["exp_id"],
        lambda s, a: _guard_cert(
            s.lab, a["exp_id"],
            lambda: verifier_module.replay_verify(
                s.lab, a["exp_id"], rerun=a.get("rerun") is True,
                max_drift_tol=float(a.get("max_drift_tol", 1e-6)), granted_by=s.caller,
            ),
        ),
    ),
    "message_trace": (
        "Verify and retrieve inter-module causal message chain (autolab.message.v1) by problem, trace, or msg_id.",
        {"target": _STR}, ["target"], lambda s, a: _message_trace_mcp(s, a),
    ),
    "exp_trace": (
        "Full provenance trace (specs, runs, 5 axes, evidence, conclusion).", {"target": TARGET}, ["target"],
        lambda s, a: _guard_cert(s.lab, a["target"], lambda: pipeline.trace(s.lab, a["target"])),
    ),
    "exp_set_overview": (
        "Write a detailed structured experiment overview (summary, background, comparison, findings, next_steps).",
        {"exp_id": _STR, "summary": _STR, "background": _STR, "comparison": _STR,
         "findings": _STR, "next_steps": _STR, "code_diff": _STR, "author": _STR},
        ["exp_id", "summary"],
        lambda s, a: _guard_cert(
            s.lab, a["exp_id"],
            lambda: pipeline.set_experiment_overview(
                s.lab, a["exp_id"], summary=a["summary"], background=a.get("background", ""),
                comparison=a.get("comparison", ""), findings=a.get("findings", ""),
                next_steps=a.get("next_steps", ""), code_diff=a.get("code_diff", ""),
                author=a.get("author", f"mcp:{s.caller}"),
            ),
        ),
    ),
    "problem_list": (
        "List research Problems with their grouped experiments, champion score, and latest delta. Read only.",
        {"domain": {"type": "string", "enum": ["physical", "non_physical"]}, "query": _STR}, [],
        lambda s, a: pipeline.list_problems(s.lab, domain=a.get("domain"), query=a.get("query")),
    ),
    "problem_create": (
        "Create a first-class Problem (from a starter template or an existing custom workspace_dir).",
        {"title": _STR, "goal": _STR, "template_id": _STR, "problem_id": _STR,
         "workspace_dir": _STR, "description": _STR},
        ["title"],
        lambda s, a: pipeline.create_problem(
            s.lab, a["title"], a.get("goal", ""), template_id=a.get("template_id"),
            problem_id=a.get("problem_id"), workspace_dir=a.get("workspace_dir"),
            description=a.get("description", ""),
        ),
    ),
    "problem_observe": (
        "Atomic Op 1 (Read-Only): inspect a Problem workspace's sources, params, 3-way pointers, metrics & failures.",
        {
            "problem_id": _d(_STR, "Registered problem_id (call problem_list to inspect)."),
            "goal": _d(_STR, "Optional focus hypothesis or goal string."),
            "pin": _d(_STR, "Optional executor@v pin to inspect directly (even if not the current leader)."),
            "include_sources": _d(_BOOL, "Default true; set false to omit file bodies and return source_file_index."),
        },
        ["problem_id"],
        lambda s, a: agent_loop.observe_problem(
            s.lab,
            a["problem_id"],
            goal_or_hypothesis=a.get("goal", ""),
            pin=a.get("pin"),
            include_sources=a.get("include_sources", True) is not False,
        ).context,
    ),
    "candidate_stage": (
        "Atomic Op 2: validate & stage cand-v<N+1>/ + stage_manifest.json in a 0-write sandbox.",
        {
            "problem_id": _d(_STR, "Target problem_id."),
            "files": _d(_OBJ, "Full file replacements {rel_path: content}, e.g. {'agent.py': 'def run(): ...'}."),
            "patches": _d(_OBJ, "Search-replace edits {rel_path: [{'old': '...', 'new': '...'}]} (preferred)."),
            "param_updates": _d(_OBJ, "Declared parameter overrides, e.g. {'max_attempts': 3}."),
            "hypothesis": _d(_STR, "Scientific hypothesis describing the expected mechanism."),
            "parent_pin": _d(_STR, "Optional code parent executor@v pin (defaults to next_parent)."),
            "baseline_pin": _d(_STR, "Optional comparison baseline executor@v pin (names arm 'baseline')."),
        },
        ["problem_id"],
        lambda s, a: _stage_mcp(s, a),
    ),
    "candidate_run": (
        "Atomic Op 3: register, execute (pass stage_id or cand_yaml/exp_yaml; auto-inherits stage_manifest), verify.",
        {
            "problem_id": _d(_STR, "Target problem_id."),
            "stage_id": _d(
                _STR,
                "Staged ID returned by candidate_stage (auto-inherits cand_yaml, exp_yaml, code_diff, and pins).",
            ),
            "cand_yaml": _d(_STR, "Staged cand_yaml path returned by candidate_stage (optional when stage_id is set)."),
            "exp_yaml": _d(_STR, "Staged exp_yaml path returned by candidate_stage (optional when stage_id is set)."),
            "prev_pin": _STR,
            "new_pin": _STR,
            "code_parent": _STR,
            "baseline_pin": _STR,
            "edit_summary": _STR,
            "code_diff": _STR,
            "lang": _STR,
            "detach": _d(_BOOL, "Set true to launch asynchronously (poll via exp_status)."),
            "request_id": _d(_STR, "Optional idempotency key for detached launches (e.g. 'req-r2-001')."),
            "evaluation_scope": _d(_STR, "Must be 'development' (default); certification uses CLI autolab-p certify."),
        },
        ["problem_id"],
        lambda s, a: _run_cand_mcp(s, a),
    ),
    "decision_list": (
        "List human adopt/reject/hold decisions (and optional drafts) for a Problem. Read only.",
        {"problem_id": _STR, "include_drafts": _BOOL}, ["problem_id"],
        lambda s, a: pipeline.list_decisions(s.lab, a["problem_id"], include_drafts=a.get("include_drafts") is True),
    ),
    "decision_draft": (
        "Propose a non-binding decision draft for human review (NEVER mutates approved_baseline).",
        {
            "problem_id": _d(_STR, "Target problem_id."),
            "action": _d({"type": "string", "enum": ["adopt", "reject", "hold"]}, "Action: adopt, reject, or hold."),
            "exp_id": _d(_STR, "Supporting dev exp_id."),
            "reason": _d(_STR, "Evidence-backed rationale for human review."),
            "target_pin": _d(_STR, "Candidate executor@v pin (e.g. 'swe-harness@2')."),
            "review_id": _STR,
            "conditions": _d({"type": "array", "items": _STR}, "Optional follow-up conditions (for action='hold')."),
            "evidence_refs": _d({"type": "array", "items": _STR}, "Optional artifact/review references."),
        },
        ["problem_id", "action", "exp_id", "reason"],
        lambda s, a: pipeline.propose_decision_draft(
            s.lab, a["problem_id"], action=a["action"], exp_id=a["exp_id"], reason=a["reason"],
            target_pin=a.get("target_pin"), review_id=a.get("review_id"),
            conditions=a.get("conditions") or (), evidence_refs=a.get("evidence_refs") or (),
            actor=f"mcp:{s.caller}",
        ),
    ),
    "research_resume": (
        "Restore research state (autolab.research_state.v1, read-only default) or resume infra_error/pending slots.",
        {"problem_id": _STR, "apply": _BOOL, "detach": _BOOL}, ["problem_id"],
        lambda s, a: resume_module.research_resume(
            s.lab, a["problem_id"], apply=a.get("apply") is True, detach=a.get("detach") is True,
            granted_by=s.caller, actor=f"mcp:{s.caller}",
        ),
    ),
    "results_import": (
        "Import existing baseline & candidate result JSON/CSV/media without re-running (post_hoc exploration).",
        {
            "problem_id": _STR, "baseline_path": _STR, "candidate_path": _STR,
            "title": _STR, "goal": _STR, "baseline_label": _STR, "candidate_label": _STR,
            "csv_baseline": _STR, "csv_candidate": _STR,
            "media_baseline": {"type": "array", "items": _STR},
            "media_candidate": {"type": "array", "items": _STR}, "metrics": {"type": "array", "items": _STR},
        },
        ["problem_id", "baseline_path", "candidate_path"],
        lambda s, a: projects_module.import_results(
            s.lab, problem_id=a["problem_id"], baseline_path=a["baseline_path"],
            candidate_path=a["candidate_path"], title=a.get("title"), goal=a.get("goal", ""),
            baseline_label=a.get("baseline_label"), candidate_label=a.get("candidate_label"),
            csv_baseline=a.get("csv_baseline"), csv_candidate=a.get("csv_candidate"),
            media_baseline=a.get("media_baseline"), media_candidate=a.get("media_candidate"),
            metrics=a.get("metrics"),
        ),
    ),
    "project_check": (
        "Validate an autolab.project.v1 command spec and show argv/metrics/budget/scope (NEVER executes commands).",
        {"config": _STR}, ["config"],
        lambda s, a: (_guard_private_paths(s.lab, a["config"]), projects_module.project_check(a["config"]))[1],
    ),
    "robodojo_check": (
        "Validate external RoboDojo adapter spec (experimental, 0-exec) and return pinned scope & isolation metadata.",
        {"config": _STR}, ["config"],
        lambda s, a: (
            _guard_private_paths(s.lab, a["config"]),
            robodojo_adapter.check_robodojo_adapter(a["config"]),
        )[1],
    ),
    "robodojo_parity": (
        "Compare external RoboDojo results vs AutoLab adapter results (episode_id, denominator, raw vs weighted mean).",
        {"external": _STR, "adapter": _STR}, ["external", "adapter"],
        lambda s, a: (
            _guard_private_paths(s.lab, a["external"], a["adapter"]),
            robodojo_adapter.compare_robodojo_parity(a["external"], a["adapter"]),
        )[1],
    ),
    "run_log": (
        "Read-only live or recorded log tail of a run plus 5 axes.",
        {"run_id": _STR, "tail_bytes": {"type": "integer", "minimum": 1, "maximum": 65536}}, ["run_id"],
        lambda s, a: _guard_cert(
            s.lab, a["run_id"], lambda: pipeline.run_log(s.lab, a["run_id"], tail_bytes=a.get("tail_bytes", 16384)),
        ),
    ),
    "run_artifact": (
        "List sealed outputs or read one SHA-256 verified artifact (private held_out/perturbed splits filtered).",
        {"run_id": _STR, "path": _STR, "max_bytes": {"type": "integer", "minimum": 1, "maximum": 262144}}, ["run_id"],
        lambda s, a: _safe_run_artifact(s, a),
    ),
}
TOOLS = {name: entry[:3] for name, entry in _SPEC.items()}

_NO_LEDGER_TOOLS = frozenset({
    "pool_init", "pool_status", "template_list", "template_install", "template_copy",
    "env_sync_assets", "sim_probe", "sim_init", "problem_list", "problem_create", "problem_observe",
    "decision_list", "decision_draft", "research_resume", "results_import", "project_check",
    "robodojo_check", "robodojo_parity", "message_trace",
})


class Server:
    def __init__(self, lab, caller, *, profile="full"):
        if not caller:
            raise ValueError("the server needs a caller")
        if profile not in MCP_PROFILES:
            raise ValueError(f"invalid MCP profile {profile!r}; expected one of {MCP_PROFILES}")
        self.lab = lab
        self.caller = caller
        self.profile = profile
        active_spec = _SPEC if profile == "full" else {
            name: spec for name, spec in _SPEC.items() if name in CORE_PROFILE_TOOLS
        }
        self._rpc = pipeline.rpc.JsonRpcServer(
            server_name="autolab-p",
            server_version=SERVER_VERSION,
            spec_map=active_spec,
            context=self,
            on_call=self._record,
            hint_resolver=_phys_hint,
        )

    def _record(self, name, arguments, outcome):
        if self.lab.read_only or (name in _NO_LEDGER_TOOLS and not pipeline.has_ledger(self.lab)):
            return
        try:
            try:
                pipeline.record_call(self.lab, self.caller, name, arguments, outcome)
            except (ValueError, TypeError):
                pipeline.record_call(self.lab, self.caller, name, {"unrecordable_arguments": True}, outcome)
        except (pipeline.core_pipeline.DB_ERROR, pipeline.core_pipeline.LedgerError, OSError) as err:
            sys.stderr.write(f"autolab-p-mcp: audit log failed for {name}: {err}\n")

    def call(self, name, arguments):
        return self._rpc.call(name, arguments)

    def _tool(self, name, arguments):
        return self._rpc._dispatch_tool(name, arguments)

    def handle(self, message):
        return self._rpc.handle(message)

    def serve(self, reader=sys.stdin, writer=sys.stdout):
        self._rpc.serve(reader, writer)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-p-mcp")
    parser.add_argument("--home", default=os.environ.get("AUTOLAB_HOME"))
    parser.add_argument("--pool", default=os.environ.get("AUTOLAB_POOL"))
    parser.add_argument("--caller", required=True)
    parser.add_argument(
        "--profile",
        choices=MCP_PROFILES,
        default=os.environ.get("AUTOLAB_MCP_PROFILE") or "full",
        help="Tool surface profile: 'core' (18 high-level research verbs) or 'full' (all 43 tools, default).",
    )
    args = parser.parse_args(argv)
    Server(pipeline.PhysLab(args.home, args.pool), args.caller, profile=args.profile).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
