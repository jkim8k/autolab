"""Stage 2 (Decompose): Extract versioned slot components (<slot>:<name>@<ver>) with contract & static gates.

INPUT : (home, slot, name, version, source_id, entrypoint, files, contract) or component YAML spec
OUTPUT: Immutable autolab_chimera.component.v1 record + verified snapshot + component_decomposed envelope
MODULE_VERSION 1.1
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from autolab.digest import digest_of
from autolab.store import file_sha256

from . import collect, guards, store

MODULE_VERSION = "1.3"
COMPONENT_SCHEMA = "autolab_chimera.component.v1"
_CONTRACT_KEYS = ("inputs", "outputs", "required_params", "forbidden_imports")


def component_record_path(home: Path | str, slot: str, name: str, version: int) -> Path:
    return store.components_dir(home) / f"{store.safe_pin_slug(slot, name, version)}.json"


def component_files_dir(home: Path | str, slot: str, name: str, version: int) -> Path:
    return store.components_dir(home) / f"{store.safe_pin_slug(slot, name, version)}_files"


def _normalize_contract(raw: dict[str, Any] | None) -> dict[str, list[str]]:
    if raw is None:
        return {k: [] for k in _CONTRACT_KEYS}
    if not isinstance(raw, dict):
        raise store.ChimeraError("invalid_contract", "contract must be a mapping")
    unknown = sorted(set(raw) - set(_CONTRACT_KEYS))
    if unknown:
        raise store.ChimeraError("invalid_contract", f"unknown contract fields: {unknown}")
    out: dict[str, list[str]] = {}
    for k in _CONTRACT_KEYS:
        val = raw.get(k, [])
        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
            raise store.ChimeraError("invalid_contract", f"contract.{k} must be a list of non-empty strings")
        out[k] = [x.strip() for x in val]
    return out


def _read_py_texts(snap_dir: Path, files_map: dict[str, dict[str, Any]]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for rel in sorted(files_map):
        if rel.endswith(".py"):
            try:
                texts[rel] = (snap_dir / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as err:
                raise store.ChimeraError("unreadable_python", f"Cannot read UTF-8 Python file {rel}: {err}") from err
    return texts


def _snapshot_from_source_files(
    home: Path | str,
    src_rec: dict[str, Any],
    source_files: Any,
    dest_dir: Path,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Extract selected relative files directly from an already-collected immutable source snapshot."""
    if not isinstance(source_files, (list, tuple)) or not source_files:
        raise store.ChimeraError(
            "invalid_source_files", "source_files must be a non-empty list of relative file paths",
        )
    source_id = src_rec["source_id"]
    src_manifest = src_rec.get("files") or {}
    src_dir = collect.source_files_dir(home, source_id)
    if not src_manifest or src_dir.is_symlink() or not src_dir.is_dir():
        raise store.ChimeraError(
            "missing_source_file",
            f"Source {source_id!r} has no stored snapshot files to extract from",
            {"source_id": source_id, "available_files": sorted(src_manifest)},
        )
    src_root = src_dir.resolve()
    selected: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for raw_rel in source_files:
        rel = store.check_rel_path(raw_rel)
        if rel in seen:
            raise store.ChimeraError("duplicate_file", f"Duplicate relative source_files entry: {rel!r}")
        if rel not in src_manifest:
            raise store.ChimeraError(
                "missing_source_file",
                f"File {rel!r} is not in source {source_id!r} snapshot (available: {sorted(src_manifest)})",
                {"source_id": source_id, "path": rel, "available_files": sorted(src_manifest)},
            )
        src_fp = src_dir / rel
        try:
            fst = os.lstat(src_fp)
        except OSError as err:
            raise store.ChimeraError("missing_source_file", f"Snapshot file missing on disk: {rel}") from err
        if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
            raise store.ChimeraError("symlink_forbidden", f"Non-regular or symlink file in source snapshot: {rel}")
        try:
            src_fp.resolve().relative_to(src_root)
        except ValueError as err:
            raise store.ChimeraError("invalid_path", f"Source snapshot path escapes root: {rel}") from err
        seen.add(rel)
        selected.append((rel, src_fp))

    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict[str, Any]] = {}
    for rel, src_fp in sorted(selected, key=lambda pair: pair[0]):
        dst = dest_dir / rel
        store.copy_regular_bounded(src_fp, dst)
        os.chmod(dst, 0o444)
        manifest[rel] = {"sha256": file_sha256(dst), "size": dst.stat().st_size}
    return manifest, "sha256:" + digest_of(manifest)


