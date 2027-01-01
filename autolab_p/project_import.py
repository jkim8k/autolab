"""Post-hoc existing results importer & shared JSON/CSV/media/metric helpers (RV-01, P1/P3 compliant).

INPUT : baseline/candidate JSON files, optional --metric key:direction[:unit], CSV cases, media
OUTPUT: autolab.imported_results.v1 with honest autolab.review.v1 (NO forged outcomes, NO assumed max direction)
MODULE_VERSION 1.0 (1.0: RV-01 strict metric/unit/outcomes import, safe bool/media dedup, fsync atomic JSON)
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import pipeline, problems

MODULE_VERSION = "1.0"
IMPORT_SCHEMA = "autolab.imported_results.v1"
_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_KEY_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_META_SKIP_KEYS = frozenset({
    "schema", "evaluator", "dataset", "aggregation", "units", "outcomes", "cases",
    "sample_ids", "sample_scores", "media", "reused_from", "seed_count", "independent_seeds", "direction",
})


class ProjectError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def imports_dir(home: Path | str) -> Path:
    return Path(home) / "imports"


def atomic_json(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".proj-", dir=str(target.parent))
    try:
        raw = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_not_private_home_path(lab_or_home: Any, path: Path | str) -> Path:
    """Fail-closed guard blocking private ledger/store/cert/message/sqlite paths (incl. symlinks & external store)."""
    if not isinstance(path, (str, Path)) or "\x00" in str(path):
        raise ProjectError("private_split_forbidden", "Invalid path containing NUL byte")
    home_raw = getattr(lab_or_home, "home", lab_or_home)
    base = Path(home_raw).expanduser().resolve()
    raw = Path(path).expanduser()
    resolved = raw.resolve()
    candidates = [resolved]
    if raw.is_absolute():
        candidates.append(raw)
    priv_dirs: list[tuple[str, Path]] = [
        ("certifications", (base / "certifications").resolve()),
        ("artifacts", (base / "artifacts").resolve()),
        ("messages", (base / "messages").resolve()),
    ]
    core = getattr(lab_or_home, "core", lab_or_home)
    store_obj = getattr(core, "store", None)
    store_root = getattr(store_obj, "root", None)
    if store_root is not None:
        priv_dirs.append(("artifacts", Path(store_root).expanduser().resolve()))
    for cand in candidates:
        for label, priv in priv_dirs:
            if cand == priv or priv in cand.parents:
                raise ProjectError(
                    "private_split_forbidden",
                    f"Accessing private ledger subtree {label!r} is forbidden",
                    {"subtree": label},
                )
        if cand.parent == base and (cand.name == "autolab.sqlite" or cand.name.startswith("autolab.sqlite-")):
            raise ProjectError(
                "private_split_forbidden",
                "Accessing private ledger database file is forbidden",
                {"subtree": "autolab.sqlite"},
            )
    return resolved


_assert_not_private_home_path = assert_not_private_home_path


def load_json_file(path: Path | str, label: str) -> tuple[Path, dict[str, Any]]:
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


def parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val != 0
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "pass", "passed", "ok"):
            return True
        if low in ("0", "false", "no", "fail", "failed", ""):
            return False
    return False


def parse_metric_flag(raw: str) -> dict[str, Any]:
    """Parse --metric key:direction[:unit] into a validated metric spec dict."""
    if not isinstance(raw, str) or not raw.strip():
        raise ProjectError("invalid_metric_spec", f"empty --metric specification: {raw!r}")
    parts = [p.strip() for p in raw.strip().split(":")]
    if len(parts) not in (2, 3):
        raise ProjectError(
            "invalid_metric_spec", f"--metric must be key:direction[:unit], got {raw!r}", {"raw": raw},
        )
    key, direction = parts[0], parts[1].lower()
    unit = parts[2] if len(parts) == 3 and parts[2] else None
    if len(parts) == 3 and not parts[2]:
        raise ProjectError("invalid_metric_spec", f"--metric has empty unit in {raw!r}", {"raw": raw})
    if not _KEY_RE.fullmatch(key):
        raise ProjectError("invalid_metric_spec", f"invalid metric key {key!r}", {"key": key})
    if direction not in ("max", "min"):
        raise ProjectError(
            "invalid_metric_spec", f"metric direction must be 'max' or 'min', got {direction!r}", {"key": key},
        )
    return {"key": key, "direction": direction, "unit": unit}


def lookup_dotted(obj: Any, dotted_key: str) -> tuple[bool, Any]:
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


def _flatten_metrics_and_units(doc: dict[str, Any]) -> tuple[dict[str, float], dict[str, str]]:
    src = doc.get("metrics") if isinstance(doc.get("metrics"), dict) else doc
    top_units = doc.get("units") if isinstance(doc.get("units"), dict) else {}
    metrics_out: dict[str, float] = {}
    units_out: dict[str, str] = {}

    def _walk(node: Any, prefix: str) -> None:
        if not isinstance(node, dict):
            return
        for k, v in sorted(node.items()):
            if k in _META_SKIP_KEYS:
                continue
            full = f"{prefix}.{k}" if prefix else str(k)
            if finite_num(v):
                metrics_out[full] = float(v)
                u_ok, u_val = lookup_dotted(top_units, full)
                if u_ok and isinstance(u_val, str) and u_val.strip():
                    units_out[full] = u_val.strip()
            elif isinstance(v, dict) and "value" in v and finite_num(v["value"]):
                metrics_out[full] = float(v["value"])
                if isinstance(v.get("unit"), str) and v["unit"].strip():
                    units_out[full] = v["unit"].strip()
                else:
                    u_ok, u_val = lookup_dotted(top_units, full)
                    if u_ok and isinstance(u_val, str) and u_val.strip():
                        units_out[full] = u_val.strip()
            elif isinstance(v, dict):
                _walk(v, full)

    _walk(src, "")
    return metrics_out, units_out


def parse_cases_csv(csv_path: Path | str | None) -> dict[str, dict[str, Any]]:
    if not csv_path:
        return {}
    p = Path(csv_path).expanduser().resolve()
    if not p.is_file():
        raise ProjectError("csv_missing", f"CSV file not found: {p}", {"file": str(p)})
    out: dict[str, dict[str, Any]] = {}
    with p.open("r", encoding="utf-8", newline="") as handle:
        for idx, row in enumerate(csv.DictReader(handle), 1):
            cid = str(row.get("case_id") or row.get("id") or row.get("episode_id") or f"row-{idx}").strip()
            raw_ok = row.get("passed") if row.get("passed") is not None else (
                row.get("ok") if row.get("ok") is not None else row.get("success")
            )
            out[cid] = {
                "case_id": cid,
                "passed": parse_bool_flag(raw_ok),
                "detail": str(row.get("detail") or row.get("error") or "").strip(),
            }
    return out


def extract_doc_cases(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = doc.get("cases")
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for cid, info in raw.items():
            if isinstance(info, dict):
                val = info.get("passed", info.get("ok", info.get("success", False)))
                out[str(cid)] = {
                    "case_id": str(cid), "passed": parse_bool_flag(val),
                    "detail": str(info.get("detail") or info.get("error") or ""),
                }
            else:
                out[str(cid)] = {"case_id": str(cid), "passed": parse_bool_flag(info), "detail": ""}
    elif isinstance(raw, list):
        for idx, info in enumerate(raw, 1):
            if isinstance(info, dict):
                cid = str(info.get("case_id") or info.get("id") or f"case-{idx}")
                val = info.get("passed", info.get("ok", info.get("success", False)))
                out[cid] = {
                    "case_id": cid, "passed": parse_bool_flag(val),
                    "detail": str(info.get("detail") or info.get("error") or ""),
                }
    return out


def compute_regressions(
    base_cases: dict[str, dict[str, Any]], cand_cases: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cid in sorted(set(base_cases) & set(cand_cases)):
        if base_cases[cid].get("passed") is True and cand_cases[cid].get("passed") is False:
            out.append({
                "case_id": cid, "baseline_passed": True, "candidate_passed": False,
                "candidate_detail": cand_cases[cid].get("detail") or "failed",
            })
    return out


def ensure_problem(
    lab: pipeline.PhysLab, problem_id: str, title: str, goal: str, workspace_dir: Path | None,
) -> None:
    if problems.load_problem_record(lab.home, problem_id) is None:
        problems.create_problem(
            lab.home, title, goal, problem_id=problem_id,
            domain="non_physical", workspace_dir=workspace_dir,
        )


def _copy_optional_media(
    home: Path, import_id: str, side: str, paths: list[str] | tuple[str, ...] | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for raw in paths or ():
        src = Path(raw).expanduser().resolve()
        if not src.is_file():
            raise ProjectError("media_missing", f"Media file not found: {src}", {"file": str(src)})
        dst_dir = imports_dir(home) / import_id / "media" / side
        dst_dir.mkdir(parents=True, exist_ok=True)
        fname = src.name
        if fname in used_names:
            idx = 2
            while f"{src.stem}-{idx}{src.suffix}" in used_names:
                idx += 1
            fname = f"{src.stem}-{idx}{src.suffix}"
        used_names.add(fname)
        dst = dst_dir / fname
        shutil.copyfile(src, dst)
        out.append({
            "name": fname, "sha256": sha256_file(dst),
            "size": dst.stat().st_size, "rel": f"{side}/{fname}",
        })
    return out


def valid_outcomes_or_none(doc: dict[str, Any]) -> dict[str, int] | None:
    raw = doc.get("outcomes")
    if not isinstance(raw, dict) or not raw:
        return None
    out: dict[str, int] = {}
    for k in ("success", "task_failure", "infra_error", "pending"):
        v = raw.get(k, 0)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ProjectError("invalid_outcomes", f"outcomes.{k} must be a non-negative integer, got {v!r}")
        out[k] = v
    return out


def side_payload(
    doc: dict[str, Any], metrics: dict[str, float], pin: str, *, default_outcomes: dict[str, int] | None,
) -> dict[str, Any]:
    outcomes = valid_outcomes_or_none(doc)
    if outcomes is None:
        outcomes = dict(default_outcomes) if default_outcomes is not None else {}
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


def _resolve_import_specs(
    base_metrics: dict[str, float],
    cand_metrics: dict[str, float],
    base_units: dict[str, str],
    cand_units: dict[str, str],
    declared_specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    all_keys = sorted(set(base_metrics) | set(cand_metrics))
    for k in all_keys:
        bu, cu = base_units.get(k), cand_units.get(k)
        if bu and cu and bu != cu:
            raise ProjectError(
                "metric_unit_mismatch",
                f"Metric {k!r} unit mismatch: baseline={bu!r} != candidate={cu!r}",
                {"field": k, "baseline_unit": bu, "candidate_unit": cu},
            )
    by_key: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for sp in declared_specs:
        k = str(sp["key"])
        if k in by_key:
            raise ProjectError("invalid_metric_spec", f"duplicate metric specification for {k!r}", {"key": k})
        want_u = sp.get("unit")
        for side_lbl, umap in (("baseline", base_units), ("candidate", cand_units)):
            obs_u = umap.get(k)
            if want_u and obs_u is not None and obs_u != want_u:
                raise ProjectError(
                    "metric_unit_mismatch",
                    f"Metric {k!r} {side_lbl} unit {obs_u!r} does not match declared unit {want_u!r}",
                    {"field": k, "expected_unit": want_u, "actual_unit": obs_u},
                )
        eff_u = want_u or base_units.get(k) or cand_units.get(k)
        by_key[k] = {**sp, "unit": eff_u}
        ordered_keys.append(k)
    for k in all_keys:
        if k not in by_key:
            by_key[k] = {"key": k, "direction": None, "unit": base_units.get(k) or cand_units.get(k)}
            ordered_keys.append(k)
    out = [by_key[k] for k in ordered_keys]
    if out and not any(s.get("primary") for s in out):
        out[0] = {**out[0], "primary": True}
    return out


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
    metrics: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Import existing baseline & candidate result files without re-running (post_hoc; NO forged outcomes/max)."""
    if not isinstance(problem_id, str) or not _NAME_RE.fullmatch(problem_id):
        raise ProjectError("invalid_problem_id", f"invalid problem_id: {problem_id!r}")
    check_paths = (
        baseline_path, candidate_path, csv_baseline, csv_candidate,
        *(media_baseline or ()), *(media_candidate or ()),
    )
    for raw_p in check_paths:
        if raw_p is not None and str(raw_p).strip():
            assert_not_private_home_path(lab, raw_p)
    bp, base_doc = load_json_file(baseline_path, "baseline")
    cp, cand_doc = load_json_file(candidate_path, "candidate")
    base_metrics, base_units = _flatten_metrics_and_units(base_doc)
    cand_metrics, cand_units = _flatten_metrics_and_units(cand_doc)
    if not base_metrics or not cand_metrics:
        raise ProjectError(
            "no_metrics",
            f"baseline ({bp}) and candidate ({cp}) must each contain at least one finite numeric metric",
        )

    parsed_flags = [parse_metric_flag(m) for m in (metrics or ())]
    combined_decl = [*(metric_specs or ()), *parsed_flags]
    eff_specs = _resolve_import_specs(base_metrics, cand_metrics, base_units, cand_units, combined_decl)

    b_out = valid_outcomes_or_none(base_doc)
    c_out = valid_outcomes_or_none(cand_doc)
    summary_only = (b_out is None) or (c_out is None)
    extra_issues = ["summary_only_exploratory"] if summary_only else []

    ensure_problem(
        lab, problem_id, (title or problem_id).strip(),
        goal or f"Imported comparison for {problem_id}", None,
    )
    import_id = f"imp-{uuid.uuid4().hex[:12]}"
    b_media = _copy_optional_media(lab.home, import_id, "baseline", media_baseline)
    c_media = _copy_optional_media(lab.home, import_id, "candidate", media_candidate)

    b_cases = {**extract_doc_cases(base_doc), **parse_cases_csv(csv_baseline)}
    c_cases = {**extract_doc_cases(cand_doc), **parse_cases_csv(csv_candidate)}
    regressions = compute_regressions(b_cases, c_cases)

    b_lbl = (baseline_label or bp.stem).strip()
    c_lbl = (candidate_label or cp.stem).strip()
    review_doc = pipeline.compare_runs(
        side_payload(base_doc, base_metrics, b_lbl, default_outcomes={}),
        side_payload(cand_doc, cand_metrics, c_lbl, default_outcomes={}),
        metric_specs=eff_specs,
        prior_holds=pipeline.prior_hold_decisions(lab, problem_id),
        evaluation_mode="post_hoc",
        isolation="unverified_host",
        extra_comparability_issues=extra_issues,
    )
    rec: dict[str, Any] = {
        "schema": IMPORT_SCHEMA,
        "import_id": import_id,
        "problem_id": problem_id,
        "evaluation_mode": "post_hoc",
        "evaluation_mode_label": {"en": "Post-hoc exploration", "ko": "사후 탐색"},
        "reproducible": False,
        "summary_only_exploratory": summary_only,
        "ts": time.time(),
        "baseline_label": b_lbl,
        "candidate_label": c_lbl,
        "baseline_sha256": sha256_file(bp),
        "candidate_sha256": sha256_file(cp),
        "media": {"baseline": b_media, "candidate": c_media},
        "regressions": regressions,
        "review": review_doc,
        "isolation": "unverified_host",
        "isolation_unverified": True,
    }
    atomic_json(imports_dir(lab.home) / f"{import_id}.json", rec)
    return rec


def list_records(
    root: Path, schema_id: str, problem_id: str | None, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            if errors is None:
                raise ProjectError("corrupt_record", f"Corrupt record {p}: {err}", {"file": str(p)}) from err
            errors.append({"path": str(p), "error": f"{type(err).__name__}: {err}"})
            continue
        if isinstance(doc, dict) and doc.get("schema") == schema_id:
            if problem_id is None or doc.get("problem_id") == problem_id:
                out.append(doc)
    out.sort(key=lambda d: (float(d.get("ts") or 0.0), str(d.get("run_id") or d.get("import_id") or "")))
    return out


def list_imports(
    home: Path | str, problem_id: str | None = None, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return list_records(imports_dir(home), IMPORT_SCHEMA, problem_id, errors=errors)
