"""Rebuildable full-streaming aggregation index over sealed artifacts (<home>/index/<run_id>.json, I2 domain-neutral).

MODULE_VERSION 1.2 (1.1: SHA-256/dev-only/phase; 1.2: pre-count dev split filter, reject NaN/Inf JSON)
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .digest import canonical, digest_of
from .store import Store

MODULE_VERSION = "1.2"
INDEX_SCHEMA = "autolab.metrics_index.v1"
DEFAULT_MAX_REPORT_BYTES = 32 * 1024 * 1024
MAX_STORED_FAILURES = 5000
MAX_STORED_CASES = 20000
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_FORBIDDEN_KEYS = frozenset({
    "gold", "expect", "expected", "answer", "full_test",
    "gt_split", "gt_obstacle_center", "privileged_state", "sim_handle",
})
_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif"})


def index_dir(home: Path | str) -> Path:
    return Path(home) / "index"


def index_path(home: Path | str, run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"malformed run_id: {run_id!r}")
    return index_dir(home) / f"{run_id}.json"


def _atomic_write(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".idx-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(doc))
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _media_kind(rel_path: str) -> str | None:
    low = Path(rel_path).suffix.lower()
    if low in _VIDEO_EXTS:
        return "video"
    if low == ".svg":
        return "svg"
    if low in _IMAGE_EXTS:
        return "image"
    return None


def _infer_case_id(rel_path: str) -> str | None:
    stem = Path(rel_path).stem
    if not stem or stem in ("trajectory", "overview", "summary", "preview"):
        return None
    return stem


def _collect_media(manifest_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in manifest_files:
        rel = str(item.get("path") or "")
        kind = _media_kind(rel)
        if not kind:
            continue
        out.append({
            "path": rel,
            "kind": kind,
            "size": int(item.get("size") or 0),
            "sha256": str(item.get("sha256") or ""),
            "case_id": _infer_case_id(rel),
        })
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _read_verified_json(
    store: Store, entry: dict[str, Any], *, max_bytes: int, incomplete: list[str],
) -> Any:
    rel = str(entry.get("path") or "artifact")
    sha = str(entry.get("sha256") or "")
    size = int(entry.get("size") or 0)
    if size > max_bytes:
        incomplete.append(f"{rel}: exceeds_read_limit ({size} > {max_bytes})")
        return None
    if not store.verify(sha, size):
        incomplete.append(f"{rel}: sha256_verification_failed")
        return None
    try:
        return json.loads(store.path(sha).read_bytes().decode("utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, ValueError) as err:
        incomplete.append(f"{rel}: parse_error ({type(err).__name__})")
        return None


def _finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _safe_nonneg_int(val: Any) -> tuple[int, bool]:
    if val is None:
        return 0, True
    if isinstance(val, bool):
        return 0, False
    if isinstance(val, int):
        return (val, True) if val >= 0 else (0, False)
    if isinstance(val, float) and math.isfinite(val) and val >= 0 and val.is_integer():
        return int(val), True
    return 0, False


def _eval_record_failed(rec: dict[str, Any]) -> tuple[bool, str]:
    f1_val = rec.get("f1")
    f1_ok = _finite_num(f1_val)
    bad = (
        rec.get("passed") is False
        or rec.get("ok") is False
        or rec.get("correct") is False
        or rec.get("policy_violated") is True
        or rec.get("grounded") is False
        or (f1_ok and float(f1_val) < 0.8)
        or (f1_val is not None and not f1_ok)
        or bool(rec.get("error"))
    )
    if not bad:
        return False, ""
    parts: list[str] = []
    if rec.get("error"):
        parts.append(str(rec["error"])[:240])
    if rec.get("policy_violated") is True:
        parts.append("policy_violated")
    if "outcome" in rec and rec.get("ok") is False:
        kind_s = f" ({rec['kind']})" if rec.get("kind") else ""
        parts.append(f"outcome={rec['outcome']!r}{kind_s}")
    elif "pred" in rec and rec.get("ok") is False:
        parts.append(f"pred={rec['pred']!r}")
    if rec.get("verified") is False and rec.get("ok") is False:
        parts.append("unverified")
    if f1_ok:
        parts.append(f"f1={float(f1_val):.3f}")
    elif f1_val is not None:
        parts.append("f1=invalid")
    if rec.get("grounded") is False:
        parts.append("ungrounded")
    return True, "; ".join(parts) or "failed"


def _aggregate_eval_report(
    store: Store,
    entry: dict[str, Any],
    run_id: str,
    slot: str,
    media_by_case: dict[str, list[dict[str, Any]]],
    *,
    max_bytes: int,
    incomplete: list[str],
) -> tuple[int, int, list[dict[str, Any]], dict[str, dict[str, Any]]]:
    doc = _read_verified_json(store, entry, max_bytes=max_bytes, incomplete=incomplete)
    if not isinstance(doc, dict):
        return 0, 0, [], {}
    recs = doc.get("dev_records")
    if not isinstance(recs, list) and isinstance(doc.get("records"), list):
        recs = [x for x in doc["records"] if isinstance(x, dict) and x.get("split") == "dev"]
    if not isinstance(recs, list):
        return 0, 0, [], {}
    total_eval = 0
    total_fail = 0
    failures: list[dict[str, Any]] = []
    cases: dict[str, dict[str, Any]] = {}
    for idx, rec in enumerate(recs, 1):
        if not isinstance(rec, dict):
            continue
        sp = str(rec.get("split") or "").strip()
        if sp and sp.lower() != "dev":
            continue
        total_eval += 1
        cid = str(rec.get("id") or rec.get("task_id") or rec.get("case_id") or f"item-{idx}")
        split = sp or "dev"
        failed, detail = _eval_record_failed(rec)
        if failed:
            total_fail += 1
            if len(failures) < MAX_STORED_FAILURES:
                failures.append({
                    "slot": slot,
                    "run_id": run_id,
                    "id": cid,
                    "split": split,
                    "detail": detail,
                    "media": [m["path"] for m in media_by_case.get(cid, ())],
                })
        if len(cases) < MAX_STORED_CASES:
            cases[cid] = {
                "passed": not failed,
                "split": split,
                "detail": detail if failed else "",
                "media": [m["path"] for m in media_by_case.get(cid, ())],
            }
    return total_eval, total_fail, failures, cases


def _stream_episodes_jsonl(
    store: Store,
    entry: dict[str, Any],
    run_id: str,
    slot: str,
    media_by_case: dict[str, list[dict[str, Any]]],
    *,
    incomplete: list[str],
) -> tuple[dict[str, Any] | None, int, int, list[dict[str, Any]], dict[str, dict[str, Any]]]:
    rel = str(entry.get("path") or "episodes.jsonl")
    sha = str(entry.get("sha256") or "")
    size = int(entry.get("size") or 0)
    if not store.has(sha, size):
        incomplete.append(f"{rel}: missing_or_size_mismatch")
        return None, 0, 0, [], {}
    hasher = hashlib.sha256()
    n = succ = ep_fail_n = eval_n = fail_n = total_bytes = 0
    rew_sum = 0.0
    rew_n = 0
    failures: list[dict[str, Any]] = []
    cases: dict[str, dict[str, Any]] = {}
    parse_errors = 0
    try:
        with open(store.path(sha), "rb") as handle:
            for raw_line in handle:
                hasher.update(raw_line)
                total_bytes += len(raw_line)
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    ep = json.loads(text)
                except ValueError:
                    parse_errors += 1
                    continue
                if not isinstance(ep, dict):
                    parse_errors += 1
                    continue
                sp_raw = str(ep.get("split") or "").strip()
                if sp_raw and sp_raw.lower() != "dev":
                    continue
                n += 1
                if ep.get("success") is True:
                    succ += 1
                rew = ep.get("reward")
                if _finite_num(rew):
                    rew_sum += float(rew)
                    rew_n += 1
                elif rew is not None:
                    parse_errors += 1
                viols, v_ok = _safe_nonneg_int(ep.get("safety_violations"))
                colls, c_ok = _safe_nonneg_int(ep.get("collision_steps"))
                if not (v_ok and c_ok):
                    parse_errors += 1
                failed_ep = (
                    ep.get("reached") is False
                    or ep.get("success") is False
                    or viols > 0
                    or colls > 0
                )
                if failed_ep:
                    ep_fail_n += 1
                eval_n += 1
                raw_cid = ep.get("episode_id") or ep.get("case_id") or ep.get("id")
                if raw_cid is not None:
                    cid = str(raw_cid)
                elif ep.get("capability"):
                    cid = f"{ep['capability']}#{n}"
                else:
                    cid = f"ep-{n}"
                bits: list[str] = []
                if failed_ep:
                    fail_n += 1
                    if viols > 0:
                        bits.append(f"violations={viols}")
                    if colls > 0:
                        bits.append(f"collisions={colls}")
                    if ep.get("reached") is False or ep.get("success") is False:
                        bits.append("not_reached")
                    if _finite_num(rew):
                        bits.append(f"reward={float(rew):.3f}")
                    detail = ", ".join(bits) or "episode_failed"
                    if len(failures) < MAX_STORED_FAILURES:
                        failures.append({
                            "slot": slot,
                            "run_id": run_id,
                            "id": cid,
                            "split": sp_raw,
                            "detail": detail,
                            "media": [m["path"] for m in media_by_case.get(cid, ())],
                        })
                else:
                    detail = ""
                if len(cases) < MAX_STORED_CASES:
                    cases[cid] = {
                        "passed": not failed_ep,
                        "split": sp_raw,
                        "detail": detail,
                        "media": [m["path"] for m in media_by_case.get(cid, ())],
                    }
    except OSError as err:
        incomplete.append(f"{rel}: read_error ({type(err).__name__})")
        return None, 0, 0, [], {}
    if total_bytes != size or hasher.hexdigest() != sha:
        incomplete.append(f"{rel}: sha256_verification_failed")
        return None, 0, 0, [], {}
    if parse_errors:
        incomplete.append(f"{rel}: {parse_errors}_malformed_jsonl_lines")
    ep_summary = {
        "count": n,
        "success_count": succ,
        "failure_count": ep_fail_n,
        "success_rate": (succ / n) if n else None,
        "mean_reward": (rew_sum / rew_n) if rew_n else None,
    }
    return ep_summary, eval_n, fail_n, failures, cases


def _stream_line_count(store: Store, entry: dict[str, Any], incomplete: list[str]) -> int | None:
    rel = str(entry.get("path") or "room.jsonl")
    sha = str(entry.get("sha256") or "")
    size = int(entry.get("size") or 0)
    if not store.has(sha, size):
        incomplete.append(f"{rel}: missing_or_size_mismatch")
        return None
    hasher = hashlib.sha256()
    count = total_bytes = 0
    try:
        with open(store.path(sha), "rb") as handle:
            for raw_line in handle:
                hasher.update(raw_line)
                total_bytes += len(raw_line)
                if raw_line.strip():
                    count += 1
    except OSError as err:
        incomplete.append(f"{rel}: read_error ({type(err).__name__})")
        return None
    if total_bytes != size or hasher.hexdigest() != sha:
        incomplete.append(f"{rel}: sha256_verification_failed")
        return None
    return count


def build_run_index(
    store: Store,
    run_row: dict[str, Any],
    *,
    max_report_bytes: int = DEFAULT_MAX_REPORT_BYTES,
) -> dict[str, Any]:
    """Compute a complete, SHA-256 verified aggregation record for one run from its sealed store blobs."""
    rid = str(run_row["run_id"])
    slot = str(run_row.get("slot") or "")
    manifest = run_row.get("outputs") if isinstance(run_row.get("outputs"), dict) else {}
    mfiles = [f for f in (manifest.get("files") or []) if isinstance(f, dict) and f.get("path")]
    by_path = {str(f["path"]): f for f in mfiles}
    media = _collect_media(mfiles)
    media_by_case: dict[str, list[dict[str, Any]]] = {}
    for m in media:
        if m.get("case_id"):
            media_by_case.setdefault(str(m["case_id"]), []).append(m)

    incomplete: list[str] = []
    safety_doc = None
    if "safety.json" in by_path:
        sdoc = _read_verified_json(store, by_path["safety.json"], max_bytes=max_report_bytes, incomplete=incomplete)
        if isinstance(sdoc, dict):
            safety_doc = {
                "intervention": sdoc.get("intervention"),
                "steps_checked": sdoc.get("steps_checked"),
                "violation_count": sdoc.get("violation_count"),
                "violated_episodes": sdoc.get("violated_episodes") or [],
            }

    traj_doc = None
    if "trajectory.json" in by_path:
        tdoc = _read_verified_json(store, by_path["trajectory.json"], max_bytes=max_report_bytes, incomplete=incomplete)
        if isinstance(tdoc, dict):
            eps = tdoc.get("episodes")
            if eps is not None and not isinstance(eps, list):
                incomplete.append("trajectory.json: invalid_episodes_type")
            traj_doc = {
                "env_pin": tdoc.get("env_pin"),
                "env_digest": tdoc.get("env_digest"),
                "episode_count": len(eps) if isinstance(eps, list) else 0,
            }

    room_msgs = _stream_line_count(store, by_path["room.jsonl"], incomplete) if "room.jsonl" in by_path else None

    total_eval = 0
    total_fail = 0
    failures: list[dict[str, Any]] = []
    cases: dict[str, dict[str, Any]] = {}

    if "eval_report.json" in by_path:
        ev_n, ev_f, ev_rows, ev_cases = _aggregate_eval_report(
            store, by_path["eval_report.json"], rid, slot, media_by_case,
            max_bytes=max_report_bytes, incomplete=incomplete,
        )
        total_eval += ev_n
        total_fail += ev_f
        failures.extend(ev_rows)
        cases.update(ev_cases)

    ep_summary = None
    if "episodes.jsonl" in by_path:
        ep_summary, ep_n, ep_f, ep_rows, ep_cases = _stream_episodes_jsonl(
            store, by_path["episodes.jsonl"], rid, slot, media_by_case, incomplete=incomplete,
        )
        total_eval += ep_n
        total_fail += ep_f
        if len(failures) < MAX_STORED_FAILURES:
            failures.extend(ep_rows[: MAX_STORED_FAILURES - len(failures)])
        for ck, cv in ep_cases.items():
            if ck not in cases and len(cases) < MAX_STORED_CASES:
                cases[ck] = cv

    body: dict[str, Any] = {
        "schema": INDEX_SCHEMA,
        "run_id": rid,
        "exp_id": run_row.get("exp_id"),
        "slot": slot,
        "stage": run_row.get("stage"),
        "evaluator": run_row.get("evaluator") or "",
        "phase": run_row.get("phase") or "",
        "attempt": run_row.get("attempt"),
        "state": run_row.get("state"),
        "intervention": run_row.get("intervention"),
        "evidence_digest": run_row.get("evidence_digest"),
        "artifacts": sorted(by_path.keys()),
        "metrics": run_row.get("metrics"),
        "safety": safety_doc,
        "episodes": ep_summary,
        "trajectory": traj_doc,
        "room_messages": room_msgs,
        "media": media,
        "total_evaluated": total_eval,
        "total_failures": total_fail,
        "failures": failures,
        "failures_truncated_at": MAX_STORED_FAILURES if total_fail > len(failures) else None,
        "cases": cases,
        "incomplete_aggregation": bool(incomplete),
        "incomplete_reasons": incomplete,
    }
    return {**body, "index_digest": digest_of(body)}


def _load_valid_cache(path: Path, run_row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    if path.is_symlink() or not path.is_file():
        return None, "cache_missing"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, ValueError) as err:
        return None, f"cache_unreadable: {type(err).__name__}: {err}"
    if not isinstance(doc, dict) or doc.get("schema") != INDEX_SCHEMA:
        return None, "cache_bad_schema"
    if doc.get("run_id") != run_row.get("run_id") or doc.get("evidence_digest") != run_row.get("evidence_digest"):
        return None, "cache_evidence_mismatch"
    if doc.get("state") != run_row.get("state"):
        return None, "cache_state_mismatch"
    if doc.get("attempt") != run_row.get("attempt") or doc.get("phase") != (run_row.get("phase") or ""):
        return None, "cache_meta_mismatch"
    expected = doc.get("index_digest")
    unsigned = {k: v for k, v in doc.items() if k != "index_digest"}
    try:
        computed = digest_of(unsigned)
    except (ValueError, TypeError):
        return None, "cache_digest_error"
    if not expected or computed != expected:
        return None, "cache_digest_mismatch"
    return doc, None


def get_run_index(
    home: Path | str,
    store: Store,
    run_row: dict[str, Any],
    *,
    persist: bool = True,
    force_rebuild: bool = False,
    max_report_bytes: int = DEFAULT_MAX_REPORT_BYTES,
) -> dict[str, Any]:
    """Return verified cached index or auto-rebuild from sealed source artifacts (0-write when persist=False)."""
    path = index_path(home, str(run_row["run_id"]))
    cache_reason: str | None = "force_rebuild" if force_rebuild else None
    if not force_rebuild:
        cached, cache_reason = _load_valid_cache(path, run_row)
        if cached is not None:
            return {**cached, "from_cache": True, "rebuilt_reason": None}
    rebuilt = build_run_index(store, run_row, max_report_bytes=max_report_bytes)
    if persist:
        _atomic_write(path, rebuilt)
    return {**rebuilt, "from_cache": False, "rebuilt_reason": cache_reason}


def rebuild_all(
    home: Path | str,
    store: Store,
    run_rows: list[dict[str, Any]],
    *,
    max_report_bytes: int = DEFAULT_MAX_REPORT_BYTES,
) -> dict[str, Any]:
    """Force full rebuild of <home>/index/<run_id>.json from sealed artifacts for all provided runs."""
    rebuilt = 0
    incomplete_runs = 0
    total_eval = 0
    total_fail = 0
    for row in run_rows:
        idx = get_run_index(home, store, row, persist=True, force_rebuild=True, max_report_bytes=max_report_bytes)
        rebuilt += 1
        if idx.get("incomplete_aggregation"):
            incomplete_runs += 1
        total_eval += int(idx.get("total_evaluated") or 0)
        total_fail += int(idx.get("total_failures") or 0)
    return {
        "schema": "autolab.index_rebuild.v1",
        "index_dir": str(index_dir(home)),
        "rebuilt_runs": rebuilt,
        "incomplete_runs": incomplete_runs,
        "total_evaluated": total_eval,
        "total_failures": total_fail,
    }


def latest_indexes(run_indexes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only the latest attempt for each (slot, stage, evaluator, phase) to prevent retry double-counting."""
    picked: dict[tuple[Any, ...], tuple[int, int, dict[str, Any]]] = {}
    for order, ix in enumerate(run_indexes):
        slot = str(ix.get("slot") or "")
        if slot:
            key: tuple[Any, ...] = (
                slot, str(ix.get("stage") or ""), str(ix.get("evaluator") or ""), str(ix.get("phase") or ""),
            )
        else:
            key = ("__run__", str(ix.get("run_id") or order))
        raw_att = ix.get("attempt")
        att = int(raw_att) if isinstance(raw_att, int) and not isinstance(raw_att, bool) else -1
        prev = picked.get(key)
        if prev is None or (att, order) >= (prev[0], prev[1]):
            picked[key] = (att, order, ix)
    return [entry[2] for entry in sorted(picked.values(), key=lambda x: x[1])]


