"""v0.7.1 -> v0.8 home copy migration, backup/restore SHA-256 verification, index rebuild, and rollback export (A10).

MODULE_VERSION 1.1 (1.0: non-destructive copy restore; 1.1: held locks, RO shadow WAL, path rewrite, manifest restore)
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from autolab_chimera import ops as chimera_ops
from . import bootstrap, pipeline, problems

MODULE_VERSION = "1.1"
MIGRATION_SCHEMA = "autolab_p.migration_verify.v1"
ROLLBACK_SCHEMA = "autolab_p.rollback_decisions.v1"
_EXTRA_TREES = (
    "environments", "overviews", "problems", "decisions", "imports",
    "project_runs", "auto_runs", "robodojo_evals", "certifications", "jobs", "messages",
)
_MANIFEST_BY_TREE = {sub: mf for sub, _, mf, _ in bootstrap._BACKUP_TREE_SPECS}
_SQLITE_TRIAD = ("autolab.sqlite", "autolab.sqlite-wal", "autolab.sqlite-shm")
_ROLLBACK_NOTE = (
    "Do not assume older AutoLab versions interpret newer v0.8 events. "
    "Keep the pre-migration v0.7.1 home untouched, export any new decisions with rollback-export, "
    "and reopen the preserved original home if rollback is required."
)


class MigrationError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_triad_hashes(home: Path) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in _SQLITE_TRIAD:
        p = home / name
        out[name] = _sha256_file(p) if p.is_file() and not p.is_symlink() else None
    return out


def _canonical_sha256(doc: Any) -> str:
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mig-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _atomic_json(path: Path, doc: dict[str, Any]) -> None:
    raw = (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_bytes(path, raw)


def _is_nested(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _safe_rel(raw_path: Any) -> str:
    if not isinstance(raw_path, str) or not raw_path or "\\" in raw_path or "\x00" in raw_path:
        raise MigrationError("unsafe_manifest_path", f"Unsafe manifest path: {raw_path!r}")
    pp = PurePosixPath(raw_path)
    if pp.is_absolute() or any(part in ("", ".", "..") for part in pp.parts):
        raise MigrationError("unsafe_manifest_path", f"Path traversal in manifest: {raw_path!r}")
    return pp.as_posix()


@contextmanager
def _hold_source_locks(source_home: Path):
    """Acquire and HOLD exclusive non-blocking locks on all source lock files across backup & snapshot."""
    candidates: list[Path] = []
    for single in (source_home / "run.lock", source_home / "auto_runs" / ".auto.lock"):
        if single.is_file() and not single.is_symlink():
            candidates.append(single)
    locks_dir = source_home / "locks"
    if locks_dir.is_dir():
        candidates.extend(sorted(p for p in locks_dir.glob("*.lock") if p.is_file() and not p.is_symlink()))
    rd_dir = source_home / "robodojo_evals"
    if rd_dir.is_dir():
        candidates.extend(sorted(p for p in rd_dir.glob("*/runner.lock") if p.is_file() and not p.is_symlink()))
    ch_dir = source_home / "chimera"
    if ch_dir.is_symlink():
        raise MigrationError("symlink_forbidden", f"Symlink chimera directory forbidden: {ch_dir}")
    ch_locks = ch_dir / ".locks"
    if ch_locks.is_symlink():
        raise MigrationError("symlink_forbidden", f"Symlink chimera locks directory forbidden: {ch_locks}")
    if ch_locks.is_dir():
        candidates.extend(sorted(p for p in ch_locks.glob("*.lock") if p.is_file() and not p.is_symlink()))
    seen: set[Path] = set()
    fds: list[int] = []
    try:
        for lp in candidates:
            res = lp.resolve()
            if res in seen:
                continue
            seen.add(res)
            fd = os.open(str(lp), os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as err:
                os.close(fd)
                raise MigrationError(
                    "source_active_writes",
                    f"Source home has an active write lock ({lp.name}); stop writes before migrating.",
                    {"lock": str(lp)},
                ) from err
            except BaseException:
                os.close(fd)
                raise
            fds.append(fd)
        yield
    finally:
        for fd in reversed(fds):
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _copy_safe_tree(src_root: Path, dst_root: Path) -> int:
    """Copy regular files from src_root to dst_root without following symlinks."""
    if not src_root.is_dir():
        return 0
    copied = 0
    for src in sorted(src_root.rglob("*")):
        if src.is_symlink() or not src.is_file():
            continue
        rel = src.relative_to(src_root)
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    return copied


def _restore_manifest_tree(backup_dir: Path, sub_name: str, dest_root: Path) -> int:
    mname = _MANIFEST_BY_TREE[sub_name]
    mpath = backup_dir / mname
    if not mpath.is_file():
        raise MigrationError("missing_manifest", f"Missing required backup manifest: {mname}")
    doc = json.loads(mpath.read_text(encoding="utf-8"))
    files = doc.get("files") or []
    src_base = (backup_dir / sub_name).resolve()
    dst_base = dest_root.resolve()
    copied = 0
    for item in files:
        rel = _safe_rel(item.get("path"))
        src = (src_base / rel).resolve()
        dst = (dst_base / rel).resolve()
        try:
            src.relative_to(src_base)
            dst.relative_to(dst_base)
        except ValueError as err:
            raise MigrationError("unsafe_manifest_path", f"Manifest path escapes root: {rel}") from err
        if (src_base / rel).is_symlink() or not src.is_file():
            raise MigrationError("missing_backup_file", f"Declared backup file missing: {sub_name}/{rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    return copied


def _restore_manifest_artifacts(backup_dir: Path, dest_home: Path) -> int:
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    copied = 0
    for item in manifest.get("artifacts") or []:
        if not item.get("included"):
            continue
        sha = str(item.get("sha256") or "")
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise MigrationError("unsafe_manifest_path", f"Invalid artifact sha256 in manifest: {sha!r}")
        src = backup_dir / "artifacts" / "sha256" / sha
        if src.is_symlink() or not src.is_file():
            raise MigrationError("missing_backup_file", f"Declared artifact blob missing: {sha}")
        dst = dest_home / "artifacts" / "sha256" / sha
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    return copied


def _restore_manifest_file(backup_dir: Path, manifest_name: str, dest_home: Path) -> int:
    mpath = backup_dir / manifest_name
    if not mpath.is_file():
        raise MigrationError("missing_manifest", f"Missing required backup manifest: {manifest_name}")
    doc = json.loads(mpath.read_text(encoding="utf-8"))
    copied = 0
    for item in doc.get("files") or []:
        rel = _safe_rel(item.get("path"))
        src = (backup_dir / rel).resolve()
        dst = (dest_home / rel).resolve()
        try:
            src.relative_to(backup_dir.resolve())
            dst.relative_to(dest_home.resolve())
        except ValueError as err:
            raise MigrationError("unsafe_manifest_path", f"Manifest path escapes root: {rel}") from err
        if (backup_dir / rel).is_symlink() or not src.is_file():
            raise MigrationError("missing_backup_file", f"Declared backup file missing: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied += 1
    return copied


def _source_ref_re(src_str: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(src_str) + r'(?=$|[/\\\s"\'`)\]},:;])')


def _rewrite_prefix_obj(obj: Any, src_str: str, dst_str: str, pat: re.Pattern[str] | None = None) -> Any:
    rx = pat or _source_ref_re(src_str)
    if isinstance(obj, str):
        return rx.sub(lambda _m: dst_str, obj)
    if isinstance(obj, list):
        return [_rewrite_prefix_obj(x, src_str, dst_str, rx) for x in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_prefix_obj(v, src_str, dst_str, rx) for k, v in obj.items()}
    return obj


def _assert_no_stale_source_ref(
    obj: Any, src_str: str, path: Path, pat: re.Pattern[str] | None = None, dst_str: str | None = None,
) -> None:
    rx = pat or _source_ref_re(src_str)
    if isinstance(obj, str):
        masked = obj.replace(dst_str, "\x00AUTOLAB_DST\x00") if dst_str else obj
        if rx.search(masked):
            raise MigrationError(
                "stale_source_home_reference",
                f"Restored file {path} still references source_home {src_str!r}: {obj!r}",
                {"path": str(path), "source_home": src_str},
            )
    elif isinstance(obj, list):
        for x in obj:
            _assert_no_stale_source_ref(x, src_str, path, rx, dst_str)
    elif isinstance(obj, dict):
        for v in obj.values():
            _assert_no_stale_source_ref(v, src_str, path, rx, dst_str)


def _rewrite_restored_home_paths(source_home: Path, dest_home: Path) -> int:
    src_str, dst_str = str(source_home.resolve()), str(dest_home.resolve())
    rx = _source_ref_re(src_str)
    rewritten = 0
    pool_p = dest_home / "pool.yaml"
    if pool_p.is_file() and not pool_p.is_symlink():
        doc = yaml.safe_load(pool_p.read_text(encoding="utf-8"))
        if doc is not None:
            new_doc = _rewrite_prefix_obj(doc, src_str, dst_str, rx)
            _assert_no_stale_source_ref(new_doc, src_str, pool_p, rx, dst_str)
            _atomic_bytes(pool_p, yaml.safe_dump(new_doc, sort_keys=False).encode("utf-8"))
            rewritten += 1
    for sub in ("problems", "jobs", "auto_runs"):
        root = dest_home / sub
        if not root.is_dir():
            continue
        for jp in sorted(root.glob("*.json")):
            if jp.is_symlink() or not jp.is_file():
                continue
            doc = json.loads(jp.read_text(encoding="utf-8"))
            new_doc = _rewrite_prefix_obj(doc, src_str, dst_str, rx)
            _assert_no_stale_source_ref(new_doc, src_str, jp, rx, dst_str)
            _atomic_json(jp, new_doc)
            rewritten += 1
    chat_p = dest_home / "studio_chat.jsonl"
    if chat_p.is_file() and not chat_p.is_symlink():
        out_lines: list[str] = []
        for raw in chat_p.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            item = json.loads(raw)
            new_item = _rewrite_prefix_obj(item, src_str, dst_str, rx)
            _assert_no_stale_source_ref(new_item, src_str, chat_p, rx, dst_str)
            out_lines.append(json.dumps(new_item, ensure_ascii=False, default=str))
        _atomic_bytes(chat_p, ("\n".join(out_lines) + ("\n" if out_lines else "")).encode("utf-8"))
        rewritten += 1
    return rewritten


def _collect_home_snapshot(lab: pipeline.PhysLab) -> dict[str, Any]:
    exps = pipeline.experiments(lab, limit=100000)
    exp_ids = sorted(str(e["exp_id"]) for e in exps)
    run_hashes: dict[str, list[dict[str, Any]]] = {}
    run_ids: list[str] = []
    for eid in exp_ids:
        tr = pipeline.trace(lab, eid)
        for r in tr.get("runs") or []:
            rid = str(r["run_id"])
            run_ids.append(rid)
            rtr = pipeline.trace(lab, rid)["run"]
            outs = sorted(
                [
                    {"path": str(f["path"]), "sha256": str(f["sha256"]), "size": int(f["size"])}
                    for f in ((rtr.get("outputs") or {}).get("files") or [])
                    if isinstance(f, dict) and f.get("path")
                ],
                key=lambda x: x["path"],
            )
            run_hashes[rid] = outs
    run_ids.sort()
    probs = pipeline.list_problems(lab)
    prob_ids = sorted(str(p["problem_id"]) for p in probs)
    dec_map: dict[str, list[dict[str, Any]]] = {}
    total_decs = 0
    for pid in prob_ids:
        decs = pipeline.list_decisions(lab, pid, include_drafts=True)
        dec_map[pid] = decs
        total_decs += len(decs)
    return {
        "exp_ids": exp_ids,
        "run_ids": run_ids,
        "run_hashes": run_hashes,
        "prob_ids": prob_ids,
        "decisions": dec_map,
        "total_decisions": total_decs,
    }


def _stage_shadow_source(src_path: Path, shadow_home: Path) -> None:
    """Copy SQLite triad and metadata trees into a shadow dir so source_home SQLite/WAL/SHM are NEVER touched."""
    shadow_home.mkdir(parents=True, exist_ok=True)
    for name in _SQLITE_TRIAD:
        sp = src_path / name
        if sp.is_file() and not sp.is_symlink():
            shutil.copyfile(sp, shadow_home / name)
    for sub in ("problems", "decisions", "certifications", "overviews", "environments"):
        _copy_safe_tree(src_path / sub, shadow_home / sub)


def _restore_backup_into_dest(
    source_home: Path, backup_dir: Path, dest_home: Path, *, include_workspaces: bool,
) -> dict[str, int]:
    dest_home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(backup_dir / "autolab.sqlite", dest_home / "autolab.sqlite")
    extra_counts: dict[str, int] = {"artifacts": _restore_manifest_artifacts(backup_dir, dest_home)}
    for sub in _EXTRA_TREES:
        extra_counts[sub] = _restore_manifest_tree(backup_dir, sub, dest_home / sub)
    extra_counts["studio_chat"] = _restore_manifest_file(backup_dir, bootstrap.CHAT_BACKUP_MANIFEST, dest_home)
    pool_src = source_home / "pool.yaml"
    if pool_src.is_file() and not pool_src.is_symlink():
        shutil.copyfile(pool_src, dest_home / "pool.yaml")
        extra_counts["pool_yaml"] = 1
    if include_workspaces and (source_home / "workspaces").is_dir():
        extra_counts["workspaces"] = _copy_safe_tree(source_home / "workspaces", dest_home / "workspaces")
    extra_counts["rewritten_path_files"] = _rewrite_restored_home_paths(source_home, dest_home)
    return extra_counts


def _verify_store_blobs_from_manifest(backup_dir: Path, dest_home: Path) -> tuple[bool, int, list[str]]:
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = manifest.get("artifacts") or []
    problems_list: list[str] = []
    verified = 0
    for item in entries:
        if not item.get("included"):
            continue
        sha = str(item["sha256"])
        size = int(item["size"])
        blob = dest_home / "artifacts" / "sha256" / sha
        if not blob.is_file() or blob.stat().st_size != size or _sha256_file(blob) != sha:
            problems_list.append(f"artifact_mismatch:{sha}")
        else:
            verified += 1
    return not problems_list, verified, problems_list


def migrate_and_verify(
    source_home: Path | str,
    dest_home: Path | str,
    *,
    backup_dir: Path | str | None = None,
    include_workspaces: bool = True,
) -> dict[str, Any]:
    """Back up source (unmodified), restore into dest copy, rewrite paths, cross-check & rebuild index."""
    src_path = Path(source_home).expanduser().resolve()
    dst_path = Path(dest_home).expanduser().resolve()
    if not src_path.is_dir():
        raise MigrationError("missing_source_dir", f"Source home is not a directory: {src_path}")
    if dst_path.exists() and (dst_path.is_symlink() or not dst_path.is_dir()):
        raise MigrationError("invalid_dest_path", f"Destination path is not a directory: {dst_path}")
    if _is_nested(src_path, dst_path):
        raise MigrationError("nested_path", f"source ({src_path}) and dest ({dst_path}) must not be equal or nested")
    if not (src_path / "autolab.sqlite").is_file():
        raise MigrationError("missing_source_ledger", f"No autolab.sqlite found in source home: {src_path}")
    if dst_path.exists() and any(dst_path.iterdir()):
        raise MigrationError("dest_not_empty", f"Destination directory must be empty or non-existent: {dst_path}")

    bdir_resolved: Path | None = None
    if backup_dir is not None:
        bdir_resolved = Path(backup_dir).expanduser().resolve()
        if bdir_resolved.exists():
            if bdir_resolved.is_symlink() or not bdir_resolved.is_dir():
                raise MigrationError("invalid_backup_dir", f"backup_dir is not a directory: {bdir_resolved}")
            if any(bdir_resolved.iterdir()):
                raise MigrationError(
                    "backup_dir_not_empty", f"backup_dir must be empty or non-existent: {bdir_resolved}",
                )
        if _is_nested(bdir_resolved, src_path) or _is_nested(bdir_resolved, dst_path):
            raise MigrationError("nested_path", f"backup_dir ({bdir_resolved}) must not be nested with source or dest")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with _hold_source_locks(src_path):
        src_triad_before = _sqlite_triad_hashes(src_path)
        src_sha_before = str(src_triad_before["autolab.sqlite"])
        src_pool = (src_path / "pool.yaml") if (src_path / "pool.yaml").is_file() else None
        with tempfile.TemporaryDirectory(prefix="autolab-mig-", dir=str(dst_path.parent)) as tmp_root:
            tmp_p = Path(tmp_root)
            shadow_home = tmp_p / "shadow_home"
            _stage_shadow_source(src_path, shadow_home)
            shadow_lab = pipeline.PhysLab(
                shadow_home, pool=src_pool, artifacts=src_path / "artifacts", read_only=True, allow_missing=False,
            )
            src_snap = _collect_home_snapshot(shadow_lab)
            bdir = bdir_resolved if bdir_resolved is not None else (tmp_p / "backup")
            if bdir.exists() and not any(bdir.iterdir()):
                bdir.rmdir()
            pipeline.core_backup(shadow_lab, bdir, with_artifacts=True)
            bootstrap.backup_extras(src_path, bdir)
            try:
                chimera_ops.backup_chimera_tree(src_path, bdir)
            except chimera_ops.store.ChimeraError as err:
                raise MigrationError("chimera_backup_failed", str(err)) from err
            backup_ver = pipeline.verify(bdir)
            if not backup_ver.get("ok"):
                raise MigrationError("backup_verify_failed", f"Backup verification failed: {backup_ver}", backup_ver)
            restored_counts = _restore_backup_into_dest(
                src_path, bdir, dst_path, include_workspaces=include_workspaces,
            )
            try:
                chimera_res = chimera_ops.restore_chimera_tree(src_path, bdir, dst_path)
            except chimera_ops.store.ChimeraError as err:
                raise MigrationError("chimera_restore_failed", str(err)) from err
            restored_counts["chimera"] = int(chimera_res.get("restored_files", 0))
            blobs_ok, verified_blobs, blob_issues = _verify_store_blobs_from_manifest(bdir, dst_path)
        src_triad_after = _sqlite_triad_hashes(src_path)

    dst_pool = (dst_path / "pool.yaml") if (dst_path / "pool.yaml").is_file() else None
    dst_lab = pipeline.PhysLab(dst_path, pool=dst_pool)
    rebuild = pipeline.rebuild_index(dst_lab)
    dst_snap = _collect_home_snapshot(dst_lab)

    source_unmodified = (src_triad_before == src_triad_after)
    counts_match = (
        src_snap["exp_ids"] == dst_snap["exp_ids"]
        and src_snap["run_ids"] == dst_snap["run_ids"]
        and src_snap["prob_ids"] == dst_snap["prob_ids"]
    )
    hashes_match = blobs_ok and (src_snap["run_hashes"] == dst_snap["run_hashes"])
    decisions_match = (src_snap["decisions"] == dst_snap["decisions"])
    index_rebuilt_ok = (
        int(rebuild.get("rebuilt_runs", -1)) == len(dst_snap["run_ids"])
        and int(rebuild.get("incomplete_runs", 1)) == 0
    )

    chimera_ok = bool(chimera_res.get("verified_ok", True))
    report = {
        "schema": MIGRATION_SCHEMA,
        "ok": bool(
            source_unmodified and counts_match and hashes_match and decisions_match
            and index_rebuilt_ok and chimera_ok
        ),
        "source_home": str(src_path),
        "dest_home": str(dst_path),
        "source_ledger_sha256": src_sha_before,
        "source_sqlite_triad_before": src_triad_before,
        "source_sqlite_triad_after": src_triad_after,
        "dest_ledger_sha256": _sha256_file(dst_path / "autolab.sqlite"),
        "source_unmodified": source_unmodified,
        "counts_match": counts_match,
        "hashes_match": hashes_match,
        "decisions_match": decisions_match,
        "index_rebuilt_ok": index_rebuilt_ok,
        "counts": {
            "experiments": len(dst_snap["exp_ids"]),
            "runs": len(dst_snap["run_ids"]),
            "problems": len(dst_snap["prob_ids"]),
            "decisions": dst_snap["total_decisions"],
            "verified_store_blobs": verified_blobs,
        },
        "restored_files": restored_counts,
        "chimera": chimera_res,
        "backup_verified": bool(backup_ver.get("ok")),
        "index_rebuild": rebuild,
        "blob_issues": blob_issues,
        "older_versions_do_not_parse_newer_events": True,
        "rollback_guidance": _ROLLBACK_NOTE,
    }
    if not report["ok"]:
        raise MigrationError("migration_verification_failed", "Migrated copy failed parity checks", report)
    return report


def export_rollback_decisions(
    home: Path | str,
    out_path: Path | str,
    *,
    problem_id: str | None = None,
    since_ts: float | None = None,
) -> dict[str, Any]:
    """Export human decisions from a migrated home to a portable JSON file before reopening a preserved old ledger."""
    home_path = Path(home).expanduser().resolve()
    out_file = Path(out_path).expanduser().resolve()
    lab = pipeline.PhysLab(home_path, read_only=True, allow_missing=True)
    probs = pipeline.list_problems(lab)
    if problem_id is not None:
        probs = [p for p in probs if p["problem_id"] == problem_id]
        if not probs and problems.load_problem_record(home_path, problem_id) is None:
            raise MigrationError("unknown_problem", f"Problem not found in {home_path}: {problem_id}")

    exported: list[dict[str, Any]] = []
    baselines: dict[str, str | None] = {}
    for p in probs:
        pid = p["problem_id"]
        baselines[pid] = p.get("approved_baseline")
        for dec in pipeline.list_decisions(lab, pid, include_drafts=False):
            if since_ts is not None and float(dec.get("ts") or 0.0) < float(since_ts):
                continue
            exported.append(dec)

    body = {
        "schema": ROLLBACK_SCHEMA,
        "source_home": str(home_path),
        "exported_at": time.time(),
        "problem_filter": problem_id,
        "since_ts": since_ts,
        "approved_baselines": baselines,
        "decision_count": len(exported),
        "decisions": exported,
        "older_versions_do_not_parse_newer_events": True,
        "note": _ROLLBACK_NOTE,
    }
    doc = {**body, "export_digest": _canonical_sha256(body)}
    _atomic_json(out_file, doc)
    return {
        "schema": ROLLBACK_SCHEMA,
        "out": str(out_file),
        "decision_count": len(exported),
        "problem_count": len(baselines),
        "export_digest": doc["export_digest"],
        "older_versions_do_not_parse_newer_events": True,
        "note": _ROLLBACK_NOTE,
    }


def verify_preserved_original(
    source_home: Path | str, *, expected_ledger_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify a preserved pre-migration home opens cleanly read-only for rollback."""
    src_path = Path(source_home).expanduser().resolve()
    db = src_path / "autolab.sqlite"
    if not db.is_file():
        raise MigrationError("missing_source_ledger", f"Preserved ledger not found: {db}")
    actual_sha = _sha256_file(db)
    if expected_ledger_sha256 and actual_sha != expected_ledger_sha256:
        raise MigrationError(
            "source_ledger_changed",
            f"Preserved ledger SHA-256 changed ({actual_sha} != {expected_ledger_sha256})",
        )
    lab = pipeline.PhysLab(src_path, read_only=True, allow_missing=False)
    exps = pipeline.experiments(lab, limit=100000)
    probs = pipeline.list_problems(lab)
    return {
        "ok": True,
        "source_home": str(src_path),
        "ledger_sha256": actual_sha,
        "experiments": len(exps),
        "problems": len(probs),
        "backup_tree_schemas": [x[1] for x in bootstrap._BACKUP_TREE_SPECS],
    }


