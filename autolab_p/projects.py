"""General project command adapter (autolab.project.v1) & post-hoc existing results importer (A06, P1/P3 compliant).

INPUT : project.yaml (check: 0-exec; run: pre_registered subprocess) OR baseline/candidate result files (post_hoc)
OUTPUT: autolab.project_check.v1 / autolab.project_run.v1 / autolab.imported_results.v1 with autolab.review.v1
GUARDS: Never auto-executes on check/open; Fail-Loud on missing metric keys or unit mismatch (NEVER zero-fills!)
MODULE_VERSION 1.0 (1.0: project_check/project_run pre_registered adapter + import_results post_hoc explorer)
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import yaml

from . import pipeline, problems

MODULE_VERSION = "1.0"
PROJECT_SCHEMA = "autolab.project.v1"
PROJECT_CHECK_SCHEMA = "autolab.project_check.v1"
PROJECT_RUN_SCHEMA = "autolab.project_run.v1"
IMPORT_SCHEMA = "autolab.imported_results.v1"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DEFAULT_WALL_SECONDS = 3600.0


class ProjectError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def imports_dir(home: Path | str) -> Path:
    return Path(home) / "imports"


def project_runs_dir(home: Path | str) -> Path:
    return Path(home) / "project_runs"


def _atomic_json(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".proj-", dir=str(target.parent))
    try:
        raw = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw.encode("utf-8"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
        norm: dict[str, Any] = {
            "key": key, "direction": direction,
            "unit": str(item["unit"]).strip() if item.get("unit") is not None else None,
            "primary": idx == 0,
        }
        for bound in ("minimum_delta", "maximum", "minimum"):
            if item.get(bound) is not None:
                if not _finite_num(item[bound]):
                    _bad_spec(path, f"metrics[{idx}].{bound} must be a finite number", f"metrics[{idx}].{bound}")
                norm[bound] = float(item[bound])
        metrics.append(norm)
    budget_in = doc.get("budget") or {}
    if not isinstance(budget_in, dict):
        _bad_spec(path, "budget must be a mapping", "budget")
    wall_s = float(budget_in.get("wall_seconds", _DEFAULT_WALL_SECONDS))
    if not _finite_num(wall_s) or wall_s <= 0:
        _bad_spec(path, "budget.wall_seconds must be > 0", "budget.wall_seconds")
    max_gpus = int(budget_in.get("max_gpus", 0))
    if max_gpus < 0:
        _bad_spec(path, "budget.max_gpus must be >= 0", "budget.max_gpus")
    max_att = int(budget_in.get("max_attempts_per_run", 1))
    if max_att < 1 or max_att > 10:
        _bad_spec(path, "budget.max_attempts_per_run must be 1..10", "budget.max_attempts_per_run")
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
            "type": "command",
            "argv": list(argv),
            "workdir": runner["workdir"].strip(),
            "result": runner["result"].strip(),
            "recovery_unit": rec_unit,
        },
        "metrics": metrics,
        "fixed": fixed,
        "budget": {"wall_seconds": wall_s, "max_gpus": max_gpus, "max_attempts_per_run": max_att},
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


def _lookup_dotted(obj: Any, dotted_key: str) -> tuple[bool, Any]:
    if not isinstance(obj, dict):
        return False, None
    if dotted_key in obj:
        return True, obj[dotted_key]
    cur: Any = obj
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _extract_strict_metrics(
    doc: dict[str, Any], metric_specs: list[dict[str, Any]], result_path: Path,
) -> dict[str, float]:
    """Fail-Loud extraction of declared metrics (NEVER fills missing keys with 0; enforces declared units)."""
    units_map = doc.get("units") if isinstance(doc.get("units"), dict) else {}
    metrics_sub = doc.get("metrics") if isinstance(doc.get("metrics"), dict) else None
    out: dict[str, float] = {}
    for sp in metric_specs:
        key = sp["key"]
        found, raw = _lookup_dotted(doc, key)
        if not found and metrics_sub is not None:
            found, raw = _lookup_dotted(metrics_sub, key)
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
            u_found, u_raw = _lookup_dotted(units_map, key)
            if u_found and u_raw is not None:
                obs_unit = str(u_raw).strip()
        if not _finite_num(val):
            raise ProjectError(
                "metric_invalid",
                f"{result_path}: field {key!r} must be a finite number, got {val!r}",
                {"file": str(result_path), "field": key},
            )
        want_unit = sp.get("unit")
        if want_unit and obs_unit is not None and obs_unit != want_unit:
            raise ProjectError(
                "metric_unit_mismatch",
                f"{result_path}: field {key!r} unit {obs_unit!r} does not match declared unit {want_unit!r}",
                {"file": str(result_path), "field": key, "expected_unit": want_unit, "actual_unit": obs_unit},
            )
        out[key] = float(val)
    return out


def _flatten_numeric_metrics(doc: dict[str, Any]) -> dict[str, float]:
    src = doc.get("metrics") if isinstance(doc.get("metrics"), dict) else doc
    out: dict[str, float] = {}

    def _walk(node: Any, prefix: str) -> None:
        if not isinstance(node, dict):
            return
        for k, v in sorted(node.items()):
            if k in ("schema", "evaluator", "dataset", "aggregation", "units", "outcomes", "cases", "sample_ids",
                     "sample_scores", "media", "reused_from", "seed_count", "independent_seeds"):
                continue
            full = f"{prefix}.{k}" if prefix else str(k)
            if _finite_num(v):
                out[full] = float(v)
            elif isinstance(v, dict) and "value" in v and _finite_num(v["value"]):
                out[full] = float(v["value"])
            elif isinstance(v, dict):
                _walk(v, full)

    _walk(src, "")
    return out


def _load_json_file(path: Path | str, label: str) -> tuple[Path, dict[str, Any]]:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise ProjectError("result_missing", f"{label} result file not found: {p}", {"file": str(p)})
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ProjectError("result_invalid", f"{p}: unreadable JSON: {err}", {"file": str(p)}) from err
    if not isinstance(doc, dict):
        raise ProjectError("result_invalid", f"{p}: result JSON must be an object", {"file": str(p)})
    return p, doc


def _parse_cases_csv(csv_path: Path | str | None) -> dict[str, dict[str, Any]]:
    if not csv_path:
        return {}
    p = Path(csv_path).expanduser().resolve()
    if not p.is_file():
        raise ProjectError("csv_missing", f"CSV file not found: {p}", {"file": str(p)})
    out: dict[str, dict[str, Any]] = {}
    with p.open("r", encoding="utf-8", newline="") as handle:
        for idx, row in enumerate(csv.DictReader(handle), 1):
            cid = str(row.get("case_id") or row.get("id") or row.get("episode_id") or f"row-{idx}").strip()
            raw_ok = str(row.get("passed") or row.get("ok") or row.get("success") or "").strip().lower()
            passed = raw_ok in ("1", "true", "yes", "pass", "passed", "ok")
            out[cid] = {
                "case_id": cid,
                "passed": passed,
                "detail": str(row.get("detail") or row.get("error") or "").strip(),
            }
    return out


def _extract_doc_cases(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = doc.get("cases")
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for cid, info in raw.items():
            if isinstance(info, dict):
                out[str(cid)] = {
                    "case_id": str(cid),
                    "passed": bool(info.get("passed", info.get("ok", info.get("success", False)))),
                    "detail": str(info.get("detail") or info.get("error") or ""),
                }
            elif isinstance(info, bool):
                out[str(cid)] = {"case_id": str(cid), "passed": info, "detail": ""}
    elif isinstance(raw, list):
        for idx, info in enumerate(raw, 1):
            if isinstance(info, dict):
                cid = str(info.get("case_id") or info.get("id") or f"case-{idx}")
                out[cid] = {
                    "case_id": cid,
                    "passed": bool(info.get("passed", info.get("ok", info.get("success", False)))),
                    "detail": str(info.get("detail") or info.get("error") or ""),
                }
    return out


def _compute_regressions(
    base_cases: dict[str, dict[str, Any]], cand_cases: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cid in sorted(set(base_cases) & set(cand_cases)):
        if base_cases[cid].get("passed") is True and cand_cases[cid].get("passed") is False:
            out.append({
                "case_id": cid,
                "baseline_passed": True,
                "candidate_passed": False,
                "candidate_detail": cand_cases[cid].get("detail") or "failed",
            })
    return out


def _ensure_problem(lab: pipeline.PhysLab, problem_id: str, title: str, goal: str, workspace_dir: Path | None) -> None:
    if problems.load_problem_record(lab.home, problem_id) is None:
        problems.create_problem(
            lab.home, title, goal, problem_id=problem_id,
            domain="non_physical", workspace_dir=workspace_dir,
        )


def _copy_optional_media(
    home: Path, import_id: str, side: str, paths: list[str] | tuple[str, ...] | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in paths or ():
        src = Path(raw).expanduser().resolve()
        if not src.is_file():
            raise ProjectError("media_missing", f"Media file not found: {src}", {"file": str(src)})
        dst_dir = imports_dir(home) / import_id / "media" / side
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        shutil.copyfile(src, dst)
        out.append({
            "name": src.name, "sha256": _sha256_file(dst),
            "size": dst.stat().st_size, "rel": f"{side}/{src.name}",
        })
    return out


def _side_payload(doc: dict[str, Any], metrics: dict[str, float], pin: str) -> dict[str, Any]:
    outcomes = doc.get("outcomes") if isinstance(doc.get("outcomes"), dict) else {"success": 1}
    return {
        "pin": pin,
        "metrics": metrics,
        "evaluator": doc.get("evaluator"),
        "dataset": doc.get("dataset"),
        "aggregation": doc.get("aggregation"),
        "sample_ids": doc.get("sample_ids"),
        "sample_scores": doc.get("sample_scores"),
        "outcomes": outcomes,
        "reused_from": doc.get("reused_from"),
        "seed_count": int(doc.get("seed_count") or 1),
        "isolation": "unverified_host",
    }


def project_run(
    lab: pipeline.PhysLab,
    project_yaml: Path | str,
    *,
    granted_by: str,
    problem_id: str | None = None,
    baseline_result: Path | str | None = None,
    actor: str = "cli:autolab-p",
) -> dict[str, Any]:
    """Run an autolab.project.v1 command in a separate process with pre_registered verification & budget guard."""
    default_approver = ((lab.pool or {}).get("approval") or {}).get("default")
    if not granted_by or (default_approver and granted_by != default_approver):
        raise ProjectError("not_approved", f"project run requires approval by {default_approver or 'owner'!r}")
    cfg_path, spec, workdir, result_path = _load_project_spec(project_yaml)
    if not workdir.is_dir():
        raise ProjectError("missing_workdir", f"project workdir not found: {workdir}", {"workdir": str(workdir)})

    run_id = f"proj-{spec['project'][:24]}-{uuid.uuid4().hex[:10]}"
    pid = problem_id or spec["project"]
    wall_s = float(spec["budget"]["wall_seconds"])
    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            spec["runner"]["argv"],
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=wall_s,
        )
        exit_code = proc.returncode
        log_text = (proc.stdout or "") + ("\n--- stderr ---\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        out_s = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err_s = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        log_text = out_s + ("\n--- stderr ---\n" + err_s if err_s else "") + f"\n[budget_exceeded: {wall_s}s]\n"
    duration_s = round(time.monotonic() - t0, 4)

    logs_root = project_runs_dir(lab.home)
    logs_root.mkdir(parents=True, exist_ok=True)
    log_path = logs_root / f"{run_id}.log"
    log_path.write_text(log_text, encoding="utf-8")

    if timed_out:
        raise ProjectError(
            "budget_exceeded",
            f"project command exceeded budget.wall_seconds={wall_s}s (log: {log_path})",
            {"run_id": run_id, "wall_seconds": wall_s, "log": str(log_path)},
        )
    if exit_code != 0:
        raise ProjectError(
            "project_command_failed",
            f"project command exited {exit_code} (log: {log_path})",
            {"run_id": run_id, "exit_code": exit_code, "log": str(log_path)},
        )

    res_p, cand_doc = _load_json_file(result_path, "project output")
    cand_metrics = _extract_strict_metrics(cand_doc, spec["metrics"], res_p)
    cand_sha = _sha256_file(res_p)

    _ensure_problem(lab, pid, spec["project"], spec["description"] or f"Project {spec['project']}", workdir)
    review_doc = None
    regressions: list[dict[str, Any]] = []
    eff_base_path = baseline_result or (
        (workdir / spec["baseline_result"]).resolve() if spec.get("baseline_result") else None
    )
    prior_runs = list_project_runs(lab.home, pid)
    if eff_base_path:
        bp, base_doc = _load_json_file(eff_base_path, "baseline")
        base_metrics = _extract_strict_metrics(base_doc, spec["metrics"], bp)
        review_doc = pipeline.compare_runs(
            _side_payload(base_doc, base_metrics, f"{spec['project']}@baseline"),
            _side_payload(cand_doc, cand_metrics, f"{spec['project']}@{run_id}"),
            metric_specs=spec["metrics"],
            prior_holds=pipeline.prior_hold_decisions(lab, pid),
            evaluation_mode="pre_registered",
            isolation="unverified_host",
        )
        regressions = _compute_regressions(_extract_doc_cases(base_doc), _extract_doc_cases(cand_doc))
    elif prior_runs:
        prev = prior_runs[-1]
        review_doc = pipeline.compare_runs(
            {"pin": f"{spec['project']}@{prev['run_id']}", "metrics": prev["metrics"],
             "outcomes": prev.get("outcomes") or {"success": 1}, "isolation": "unverified_host"},
            _side_payload(cand_doc, cand_metrics, f"{spec['project']}@{run_id}"),
            metric_specs=spec["metrics"],
            prior_holds=pipeline.prior_hold_decisions(lab, pid),
            evaluation_mode="pre_registered",
            isolation="unverified_host",
        )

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
        "exit_code": exit_code,
        "result_sha256": cand_sha,
        "metrics": cand_metrics,
        "outcomes": cand_doc.get("outcomes") if isinstance(cand_doc.get("outcomes"), dict) else {"success": 1},
        "review": review_doc,
        "regressions": regressions,
        "isolation": "unverified_host",
        "isolation_unverified": True,
        "reproducible": True,
        "log_name": log_path.name,
    }
    _atomic_json(logs_root / f"{run_id}.json", rec)
    return rec


def import_results(
    lab: pipeline.PhysLab,
    *,
    problem_id: str,
    baseline_path: Path | str,
    candidate_path: Path | str,
    title: str | None = None,
    goal: str = "",
    baseline_label: str | None = None,
    candidate_label: str | None = None,
    csv_baseline: Path | str | None = None,
    csv_candidate: Path | str | None = None,
    media_baseline: list[str] | tuple[str, ...] | None = None,
    media_candidate: list[str] | tuple[str, ...] | None = None,
    metric_specs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Import existing baseline & candidate result files without re-running (post_hoc exploration)."""
    if not isinstance(problem_id, str) or not _NAME_RE.fullmatch(problem_id):
        raise ProjectError("invalid_problem_id", f"invalid problem_id: {problem_id!r}")
    bp, base_doc = _load_json_file(baseline_path, "baseline")
    cp, cand_doc = _load_json_file(candidate_path, "candidate")
    base_metrics = _flatten_numeric_metrics(base_doc)
    cand_metrics = _flatten_numeric_metrics(cand_doc)
    if not base_metrics or not cand_metrics:
        raise ProjectError(
            "no_metrics",
            f"baseline ({bp}) and candidate ({cp}) must each contain at least one finite numeric metric",
        )

    _ensure_problem(
        lab, problem_id, (title or problem_id).strip(),
        goal or f"Imported comparison for {problem_id}", None,
    )
    import_id = f"imp-{uuid.uuid4().hex[:12]}"
    b_media = _copy_optional_media(lab.home, import_id, "baseline", media_baseline)
    c_media = _copy_optional_media(lab.home, import_id, "candidate", media_candidate)

    b_cases = {**_extract_doc_cases(base_doc), **_parse_cases_csv(csv_baseline)}
    c_cases = {**_extract_doc_cases(cand_doc), **_parse_cases_csv(csv_candidate)}
    regressions = _compute_regressions(b_cases, c_cases)

    b_lbl = (baseline_label or bp.stem).strip()
    c_lbl = (candidate_label or cp.stem).strip()
    review_doc = pipeline.compare_runs(
        _side_payload(base_doc, base_metrics, b_lbl),
        _side_payload(cand_doc, cand_metrics, c_lbl),
        metric_specs=metric_specs,
        prior_holds=pipeline.prior_hold_decisions(lab, problem_id),
        evaluation_mode="post_hoc",
        isolation="unverified_host",
    )
    rec: dict[str, Any] = {
        "schema": IMPORT_SCHEMA,
        "import_id": import_id,
        "problem_id": problem_id,
        "evaluation_mode": "post_hoc",
        "evaluation_mode_label": {"en": "Post-hoc exploration", "ko": "사후 탐색"},
        "reproducible": False,
        "ts": time.time(),
        "baseline_label": b_lbl,
        "candidate_label": c_lbl,
        "baseline_sha256": _sha256_file(bp),
        "candidate_sha256": _sha256_file(cp),
        "media": {"baseline": b_media, "candidate": c_media},
        "regressions": regressions,
        "review": review_doc,
        "isolation": "unverified_host",
        "isolation_unverified": True,
    }
    _atomic_json(imports_dir(lab.home) / f"{import_id}.json", rec)
    return rec


def _list_records(root: Path, schema_id: str, problem_id: str | None) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise ProjectError("corrupt_record", f"Corrupt record {p}: {err}", {"file": str(p)}) from err
        if isinstance(doc, dict) and doc.get("schema") == schema_id:
            if problem_id is None or doc.get("problem_id") == problem_id:
                out.append(doc)
    out.sort(key=lambda d: (float(d.get("ts") or 0.0), str(d.get("run_id") or d.get("import_id") or "")))
    return out


def list_imports(home: Path | str, problem_id: str | None = None) -> list[dict[str, Any]]:
    return _list_records(imports_dir(home), IMPORT_SCHEMA, problem_id)


def list_project_runs(home: Path | str, problem_id: str | None = None) -> list[dict[str, Any]]:
    return _list_records(project_runs_dir(home), PROJECT_RUN_SCHEMA, problem_id)