def paginate_failures(
    run_indexes: list[dict[str, Any]],
    *,
    page: int = 1,
    page_size: int = 40,
) -> dict[str, Any]:
    """Separate full aggregation totals from paged display slices (e.g. '1-40 of 41 failures')."""
    eff_indexes = latest_indexes(run_indexes)
    page_size = max(1, min(200, int(page_size)))
    total_eval = sum(int(ix.get("total_evaluated") or 0) for ix in eff_indexes)
    total_fail = sum(int(ix.get("total_failures") or 0) for ix in eff_indexes)
    incomplete_reasons: list[str] = []
    all_rows: list[dict[str, Any]] = []
    media_files: list[dict[str, Any]] = []
    for ix in eff_indexes:
        rid = str(ix.get("run_id") or "")
        slot = str(ix.get("slot") or "")
        for rsn in ix.get("incomplete_reasons") or ():
            incomplete_reasons.append(f"{rid}: {rsn}")
        all_rows.extend(ix.get("failures") or ())
        for m in ix.get("media") or ():
            media_files.append({**m, "run_id": rid, "slot": slot})
    incomplete = bool(incomplete_reasons) or any(bool(ix.get("incomplete_aggregation")) for ix in eff_indexes)
    total_pages = max(1, math.ceil(total_fail / page_size)) if total_fail else 1
    eff_page = max(1, min(int(page), total_pages))
    start_idx = (eff_page - 1) * page_size
    sliced = all_rows[start_idx : start_idx + page_size]
    showing_start = (start_idx + 1) if sliced else 0
    showing_end = (start_idx + len(sliced)) if sliced else 0
    return {
        "total_evaluated": total_eval,
        "total_failures": total_fail,
        "failure_count": total_fail,
        "page": eff_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "showing_start": showing_start,
        "showing_end": showing_end,
        "showing": f"{showing_start}-{showing_end}" if sliced else "0-0",
        "failures": sliced,
        "truncated": bool(incomplete or total_fail > len(sliced)),
        "incomplete_aggregation": incomplete,
        "incomplete_reasons": incomplete_reasons,
        "media_files": media_files,
    }


