"""General project command adapter (autolab.project.v1) & CLI surface (A06, RV-01, P1/P3 compliant).

INPUT : project.yaml (check: 0-exec; run: locked pre_registered subprocess with killpg + retry + log streaming)
OUTPUT: autolab.project_check.v1 / autolab.project_run.v1 / autolab.imported_results.v1 with autolab.review.v1
GUARDS: Workdir flock, stale result deletion, killpg timeout, strict declared units, 64-char IDs, no bool budgets
MODULE_VERSION 1.1 (1.0: project_check/project_run; 1.1: workdir flock, stale cleanup, killpg, retries, strict units)
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import os
import re
import signal
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import yaml

from . import pipeline, project_import
from .project_import import (
    IMPORT_SCHEMA,
    ProjectError,
    assert_not_private_home_path,
    atomic_json,
    compute_regressions,
    ensure_problem,
    extract_doc_cases,
    finite_num,
    import_results,
    imports_dir,
    list_imports,
    list_records,
    load_json_file,
    lookup_dotted,
    parse_metric_flag,
    sha256_file,
    side_payload,
    valid_outcomes_or_none,
)

MODULE_VERSION = "1.1"
PROJECT_SCHEMA = "autolab.project.v1"
PROJECT_CHECK_SCHEMA = "autolab.project_check.v1"
PROJECT_RUN_SCHEMA = "autolab.project_run.v1"
_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_KEY_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_DEFAULT_WALL_SECONDS = 3600.0

__all__ = [
    "IMPORT_SCHEMA", "MODULE_VERSION", "PROJECT_CHECK_SCHEMA", "PROJECT_RUN_SCHEMA", "PROJECT_SCHEMA",
    "ProjectError", "assert_not_private_home_path", "import_results", "imports_dir", "list_imports",
    "list_project_runs", "parse_metric_flag", "project_check", "project_run", "project_runs_dir",
    "register_cli", "dispatch_cli",
]


def project_runs_dir(home: Path | str) -> Path:
    return Path(home) / "project_runs"


@contextmanager
def _workdir_lock(home: Path | str, workdir: Path):
    lock_dir = Path(home) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(workdir.resolve()).encode("utf-8")).hexdigest()[:16]
    lock_path = lock_dir / f"project-{digest}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _bad_spec(path: Path, msg: str, field: str | None = None) -> None:
    det = {"file": str(path), **({"field": field} if field else {})}
    raise ProjectError("invalid_project_spec", f"{path}: {msg}", det)


def _validate_project_doc(doc: Any, path: Path) -> dict[str, Any]:
    if not isinstance(doc, dict):
        _bad_spec(path, "must be a YAML/JSON object")
    if doc.get("schema") != PROJECT_SCHEMA:
        _bad_spec(path, f"schema must be {PROJECT_SCHEMA!r}", "schema")
    proj = doc.get("project")
    if not isinstance(proj, str) or not _NAME_RE.fullmatch(proj):
        _bad_spec(path, f"invalid project name {proj!r}", "project")
    runner = doc.get("runner")
    if not isinstance(runner, dict) or runner.get("type") != "command":
        _bad_spec(path, "runner.type must be 'command'", "runner")
    argv = runner.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x.strip() for x in argv):
        _bad_spec(path, "runner.argv must be a non-empty list of strings", "runner.argv")
    for req_k in ("workdir", "result"):
        v = runner.get(req_k)
        if not isinstance(v, str) or not v.strip():
            _bad_spec(path, f"runner.{req_k} must be a non-empty string", f"runner.{req_k}")
    rec_unit = runner.get("recovery_unit", "run")
    if rec_unit not in ("run", "episode"):
        _bad_spec(path, "runner.recovery_unit must be 'run' or 'episode'", "runner.recovery_unit")
    raw_metrics = doc.get("metrics")
    if not isinstance(raw_metrics, list) or not raw_metrics:
        _bad_spec(path, "metrics must be a non-empty list", "metrics")
    metrics: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_metrics):
        if not isinstance(item, dict):
            _bad_spec(path, f"metrics[{idx}] must be a mapping", f"metrics[{idx}]")
        key = item.get("key")
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key) or key in seen_keys:
            _bad_spec(path, f"invalid or duplicate metric key {key!r}", f"metrics[{idx}].key")
        seen_keys.add(key)
        direction = item.get("direction")
        if direction not in ("max", "min"):
            _bad_spec(path, f"metrics[{idx}].direction must be 'max' or 'min'", f"metrics[{idx}].direction")
        raw_u = item.get("unit")
        if raw_u is not None and (not isinstance(raw_u, str) or not raw_u.strip()):
            _bad_spec(path, f"metrics[{idx}].unit must be a non-empty string", f"metrics[{idx}].unit")
        norm: dict[str, Any] = {
            "key": key, "direction": direction,
            "unit": raw_u.strip() if isinstance(raw_u, str) else None,
            "primary": idx == 0,
        }
        for bound in ("minimum_delta", "maximum", "minimum"):
            if item.get(bound) is not None:
                if not finite_num(item[bound]):
                    _bad_spec(path, f"metrics[{idx}].{bound} must be a finite number", f"metrics[{idx}].{bound}")
                norm[bound] = float(item[bound])
        metrics.append(norm)
    budget_in = doc.get("budget") or {}
    if not isinstance(budget_in, dict):
        _bad_spec(path, "budget must be a mapping", "budget")
    raw_wall = budget_in.get("wall_seconds", _DEFAULT_WALL_SECONDS)
    if not finite_num(raw_wall) or float(raw_wall) <= 0:
        _bad_spec(path, "budget.wall_seconds must be a positive finite number", "budget.wall_seconds")
    wall_s = float(raw_wall)
    raw_gpus = budget_in.get("max_gpus", 0)
    if isinstance(raw_gpus, bool) or not isinstance(raw_gpus, int) or raw_gpus < 0:
        _bad_spec(path, "budget.max_gpus must be a non-negative integer", "budget.max_gpus")
    raw_att = budget_in.get("max_attempts_per_run", 1)
    if isinstance(raw_att, bool) or not isinstance(raw_att, int) or raw_att < 1 or raw_att > 10:
        _bad_spec(path, "budget.max_attempts_per_run must be an integer in 1..10", "budget.max_attempts_per_run")
    storage_in = doc.get("storage") or {}
    if not isinstance(storage_in, dict):
        _bad_spec(path, "storage must be a mapping", "storage")
    backend, media_pol = storage_in.get("backend", "local"), storage_in.get("media", "failures_only")
    if backend != "local":
        _bad_spec(path, "storage.backend must be 'local' (external trackers excluded)", "storage.backend")
    if media_pol not in ("off", "failures_only", "all"):
        _bad_spec(path, "storage.media must be off|failures_only|all", "storage.media")
    fixed = [str(x).strip() for x in (doc.get("fixed") or []) if str(x).strip()]
    return {
        "schema": PROJECT_SCHEMA,
        "project": proj,
        "description": str(doc.get("description") or "").strip(),
        "baseline_result": str(doc["baseline_result"]).strip() if doc.get("baseline_result") else None,
        "runner": {
            "type": "command", "argv": list(argv),
            "workdir": runner["workdir"].strip(), "result": runner["result"].strip(), "recovery_unit": rec_unit,
        },
        "metrics": metrics,
        "fixed": fixed,
        "budget": {"wall_seconds": wall_s, "max_gpus": raw_gpus, "max_attempts_per_run": raw_att},
        "storage": {"backend": backend, "media": media_pol},
    }


def _load_project_spec(project_yaml: Path | str) -> tuple[Path, dict[str, Any], Path, Path]:
    cfg_path = Path(project_yaml).expanduser().resolve()
    if not cfg_path.is_file():
        raise ProjectError("missing_project_spec", f"Project spec file not found: {cfg_path}", {"file": str(cfg_path)})
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise ProjectError(
            "invalid_project_spec", f"{cfg_path}: unreadable YAML: {err}", {"file": str(cfg_path)},
        ) from err
    spec = _validate_project_doc(raw, cfg_path)
    workdir = (cfg_path.parent / spec["runner"]["workdir"]).resolve()
    result_path = (workdir / spec["runner"]["result"]).resolve()
    return cfg_path, spec, workdir, result_path


def project_check(project_yaml: Path | str) -> dict[str, Any]:
    """Read-only inspection of autolab.project.v1 (NEVER executes runner.argv!)."""
    cfg_path, spec, workdir, result_path = _load_project_spec(project_yaml)
    warnings: list[str] = []
    if not workdir.is_dir():
        warnings.append(f"workdir does not exist yet: {workdir}")
    if spec["baseline_result"]:
        bp = (workdir / spec["baseline_result"]).resolve()
        if not bp.is_file():
            warnings.append(f"baseline_result file not found: {bp}")
    return {
        "schema": PROJECT_CHECK_SCHEMA,
        "executed": False,
        "ready": workdir.is_dir(),
        "project": spec["project"],
        "description": spec["description"],
        "config_path": str(cfg_path),
        "argv": spec["runner"]["argv"],
        "workdir": str(workdir),
        "result_path": str(result_path),
        "recovery_unit": spec["runner"]["recovery_unit"],
        "metrics": spec["metrics"],
        "fixed": spec["fixed"],
        "budget": spec["budget"],
        "storage": spec["storage"],
        "access_scope": {
            "reads": [str(cfg_path), str(workdir)],
            "writes": [str(result_path)],
            "spawns_subprocess": True,
            "network_isolation": "unverified_host (host subprocess network is not automatically blocked)",
        },
        "isolation": "unverified_host",
        "isolation_unverified": True,
        "warnings": warnings,
    }


def _extract_strict_metrics(
    doc: dict[str, Any], metric_specs: list[dict[str, Any]], result_path: Path,
) -> dict[str, float]:
    """Fail-Loud extraction of declared metrics (NEVER zero-fills; requires declared units to match)."""
    units_map = doc.get("units") if isinstance(doc.get("units"), dict) else {}
    metrics_sub = doc.get("metrics") if isinstance(doc.get("metrics"), dict) else None
    out: dict[str, float] = {}
    for sp in metric_specs:
        key = sp["key"]
        found, raw = lookup_dotted(doc, key)
        if not found and metrics_sub is not None:
            found, raw = lookup_dotted(metrics_sub, key)
        if not found or raw is None:
            raise ProjectError(
                "metric_missing",
                f"{result_path}: missing required metric field {key!r} (never zero-filled)",
                {"file": str(result_path), "field": key},
            )
        obs_unit: str | None = None
        if isinstance(raw, dict) and "value" in raw:
            obs_unit = str(raw["unit"]).strip() if raw.get("unit") is not None else None
            val = raw["value"]
        else:
            val = raw
            u_found, u_raw = lookup_dotted(units_map, key)
            if u_found and u_raw is not None:
                obs_unit = str(u_raw).strip()
        if not finite_num(val):
            raise ProjectError(
                "metric_invalid",
                f"{result_path}: field {key!r} must be a finite number, got {val!r}",
                {"file": str(result_path), "field": key},
            )
        want_unit = sp.get("unit")
        if want_unit and obs_unit != want_unit:
            raise ProjectError(
                "metric_unit_mismatch",
                f"{result_path}: field {key!r} unit {obs_unit!r} does not match declared unit {want_unit!r}",
                {"file": str(result_path), "field": key, "expected_unit": want_unit, "actual_unit": obs_unit},
            )
        out[key] = float(val)
    return out


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if proc.poll() is None:
        proc.wait()


def _run_command_with_retries(
    argv: list[str], workdir: Path, result_path: Path, log_path: Path, *, wall_s: float, max_att: int, run_id: str,
) -> tuple[int, int, float]:
    t0 = time.monotonic()
    last_code = -1
    last_err: str | None = None
    attempts_done = 0
    for att in range(1, max_att + 1):
        attempts_done = att
        rem = wall_s - (time.monotonic() - t0)
        if rem <= 0:
            raise ProjectError(
                "budget_exceeded",
                f"project command exceeded budget.wall_seconds={wall_s}s (log: {log_path})",
                {"run_id": run_id, "wall_seconds": wall_s, "log": str(log_path), "attempts": attempts_done},
            )
        result_path.unlink(missing_ok=True)
        with log_path.open("ab") as log_fh:
            if att > 1:
                log_fh.write(f"\n--- retry attempt {att}/{max_att} ---\n".encode("utf-8"))
                log_fh.flush()
            try:
                proc_env = {**os.environ, "AUTOLAB_EVAL_SCOPE": "dev"}
                with subprocess.Popen(
                    argv, cwd=str(workdir), env=proc_env,
                    stdout=log_fh, stderr=subprocess.STDOUT, start_new_session=True,
                ) as proc:
                    try:
                        last_code = proc.wait(timeout=rem)
                    except subprocess.TimeoutExpired:
                        _kill_process_group(proc)
                        log_fh.write(f"\n[budget_exceeded: {wall_s}s]\n".encode("utf-8"))
                        log_fh.flush()
                        raise ProjectError(
                            "budget_exceeded",
                            f"project command exceeded budget.wall_seconds={wall_s}s (log: {log_path})",
                            {"run_id": run_id, "wall_seconds": wall_s, "log": str(log_path), "attempts": attempts_done},
                        ) from None
            except OSError as err:
                last_code, last_err = -1, str(err)
                log_fh.write(f"[spawn_error: {err}]\n".encode("utf-8"))
                log_fh.flush()
                continue
        if last_code == 0 and result_path.is_file():
            return last_code, attempts_done, round(time.monotonic() - t0, 4)
        last_err = f"exit {last_code}" if last_code != 0 else f"missing result file {result_path}"
    if last_code == 0 and not result_path.is_file():
        raise ProjectError(
            "result_missing", f"project output result file not found: {result_path}",
            {"run_id": run_id, "file": str(result_path), "log": str(log_path), "attempts": attempts_done},
        )
    raise ProjectError(
        "project_command_failed",
        f"project command failed after {attempts_done} attempt(s): {last_err} (log: {log_path})",
        {"run_id": run_id, "exit_code": last_code, "log": str(log_path), "attempts": attempts_done},
    )


def _derive_project_outcomes(doc: dict[str, Any], cases: dict[str, dict[str, Any]]) -> dict[str, int]:
    explicit = valid_outcomes_or_none(doc)
    if explicit is not None:
        return explicit
    if cases:
        ok_n = sum(1 for c in cases.values() if c.get("passed") is True)
        fail_n = len(cases) - ok_n
        return {"success": ok_n, "task_failure": fail_n, "infra_error": 0, "pending": 0}
    return {"success": 1, "task_failure": 0, "infra_error": 0, "pending": 0}


def project_run(
    lab: pipeline.PhysLab,
    project_yaml: Path | str,
    *,
    granted_by: str,
    problem_id: str | None = None,
    baseline_result: Path | str | None = None,
    actor: str = "cli:autolab-p",
) -> dict[str, Any]:
    """Run an autolab.project.v1 command under workdir lock with killpg timeout, retries & strict metrics."""
    default_approver = ((lab.pool or {}).get("approval") or {}).get("default")
    if not granted_by or (default_approver and granted_by != default_approver):
        raise ProjectError("not_approved", f"project run requires approval by {default_approver or 'owner'!r}")
    cfg_path, spec, workdir, result_path = _load_project_spec(project_yaml)
    pid = problem_id if problem_id is not None else spec["project"]
    if not isinstance(pid, str) or not _NAME_RE.fullmatch(pid):
        raise ProjectError("invalid_problem_id", f"invalid problem_id: {pid!r}")
    if not workdir.is_dir():
        raise ProjectError("missing_workdir", f"project workdir not found: {workdir}", {"workdir": str(workdir)})

    run_id = f"proj-{spec['project'][:24]}-{uuid.uuid4().hex[:10]}"
    wall_s = float(spec["budget"]["wall_seconds"])
    max_att = int(spec["budget"]["max_attempts_per_run"])
    logs_root = project_runs_dir(lab.home)
    logs_root.mkdir(parents=True, exist_ok=True)
    log_path = logs_root / f"{run_id}.log"

    with _workdir_lock(lab.home, workdir):
        exit_code, attempts_done, duration_s = _run_command_with_retries(
            spec["runner"]["argv"], workdir, result_path, log_path,
            wall_s=wall_s, max_att=max_att, run_id=run_id,
        )
        res_p, cand_doc = load_json_file(result_path, "project output")
        cand_metrics = _extract_strict_metrics(cand_doc, spec["metrics"], res_p)
        cand_sha = sha256_file(res_p)

    cand_cases = extract_doc_cases(cand_doc)
    cand_outcomes = _derive_project_outcomes(cand_doc, cand_cases)
    ensure_problem(lab, pid, spec["project"], spec["description"] or f"Project {spec['project']}", workdir)

    review_doc = None
    regressions: list[dict[str, Any]] = []
    eff_base_path = baseline_result or (
        (workdir / spec["baseline_result"]).resolve() if spec.get("baseline_result") else None
    )
    prior_runs = list_project_runs(lab.home, pid)
    cand_side = side_payload(cand_doc, cand_metrics, f"{spec['project']}@{run_id}", default_outcomes=cand_outcomes)
    if eff_base_path:
        bp, base_doc = load_json_file(eff_base_path, "baseline")
        base_metrics = _extract_strict_metrics(base_doc, spec["metrics"], bp)
        base_cases = extract_doc_cases(base_doc)
        base_out = _derive_project_outcomes(base_doc, base_cases)
        review_doc = pipeline.compare_runs(
            side_payload(base_doc, base_metrics, f"{spec['project']}@baseline", default_outcomes=base_out),
            cand_side,
            metric_specs=spec["metrics"],
            prior_holds=pipeline.prior_hold_decisions(lab, pid),
            evaluation_mode="pre_registered",
            isolation="unverified_host",
        )
        regressions = compute_regressions(base_cases, cand_cases)
    elif prior_runs:
        prev = prior_runs[-1]
        prev_side = {
            "pin": f"{spec['project']}@{prev['run_id']}",
            "metrics": prev["metrics"],
            "evaluator": prev.get("evaluator"),
            "dataset": prev.get("dataset"),
            "aggregation": prev.get("aggregation"),
            "sample_ids": prev.get("sample_ids"),
            "sample_scores": prev.get("sample_scores"),
            "outcomes": prev.get("outcomes") or {"success": 1},
            "isolation": "unverified_host",
        }
        review_doc = pipeline.compare_runs(
            prev_side,
            cand_side,
            metric_specs=spec["metrics"],
            prior_holds=pipeline.prior_hold_decisions(lab, pid),
            evaluation_mode="pre_registered",
            isolation="unverified_host",
        )
        prev_cases = prev.get("cases") if isinstance(prev.get("cases"), dict) else {}
        regressions = compute_regressions(prev_cases, cand_cases)

    rec: dict[str, Any] = {
        "schema": PROJECT_RUN_SCHEMA,
        "run_id": run_id,
        "problem_id": pid,
        "project": spec["project"],
        "evaluation_mode": "pre_registered",
        "evaluation_mode_label": {"en": "Pre-registered verification", "ko": "사전 검증"},
        "config_file": cfg_path.name,
        "argv": spec["runner"]["argv"],
        "recovery_unit": spec["runner"]["recovery_unit"],
        "fixed": spec["fixed"],
        "budget": spec["budget"],
        "storage": spec["storage"],
        "actor": actor,
        "granted_by": granted_by,
        "ts": time.time(),
        "duration_s": duration_s,
        "attempts": attempts_done,
        "exit_code": exit_code,
        "result_sha256": cand_sha,
        "evaluator": cand_doc.get("evaluator"),
        "dataset": cand_doc.get("dataset"),
        "aggregation": cand_doc.get("aggregation"),
        "sample_ids": cand_doc.get("sample_ids"),
        "sample_scores": cand_doc.get("sample_scores"),
        "cases": cand_cases,
        "metrics": cand_metrics,
        "outcomes": cand_outcomes,
        "review": review_doc,
        "regressions": regressions,
        "isolation": "unverified_host",
        "isolation_unverified": True,
        "reproducible": True,
        "log_name": log_path.name,
    }
    atomic_json(logs_root / f"{run_id}.json", rec)
    return rec


def list_project_runs(
    home: Path | str, problem_id: str | None = None, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return list_records(project_runs_dir(home), PROJECT_RUN_SCHEMA, problem_id, errors=errors)


def register_cli(subparsers: Any) -> None:
    pi = subparsers.add_parser(
        "import-results", help="import existing baseline/candidate results without re-running (post_hoc)",
    )
    pi.add_argument("--problem", dest="problem_id", required=True)
    pi.add_argument("--baseline", dest="baseline_path", required=True)
    pi.add_argument("--candidate", dest="candidate_path", required=True)
    pi.add_argument("--title")
    pi.add_argument("--goal", default="")
    pi.add_argument("--baseline-label", dest="baseline_label")
    pi.add_argument("--candidate-label", dest="candidate_label")
    pi.add_argument("--csv-baseline", dest="csv_baseline")
    pi.add_argument("--csv-candidate", dest="csv_candidate")
    pi.add_argument("--media-baseline", action="append", default=[], dest="media_baseline")
    pi.add_argument("--media-candidate", action="append", default=[], dest="media_candidate")
    pi.add_argument("--metric", action="append", default=[], dest="metrics", help="key:direction[:unit]")

    proj_sub = subparsers.add_parser("project", help="check or run autolab.project.v1 command specs").add_subparsers(
        dest="proj_cmd", required=True,
    )
    p_chk = proj_sub.add_parser("check", help="inspect project.yaml without executing any command")
    p_chk.add_argument("config")
    p_run = proj_sub.add_parser("run", help="execute project.yaml command in separate process (pre_registered)")
    p_run.add_argument("config")
    p_run.add_argument("--granted-by", required=True, dest="granted_by")
    p_run.add_argument("--problem", dest="problem_id")
    p_run.add_argument("--baseline-result", dest="baseline_result")


def dispatch_cli(lab: pipeline.PhysLab | None, args: Any) -> dict[str, Any]:
    if args.command == "import-results":
        assert lab is not None
        return project_import.import_results(
            lab, problem_id=args.problem_id, baseline_path=args.baseline_path, candidate_path=args.candidate_path,
            title=args.title, goal=args.goal, baseline_label=args.baseline_label, candidate_label=args.candidate_label,
            csv_baseline=args.csv_baseline, csv_candidate=args.csv_candidate,
            media_baseline=args.media_baseline, media_candidate=args.media_candidate,
            metrics=args.metrics,
        )
    if args.proj_cmd == "check":
        return project_check(args.config)
    assert lab is not None
    return project_run(
        lab, args.config, granted_by=args.granted_by, problem_id=args.problem_id,
        baseline_result=args.baseline_result, actor="cli:autolab-p",
    )
