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
import tempfile
import time
from pathlib import Path
from typing import Any

from autolab.digest import digest_of
from autolab.store import file_sha256

from . import guards, store

MODULE_VERSION = "1.3"
SOURCE_SCHEMA = "autolab_chimera.source.v1"
_URL_RE = re.compile(r"\A(?:https?|git\+https?|ssh|git|inline)://", re.I)
_SPDX_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 .+-]{0,79}\Z")
MAX_INLINE_FILES = 256
MAX_TOTAL_INLINE_BYTES = 16 * 1024 * 1024


def snapshot_inline_files(
    inline_files: Any, dest_dir: Path, *, max_bytes: int = store.MAX_FILE_BYTES,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Write validated inline {rel_path: utf8_text} files atomically (0o444) with SHA-256 manifest."""
    if not isinstance(inline_files, dict) or not inline_files or len(inline_files) > MAX_INLINE_FILES:
        raise store.ChimeraError(
            "invalid_inline_files", f"inline_files must be a non-empty dict (<= {MAX_INLINE_FILES} files)",
        )
    staged: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    total_bytes = 0
    for raw_rel, content in sorted(inline_files.items(), key=lambda kv: str(kv[0])):
        rel = store.check_rel_path(raw_rel)
        if rel in seen:
            raise store.ChimeraError("duplicate_file", f"Duplicate relative file path: {rel!r}")
        if not isinstance(content, str) or "\x00" in content:
            raise store.ChimeraError("invalid_inline_files", f"Inline file {rel!r} must be a UTF-8 string without NUL")
        store.assert_not_claude(rel, content, field="inline_files")
        try:
            raw = content.encode("utf-8")
        except UnicodeEncodeError as err:
            raise store.ChimeraError("invalid_inline_files", f"Inline file {rel!r} has invalid UTF-8: {err}") from err
        if len(raw) > max_bytes:
            raise store.ChimeraError("file_too_large", f"Inline file {rel!r} exceeds {max_bytes} bytes")
        total_bytes += len(raw)
        if total_bytes > MAX_TOTAL_INLINE_BYTES:
            raise store.ChimeraError("file_too_large", f"Total inline_files size exceeds {MAX_TOTAL_INLINE_BYTES} B")
        seen.add(rel)
        staged.append((rel, raw))
    dir_prefixes: set[str] = set()
    for rel in seen:
        parts = rel.split("/")
        for idx in range(1, len(parts)):
            dir_prefixes.add("/".join(parts[:idx]))
    conflict = sorted(seen & dir_prefixes)
    if conflict:
        raise store.ChimeraError(
            "path_prefix_conflict", f"Inline file/directory prefix collision: {conflict[0]!r}",
        )
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".snap-", dir=str(dest_dir.parent)))
    manifest: dict[str, dict[str, Any]] = {}
    try:
        for rel, raw in staged:
            dst = tmp_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            os.chmod(dst, 0o444)
            manifest[rel] = {"sha256": file_sha256(dst), "size": len(raw)}
        if dest_dir.exists() or dest_dir.is_symlink():
            raise store.ChimeraError("snapshot_exists", f"Snapshot target already exists: {dest_dir}")
        os.replace(tmp_dir, dest_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return manifest, "sha256:" + digest_of(manifest)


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
    inline_files: dict[str, str] | None = None,
    notes: str = "",
    trace_id: str | None = None,
    store_root: Path | str | None = None,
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

    guards.assert_no_symlink_ancestors(home, "chimera", "sources")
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
        if file_list and inline_files is not None:
            raise store.ChimeraError("invalid_files_conflict", "Specify either files or inline_files, not both")
        if not is_url:
            store.assert_not_private_home_path(home, origin, store_root=store_root)
        for fp in file_list:
            store.assert_not_private_home_path(home, fp, store_root=store_root)
        if not file_list and inline_files is None and not is_url:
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
        if file_list:
            guards.check_disk_files_not_claude(file_list)

        manifest: dict[str, dict[str, Any]] = {}
        try:
            if inline_files is not None:
                manifest, content_digest = snapshot_inline_files(inline_files, snap_dir)
            elif file_list:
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
    guards.assert_no_symlink_ancestors(home, "chimera", "sources")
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
    sdir = guards.assert_no_symlink_ancestors(home, "chimera", "sources")
    if not sdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(sdir.glob("*.json")):
        out.append(get_source(home, p.stem, verify_files=False))
    out.sort(key=lambda r: (float(r.get("created_at") or 0.0), str(r.get("source_id") or "")))
    return out