def extract_case_outcomes(
    run_indexes: list[dict[str, Any]],
    *,
    arm: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Build per-case outcome & media map across latest-attempt runs (supporting arm and before_after phase)."""
    out: dict[str, dict[str, Any]] = {}
    for ix in latest_indexes(run_indexes):
        slot = str(ix.get("slot") or "")
        phase = str(ix.get("phase") or "")
        if arm:
            if phase:
                if phase != arm:
                    continue
            elif not slot.startswith(f"{arm}/"):
                continue
        rid = str(ix.get("run_id") or "")
        arts = set(ix.get("artifacts") or ())
        has_traj = "trajectory.svg" in arts
        media_by_case: dict[str, list[dict[str, Any]]] = {}
        for m in ix.get("media") or ():
            if m.get("case_id"):
                media_by_case.setdefault(str(m["case_id"]), []).append({**m, "run_id": rid})
        for cid, info in (ix.get("cases") or {}).items():
            prev = out.get(cid)
            # If any seed/attempt fails, preserve failure so regressions are never hidden
            passed = bool(info.get("passed")) and (prev["passed"] if prev else True)
            detail = info.get("detail") or (prev["detail"] if prev else "")
            m_list = list(media_by_case.get(cid, ()))
            if prev:
                seen_p = {(x["run_id"], x["path"]) for x in m_list}
                for pm in prev.get("media") or ():
                    if (pm["run_id"], pm["path"]) not in seen_p:
                        m_list.append(pm)
            out[cid] = {
                "case_id": cid,
                "passed": passed,
                "split": info.get("split") or (prev["split"] if prev else ""),
                "detail": detail,
                "run_id": rid if not bool(info.get("passed")) else (prev["run_id"] if prev else rid),
                "slot": slot if not bool(info.get("passed")) else (prev["slot"] if prev else slot),
                "media": m_list,
                "has_trajectory": has_traj or (prev["has_trajectory"] if prev else False),
            }
    return out
