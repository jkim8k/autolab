"""Human decision ledger (<home>/decisions/<problem_id>.jsonl) & optimistic-concurrency adopt/reject/hold.

INPUT : (home, problem_id, action, exp_id, reason, expected_baseline, ...) -> Decision / DecisionDraft
OUTPUT: Immutable decision records; ONLY human record_decision(action='adopt') can change approved_baseline
PURITY: Pure filesystem ledger + unified problem_lock + full-write fsync + causal envelope (P1/P3 compliant)
MODULE_VERSION 1.1 (1.0: adopt/reject/hold; 1.1: unified problem_lock, DC-02 single truth/idempotency, envelope)
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from autolab import envelope as envelope_module

from . import problems

MODULE_VERSION = "1.1"
DECISION_SCHEMA = "autolab_p.decision.v1"
DRAFT_SCHEMA = "autolab_p.decision_draft.v1"
ACTIONS = ("adopt", "reject", "hold")
_DEC_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_UNSET = object()


class DecisionError(RuntimeError):
    """Structured fail-closed error for decision validation and optimistic concurrency conflicts."""

    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def decisions_dir(home: Path | str) -> Path:
    return Path(home) / "decisions"


def _validate_pid(problem_id: Any) -> str:
    try:
        return problems.validate_problem_id(problem_id)
    except problems.ProblemError as err:
        raise DecisionError("invalid_problem_id", str(err), err.detail) from err


def _log_path(home: Path | str, problem_id: str) -> Path:
    return decisions_dir(home) / f"{_validate_pid(problem_id)}.jsonl"


def _draft_path(home: Path | str, problem_id: str) -> Path:
    return decisions_dir(home) / f"{_validate_pid(problem_id)}.drafts.jsonl"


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
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        view = memoryview(line)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"short write while appending {path}")
            view = view[written:]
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
    pid = _validate_pid(problem_id)
    prob = problems.load_problem_record(home, pid)
    if prob is None:
        raise DecisionError("unknown_problem", f"problem {pid!r} not found", {"problem_id": pid})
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
    pid = _validate_pid(problem_id)
    records = _read_jsonl(_log_path(home, pid), DECISION_SCHEMA)
    if include_drafts:
        drafts = _read_jsonl(_draft_path(home, pid), DRAFT_SCHEMA)
        records = [*records, *drafts]
    return records


def list_drafts(home: Path | str, problem_id: str) -> list[dict[str, Any]]:
    pid = _validate_pid(problem_id)
    return _read_jsonl(_draft_path(home, pid), DRAFT_SCHEMA)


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
    pid = _validate_pid(problem_id)
    with problems.problem_lock(home, pid):
        prob = _validate_common(home, pid, action, exp_id, reason)
        clean_pin = str(target_pin).strip() if target_pin else None
        draft: dict[str, Any] = {
            "schema": DRAFT_SCHEMA,
            "draft_id": f"draft-{uuid.uuid4().hex[:12]}",
            "problem_id": pid,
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
        _append_jsonl(_draft_path(home, pid), draft)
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
    decision_id: str | None = None,
    manual_override: bool = False,
    parent_msg_id: str | None = None,
    _evidence_verified: bool = False,
) -> dict[str, Any]:
    """Atomically record a human research decision with DC-01/DC-02 guards, idempotency, and causal envelope."""
    pid = _validate_pid(problem_id)
    if not isinstance(actor, str) or not actor.strip():
        raise DecisionError("invalid_decision", "actor must be a non-empty string")
    eff_dec_id: str
    if decision_id is not None:
        if not isinstance(decision_id, str) or not _DEC_ID_RE.fullmatch(decision_id.strip()):
            raise DecisionError("invalid_decision_id", f"malformed decision_id: {decision_id!r}")
        eff_dec_id = decision_id.strip()
    else:
        eff_dec_id = f"dec-{uuid.uuid4().hex[:12]}"

    clean_refs = _norm_str_list(evidence_refs)
    if not _evidence_verified:
        if manual_override:
            if not clean_refs:
                raise DecisionError(
                    "manual_override_requires_evidence",
                    "manual_override=True requires non-empty evidence_refs and reason",
                )
        else:
            raise DecisionError(
                "unverified_decision_evidence",
                "record_decision requires server-side evidence verification via pipeline.record_decision "
                "or explicit manual_override=True with evidence_refs",
            )

    with problems.problem_lock(home, pid):
        prob = _validate_common(home, pid, action, exp_id, reason)
        clean_pin = str(target_pin).strip() if isinstance(target_pin, str) and target_pin.strip() else None
        clean_exp = exp_id.strip()
        existing = _read_jsonl(_log_path(home, pid), DECISION_SCHEMA)
        for prev in existing:
            if prev.get("decision_id") == eff_dec_id:
                if (
                    prev.get("action") != action
                    or prev.get("exp_id") != clean_exp
                    or prev.get("target_pin") != clean_pin
                ):
                    raise DecisionError(
                        "decision_id_conflict",
                        f"decision_id {eff_dec_id!r} already exists with different action/exp_id/target_pin",
                        {"decision_id": eff_dec_id},
                    )
                if prev.get("action") == "adopt":
                    has_adopt, latest_base = problems._latest_committed_adopt(home, pid)
                    if has_adopt:
                        problems.set_approved_baseline(home, pid, latest_base)
                return {**prev, "idempotent_replay": True}

        prev_base = prob.get("approved_baseline")
        if expected_baseline is not _UNSET:
            exp_b = _normalize_expected(expected_baseline)
            if prev_base != exp_b:
                raise DecisionError(
                    "baseline_conflict",
                    f"approved_baseline conflict for {pid!r}: expected {exp_b!r}, current is {prev_base!r}",
                    {
                        "problem_id": pid,
                        "expected_baseline": exp_b,
                        "actual_baseline": prev_base,
                    },
                )
        if action == "adopt":
            if not clean_pin:
                raise DecisionError(
                    "missing_target_pin",
                    "action='adopt' requires a target pin (--pin or candidate pin from experiment)",
                )
            new_base: str | None = clean_pin
        else:
            new_base = prev_base

        tid = envelope_module.trace_id_for(pid)
        clean_parent = str(parent_msg_id).strip() if isinstance(parent_msg_id, str) and parent_msg_id.strip() else None
        try:
            env = envelope_module.emit_message(
                home,
                trace_id=tid,
                producer="decisions.record_decision",
                kind="decision",
                subject_id=eff_dec_id,
                payload={
                    "decision_id": eff_dec_id, "problem_id": pid, "action": action,
                    "exp_id": clean_exp, "target_pin": clean_pin, "new_baseline": new_base,
                    "review_id": str(review_id).strip() if review_id else None,
                    "manual_override": bool(manual_override),
                },
                parent_msg_id=clean_parent,
                validate_parent=True,
            )
        except envelope_module.EnvelopeError as err:
            raise DecisionError("invalid_parent_msg_id", str(err), err.detail) from err

        rec: dict[str, Any] = {
            "schema": DECISION_SCHEMA,
            "decision_id": eff_dec_id,
            "problem_id": pid,
            "action": action,
            "target_pin": clean_pin,
            "previous_baseline": prev_base,
            "new_baseline": new_base,
            "exp_id": clean_exp,
            "review_id": str(review_id).strip() if review_id else None,
            "actor": actor.strip(),
            "ts": time.time(),
            "reason": reason.strip(),
            "conditions": _norm_str_list(conditions),
            "evidence_refs": clean_refs,
            "supersedes": str(supersedes).strip() if supersedes else None,
            "manual_override": bool(manual_override),
            "msg_id": env["msg_id"],
            "parent_msg_id": env["parent_msg_id"],
            "trace_id": env["trace_id"],
        }
        _append_jsonl(_log_path(home, pid), rec)
        if action == "adopt":
            problems.set_approved_baseline(home, pid, new_base)
        return rec