def register_cli(subparsers: Any) -> None:
    pm = subparsers.add_parser(
        "migrate-verify",
        help="back up source home (unmodified), restore into dest copy, verify counts/hashes/decisions & rebuild index",
    )
    pm.add_argument("--source", required=True, help="existing (e.g. v0.7.1) home directory (writes stopped)")
    pm.add_argument("--dest", required=True, help="empty destination directory for the migrated copy")
    pm.add_argument("--backup-dir", dest="backup_dir", help="optional path to keep the intermediate verified backup")
    pm.add_argument("--no-workspaces", action="store_true", help="skip copying workspaces/ directory")

    pr = subparsers.add_parser(
        "rollback-export",
        help="export human decisions from a migrated copy to standalone JSON before reopening the preserved old ledger",
    )
    pr.add_argument("--home", dest="export_home", required=True, help="migrated home to export decisions from")
    pr.add_argument("--out", required=True, help="output JSON path for exported decisions")
    pr.add_argument("--problem", dest="problem_id", help="optional problem_id filter")
    pr.add_argument("--since-ts", dest="since_ts", type=float, help="optional Unix timestamp lower bound")


def dispatch_cli(args: Any) -> dict[str, Any]:
    if args.command == "migrate-verify":
        return migrate_and_verify(
            args.source, args.dest, backup_dir=args.backup_dir, include_workspaces=not args.no_workspaces,
        )
    return export_rollback_decisions(
        args.export_home, args.out, problem_id=args.problem_id, since_ts=args.since_ts,
    )
