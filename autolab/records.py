"""Record preservation: consistent backup, verified restore to a new path, and run comparison."""

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .composition import canonical, digest_bytes
from .local_runs import LocalRuns, RunError

SCHEMA = "autolab.backup.v2"
# v1 backups (before the mock GPU lane) hold no mode or lease binding and stay restorable.
SCHEMAS = ("autolab.backup.v1", SCHEMA)
# access.sqlite carries the caller policy: a restored work directory stays enforced with the same grants.
STORES = ("runs.sqlite", "worker.sqlite", "room.sqlite", "lane.sqlite", "mock-worker.sqlite", "access.sqlite")
V1_KEYS = ("run_id", "study", "slot", "composition_digest", "evidence_digest", "verdict_id", "integrity")
MANIFEST = "manifest.json"
MAX_MEMBER = 1 << 30


def _snapshot_all(work_dir, staging):
    """Copy every store at one point in time and return the names copied.

    Stores are locked with BEGIN IMMEDIATE as they are found. The set is re-read while the
    locks are held until every existing store is locked; that moment is the backup's point
    in time. A store absent then held no committed data before it, and anything written to a
    store created later is after the point. Readers continue; writers wait within SQLite's
    timeout until the copies are taken.
    """
    locks = {}
    try:
        while True:
            present = [name for name in STORES if (work_dir / name).is_file()]
            missing = [name for name in present if name not in locks]
            if not missing:
                break
            for name in missing:
                lock = sqlite3.connect(work_dir / name, timeout=10, isolation_level=None)
                locks[name] = lock
                lock.execute("BEGIN IMMEDIATE")
        names = [name for name in STORES if name in locks]
        for name in names:
            # A separate reader can copy while the lock holders keep every writer out.
            with closing(sqlite3.connect(f"{(work_dir / name).resolve().as_uri()}?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(staging / name)) as target:
                source.backup(target)
        return names
    finally:
        for lock in locks.values():
            if lock.in_transaction:
                lock.execute("ROLLBACK")
            lock.close()


def _publish_file(partial, out):
    # link() is atomic and fails on an existing path, so a file created meanwhile is never replaced.
    try:
        os.link(partial, out)
    except FileExistsError as error:
        raise RunError("backup target already exists") from error


def _check_stores(directory):
    """Cross-store relations that hold at every committed point in time."""
    runs = directory / "runs.sqlite"
    with closing(sqlite3.connect(f"{runs.resolve().as_uri()}?mode=ro", uri=True)) as db:
        known = {row[0] for row in db.execute("SELECT id FROM runs")}
        reports = {row[0]: json.loads(row[1]) for row in db.execute("SELECT id, runner FROM runs WHERE runner IS NOT NULL")}
        spec = {row[0]: json.loads(row[1])["composition_digest"]
                for row in db.execute("SELECT id, spec FROM runs WHERE runner IS NOT NULL")}
        try:
            modes = {row[0]: row[1] for row in db.execute("SELECT run_id, mode FROM run_modes")}
        except sqlite3.OperationalError:
            modes = {}
    started = {run_id: digest for run_id, digest in spec.items() if modes.get(run_id, "cpu") == "cpu"}
    mocked = {run_id: reports[run_id] for run_id in spec if modes.get(run_id, "cpu") == "mock"}
    _check_mock(directory, known, modes, mocked, spec)
    for name, query in (("worker.sqlite", "SELECT run_id, digest FROM invocations"),
                        ("room.sqlite", "SELECT DISTINCT run_id, NULL FROM messages")):
        path = directory / name
        if not path.is_file():
            if name == "worker.sqlite" and started:
                raise RunError("stores are not from one point in time: worker store is missing")
            continue
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            try:
                rows = db.execute(query).fetchall()
            except sqlite3.OperationalError:
                rows = []
        unknown = sorted({run_id for run_id, _ in rows} - known)
        if unknown:
            raise RunError(f"stores are not from one point in time: {name} has runs absent from runs.sqlite")
        if name == "worker.sqlite":
            invoked = dict(rows)
            if any(invoked.get(run_id) != digest for run_id, digest in started.items()):
                raise RunError("stores are not from one point in time: a started run has no matching worker record")


def _rows(path, query):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        try:
            return db.execute(query).fetchall()
        except sqlite3.OperationalError:
            return []


def _check_mock(directory, known, modes, mocked, spec):
    """Mock-lane stores: every row names a known run, and a started mock run is bound end to end.

    A mock run whose runner is recorded must have the mock worker's report for that attempt,
    written under the same fence, and its lease completed with that attempt and fence.
    """
    lane = _rows(directory / "lane.sqlite", "SELECT run_id, attempt, fence, slot_id, state FROM leases")
    approvals = _rows(directory / "lane.sqlite", "SELECT run_id FROM approvals")
    written = _rows(directory / "mock-worker.sqlite", "SELECT run_id, attempt, fence, digest FROM reports")
    for name, rows in (("lane.sqlite", (lane or []) + [(row[0],) for row in approvals or []]),
                       ("mock-worker.sqlite", written or [])):
        foreign = sorted({row[0] for row in rows} - known)
        if foreign:
            raise RunError(f"stores are not from one point in time: {name} has runs absent from runs.sqlite")
        if any(modes.get(row[0], "cpu") != "mock" for row in rows):
            raise RunError(f"{name} holds a run that is not bound to the mock lane")
    if not mocked:
        return
    if lane is None or written is None:
        raise RunError("stores are not from one point in time: mock lane store is missing")
    completed = {(row[0], row[1], row[2], row[3]) for row in lane if row[4] == "completed"}
    reported = {(row[0], row[1], row[2]): row[3] for row in written}
    for run_id, runner in mocked.items():
        key = (run_id, runner.get("attempt"), runner.get("fence"))
        if reported.get(key) != spec[run_id] or key + (runner.get("slot"),) not in completed:
            raise RunError("stores are not from one point in time: a mock run has no matching lease and report")


def _run_records(database):
    runs = LocalRuns(database, read_only=True)
    records = []
    for view in reversed(runs.list_views()):
        audit = runs.audit(view["run_id"])
        record = {key: audit[key] for key in V1_KEYS}
        mode, adapter = runs.mode(view["run_id"])
        runner = view["runner"] or {}
        binding = ({key: runner.get(key) for key in ("slot", "attempt", "fence")}
                   if mode == "mock" and view["runner"] else None)
        records.append({**record, "mode": mode, "adapter": adapter, "lease": binding})
    return records


def _manifest_digest(body):
    return digest_bytes(canonical(body))


def backup(work_dir, out):
    """Write one tar holding consistent copies of the stores and a manifest of every run's identifiers."""
    work_dir, out = Path(work_dir), Path(out)
    if not (work_dir / "runs.sqlite").is_file():
        raise RunError("run database does not exist")
    if out.exists():
        raise RunError("backup target already exists")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".autolab-backup-") as staging:
        staging = Path(staging)
        names = _snapshot_all(work_dir, staging)
        _check_stores(staging)
        files = []
        for name in names:
            data = (staging / name).read_bytes()
            files.append({"name": name, "sha256": digest_bytes(data), "size": len(data)})
        body = {"schema": SCHEMA, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "files": files, "runs": _run_records(staging / "runs.sqlite")}
        manifest = {**body, "manifest_digest": _manifest_digest(body)}
        partial = staging / "backup.tar"
        with tarfile.open(partial, "w", format=tarfile.PAX_FORMAT) as archive:
            for name, data in [(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))] + \
                    [(item["name"], (staging / item["name"]).read_bytes()) for item in files]:
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(data), 0o600, 0
                archive.addfile(info, io.BytesIO(data))
        _publish_file(partial, out)
    return {"backup": str(out), "sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
            "manifest_digest": manifest["manifest_digest"], "runs": len(manifest["runs"]),
            "files": [item["name"] for item in files]}


