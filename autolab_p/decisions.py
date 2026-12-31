"""Human decision ledger (<home>/decisions/<problem_id>.jsonl) & optimistic-concurrency adopt/reject/hold.

INPUT : (home, problem_id, action, exp_id, reason, expected_baseline, ...) -> Decision / DecisionDraft
OUTPUT: Immutable decision records; ONLY human record_decision(action='adopt') can change approved_baseline
PURITY: Pure filesystem ledger + flock optimistic concurrency (ZERO SQLite, ZERO autolab.ledger, P1/P3 compliant)
MODULE_VERSION 1.0 (1.0: adopt/reject/hold ledger, baseline_conflict 0-write guard, MCP-safe drafts, hold conditions)
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import problems

MODULE_VERSION = "1.0"
DECISION_SCHEMA = "autolab_p.decision.v1"
DRAFT_SCHEMA = "autolab_p.decision_draft.v1"
ACTIONS = ("adopt", "reject", "hold")
_UNSET = object()


class DecisionError(RuntimeError):
    """Structured fail-closed error for decision validation and optimistic concurrency conflicts."""

    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def decisions_dir(home: Path | str) -> Path:
    return Path(home) / "decisions"


def _log_path(home: Path | str, problem_id: str) -> Path:
    return decisions_dir(home) / f"{problem_id}.jsonl"


def _draft_path(home: Path | str, problem_id: str) -> Path:
    return decisions_dir(home) / f"{problem_id}.drafts.jsonl"


@contextmanager
def _problem_lock(home: Path | str, problem_id: str):
    lock_dir = Path(home) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"decision-{problem_id}.lock"
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _read_jsonl(path: Path, expected_schema: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as err:
            raise DecisionError(
                "corrupt_decision_log",
                f"Corrupt JSON in {path}:{lineno}: {err}",
                {"path": str(path), "line": lineno},
            ) from err
        if not isinstance(doc, dict) or doc.get("schema") != expected_schema:
            raise DecisionError(
                "corrupt_decision_log",
                f"Invalid decision record schema in {path}:{lineno}",
                {"path": str(path), "line": lineno},
            )
        out.append(doc)
    return out


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _norm_str_list(items: Any) -> list[str]:
    if items is None:
        return []
    if isinstance(items, str):
        return [items.strip()] if items.strip() else []
    return [str(x).strip() for x in items if str(x).strip()]


def _validate_common(
    home: Path | str,
    problem_id: str,
    action: str,
    exp_id: str,
    reason: str,
) -> dict[str, Any]:
    prob = problems.load_problem_record(home, problem_id)
    if prob is None:
        raise DecisionError("unknown_problem", f"problem {problem_id!r} not found", {"problem_id": problem_id})
    if action not in ACTIONS:
        raise DecisionError(
            "invalid_decision_action",
            f"action must be one of {', '.join(ACTIONS)}, got {action!r}",
            {"action": action},
        )
    if not isinstance(exp_id, str) or not exp_id.strip():
        raise DecisionError("invalid_decision", "exp_id must be a non-empty string")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise DecisionError("invalid_decision", "reason must be a non-empty string (<= 2000 chars)")
    return prob


def list_decisions(
    home: Path | str,
    problem_id: str,
    *,
    include_drafts: bool = False,
) -> list[dict[str, Any]]:
    records = _read_jsonl(_log_path(home, problem_id), DECISION_SCHEMA)
    if include_drafts:
        drafts = _read_jsonl(_draft_path(home, problem_id), DRAFT_SCHEMA)
        records = [*records, *drafts]
    return records


def list_drafts(home: Path | str, problem_id: str) -> list[dict[str, Any]]:
    return _read_jsonl(_draft_path(home, problem_id), DRAFT_SCHEMA)


def prior_hold_decisions(home: Path | str, problem_id: str) -> list[dict[str, Any]]:
    """Return active (non-superseded) hold decisions with their conditions for review attachment."""
    recs = list_decisions(home, problem_id, include_drafts=False)
    superseded = {str(r["supersedes"]) for r in recs if r.get("supersedes")}
    return [
        r for r in recs
        if r.get("action") == "hold" and str(r.get("decision_id")) not in superseded
    ]


def propose_decision_draft(
    home: Path | str,
    problem_id: str,
    *,
    action: str,
    exp_id: str,
    reason: str,
    target_pin: str | None = None,
    review_id: str | None = None,
    conditions: Any = (),
    evidence_refs: Any = (),
    actor: str = "mcp",
) -> dict[str, Any]:
    """Record a non-binding decision draft (MCP-safe; NEVER mutates approved_baseline)."""
    prob = _validate_common(home, problem_id, action, exp_id, reason)
    clean_pin = str(target_pin).strip() if target_pin else None
    draft: dict[str, Any] = {
        "schema": DRAFT_SCHEMA,
        "draft_id": f"draft-{uuid.uuid4().hex[:12]}",
        "problem_id": problem_id,
        "action": action,
        "target_pin": clean_pin,
        "current_approved_baseline": prob.get("approved_baseline"),
        "exp_id": exp_id.strip(),
        "review_id": str(review_id).strip() if review_id else None,
        "actor": (actor or "mcp").strip(),
        "ts": time.time(),
        "reason": reason.strip(),
        "conditions": _norm_str_list(conditions),
        "evidence_refs": _norm_str_list(evidence_refs),
        "applied": False,
        "approved_baseline_unchanged": True,
    }
    _append_jsonl(_draft_path(home, problem_id), draft)
    return draft


def _normalize_expected(val: Any) -> str | None:
    if val is None:
        return None
    txt = str(val).strip()
    if txt.lower() in ("", "none", "null"):
        return None
    return txt


def record_decision(
    home: Path | str,
    problem_id: str,
    *,
    action: str,
    exp_id: str,
    reason: str,
    target_pin: str | None = None,
    review_id: str | None = None,
    conditions: Any = (),
    evidence_refs: Any = (),
    expected_baseline: Any = _UNSET,
    supersedes: str | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """Atomically record a human research decision with optimistic-concurrency baseline guard."""
    if not isinstance(actor, str) or not actor.strip():
        raise DecisionError("invalid_decision", "actor must be a non-empty string")
    with _problem_lock(home, problem_id):
        prob = _validate_common(home, problem_id, action, exp_id, reason)
        prev_base = prob.get("approved_baseline")
        if expected_baseline is not _UNSET:
            exp_b = _normalize_expected(expected_baseline)
            if prev_base != exp_b:
                raise DecisionError(
                    "baseline_conflict",
                    f"approved_baseline conflict for {problem_id!r}: expected {exp_b!r}, current is {prev_base!r}",
                    {
                        "problem_id": problem_id,
                        "expected_baseline": exp_b,
                        "actual_baseline": prev_base,
                    },
                )
        clean_pin = str(target_pin).strip() if target_pin else None
        if action == "adopt":
            if not clean_pin:
                raise DecisionError(
                    "missing_target_pin",
                    "action='adopt' requires a target pin (--pin or candidate pin from experiment)",
                )
            new_base: str | None = clean_pin
        else:
            new_base = prev_base
        rec: dict[str, Any] = {
            "schema": DECISION_SCHEMA,
            "decision_id": f"dec-{uuid.uuid4().hex[:12]}",
            "problem_id": problem_id,
            "action": action,
            "target_pin": clean_pin,
            "previous_baseline": prev_base,
            "new_baseline": new_base,
            "exp_id": exp_id.strip(),
            "review_id": str(review_id).strip() if review_id else None,
            "actor": actor.strip(),
            "ts": time.time(),
            "reason": reason.strip(),
            "conditions": _norm_str_list(conditions),
            "evidence_refs": _norm_str_list(evidence_refs),
            "supersedes": str(supersedes).strip() if supersedes else None,
        }
        _append_jsonl(_log_path(home, problem_id), rec)
        if action == "adopt":
            problems.set_approved_baseline(home, problem_id, new_base)
        return rec
