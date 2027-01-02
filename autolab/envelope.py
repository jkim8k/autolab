"""Inter-module causal message envelope & append-only trace ledger (autolab.message.v1, domain-neutral I2).

Provides immutable message IDs (msg-<16hex>), parent causal links, trace logs (<home>/messages/<trace_id>.jsonl)
under flock + full-write + fsync, and chain verification with zero secret or raw private-split payloads stored.
MODULE_VERSION 1.0 (1.0: autolab.message.v1 envelope, flock+fsync JSONL trace log, verify_chain & find_message)
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .digest import digest_of

MODULE_VERSION = "1.1"
MESSAGE_SCHEMA = "autolab.message.v1"
TRACE_SCHEMA = "autolab.message_trace.v1"
KINDS = (
    "observation", "proposal", "stage", "plan", "job", "run",
    "review", "certification", "decision",
    "source_collected", "component_decomposed", "combination_recombined", "tournament_completed",
)
MSG_ID_RE = re.compile(r"\Amsg-[0-9a-f]{16}\Z")
TRACE_ID_RE = re.compile(r"\Atrc-[A-Za-z0-9._:-]{1,110}\Z")
_SUBJECT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:@/-]{0,199}\Z")
_DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_REDACT_SUBSTRS = (
    "secret", "api_key", "apikey", "password", "passwd", "token", "private_key",
    "held_out", "perturbed", "generalization_gap", "gold", "full_test", "log_tail", "raw_logs",
)

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_LOCAL = threading.local()


class EnvelopeError(RuntimeError):
    """Structured fail-closed error for message envelope validation and causal verification."""

    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def messages_dir(home: Path | str) -> Path:
    return Path(home) / "messages"


def trace_id_for(subject: str) -> str:
    """Validate and normalize a problem_id, exp_id, or trc-... identifier into a safe trace_id."""
    if not isinstance(subject, str) or not subject.strip():
        raise EnvelopeError("invalid_trace_id", "trace subject must be a non-empty string")
    raw = subject.strip()
    if "/" in raw or "\\" in raw or ".." in raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        raise EnvelopeError("invalid_trace_id", f"unsafe trace identifier: {subject!r}", {"trace_id": subject})
    tid = raw if raw.startswith("trc-") else f"trc-{raw}"
    if not TRACE_ID_RE.fullmatch(tid):
        raise EnvelopeError("invalid_trace_id", f"malformed trace_id: {tid!r}", {"trace_id": tid})
    return tid


def _trace_path(home: Path | str, trace_id: str) -> Path:
    tid = trace_id_for(trace_id)
    return messages_dir(home) / f"{tid}.jsonl"


def _sanitize_for_digest(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(sub in kl for sub in _REDACT_SUBSTRS):
                continue
            out[str(k)] = _sanitize_for_digest(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_digest(x) for x in obj]
    return obj


def payload_digest_of(payload: Any) -> str:
    """Compute sha256:<64hex> over a sanitized canonical representation of payload (never stores raw content)."""
    return "sha256:" + digest_of(_sanitize_for_digest(payload))


@contextmanager
def _trace_lock(home: Path | str, trace_id: str):
    tid = trace_id_for(trace_id)
    lock_dir = Path(home) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = (lock_dir / f"msg-{tid}.lock").resolve()
    key = str(lock_path)
    with _LOCK_GUARD:
        rlock = _PATH_LOCKS.setdefault(key, threading.RLock())
    held: dict[str, list[Any]] = getattr(_LOCAL, "held", None)
    if held is None:
        held = {}
        _LOCAL.held = held
    rlock.acquire()
    try:
        slot = held.get(key)
        if slot is not None:
            slot[1] += 1
            try:
                yield
            finally:
                slot[1] -= 1
            return
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        held[key] = [fd, 1]
        try:
            yield
        finally:
            held.pop(key, None)
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
    finally:
        rlock.release()


@contextmanager
def _trace_read_lock(home: Path | str, trace_id: str):
    tid = trace_id_for(trace_id)
    lock_path = (Path(home) / "locks" / f"msg-{tid}.lock").resolve()
    key = str(lock_path)
    with _LOCK_GUARD:
        rlock = _PATH_LOCKS.setdefault(key, threading.RLock())
    held: dict[str, list[Any]] = getattr(_LOCAL, "held", None)
    if held is None:
        held = {}
        _LOCAL.held = held
    rlock.acquire()
    try:
        if key in held:
            yield
            return
        if lock_path.is_file() and not lock_path.is_symlink():
            fd = os.open(str(lock_path), os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
            return
        yield
    finally:
        rlock.release()


def _append_jsonl_durable(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise EnvelopeError("corrupt_message_log", f"Refusing symlink message log: {path}", {"path": str(path)})
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags, 0o644)
    except OSError as err:
        raise EnvelopeError(
            "corrupt_message_log", f"Cannot open message log {path}: {err}", {"path": str(path)},
        ) from err
    try:
        view = memoryview(line)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"short write appending message log {path}")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_trace_file(path: Path) -> list[dict[str, Any]]:
    if path.is_symlink():
        raise EnvelopeError("corrupt_message_log", f"Refusing symlink message log: {path}", {"path": str(path)})
    if not path.is_file():
        return []
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise EnvelopeError(
            "corrupt_message_log", f"Unreadable UTF-8 message log {path}: {err}", {"path": str(path)},
        ) from err
    out: list[dict[str, Any]] = []
    for lineno, raw in enumerate(raw_text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as err:
            raise EnvelopeError(
                "corrupt_message_log",
                f"Corrupt JSON in {path}:{lineno}: {err}",
                {"path": str(path), "line": lineno},
            ) from err
        if not isinstance(doc, dict) or doc.get("schema") != MESSAGE_SCHEMA:
            raise EnvelopeError(
                "corrupt_message_log",
                f"Invalid message envelope schema in {path}:{lineno}",
                {"path": str(path), "line": lineno},
            )
        out.append(doc)
    return out


def emit_message(
    home: Path | str,
    *,
    trace_id: str,
    producer: str,
    kind: str,
    subject_id: str,
    payload: Any = None,
    payload_digest: str | None = None,
    parent_msg_id: str | None = None,
    validate_parent: bool = True,
    deduplicate: bool = False,
) -> dict[str, Any]:
    """Append one autolab.message.v1 envelope to <home>/messages/<trace_id>.jsonl under flock + fsync."""
    tid = trace_id_for(trace_id)
    if not isinstance(producer, str) or not producer.strip() or len(producer.strip()) > 120:
        raise EnvelopeError("invalid_producer", "producer must be a non-empty string (<= 120 chars)")
    if kind not in KINDS:
        raise EnvelopeError("invalid_kind", f"kind must be one of {', '.join(KINDS)}, got {kind!r}", {"kind": kind})
    if not isinstance(subject_id, str) or not _SUBJECT_RE.fullmatch(subject_id.strip()):
        raise EnvelopeError("invalid_subject_id", f"invalid subject_id: {subject_id!r}")
    clean_subj = subject_id.strip()
    clean_parent: str | None = None
    if parent_msg_id is not None and str(parent_msg_id).strip():
        clean_parent = str(parent_msg_id).strip()
        if not MSG_ID_RE.fullmatch(clean_parent):
            raise EnvelopeError("invalid_parent_msg_id", f"malformed parent_msg_id: {clean_parent!r}")
    if payload_digest is not None:
        if not isinstance(payload_digest, str) or not _DIGEST_RE.fullmatch(payload_digest.strip()):
            raise EnvelopeError("invalid_payload_digest", f"malformed payload_digest: {payload_digest!r}")
        p_digest = payload_digest.strip()
    else:
        p_digest = payload_digest_of(payload if payload is not None else {"kind": kind, "subject_id": clean_subj})

    path = _trace_path(home, tid)
    with _trace_lock(home, tid):
        existing = _read_trace_file(path)
        by_id = {str(m.get("msg_id")): m for m in existing}
        if clean_parent is not None and validate_parent and clean_parent not in by_id:
            raise EnvelopeError(
                "invalid_parent_msg_id",
                f"parent_msg_id {clean_parent!r} does not exist in trace {tid!r}",
                {"parent_msg_id": clean_parent, "trace_id": tid},
            )
        if deduplicate:
            for item in reversed(existing):
                if (
                    item.get("kind") == kind
                    and item.get("subject_id") == clean_subj
                    and item.get("payload_digest") == p_digest
                    and (clean_parent is None or item.get("parent_msg_id") == clean_parent)
                ):
                    return item
        msg_id = f"msg-{uuid.uuid4().hex[:16]}"
        while msg_id in by_id:
            msg_id = f"msg-{uuid.uuid4().hex[:16]}"
        rec: dict[str, Any] = {
            "schema": MESSAGE_SCHEMA,
            "msg_id": msg_id,
            "parent_msg_id": clean_parent,
            "trace_id": tid,
            "producer": producer.strip(),
            "kind": kind,
            "subject_id": clean_subj,
            "payload_digest": p_digest,
            "ts": time.time(),
        }
        _append_jsonl_durable(path, rec)
        return rec


def list_messages(home: Path | str, trace_id: str) -> list[dict[str, Any]]:
    """Return all autolab.message.v1 envelopes recorded for a problem/experiment trace."""
    path = _trace_path(home, trace_id)
    if path.is_symlink():
        raise EnvelopeError("corrupt_message_log", f"Refusing symlink message log: {path}", {"path": str(path)})
    if not path.exists():
        return []
    with _trace_read_lock(home, trace_id):
        return _read_trace_file(path)


def latest_message(
    home: Path | str,
    trace_id: str,
    *,
    kind: str | None = None,
    subject_id: str | None = None,
) -> dict[str, Any] | None:
    """Return the latest envelope in trace_id matching optional kind and subject_id."""
    for item in reversed(list_messages(home, trace_id)):
        if kind is not None and item.get("kind") != kind:
            continue
        if subject_id is not None and item.get("subject_id") != subject_id:
            continue
        return item
    return None


def find_message(home: Path | str, msg_id: str) -> dict[str, Any] | None:
    """Locate one envelope by msg_id across <home>/messages/*.jsonl."""
    if not isinstance(msg_id, str) or not MSG_ID_RE.fullmatch(msg_id.strip()):
        raise EnvelopeError("invalid_msg_id", f"malformed msg_id: {msg_id!r}")
    want = msg_id.strip()
    root = messages_dir(home)
    if not root.is_dir():
        return None
    for path in sorted(root.glob("*.jsonl")):
        if path.is_symlink() or not path.is_file():
            continue
        for item in _read_trace_file(path):
            if item.get("msg_id") == want:
                return item
    return None


def verify_chain(home: Path | str, trace_id: str) -> dict[str, Any]:
    """Verify causal integrity, schema validity, uniqueness, and acyclicity of a trace log."""
    tid = trace_id_for(trace_id)
    msgs = list_messages(home, tid)
    problems: list[str] = []
    seen: dict[str, dict[str, Any]] = {}
    referenced_parents: set[str] = set()
    roots: list[str] = []

    for idx, msg in enumerate(msgs, 1):
        mid = msg.get("msg_id")
        if not isinstance(mid, str) or not MSG_ID_RE.fullmatch(mid):
            problems.append(f"line {idx}: invalid msg_id {mid!r}")
            continue
        if mid in seen:
            problems.append(f"line {idx}: duplicate msg_id {mid}")
            continue
        if msg.get("trace_id") != tid:
            problems.append(f"line {idx}: trace_id {msg.get('trace_id')!r} != {tid!r}")
        if msg.get("kind") not in KINDS:
            problems.append(f"line {idx}: unknown kind {msg.get('kind')!r}")
        if not isinstance(msg.get("producer"), str) or not str(msg.get("producer")).strip():
            problems.append(f"line {idx}: missing producer")
        if not isinstance(msg.get("subject_id"), str) or not str(msg.get("subject_id")).strip():
            problems.append(f"line {idx}: missing subject_id")
        pd = msg.get("payload_digest")
        if not isinstance(pd, str) or not _DIGEST_RE.fullmatch(pd):
            problems.append(f"line {idx}: invalid payload_digest {pd!r}")
        pmid = msg.get("parent_msg_id")
        if pmid is None:
            roots.append(mid)
        else:
            if not isinstance(pmid, str) or not MSG_ID_RE.fullmatch(pmid):
                problems.append(f"line {idx}: malformed parent_msg_id {pmid!r}")
            elif pmid == mid:
                problems.append(f"line {idx}: self-parent cycle on {mid}")
            elif pmid not in seen:
                problems.append(f"line {idx}: dangling or out-of-order parent_msg_id {pmid} for {mid}")
            else:
                referenced_parents.add(pmid)
        seen[mid] = msg

    heads = [mid for mid in seen if mid not in referenced_parents]
    return {
        "schema": TRACE_SCHEMA,
        "ok": not problems,
        "trace_id": tid,
        "count": len(msgs),
        "roots": roots,
        "heads": heads,
        "problems": problems,
        "messages": msgs,
    }
