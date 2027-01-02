"""Physical AI orchestration layer over autolab.pipeline: 4-axis binding, clearance gate, sim onboarding, inspection.

MODULE_VERSION 2.12 (2.11: DC-01/DC-02 & envelope; 2.12: dev scope pin, eval-stage inspect, overview errors)
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
import json
from pathlib import Path
from typing import Any

import yaml
from autolab import pipeline as core_pipeline

from . import (
    adapters as adapters_module,
    bootstrap as bootstrap_module,
    decision_evidence as decision_evidence_module,
    decisions as decisions_module,
    env as env_module,
    problems as problems_module,
    rollout as rollout_module,
    room as room_module,
    safety as safety_module,
    scaffold as scaffold_module,
    sim as sim_module,
    templates as templates_module,
)

MODULE_VERSION = "2.12"
DEFAULT_HOME = core_pipeline.DEFAULT_HOME
ENV_BACKUP_SCHEMA, ENV_BACKUP_MANIFEST = bootstrap_module.ENV_BACKUP_SCHEMA, bootstrap_module.ENV_BACKUP_MANIFEST
OV_BACKUP_SCHEMA, OV_BACKUP_MANIFEST = bootstrap_module.OV_BACKUP_SCHEMA, bootstrap_module.OV_BACKUP_MANIFEST
PROB_BACKUP_SCHEMA, PROB_BACKUP_MANIFEST = bootstrap_module.PROB_BACKUP_SCHEMA, bootstrap_module.PROB_BACKUP_MANIFEST
DEC_BACKUP_SCHEMA, DEC_BACKUP_MANIFEST = bootstrap_module.DEC_BACKUP_SCHEMA, bootstrap_module.DEC_BACKUP_MANIFEST
AUTO_BACKUP_SCHEMA, AUTO_BACKUP_MANIFEST = bootstrap_module.AUTO_BACKUP_SCHEMA, bootstrap_module.AUTO_BACKUP_MANIFEST
CHAT_BACKUP_SCHEMA, CHAT_BACKUP_MANIFEST = bootstrap_module.CHAT_BACKUP_SCHEMA, bootstrap_module.CHAT_BACKUP_MANIFEST
OVERVIEW_SCHEMA = bootstrap_module.OVERVIEW_SCHEMA
PhysError = bootstrap_module.PhysError
rpc = core_pipeline.rpc
EnvelopeError = core_pipeline.EnvelopeError
emit_message = core_pipeline.emit_message
list_messages = core_pipeline.list_messages
find_message = core_pipeline.find_message
latest_message = core_pipeline.latest_message
verify_message_chain = core_pipeline.verify_message_chain
trace_id_for = core_pipeline.trace_id_for
CORE_MODULE_VERSIONS = core_pipeline.MODULE_VERSIONS
MODULE_VERSIONS = {
    "env": env_module.MODULE_VERSION, "safety": safety_module.MODULE_VERSION,
    "rollout": rollout_module.MODULE_VERSION, "room": room_module.MODULE_VERSION,
    "templates": templates_module.MODULE_VERSION, "problems": problems_module.MODULE_VERSION,
    "decisions": decisions_module.MODULE_VERSION, "decision_evidence": decision_evidence_module.MODULE_VERSION,
    "scaffold": scaffold_module.MODULE_VERSION, "adapters": adapters_module.MODULE_VERSION,
    "sim": sim_module.MODULE_VERSION, "bootstrap": bootstrap_module.MODULE_VERSION, "pipeline": MODULE_VERSION,
}


class PhysLab:
    def __init__(
        self, home: Path | str | None = None, pool: Path | str | None = None,
        artifacts: Path | str | None = None, *, read_only: bool = False, allow_missing: bool = False,
    ) -> None:
        self.core = core_pipeline.Lab(home, pool, artifacts, read_only=read_only, allow_missing=allow_missing)
        self.home: Path = self.core.home
        self.read_only: bool = read_only

    @property
    def pool(self) -> dict[str, Any] | None:
        return self.core.pool


def has_ledger(lab: PhysLab) -> bool:
    return core_pipeline.has_ledger(lab.core)


overviews_dir = bootstrap_module.overviews_dir
set_experiment_overview = bootstrap_module.set_experiment_overview
get_experiment_overview = bootstrap_module.get_experiment_overview
label_verdict, label_intervention = bootstrap_module._v_label, bootstrap_module._i_label
label_design, format_num = bootstrap_module._d_label, bootstrap_module._fmt_num


def create_problem(
    lab: PhysLab, title: str, goal: str = "", *, template_id: str | None = None, problem_id: str | None = None,
    description: str = "", domain: str | None = None, workspace_dir: Path | str | None = None,
    benchmark_pin: str | None = None, environment_pin: str | None = None, source: Path | str | None = None,
) -> dict[str, Any]:
    return problems_module.create_problem(
        lab.home, title, goal, template_id=template_id, problem_id=problem_id, description=description,
        domain=domain, workspace_dir=workspace_dir, benchmark_pin=benchmark_pin,
        environment_pin=environment_pin, source=source,
    )


def attach_experiment_to_problem(lab: PhysLab, problem_id: str, exp_id: str) -> dict[str, Any]:
    return problems_module.attach_experiment(lab.home, problem_id, exp_id)


def update_problem_roles(
    lab: PhysLab, problem_id: str, *,
    code_parent: Any = problems_module._UNSET, candidate: Any = problems_module._UNSET,
) -> dict[str, Any]:
    return problems_module.update_problem_roles(lab.home, problem_id, code_parent=code_parent, candidate=candidate)


def list_decisions(lab: PhysLab, problem_id: str, *, include_drafts: bool = False) -> list[dict[str, Any]]:
    return decisions_module.list_decisions(lab.home, problem_id, include_drafts=include_drafts)


def prior_hold_decisions(lab: PhysLab, problem_id: str) -> list[dict[str, Any]]:
    return decisions_module.prior_hold_decisions(lab.home, problem_id)


def propose_decision_draft(lab: PhysLab, problem_id: str, **kw: Any) -> dict[str, Any]:
    return decisions_module.propose_decision_draft(lab.home, problem_id, **kw)


def record_decision(lab: PhysLab, problem_id: str, **kw: Any) -> dict[str, Any]:
    return decision_evidence_module.verify_and_record_decision(lab, problem_id, review, **kw)


def compose_detailed_overview(lab: PhysLab, exp_id: str, pers_note_fn: Any, lang: str = "ko") -> dict[str, str]:
    return bootstrap_module.compose_detailed_overview(lab, exp_id, inspect_physical, pers_note_fn, lang=lang)


def _enrich_exp_for_problem(
    lab: PhysLab, row: dict[str, Any], *, errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return bootstrap_module.enrich_exp_for_problem(lab, row, inspect_physical, errors=errors)


def list_problems(
    lab: PhysLab, *, domain: str | None = None, query: str | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    rows = [_enrich_exp_for_problem(lab, r, errors=errors) for r in core_pipeline.experiments(lab.core)]
    items = problems_module.assemble_problems(lab.home, rows, errors=errors)
    if domain in ("physical", "non_physical"):
        items = [p for p in items if p.get("domain") == domain]
    q = (query or "").strip().lower()
    if q:
        items = [
            p for p in items
            if q in " ".join(
                str(p.get(k) or "") for k in ("problem_id", "title", "goal", "benchmark_pin", "environment_pin")
            ).lower() or any(q in str(e.get("exp_id") or "").lower() for e in p.get("experiments") or [])
        ]
    return items


def get_problem(lab: PhysLab, problem_id: str, *, errors: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if errors is not None and (problems_module.problems_dir(lab.home) / f"{problem_id}.json").is_file():
        problems_module.load_problem_record(lab.home, problem_id)
    for item in list_problems(lab, errors=errors):
        if item["problem_id"] == problem_id:
            return item
    raise PhysError("unknown_problem", f"problem {problem_id!r} not found")


ensure_explicit_problem = problems_module.ensure_explicit_problem


def find_problem_for_experiment(
    lab: PhysLab, exp_id: str, *, errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    for item in list_problems(lab, errors=errors):
        for exp in item.get("experiments") or []:
            if exp["exp_id"] == exp_id:
                return {
                    "problem_id": item["problem_id"], "title": item["title"],
                    "exp_index": exp["index"], "experiment_count": item["experiment_count"],
                }
    return None


def register_env(
    lab: PhysLab | Path | str, paths: Path | str | dict[str, Any] | Iterable[Path | str | dict[str, Any]],
) -> list[dict[str, Any]]:
    if getattr(lab, "read_only", False):
        raise PhysError("read_only", "cannot register environments on a read-only PhysLab")
    home = lab.home if hasattr(lab, "home") else Path(lab)
    items = [paths] if isinstance(paths, (str, Path, dict)) else list(paths)
    if not items:
        raise PhysError("no_environments", "provide at least one environment spec")
    return [env_module.register_env(home, item) for item in items]


def list_envs(lab: PhysLab) -> list[dict[str, Any]]:
    return env_module.list_envs(lab.home)


def resolve_env(lab: PhysLab, pin: str) -> dict[str, Any]:
    return env_module.resolve_env(lab.home, pin)


def sync_env_assets(path: Path | str) -> dict[str, Any]:
    return env_module.sync_env_assets(path)


def _load_exp(exp: Path | str | dict[str, Any] | None) -> dict[str, Any] | None:
    if exp is None:
        return None
    if isinstance(exp, dict):
        return json.loads(json.dumps(exp))
    path = Path(exp)
    if not path.is_file():
        raise PhysError("missing_exp", f"experiment file not found: {path}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise PhysError("invalid_exp", f"{path} must contain a YAML/JSON mapping")
    return doc


def _assert_env_param(exec_pin: str, exec_params: dict[str, dict[str, Any]], env_pin: str) -> None:
    if exec_pin not in exec_params:
        raise PhysError("unknown_executor", f"executor {exec_pin} is not registered")
    rule = exec_params[exec_pin].get(env_module.ENV_PARAM_KEY)
    if not isinstance(rule, dict) or rule.get("type") != "string":
        msg = (
            f"executor {exec_pin} must declare param '{env_module.ENV_PARAM_KEY}' "
            f"(type: string) to bind environment {env_pin}"
        )
        raise PhysError("executor_missing_env_param", msg, {"executor": exec_pin, "environment": env_pin})


def _prepare_launch(
    lab: PhysLab, exp: Path | str | dict[str, Any] | None = None, *, environment: str | dict[str, str] | None = None,
    modules: dict[str, Any] | None = None, options: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    exp_doc, env_arg = _load_exp(exp), environment
    if exp_doc is not None and "environment" in exp_doc:
        embedded = exp_doc.pop("environment")
        if env_arg is None and embedded is not None:
            env_arg = embedded
    if env_arg is None:
        return exp_doc, options, {}
    if isinstance(env_arg, str):
        rec = env_module.resolve_env(lab.home, env_arg)
        per_arm, resolved = None, {rec["pin"]: rec}
    elif (
        isinstance(env_arg, dict) and env_arg
        and all(isinstance(k, str) and isinstance(v, str) for k, v in env_arg.items())
    ):
        per_arm = {arm: env_module.resolve_env(lab.home, pin) for arm, pin in env_arg.items()}
        resolved = {rec["pin"]: rec for rec in per_arm.values()}
    else:
        raise PhysError("bad_environment", "environment must be 'name@version' or {arm: 'name@version'}")
    merged_options = json.loads(json.dumps(options)) if options else {}
    design_kind = (
        (exp_doc.get("design") or {}).get("kind") if exp_doc is not None else merged_options.get("design", "ab")
    )
    default_exec = (modules or {}).get("executor") or (exp_doc or {}).get("executor")
    exec_params = {
        s["pin"]: (s.get("summary") or {}).get("params") or {} for s in core_pipeline.specs(lab.core, "executor")
    }
    if design_kind == "ab":
        arms = (
            (exp_doc.get("design") or {}).get("arms") or {}
            if exp_doc is not None else {"base": {"executor": None}, "treat": {}}
        )
        mod_arms = (modules or {}).get("arms") or {}
        eff_exec = {
            a: (mod_arms[a] if a in mod_arms else (c["executor"] if "executor" in c else default_exec))
            for a, c in arms.items()
        }
        arm_params = dict(merged_options.get("arm_params") or {})
        if per_arm is not None:
            unknown = sorted(set(per_arm) - set(arms))
            if unknown:
                raise PhysError("unknown_arm", f"environment arms {unknown} are not arms of this ab design")
            pairs = list(per_arm.items())
        else:
            rec = next(iter(resolved.values()))
            pairs = [(a, rec) for a, epin in sorted(eff_exec.items()) if epin]
            if not pairs:
                raise PhysError("no_executor_for_environment", f"no arm executor available to bind {rec['pin']}")
        for arm, rec in pairs:
            if not eff_exec.get(arm):
                raise PhysError("arm_has_no_executor", f"arm {arm} has no executor to bind {rec['pin']}")
            _assert_env_param(eff_exec[arm], exec_params, rec["pin"])
            enc = env_module.encode_env_param(rec, lab.home)
            arm_params[arm] = {**(arm_params.get(arm) or {}), env_module.ENV_PARAM_KEY: enc}
        merged_options["arm_params"] = arm_params
    else:
        if per_arm is not None:
            raise PhysError("bad_environment", "per-arm environment map requires design ab")
        rec = next(iter(resolved.values()))
        if not default_exec:
            raise PhysError(
                "no_executor_for_environment", f"design {design_kind} needs an executor to bind {rec['pin']}",
            )
        _assert_env_param(default_exec, exec_params, rec["pin"])
        enc = env_module.encode_env_param(rec, lab.home)
        merged_options["params"] = {**(merged_options.get("params") or {}), env_module.ENV_PARAM_KEY: enc}
    return exp_doc, merged_options or None, resolved


def _env_summary(resolved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        pin: {
            "digest": rec["digest"], "mode": rec["spec"]["mode"],
            "simulator": rec["spec"]["simulator"]["engine"], "embodiment": rec["spec"]["embodiment"]["kind"],
            "on_violation": rec["spec"]["safety"]["on_violation"],
            "clearance_required": safety_module.clearance_required(rec["spec"]),
        }
        for pin, rec in sorted(resolved.items())
    }


def plan_physical(
    lab: PhysLab, exp: Path | str | dict[str, Any] | None = None, *, environment: str | dict[str, str] | None = None,
    modules: dict[str, Any] | None = None, options: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None, require_modules: dict[str, str] | None = None,
) -> dict[str, Any]:
    clean_exp, merged_options, resolved = _prepare_launch(
        lab, exp, environment=environment, modules=modules, options=options,
    )
    planned = core_pipeline.plan(
        lab.core, clean_exp, modules=modules, options=merged_options, target=target, require_modules=require_modules,
    )
    envs = _env_summary(resolved)
    return {
        **planned, "environments": envs,
        "clearance_required": any(i["clearance_required"] for i in envs.values()),
        "autolab_p_modules": MODULE_VERSIONS,
    }


def _default_dev_env(extra_env: dict[str, str] | None) -> dict[str, str]:
    return {"AUTOLAB_EVAL_SCOPE": "dev", **(dict(extra_env) if extra_env else {})}


def run_physical(
    lab: PhysLab, exp: Path | str | dict[str, Any] | None = None, plan_digest: str | None = None,
    granted_by: str | None = None, *, environment: str | dict[str, str] | None = None,
    modules: dict[str, Any] | None = None, options: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None, require_modules: dict[str, str] | None = None,
    hardware_clearance: dict[str, Any] | None = None, detach: bool = False,
    actor: str = "autolab-p", surface: str | None = None, extra_env: dict[str, str] | None = None, **kwargs: Any,
) -> dict[str, Any]:
    clean_exp, merged_options, resolved = _prepare_launch(
        lab, exp, environment=environment, modules=modules, options=options,
    )
    clearances = {}
    for pin, rec in sorted(resolved.items()):
        cleared = safety_module.require_clearance(rec["spec"], hardware_clearance)
        if cleared is not None:
            clearances[pin] = cleared
    fn = core_pipeline.start_detached if detach else core_pipeline.run_experiment
    res = fn(
        lab.core, clean_exp, plan_digest, granted_by, modules=modules, options=merged_options,
        target=target, require_modules=require_modules, actor=actor,
        surface=surface or f"autolab-p {MODULE_VERSION}", extra_env=_default_dev_env(extra_env), **kwargs,
    )
    return {**res, "environments": _env_summary(resolved), "hardware_clearance": clearances or None}


def read_artifact_bytes(lab: PhysLab, run_id: str, path: str, *, max_bytes: int = 32 * 1024 * 1024) -> bytes:
    """Return full SHA-256 verified bytes of a sealed run artifact (for Studio media serving)."""
    listing = core_pipeline.artifact_read(lab.core, run_id)
    entry = next((f for f in (listing.get("files") or ()) if f.get("path") == path), None)
    if entry is None:
        raise PhysError("artifact_not_found", f"run {run_id} has no sealed artifact {path!r}")
    if int(entry.get("size") or 0) > max_bytes:
        raise PhysError("artifact_too_large", f"{path} exceeds {max_bytes} bytes")
    if not lab.core.store.verify(entry["sha256"], entry["size"]):
        raise PhysError("artifact_tampered", f"artifact {path!r} failed SHA-256 verification")
    return lab.core.store.path(entry["sha256"]).read_bytes()


def read_artifact_text(
    lab: PhysLab, run_id: str, path: str, *, max_total_bytes: int | None = 32 * 1024 * 1024,
) -> str | None:
    """Stream full UTF-8 sealed artifact via chunked offsets (never silently drops >256 KiB files)."""
    chunks, offset, total = [], 0, 0
    while True:
        art = core_pipeline.artifact_read(lab.core, run_id, path=path, max_bytes=262144, offset=offset)
        if art["is_binary"]:
            return None
        txt = art.get("text") or ""
        chunks.append(txt)
        nxt = int(art.get("next_offset", offset + len(txt.encode("utf-8"))))
        total += max(0, nxt - offset)
        if not art["truncated"]:
            return "".join(chunks)
        if max_total_bytes is not None and total >= max_total_bytes:
            raise PhysError("artifact_too_large", f"{path} exceeds {max_total_bytes} bytes", {"path": path})
        if nxt <= offset:
            break
        offset = nxt
    return "".join(chunks)


def iter_artifact_lines(lab: PhysLab, run_id: str, path: str) -> Iterator[str]:
    """Yield complete UTF-8 lines across arbitrarily large sealed JSONL artifacts with O(256 KiB) memory."""
    offset, carry = 0, ""
    while True:
        art = core_pipeline.artifact_read(lab.core, run_id, path=path, max_bytes=262144, offset=offset)
        if art["is_binary"]:
            return
        buf = carry + (art.get("text") or "")
        lines = buf.splitlines(keepends=True)
        carry = ""
        for idx, line in enumerate(lines):
            if idx == len(lines) - 1 and art["truncated"] and not line.endswith(("\n", "\r")):
                carry = line
                break
            stripped = line.strip()
            if stripped:
                yield stripped
        if not art["truncated"]:
            if carry.strip():
                yield carry.strip()
            return
        nxt = int(art.get("next_offset", offset + 262144))
        if nxt <= offset:
            return
        offset = nxt


def _inspect_one_run(lab: PhysLab, run: dict[str, Any]) -> dict[str, Any]:
    idx = core_pipeline.run_index(lab.core, run["run_id"])
    return {
        **{k: run.get(k) for k in ("run_id", "slot", "stage", "evaluator", "state", "intervention")},
        "artifacts": idx.get("artifacts") or [],
        "safety": idx.get("safety"),
        "episodes": idx.get("episodes"),
        "trajectory": idx.get("trajectory"),
        "room_messages": idx.get("room_messages"),
        "media": idx.get("media") or [],
        "total_evaluated": idx.get("total_evaluated", 0),
        "total_failures": idx.get("total_failures", 0),
        "incomplete_aggregation": bool(idx.get("incomplete_aggregation")),
        "incomplete_reasons": idx.get("incomplete_reasons") or [],
    }


def _prefer_eval_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    eval_slots = {
        r.get("slot") for r in runs
        if r.get("stage") == "eval" and any(r.get(k) is not None for k in ("safety", "episodes", "trajectory"))
    }
    if not eval_slots:
        return runs
    return [r for r in runs if r.get("stage") == "eval" or r.get("slot") not in eval_slots]


def inspect_physical(lab: PhysLab, target: str) -> dict[str, Any]:
    traced = core_pipeline.trace(lab.core, target)
    if "run" in traced:
        r = traced["run"]
        return {
            "target": target, "kind": "run", "exp_id": r.get("exp_id"),
            "intervention": r.get("intervention"), "runs": [_inspect_one_run(lab, r)],
        }
    runs = [_inspect_one_run(lab, r) for r in traced.get("runs") or []]
    agg = _prefer_eval_runs(runs)
    envs = {
        r["trajectory"]["env_pin"]: r["trajectory"].get("env_digest")
        for r in agg if (r.get("trajectory") or {}).get("env_pin")
    }
    return {
        "target": target, "kind": "experiment", "exp_id": traced.get("exp_id"),
        "verdict": (traced.get("conclusion") or {}).get("verdict"), "environments": envs,
        "interventions": sorted({r["intervention"] for r in agg if r.get("intervention")}),
        "total_episodes": sum((r["episodes"] or {}).get("count", 0) for r in agg),
        "total_violations": sum((r["safety"] or {}).get("violation_count", 0) for r in agg),
        "total_evaluated": sum(int(r.get("total_evaluated") or 0) for r in agg),
        "total_failures": sum(int(r.get("total_failures") or 0) for r in agg),
        "incomplete_aggregation": any(bool(r.get("incomplete_aggregation")) for r in agg),
        "incomplete_reasons": [x for r in agg for x in (r.get("incomplete_reasons") or ())],
        "runs": runs,
    }


def init_project(
    engine: str, out_dir: Path | str, *, name: str | None = None, scene: str | None = None,
    dof: int = 7, timestep_s: float | None = None, episodes: int = 20, runtime_pin: str | None = None,
) -> dict[str, Any]:
    return scaffold_module.scaffold_project(
        engine, out_dir, name=name, scene=scene, dof=dof,
        timestep_s=timestep_s, episodes=episodes, runtime_pin=runtime_pin,
    )


def list_templates(
    *, category: str | None = None, domain: str | None = None, installed_only: bool = False,
    source: Path | str | None = None, home: Path | str = DEFAULT_HOME,
) -> list[dict[str, Any]]:
    return templates_module.list_templates(
        category=category, domain=domain, installed_only=installed_only, source=source, home=home,
    )


def setup_problem(lab: PhysLab, **kw: Any) -> dict[str, Any]:
    return bootstrap_module.setup_problem(
        lab, plan_phys_fn=plan_physical, run_phys_fn=run_physical, inspect_fn=inspect_physical, **kw,
    )


def install_templates(
    targets: str | Iterable[str], *, source: Path | str | None = None, archive: Path | str | None = None,
    ref: str = "main", force: bool = False, home: Path | str = DEFAULT_HOME,
) -> dict[str, Any]:
    return templates_module.install_templates(
        targets, source=source, archive=archive, ref=ref, force=force, home=home,
    )


def copy_template(
    template_id: str, dest_dir: Path | str, *, name: str | None = None, force: bool = False,
    source: Path | str | None = None, home: Path | str = DEFAULT_HOME,
) -> dict[str, Any]:
    return templates_module.copy_template(template_id, dest_dir, name=name, force=force, source=source, home=home)


def probe_sim(
    *, engine: str = "auto", python_path: Path | str | None = None, image: str | None = None,
) -> dict[str, Any]:
    return adapters_module.probe_runtime_env(engine=engine, python_path=python_path, image=image)


onboard_sim = bootstrap_module.onboard_sim


def core_backup(lab: PhysLab, out: Path | str, with_artifacts: bool = True) -> dict[str, Any]:
    return core_pipeline.backup(lab.core, Path(out), with_artifacts=with_artifacts)


def backup(lab: PhysLab, out: Path | str, with_artifacts: bool = True) -> dict[str, Any]:
    out = Path(out)
    return {
        **core_pipeline.backup(lab.core, out, with_artifacts=with_artifacts),
        **bootstrap_module.backup_extras(lab.home, out),
    }


def verify(out: Path | str) -> dict[str, Any]:
    out = Path(out)
    return {**core_pipeline.backup_verify(out), **bootstrap_module.verify_extras(out)}


def pool_config(lab: PhysLab) -> dict[str, Any] | None: return lab.pool
def pool_status(lab: PhysLab) -> dict[str, Any]: return core_pipeline.pool_status(lab.core)
def pool_init(home: Path | str = DEFAULT_HOME, out: Path | str | None = None, **kw: Any) -> dict[str, Any]:
    return core_pipeline.pool_init(home, out, **kw)
def specs(lab: PhysLab, kind: str | None = None) -> list[dict[str, Any]]: return core_pipeline.specs(lab.core, kind)
def register(lab: PhysLab, paths: Path | str | Iterable[Path | str]) -> list[dict[str, Any]]:
    return core_pipeline.register(lab.core, paths)
def core_plan(lab: PhysLab, exp: Path | str | dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return core_pipeline.plan(lab.core, exp, **kw)


def core_run(
    lab: PhysLab, exp: Path | str | dict[str, Any] | None = None, plan_digest: str | None = None,
    granted_by: str | None = None, *, detach: bool = True, actor: str = "autolab-p",
    surface: str | None = None, extra_env: dict[str, str] | None = None, **kw: Any,
) -> dict[str, Any]:
    fn = core_pipeline.start_detached if detach else core_pipeline.run_experiment
    surf = surface or f"autolab-p {MODULE_VERSION}"
    return fn(
        lab.core, exp, plan_digest, granted_by, actor=actor, surface=surf,
        extra_env=_default_dev_env(extra_env), **kw,
    )


capture_runtime, capture_cache = core_pipeline.capture_runtime, core_pipeline.capture_cache


def provision_runtime(lab: PhysLab, pin: str, node_name: str, **kw: Any) -> dict[str, Any]:
    return core_pipeline.provision_runtime(lab.core, pin, node_name, **kw)


def provision_cache(
    lab: PhysLab, pin: str, cache_name: str, node_name: str, src_dir: Path | str, **kw: Any,
) -> dict[str, Any]:
    return core_pipeline.provision_cache(lab.core, pin, cache_name, node_name, src_dir, **kw)


def experiments(
    lab: PhysLab, state: str | None = None, verdict: str | None = None, limit: int | None = None,
) -> list[dict[str, Any]]:
    return core_pipeline.experiments(lab.core, state=state, verdict=verdict, limit=limit)


def status(lab: PhysLab, exp_id: str, wait_seconds: float = 0) -> dict[str, Any]:
    return core_pipeline.status(lab.core, exp_id, wait_seconds)


def cancel(lab: PhysLab, target: str) -> dict[str, Any]:
    return core_pipeline.cancel(lab.core, target)


def compare(lab: PhysLab, exp_id: str, record: bool = False) -> dict[str, Any]:
    return core_pipeline.compare(lab.core, exp_id, record=record)


compare_runs = core_pipeline.compare_runs


def rebuild_index(lab: PhysLab, exp_id: str | None = None, **kw: Any) -> dict[str, Any]:
    return core_pipeline.rebuild_index(lab.core, exp_id=exp_id, **kw)


def exp_failures(lab: PhysLab, exp_id: str, *, page: int = 1, page_size: int = 40, **kw: Any) -> dict[str, Any]:
    return core_pipeline.exp_failures(lab.core, exp_id, page=page, page_size=page_size, **kw)


def exp_case_outcomes(lab: PhysLab, exp_id: str, *, arm: str | None = None, **kw: Any) -> dict[str, Any]:
    return core_pipeline.exp_case_outcomes(lab.core, exp_id, arm=arm, **kw)


def review(
    lab: PhysLab, exp_id: str, *, problem_id: str | None = None,
    constraints: list[dict[str, Any]] | None = None, expected_samples: list[str] | None = None,
) -> dict[str, Any]:
    holds = prior_hold_decisions(lab, problem_id) if problem_id else []
    return core_pipeline.review(
        lab.core, exp_id, prior_holds=holds, constraints=constraints, expected_samples=expected_samples,
    )


def events_all(lab: PhysLab, **kw: Any) -> list[dict[str, Any]]: return core_pipeline.events_all(lab.core, **kw)
def find_request(lab: PhysLab, request_id: str) -> dict[str, Any] | None:
    return core_pipeline.find_request(lab.core, request_id)
def is_exp_active(lab: PhysLab, exp_id: str) -> bool: return core_pipeline.is_exp_active(lab.core, exp_id)
def eligible_resume_slots(lab: PhysLab, exp_id: str, *, retry_infra_errors: bool = True) -> int:
    return core_pipeline.eligible_resume_slots(lab.core, exp_id, retry_infra_errors=retry_infra_errors)
def exp_budget(lab: PhysLab, exp_id: str) -> dict[str, Any]: return core_pipeline.exp_budget(lab.core, exp_id)
def exp_document(lab: PhysLab, exp_id: str) -> dict[str, Any]: return core_pipeline.exp_document(lab.core, exp_id)
def trace(lab: PhysLab, target: str) -> dict[str, Any]: return core_pipeline.trace(lab.core, target)
def run_log(lab: PhysLab, run_id: str, tail_bytes: int = 16384) -> dict[str, Any]:
    return core_pipeline.run_log(lab.core, run_id, tail_bytes=tail_bytes)
def artifact_read(
    lab: PhysLab, run_id: str, path: str | None = None, max_bytes: int = 32768, offset: int = 0,
) -> dict[str, Any]:
    return core_pipeline.artifact_read(lab.core, run_id, path=path, max_bytes=max_bytes, offset=offset)
def record_call(lab: PhysLab, caller: str, tool: str, arguments: dict[str, Any], outcome: dict[str, Any]) -> None:
    return core_pipeline.record_call(lab.core, caller, tool, arguments, outcome)
