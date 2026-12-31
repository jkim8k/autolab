"""v0.7.1 -> v0.8 home copy migration, backup/restore SHA-256 verification, index rebuild, and rollback export (A10).

MODULE_VERSION 1.0 (1.0: non-destructive copy restore, counts/hashes/decisions parity, rebuild_index, rollback export)
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from . import bootstrap, pipeline, problems

MODULE_VERSION = "1.0"
MIGRATION_SCHEMA = "autolab_p.migration_verify.v1"
ROLLBACK_SCHEMA = "autolab_p.rollback_decisions.v1"
_EXTRA_TREES = (
    "environments", "overviews", "problems", "decisions", "imports",
    "project_runs", "auto_runs", "robodojo_evals",
)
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


def _canonical_sha256(doc: Any) -> str:
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mig-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _check_source_quiescent(source_home: Path) -> None:
    """Fail closed if any experiment/home lock is currently held by an active writer."""
    lock_candidates: list[Path] = []
    if (source_home / "run.lock").is_file():
        lock_candidates.append(source_home / "run.lock")
    locks_dir = source_home / "locks"
    if locks_dir.is_dir():
        lock_candidates.extend(sorted(locks_dir.glob("*.lock")))
    for lp in lock_candidates:
        fd = os.open(str(lp), os.O_RDONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as err:
                raise MigrationError(
                    "source_active_writes",
                    f"Source home has an active write lock ({lp.name}); stop writes before migrating.",
                    {"lock": str(lp)},
                ) from err
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _copy_safe_tree(src_root: Path, dst_root: Path) -> int:
    """Copy regular files from src_root to dst_root without following symlinks outside src_root."""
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


def _restore_backup_into_dest(
    source_home: Path, backup_dir: Path, dest_home: Path, *, include_workspaces: bool,
) -> dict[str, int]:
    dest_home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(backup_dir / "autolab.sqlite", dest_home / "autolab.sqlite")
    copied_blobs = _copy_safe_tree(backup_dir / "artifacts", dest_home / "artifacts")
    extra_counts: dict[str, int] = {"artifacts": copied_blobs}
    for sub in _EXTRA_TREES:
        extra_counts[sub] = _copy_safe_tree(backup_dir / sub, dest_home / sub)
    chat_src = backup_dir / "studio_chat.jsonl"
    if chat_src.is_file() and not chat_src.is_symlink():
        shutil.copyfile(chat_src, dest_home / "studio_chat.jsonl")
        extra_counts["studio_chat"] = 1
    pool_src = source_home / "pool.yaml"
    if pool_src.is_file() and not pool_src.is_symlink():
        shutil.copyfile(pool_src, dest_home / "pool.yaml")
        extra_counts["pool_yaml"] = 1
    if include_workspaces and (source_home / "workspaces").is_dir():
        extra_counts["workspaces"] = _copy_safe_tree(source_home / "workspaces", dest_home / "workspaces")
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
    """Back up source (unmodified), restore into dest copy, cross-check counts/hashes/decisions & rebuild index."""
    src_path = Path(source_home).expanduser().resolve()
    dst_path = Path(dest_home).expanduser().resolve()
    if src_path == dst_path:
        raise MigrationError("same_path", "source and dest must be distinct directories")
    if not (src_path / "autolab.sqlite").is_file():
        raise MigrationError("missing_source_ledger", f"No autolab.sqlite found in source home: {src_path}")
    if dst_path.exists() and any(dst_path.iterdir()):
        raise MigrationError("dest_not_empty", f"Destination directory must be empty or non-existent: {dst_path}")

    _check_source_quiescent(src_path)
    src_sha_before = _sha256_file(src_path / "autolab.sqlite")
    src_pool = (src_path / "pool.yaml") if (src_path / "pool.yaml").is_file() else None
    src_lab = pipeline.PhysLab(src_path, pool=src_pool, read_only=True, allow_missing=False)
    src_snap = _collect_home_snapshot(src_lab)

    if backup_dir is None:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_ctx = (
        tempfile.TemporaryDirectory(prefix="autolab-mig-", dir=str(dst_path.parent))
        if backup_dir is None else None
    )
    try:
        if tmp_ctx is not None:
            bdir = Path(tmp_ctx.name) / "backup"
        else:
            bdir = Path(backup_dir).expanduser().resolve()
        pipeline.backup(src_lab, bdir)
        backup_ver = pipeline.verify(bdir)
        if not backup_ver.get("ok"):
            raise MigrationError("backup_verify_failed", f"Backup verification failed: {backup_ver}", backup_ver)

        restored_counts = _restore_backup_into_dest(src_path, bdir, dst_path, include_workspaces=include_workspaces)
        blobs_ok, verified_blobs, blob_issues = _verify_store_blobs_from_manifest(bdir, dst_path)

        dst_pool = (dst_path / "pool.yaml") if (dst_path / "pool.yaml").is_file() else None
        dst_lab = pipeline.PhysLab(dst_path, pool=dst_pool)
        rebuild = pipeline.rebuild_index(dst_lab)
        dst_snap = _collect_home_snapshot(dst_lab)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    src_sha_after = _sha256_file(src_path / "autolab.sqlite")
    source_unmodified = (src_sha_before == src_sha_after)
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

    report = {
        "schema": MIGRATION_SCHEMA,
        "ok": bool(source_unmodified and counts_match and hashes_match and decisions_match and index_rebuilt_ok),
        "source_home": str(src_path),
        "dest_home": str(dst_path),
        "source_ledger_sha256": src_sha_before,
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
