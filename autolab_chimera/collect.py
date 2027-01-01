"""Stage 1 (Collect): Register immutable external/local research sources with SPDX license & SHA-256 pinning.

INPUT : (home, source_id, name, origin, ref, license_spdx, optional files/notes)
OUTPUT: Immutable autolab_chimera.source.v1 record + read-only file snapshot + source_collected envelope
MODULE_VERSION 1.1
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from autolab.digest import digest_of

from . import store

MODULE_VERSION = "1.1"
SOURCE_SCHEMA = "autolab_chimera.source.v1"
_URL_RE = re.compile(r"\A(?:https?|git\+https?|ssh|git)://", re.I)
_SPDX_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 .+-]{0,79}\Z")


def source_record_path(home: Path | str, source_id: str) -> Path:
    sid = store.validate_id(source_id, field="source_id")
    return store.sources_dir(home) / f"{sid}.json"


def source_files_dir(home: Path | str, source_id: str) -> Path:
    sid = store.validate_id(source_id, field="source_id")
    return store.sources_dir(home) / f"{sid}_files"


def collect_source(
    home: Path | str,
    *,
    source_id: str,
    name: str,
    origin: str,
    ref: str,
    license_spdx: str,
    files: list[Path | str] | tuple[Path | str, ...] = (),
    notes: str = "",
    trace_id: str | None = None,
) -> dict[str, Any]:
    """Register an immutable research source (local snapshot or URL metadata pin)."""
    sid = store.validate_id(source_id, field="source_id")
    if not isinstance(name, str) or not name.strip():
        raise store.ChimeraError("invalid_name", "source name must be a non-empty string")
    if not isinstance(origin, str) or not origin.strip() or "\x00" in origin:
        raise store.ChimeraError("invalid_origin", "source origin must be a non-empty string")
    if not isinstance(ref, str) or not ref.strip():
        raise store.ChimeraError("invalid_ref", "source ref (commit/tag/version) must be a non-empty string")
    if not isinstance(license_spdx, str) or not _SPDX_RE.fullmatch(license_spdx.strip()):
        raise store.ChimeraError("invalid_license", f"valid SPDX license string required, got {license_spdx!r}")
    if not isinstance(notes, str):
        raise store.ChimeraError("invalid_notes", "notes must be a string")
    store.validate_trace_subject(trace_id)

    clean_name, clean_origin, clean_ref, clean_lic = name.strip(), origin.strip(), ref.strip(), license_spdx.strip()
    store.assert_not_claude(sid, clean_name, clean_origin, clean_ref, clean_lic, notes, trace_id, field="source")

    rec_path = source_record_path(home, sid)
    snap_dir = source_files_dir(home, sid)
    with store.chimera_lock(home, f"source-{sid}"):
        if rec_path.exists() or rec_path.is_symlink():
            raise store.ChimeraError(
                "source_exists", f"source {sid!r} is already registered (immutable)", {"source_id": sid},
            )
        is_url = bool(_URL_RE.match(clean_origin))
        if not isinstance(files, (list, tuple)):
            raise store.ChimeraError("invalid_path", "files must be a list or tuple of paths")
        file_list = list(files or ())
        if not file_list and not is_url:
            orig_p = Path(clean_origin)
            try:
                ost = os.lstat(orig_p)
            except OSError as err:
                raise store.ChimeraError("missing_origin", f"Local origin path does not exist: {clean_origin}") from err
            if stat.S_ISLNK(ost.st_mode):
                raise store.ChimeraError("symlink_forbidden", f"Symlink origin forbidden: {clean_origin}")
            if not (stat.S_ISREG(ost.st_mode) or stat.S_ISDIR(ost.st_mode)):
                raise store.ChimeraError("non_regular_file", f"Non-regular origin forbidden: {clean_origin}")
            file_list = [orig_p]

        manifest: dict[str, dict[str, Any]] = {}
        try:
            if file_list:
                manifest, content_digest = store.snapshot_files(file_list, snap_dir)
            else:
                content_digest = "sha256:" + digest_of({
                    "origin": clean_origin, "ref": clean_ref, "license": clean_lic,
                })
            env = store.emit_chimera_message(
                home,
                trace_subject=trace_id,
                producer="autolab_chimera.collect",
                kind="source_collected",
                subject_id=sid,
                payload={
                    "source_id": sid, "origin": clean_origin, "ref": clean_ref,
                    "license": clean_lic, "content_digest": content_digest, "file_count": len(manifest),
                },
            )
            record: dict[str, Any] = {
                "schema": SOURCE_SCHEMA,
                "source_id": sid,
                "name": clean_name,
                "origin": clean_origin,
                "ref": clean_ref,
                "license": clean_lic,
                "notes": notes.strip(),
                "files": manifest,
                "content_digest": content_digest,
                "msg_id": env["msg_id"],
                "trace_id": env["trace_id"],
                "created_at": time.time(),
            }
            store.atomic_write_json(rec_path, record)
            return record
        except Exception:
            if snap_dir.exists() and not rec_path.exists():
                shutil.rmtree(snap_dir, ignore_errors=True)
            raise


def get_source(home: Path | str, source_id: str, *, verify_files: bool = True) -> dict[str, Any]:
    sid = store.validate_id(source_id, field="source_id")
    rec_path = source_record_path(home, sid)
    if not rec_path.exists():
        raise store.ChimeraError("unknown_source", f"source {sid!r} is not registered", {"source_id": sid})
    doc = store.read_json(rec_path)
    if (
        doc.get("schema") != SOURCE_SCHEMA
        or doc.get("source_id") != sid
        or not isinstance(doc.get("files"), dict)
        or not isinstance(doc.get("origin"), str)
        or not isinstance(doc.get("ref"), str)
        or not isinstance(doc.get("license"), str)
    ):
        raise store.ChimeraError("corrupt_source", f"invalid source record {rec_path}", {"source_id": sid})
    files_map = doc["files"]
    expected_dg = (
        "sha256:" + digest_of(files_map)
        if files_map
        else "sha256:" + digest_of({"origin": doc["origin"], "ref": doc["ref"], "license": doc["license"]})
    )
    if doc.get("content_digest") != expected_dg:
        raise store.ChimeraError(
            "snapshot_tampered", f"content_digest mismatch in source {sid!r}", {"source_id": sid},
        )
    if verify_files:
        store.verify_snapshot(files_map, source_files_dir(home, sid))
    return doc


def list_sources(home: Path | str) -> list[dict[str, Any]]:
    sdir = store.sources_dir(home)
    if not sdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(sdir.glob("*.json")):
        out.append(get_source(home, p.stem, verify_files=False))
    out.sort(key=lambda r: (float(r.get("created_at") or 0.0), str(r.get("source_id") or "")))
    return out