def decompose_component(
    home: Path | str,
    *,
    slot: str,
    name: str,
    version: int,
    source_id: str,
    entrypoint: str,
    files: list[Path | str] | tuple[Path | str, ...] = (),
    inline_files: dict[str, str] | None = None,
    source_files: list[str] | tuple[str, ...] | None = None,
    contract: dict[str, Any] | None = None,
    notes: str = "",
    trace_id: str | None = None,
    store_root: Path | str | None = None,
) -> dict[str, Any]:
    """Decompose and register a verified immutable component pin (<slot>:<name>@<version>)."""
    guards.assert_no_symlink_ancestors(home, "chimera", "components")
    sl = store.validate_slot(slot)
    nm = store.validate_comp_name(name)
    ver = store.validate_version(version)
    pin = f"{sl}:{nm}@{ver}"
    if not isinstance(files, (list, tuple)):
        raise store.ChimeraError("invalid_path", "files must be a list or tuple of paths")
    file_list = list(files or ())
    mode_count = int(bool(file_list)) + int(inline_files is not None) + int(source_files is not None)
    if mode_count > 1:
        raise store.ChimeraError(
            "invalid_files_conflict", "Specify exactly one of files, inline_files, or source_files",
        )
    if mode_count == 0:
        raise store.ChimeraError(
            "missing_files", "component decomposition requires files, inline_files, or source_files",
        )
    for fp in file_list:
        store.assert_not_private_home_path(home, fp, store_root=store_root)
    if file_list:
        guards.check_disk_files_not_claude(file_list)
    if not isinstance(notes, str):
        raise store.ChimeraError("invalid_notes", "notes must be a string")
    norm_contract = _normalize_contract(contract)
    store.assert_not_claude(
        sl, nm, source_id, entrypoint, source_files or (), norm_contract, notes, trace_id, field="component",
    )

    src_rec = collect.get_source(home, source_id, verify_files=True)
    eff_trace = trace_id or src_rec.get("trace_id")
    store.validate_trace_subject(eff_trace)
    slug = store.safe_pin_slug(sl, nm, ver)
    rec_path = component_record_path(home, sl, nm, ver)
    snap_dir = component_files_dir(home, sl, nm, ver)

    with store.chimera_lock(home, f"comp-{slug}"):
        if rec_path.exists() or rec_path.is_symlink():
            raise store.ChimeraError("component_exists", f"component {pin!r} already exists (immutable)", {"pin": pin})

        store.components_dir(home).mkdir(parents=True, exist_ok=True)
        stage_parent = Path(tempfile.mkdtemp(prefix=".comp-stage-", dir=str(store.components_dir(home))))
        stage_files = stage_parent / "files"
        try:
            if inline_files is not None:
                manifest, content_digest = collect.snapshot_inline_files(inline_files, stage_files)
            elif source_files is not None:
                manifest, content_digest = _snapshot_from_source_files(home, src_rec, source_files, stage_files)
            else:
                manifest, content_digest = store.snapshot_files(file_list, stage_files)
            py_texts = _read_py_texts(stage_files, manifest)
            store.check_python_files(py_texts, forbidden_imports=tuple(norm_contract["forbidden_imports"]))
            ep_file, ep_sym = store.verify_entrypoint(
                py_texts, entrypoint, required_params=tuple(norm_contract["required_params"]),
            )
            if snap_dir.exists() or snap_dir.is_symlink():
                raise store.ChimeraError("component_exists", f"component files dir already exists: {snap_dir}")
            stage_files.replace(snap_dir)
            env = store.emit_chimera_message(
                home,
                trace_subject=eff_trace,
                producer="autolab_chimera.components",
                kind="component_decomposed",
                subject_id=pin,
                payload={
                    "pin": pin, "slot": sl, "name": nm, "version": ver,
                    "derived_from": src_rec["source_id"], "source_digest": src_rec["content_digest"],
                    "entrypoint": f"{ep_file}:{ep_sym}", "content_digest": content_digest,
                },
                parent_msg_id=src_rec.get("msg_id"),
            )
            record: dict[str, Any] = {
                "schema": COMPONENT_SCHEMA,
                "pin": pin,
                "slot": sl,
                "name": nm,
                "version": ver,
                "derived_from": src_rec["source_id"],
                "source_digest": src_rec["content_digest"],
                "license": src_rec["license"],
                "entrypoint": f"{ep_file}:{ep_sym}",
                "contract": norm_contract,
                "files": manifest,
                "content_digest": content_digest,
                "notes": notes.strip(),
                "msg_id": env["msg_id"],
                "parent_msg_id": env["parent_msg_id"],
                "trace_id": env["trace_id"],
                "created_at": time.time(),
            }
            store.atomic_write_json(rec_path, record)
            return record
        except Exception:
            if snap_dir.exists() and not rec_path.exists():
                shutil.rmtree(snap_dir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(stage_parent, ignore_errors=True)


def decompose_from_spec(
    home: Path | str, spec_path: Path | str, *, trace_id: str | None = None, store_root: Path | str | None = None,
) -> dict[str, Any]:
    if not isinstance(spec_path, (str, Path)) or "\x00" in str(spec_path):
        raise store.ChimeraError("invalid_spec", f"invalid spec path: {spec_path!r}")
    store.assert_not_private_home_path(home, spec_path, store_root=store_root)
    sp = Path(spec_path)
    if sp.is_symlink() or not sp.is_file():
        raise store.ChimeraError("missing_spec", f"component spec not found: {sp}")
    try:
        doc = yaml.safe_load(sp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as err:
        raise store.ChimeraError("invalid_spec", f"unreadable component spec {sp}: {err}") from err
    if not isinstance(doc, dict):
        raise store.ChimeraError("invalid_spec", f"component spec {sp} must be a YAML mapping")
    base_dir = sp.parent
    raw_files = doc.get("files")
    raw_source_files = doc.get("source_files")
    if raw_files is not None and raw_source_files is not None:
        raise store.ChimeraError("invalid_files_conflict", "component spec cannot set both 'files' and 'source_files'")
    resolved: list[str] = []
    if raw_source_files is not None:
        if not isinstance(raw_source_files, list) or not raw_source_files:
            raise store.ChimeraError("invalid_spec", "component spec 'source_files' must be a non-empty list")
    else:
        if not isinstance(raw_files, list) or not raw_files:
            raise store.ChimeraError("invalid_spec", "component spec requires non-empty 'files' or 'source_files' list")
        for f in raw_files:
            if not isinstance(f, str) or not f.strip() or "\x00" in f:
                raise store.ChimeraError("invalid_spec", f"component spec file entry must be a string, got {f!r}")
            resolved.append(str(Path(f) if Path(f).is_absolute() else (base_dir / f)))
    raw_notes = doc.get("notes", "")
    if raw_notes is None:
        raw_notes = ""
    if not isinstance(raw_notes, str):
        raise store.ChimeraError("invalid_notes", "component spec 'notes' must be a string")
    return decompose_component(
        home,
        slot=doc.get("slot"),
        name=doc.get("name"),
        version=doc.get("version"),
        source_id=doc.get("derived_from") or doc.get("source"),
        entrypoint=doc.get("entrypoint"),
        files=resolved,
        source_files=raw_source_files,
        contract=doc.get("contract"),
        notes=raw_notes,
        trace_id=trace_id or doc.get("trace_id"),
        store_root=store_root,
    )


def get_component(home: Path | str, pin: str, *, verify_files: bool = True) -> dict[str, Any]:
    guards.assert_no_symlink_ancestors(home, "chimera", "components")
    sl, nm, ver = store.parse_pin(pin)
    rec_path = component_record_path(home, sl, nm, ver)
    if not rec_path.exists():
        raise store.ChimeraError("unknown_component", f"component {pin!r} is not registered", {"pin": pin})
    doc = store.read_json(rec_path)
    expected_pin = f"{sl}:{nm}@{ver}"
    guards.validate_component_record(doc, expected_pin, rec_path)
    files_map = doc["files"]
    if doc.get("content_digest") != "sha256:" + digest_of(files_map):
        raise store.ChimeraError(
            "snapshot_tampered", f"content_digest mismatch in component {expected_pin!r}", {"pin": expected_pin},
        )
    if verify_files:
        store.verify_snapshot(files_map, component_files_dir(home, sl, nm, ver))
    return doc


def list_components(home: Path | str, *, slot: str | None = None) -> list[dict[str, Any]]:
    want_slot = store.validate_slot(slot) if slot is not None else None
    cdir = guards.assert_no_symlink_ancestors(home, "chimera", "components")
    if not cdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(cdir.glob("*.json")):
        doc = store.read_json(p)
        if doc.get("schema") != COMPONENT_SCHEMA:
            continue
        if want_slot is None or doc.get("slot") == want_slot:
            out.append(doc)
    out.sort(key=lambda r: (str(r.get("slot") or ""), str(r.get("name") or ""), int(r.get("version") or 0)))
    return out