def _read_members(path):
    allowed = set(STORES) | {MANIFEST}
    members = {}
    try:
        with tarfile.open(path, "r:") as archive:
            for info in archive:
                if not info.isfile() or info.name not in allowed or info.name in members or info.size > MAX_MEMBER:
                    raise RunError(f"backup contains an unexpected entry: {info.name}")
                members[info.name] = archive.extractfile(info).read()
    except (tarfile.TarError, OSError) as error:
        raise RunError("backup is not a readable archive") from error
    if MANIFEST not in members:
        raise RunError("backup manifest is missing")
    try:
        manifest = json.loads(members[MANIFEST])
        body = {key: value for key, value in manifest.items() if key != "manifest_digest"}
        if manifest.get("schema") not in SCHEMAS or manifest.get("manifest_digest") != _manifest_digest(body):
            raise RunError("backup manifest digest does not match")
    except (ValueError, AttributeError, TypeError) as error:
        raise RunError("backup manifest is invalid") from error
    listed = {item["name"]: item for item in manifest["files"]}
    if set(listed) != set(members) - {MANIFEST} or "runs.sqlite" not in listed:
        raise RunError("backup files do not match the manifest")
    for name, item in listed.items():
        data = members[name]
        if len(data) != item["size"] or digest_bytes(data) != item["sha256"]:
            raise RunError(f"backup file changed: {name}")
    return manifest, members


