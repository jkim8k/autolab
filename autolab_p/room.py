"""Run-scoped multi-participant coordination room with idempotency, visibility, approval, and JSONL export.

MODULE_VERSION 1.0 (domain-agnostic participant room, client_key idempotency, audience filtering, authorization, JSONL)
"""

import hashlib
import os
import re
import tempfile
import time
from pathlib import Path

from autolab.digest import canonical, digest_of

MODULE_VERSION = "1.0"
ROOM_SCHEMA = "autolab_p.room.v1"
PARTICIPANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class RoomError(RuntimeError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


class Room:
    def __init__(self, run_id, participants, *, authorizer=None):
        if not isinstance(run_id, str) or not run_id.strip():
            raise RoomError("bad_run_id", "run_id must be a non-empty string")
        names = list(participants or [])
        if not names or not all(isinstance(p, str) and PARTICIPANT_RE.match(p) for p in names):
            raise RoomError("bad_participants", "participants must be a non-empty collection of valid IDs")
        self.run_id, self.participants, self._authorizer = run_id, frozenset(names), authorizer
        self._messages, self._by_client_key = [], {}

    def post(self, sender, body, *, kind="message", audience=None, client_key=None, meta=None):
        if sender not in self.participants:
            raise RoomError("unknown_participant", f"sender {sender!r} is not in room participants")
        if not isinstance(kind, str) or not kind.strip():
            raise RoomError("bad_kind", "kind must be a non-empty string")
        aud = sorted(set(audience)) if audience is not None else None
        if aud is not None and (not aud or not set(aud) <= self.participants):
            raise RoomError("unknown_audience", f"invalid audience {sorted(set(aud) - self.participants) or aud}")
        pdig = digest_of({"sender": sender, "kind": kind, "audience": aud, "body": body, "meta": meta or {}})
        if client_key is not None:
            if not isinstance(client_key, str) or not client_key.strip():
                raise RoomError("bad_client_key", "client_key must be a non-empty string")
            if client_key in self._by_client_key:
                prev_dig, prev_msg = self._by_client_key[client_key]
                if prev_dig != pdig:
                    raise RoomError(
                        "client_key_conflict", f"client_key {client_key!r} already used with a different payload"
                    )
                return {**prev_msg, "idempotent": True}
        msg = {
            "schema": ROOM_SCHEMA,
            "run_id": self.run_id,
            "seq": len(self._messages) + 1,
            "at": time.time(),
            "sender": sender,
            "kind": kind,
            "audience": aud,
            "body": body,
            "meta": meta or {},
        }
        if client_key is not None:
            msg["client_key"] = client_key
        msg["digest"] = digest_of({key: val for key, val in msg.items() if key != "at"})
        self._messages.append(msg)
        if client_key is not None:
            self._by_client_key[client_key] = (pdig, msg)
        return {**msg, "idempotent": False}

    def messages(self, viewer=None, *, since_seq=0, kind=None):
        if viewer is not None and viewer not in self.participants:
            raise RoomError("unknown_participant", f"viewer {viewer!r} is not in room participants")
        return [
            dict(msg)
            for msg in self._messages
            if msg["seq"] > since_seq
            and (kind is None or msg["kind"] == kind)
            and (viewer is None or msg["audience"] is None or viewer in msg["audience"] or msg["sender"] == viewer)
        ]

    def authorize_run(self, requester, action, *, details=None):
        if requester not in self.participants:
            raise RoomError("unknown_participant", f"requester {requester!r} is not in room participants")
        if self._authorizer is None:
            raise RoomError("no_authorizer", "no human authorizer callback configured for this room")
        dec = self._authorizer(self.run_id, requester, action, details or {})
        if isinstance(dec, bool):
            approved, by, reason = dec, "authorizer", ""
        elif isinstance(dec, dict):
            approved = bool(dec.get("approved"))
            by, reason = str(dec.get("approved_by") or "authorizer"), str(dec.get("reason") or "")
        else:
            raise RoomError(
                "bad_authorizer_response", "authorizer must return bool or {approved, approved_by, reason}"
            )
        payload = {
            "action": action,
            "approved": approved,
            "approved_by": by,
            "reason": reason,
            "details": details or {},
        }
        rec = self.post(requester, payload, kind="authorization")
        if not approved:
            raise RoomError("authorization_denied", f"authorization denied for {action}: {reason or 'rejected'}")
        return {"approved": True, "approved_by": by, "reason": reason, "seq": rec["seq"]}

    def export_jsonl(self, path=None):
        lines = [canonical(msg).decode("utf-8") for msg in self._messages]
        raw = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        sha = hashlib.sha256(raw).hexdigest()
        if path is None:
            return {"jsonl": raw.decode("utf-8"), "count": len(lines), "sha256": sha}
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".room-", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(tmp, target)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise
        return {"path": str(target), "count": len(lines), "sha256": sha}