def verify_backup(path):
    manifest, members = _read_members(Path(path))
    with tempfile.TemporaryDirectory(prefix=".autolab-verify-") as staging:
        staging = Path(staging)
        for name, data in members.items():
            if name != MANIFEST:
                (staging / name).write_bytes(data)
        _check_runs(staging, manifest)
    return {"manifest_digest": manifest["manifest_digest"], "runs": len(manifest["runs"]), "state": "verified"}


def _check_runs(directory, manifest):
    _check_stores(directory)
    found = _run_records(directory / "runs.sqlite")
    compared = found if manifest["schema"] == SCHEMA else [{key: r[key] for key in V1_KEYS} for r in found]
    if compared != manifest["runs"]:
        raise RunError("restored run, evidence or verdict identifiers differ from the manifest")
    failed = [record["run_id"] for record in found if record["integrity"] == "failed"]
    if failed:
        raise RunError("restored records fail their audit: " + ", ".join(failed))
    return found


def restore(path, work_dir):
    """Restore into a new directory only after the archive, the stores and every run audit verify."""
    work_dir = Path(work_dir)
    if work_dir.exists():
        raise RunError("restore target already exists")
    manifest, members = _read_members(Path(path))
    work_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=work_dir.parent, prefix=f".{work_dir.name}.restoring-"))
    try:
        for name, data in members.items():
            if name != MANIFEST:
                (staging / name).write_bytes(data)
        runs = _check_runs(staging, manifest)
        _publish(staging, work_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {"restored": str(work_dir), "manifest_digest": manifest["manifest_digest"], "runs": runs}


def _claim(work_dir):
    # mkdir is atomic and never replaces: a directory created by anyone else makes this fail.
    try:
        os.mkdir(work_dir)
    except FileExistsError as error:
        raise RunError("restore target already exists") from error


def _publish(staging, work_dir):
    """Move verified files into a target this call created; never rename over an existing path."""
    _claim(work_dir)
    try:
        for path in sorted(staging.iterdir()):
            os.link(path, work_dir / path.name)
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def compare(runs, first, second):
    """Which pinned modules, case files and identifiers differ between two runs."""
    def side(run_id):
        spec = runs.spec(run_id)
        view = runs.view(run_id)
        return spec, {"run_id": run_id, "study": view["study"], "slot": view["slot"],
                      "recipe_id": spec["recipe_id"], "composition_digest": spec["composition_digest"],
                      "evidence_digest": view["evidence_digest"],
                      "verdict_id": (view["verdict"] or {}).get("verdict_id"),
                      "official": (view["verdict"] or {}).get("official")}

    spec_a, a = side(first)
    spec_b, b = side(second)

    def pin(module):
        return None if module is None else {"ref": module["ref"], "interface_version": module["interface_version"],
                                            "sha256": module["artifact"]["sha256"]}

    modules = [{"role": role, "a": pin(spec_a["modules"].get(role)), "b": pin(spec_b["modules"].get(role))}
               for role in sorted(set(spec_a["modules"]) | set(spec_b["modules"]))]
    case = [{"name": name, "a": (spec_a["case"].get(name) or {}).get("sha256"),
             "b": (spec_b["case"].get(name) or {}).get("sha256")} for name in ("scenario", "task", "intervention")]
    for row in modules + case:
        row["changed"] = row["a"] != row["b"]
    return {"schema": "autolab.compare.v1", "a": a, "b": b,
            "same_composition": a["composition_digest"] == b["composition_digest"],
            "modules": modules, "case": case,
            "execution": {"a": spec_a["execution"], "b": spec_b["execution"],
                          "changed": spec_a["execution"] != spec_b["execution"]}}
