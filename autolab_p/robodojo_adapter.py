"""External RoboDojo episode execution, single-runner flock crash recovery, and CLI surface (A09).

MODULE_VERSION 1.1 (1.0: flock single-runner resume; 1.1: eval_id_exists, qdoc freeze/spec digest, killpg, elapsed)
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import pipeline, problems
from .robodojo_spec import (
    ADAPTER_SCHEMA,
    ADAPTER_STATUS,
    PARITY_SCHEMA,
    VERIFIED_ON_OFFICIAL_ENV,
    RobodojoError,
    check_robodojo_adapter,
    compare_robodojo_parity,
    compute_episode_aggregates,
    load_spec,
    spec_digest,
    verification_scope,
)

MODULE_VERSION = "1.1"
RUN_SCHEMA = "autolab_p.robodojo_run.v1"
QUEUE_SCHEMA = "autolab_p.robodojo_queue.v1"
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")

__all__ = [
    "ADAPTER_SCHEMA", "ADAPTER_STATUS", "PARITY_SCHEMA", "RUN_SCHEMA", "QUEUE_SCHEMA",
    "VERIFIED_ON_OFFICIAL_ENV", "RobodojoError", "RobodojoResumeQueue",
    "check_robodojo_adapter", "compare_robodojo_parity", "compute_episode_aggregates",
    "verification_scope", "evals_dir", "run_robodojo_episodes", "list_robodojo_evals",
    "register_cli", "dispatch_cli",
]


def evals_dir(home: Path | str) -> Path:
    return Path(home) / "robodojo_evals"


def _atomic_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".rd-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if proc.poll() is None:
        proc.wait()


class RobodojoResumeQueue:
    """Shared episode queue with flock single-runner reassignment lock (0 duplicates, 0 drops across SIGKILL)."""

    def __init__(self, home: Path | str, eval_id: str) -> None:
        if not isinstance(eval_id, str) or not _ID_RE.fullmatch(eval_id):
            raise RobodojoError("invalid_eval_id", f"invalid eval_id: {eval_id!r}")
        self.eval_id = eval_id
        self.root = evals_dir(home) / eval_id
        self.queue_path = self.root / "queue.json"
        self.lock_path = self.root / "runner.lock"
        self.episodes_dir = self.root / "episodes"
        self._lock_fd: int | None = None

    def acquire_runner_lock(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            os.close(fd)
            raise RobodojoError(
                "runner_lock_busy",
                f"Another RoboDojo runner already holds the single-runner reassignment lock for {self.eval_id}",
                {"eval_id": self.eval_id, "lock_path": str(self.lock_path)},
            ) from err
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._lock_fd = fd

    def release_runner_lock(self) -> None:
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self._lock_fd)
                self._lock_fd = None

    def __enter__(self) -> RobodojoResumeQueue:
        self.acquire_runner_lock()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release_runner_lock()

    def load_or_init(self, spec: dict[str, Any], *, problem_id: str | None, cur_digest: str) -> dict[str, Any]:
        if self.queue_path.is_file():
            try:
                doc = json.loads(self.queue_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                raise RobodojoError("corrupt_queue", f"Corrupt RoboDojo queue {self.queue_path}: {err}") from err
            if not isinstance(doc, dict) or doc.get("schema") != QUEUE_SCHEMA or doc.get("eval_id") != self.eval_id:
                raise RobodojoError("corrupt_queue", f"Invalid queue schema/eval_id in {self.queue_path}")
            return doc
        entries = {
            ep["episode_id"]: {
                "episode_id": ep["episode_id"],
                "category": ep["category"],
                "weight": ep["weight"],
                "status": "pending",
                "attempts": 0,
                "result_file": None,
                "result_sha256": None,
                "error": None,
            }
            for ep in spec["eval_config"]["episodes"]
        }
        doc = {
            "schema": QUEUE_SCHEMA,
            "eval_id": self.eval_id,
            "adapter": spec["adapter"],
            "problem_id": problem_id,
            "track": spec["eval_config"]["track"],
            "submission_frozen": spec["eval_config"]["submission_frozen"],
            "spec_digest": cur_digest,
            "repo_rev": spec["repo_rev"],
            "asset_digest": spec["asset_digest"],
            "agent_memory_isolation": "per_episode",
            "adapter_status": ADAPTER_STATUS,
            "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
            "elapsed_seconds": 0.0,
            "created_at": time.time(),
            "updated_at": time.time(),
            "episodes": entries,
        }
        _atomic_json(self.queue_path, doc)
        return doc

    def save(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = time.time()
        _atomic_json(self.queue_path, doc)


def _verified_done_result(queue: RobodojoResumeQueue, entry: dict[str, Any]) -> dict[str, Any] | None:
    if entry.get("status") not in ("completed", "task_failure"):
        return None
    rname, rsha = entry.get("result_file"), entry.get("result_sha256")
    if not rname or not rsha:
        return None
    rpath = queue.episodes_dir / rname
    if not rpath.is_file() or _sha256_file(rpath) != rsha:
        return None
    try:
        doc = json.loads(rpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise RobodojoError("corrupt_episode_result", f"Corrupt episode result {rpath}: {err}") from err
    return doc if isinstance(doc, dict) else None


def _run_one_episode(
    queue: RobodojoResumeQueue, qdoc: dict[str, Any], spec: dict[str, Any],
    workdir: Path, ep_spec: dict[str, Any], entry: dict[str, Any], rem: float,
) -> None:
    eid = ep_spec["episode_id"]
    out_file = queue.episodes_dir / f"{eid}.json"
    out_file.unlink(missing_ok=True)
    mem_dir = Path(tempfile.mkdtemp(prefix=f"rd-mem-{eid[:16]}-", dir=str(queue.root)))
    ep_t0 = time.monotonic()
    try:
        env = {
            **os.environ,
            "AUTOLAB_EVAL_SCOPE": "dev",
            "AUTOLAB_ROBODOJO_EVAL_ID": queue.eval_id,
            "AUTOLAB_ROBODOJO_EPISODE_ID": eid,
            "AUTOLAB_ROBODOJO_CATEGORY": ep_spec["category"],
            "AUTOLAB_ROBODOJO_OUTPUT": str(out_file),
            "AUTOLAB_ROBODOJO_AGENT_MEMORY_DIR": str(mem_dir),
            "AUTOLAB_ROBODOJO_TRACK": spec["eval_config"]["track"],
        }
        try:
            with subprocess.Popen(
                spec["runner"]["argv"], cwd=str(workdir), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            ) as proc:
                try:
                    stdout_s, stderr_s = proc.communicate(timeout=rem)
                except subprocess.TimeoutExpired:
                    _kill_process_group(proc)
                    entry["status"] = "infra_error"
                    entry["error"] = f"episode_timeout ({rem:.2f}s)"
                    return
                rc = proc.returncode
        except OSError as err:
            entry["status"] = "infra_error"
            entry["error"] = f"spawn_error: {err}"
            return
        if rc != 0 or not out_file.is_file():
            err_tail = (stderr_s or stdout_s or f"exit {rc}").strip()[-240:]
            entry["status"] = "infra_error"
            entry["error"] = f"exit_{rc}: {err_tail}"
            return
        try:
            ep_out = json.loads(out_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            entry["status"] = "infra_error"
            entry["error"] = f"invalid_episode_json: {err}"
            return
        if not isinstance(ep_out, dict):
            entry["status"] = "infra_error"
            entry["error"] = "episode_json_not_object"
            return
        if "episode_id" in ep_out and str(ep_out["episode_id"]) != eid:
            entry["status"] = "infra_error"
            entry["error"] = f"episode_id_mismatch: got {ep_out['episode_id']!r}, expected {eid!r}"
            return
        if "partial_score" in ep_out and ep_out["partial_score"] is not None:
            ps = ep_out["partial_score"]
            if isinstance(ps, bool) or not isinstance(ps, (int, float)) or not math.isfinite(ps):
                entry["status"] = "infra_error"
                entry["error"] = f"invalid_partial_score: {ps!r}"
                return
            ep_out["partial_score"] = float(ps)
        if "weight" in ep_out and ep_out["weight"] is not None:
            wt = ep_out["weight"]
            if isinstance(wt, bool) or not isinstance(wt, (int, float)) or not math.isfinite(wt) or wt <= 0:
                entry["status"] = "infra_error"
                entry["error"] = f"invalid_weight: {wt!r}"
                return
            ep_out["weight"] = float(wt)
        ep_out["episode_id"] = eid
        ep_out.setdefault("category", ep_spec["category"])
        ep_out.setdefault("weight", ep_spec["weight"])
        ep_out["memory_isolated"] = True
        _atomic_json(out_file, ep_out)
        entry["result_file"] = out_file.name
        entry["result_sha256"] = _sha256_file(out_file)
        entry["status"] = "completed" if bool(ep_out.get("success")) else "task_failure"
        entry["error"] = None if bool(ep_out.get("success")) else str(ep_out.get("detail") or "task_failure")
    finally:
        elapsed_now = float(qdoc.get("elapsed_seconds") or 0.0) + max(0.0, time.monotonic() - ep_t0)
        qdoc["elapsed_seconds"] = round(elapsed_now, 6)
        queue.save(qdoc)
        shutil.rmtree(mem_dir, ignore_errors=True)


def run_robodojo_episodes(
    lab: pipeline.PhysLab,
    config_path: Path | str,
    *,
    eval_id: str,
    granted_by: str,
    resume: bool = False,
    problem_id: str | None = None,
    actor: str = "cli:autolab-p",
) -> dict[str, Any]:
    """Run or resume RoboDojo episodes under single-runner flock with per-episode memory isolation."""
    default_approver = ((lab.pool or {}).get("approval") or {}).get("default")
    if not granted_by or (default_approver and granted_by != default_approver):
        raise RobodojoError("not_approved", f"robodojo run requires approval by {default_approver or 'owner'!r}")
    cfg_path, spec, workdir = load_spec(config_path)
    if not workdir.is_dir():
        raise RobodojoError("missing_workdir", f"adapter workdir not found: {workdir}", {"workdir": str(workdir)})
    if resume and (spec["eval_config"]["submission_frozen"] or spec["eval_config"]["track"] == "official_frozen"):
        raise RobodojoError(
            "official_submission_frozen",
            "Development episode-resume is separated from official_frozen submission protocol",
            {"eval_id": eval_id, "track": spec["eval_config"]["track"]},
        )

    pid = problem_id if problem_id is not None else spec["adapter"]
    try:
        pid = problems.validate_problem_id(pid)
    except problems.ProblemError as err:
        raise RobodojoError("invalid_problem_id", str(err), err.detail) from err

    cur_digest = spec_digest(spec)
    wall_budget = float(spec["budget"]["wall_seconds"])
    max_att = int(spec["budget"]["max_attempts_per_episode"])
    executed_ids: list[str] = []
    skipped_ids: list[str] = []
    reassigned_interrupted: list[str] = []

    with RobodojoResumeQueue(lab.home, eval_id) as queue:
        if not resume and queue.queue_path.is_file():
            raise RobodojoError(
                "eval_id_exists",
                f"eval_id {eval_id!r} already exists; use resume=True or choose a new eval_id",
                {"eval_id": eval_id},
            )
        if resume and not queue.queue_path.is_file():
            raise RobodojoError("unknown_eval_id", f"Cannot resume unknown eval_id: {eval_id}")
        qdoc = queue.load_or_init(spec, problem_id=pid, cur_digest=cur_digest)
        if resume:
            if qdoc.get("submission_frozen") or qdoc.get("track") == "official_frozen":
                raise RobodojoError(
                    "official_submission_frozen",
                    f"Stored queue for {eval_id!r} is submission_frozen / official_frozen; resume refused",
                    {"eval_id": eval_id, "track": qdoc.get("track")},
                )
            if qdoc.get("spec_digest") and qdoc.get("spec_digest") != cur_digest:
                raise RobodojoError(
                    "spec_mismatch",
                    f"Config spec digest {cur_digest} does not match recorded queue spec {qdoc.get('spec_digest')}",
                    {
                        "eval_id": eval_id, "expected_spec_digest": qdoc.get("spec_digest"),
                        "actual_spec_digest": cur_digest,
                    },
                )
            if qdoc.get("adapter") != spec["adapter"] or qdoc.get("asset_digest") != spec["asset_digest"]:
                raise RobodojoError("spec_mismatch", f"Adapter or asset_digest mismatch on resume for {eval_id!r}")
            if problem_id is not None and qdoc.get("problem_id") and qdoc["problem_id"] != pid:
                raise RobodojoError(
                    "problem_mismatch", f"Resume problem_id {pid!r} != recorded {qdoc['problem_id']!r}",
                )

        if problems.load_problem_record(lab.home, pid) is None:
            problems.create_problem(
                lab.home, spec["adapter"], spec["description"] or f"External RoboDojo adapter {spec['adapter']}",
                problem_id=pid, domain="physical", workspace_dir=workdir,
            )

        queue.episodes_dir.mkdir(parents=True, exist_ok=True)
        eps_map: dict[str, dict[str, Any]] = qdoc["episodes"]

        for eid, entry in eps_map.items():
            if entry.get("status") == "running":
                entry["status"] = "infra_error"
                entry["error"] = "interrupted_runner_reassigned"
                reassigned_interrupted.append(eid)
        if reassigned_interrupted:
            queue.save(qdoc)

        for ep_spec in spec["eval_config"]["episodes"]:
            eid = ep_spec["episode_id"]
            entry = eps_map[eid]
            if _verified_done_result(queue, entry) is not None:
                skipped_ids.append(eid)
                continue
            if int(entry.get("attempts") or 0) >= max_att:
                continue
            rem = wall_budget - float(qdoc.get("elapsed_seconds") or 0.0)
            if rem <= 0:
                entry["status"] = "infra_error"
                entry["error"] = "budget_exceeded"
                queue.save(qdoc)
                break
            entry["status"] = "running"
            entry["attempts"] = int(entry.get("attempts") or 0) + 1
            entry["runner_pid"] = os.getpid()
            entry["error"] = None
            queue.save(qdoc)
            executed_ids.append(eid)
            _run_one_episode(queue, qdoc, spec, workdir, ep_spec, entry, rem)

        collected: dict[str, dict[str, Any]] = {}
        ep_rows: list[dict[str, Any]] = []
        counts = {"completed": 0, "task_failure": 0, "infra_error": 0, "pending": 0}
        for ep_spec in spec["eval_config"]["episodes"]:
            eid = ep_spec["episode_id"]
            entry = eps_map[eid]
            st = str(entry.get("status") or "pending")
            counts[st] = counts.get(st, 0) + 1
            res = _verified_done_result(queue, entry)
            if res is not None:
                ps = res.get("partial_score")
                ps_ok = isinstance(ps, (int, float)) and not isinstance(ps, bool) and math.isfinite(ps)
                ps_val = float(ps) if ps_ok else (1.0 if res.get("success") else 0.0)
                row = {
                    "episode_id": eid,
                    "category": str(res.get("category") or ep_spec["category"]),
                    "weight": float(res.get("weight", ep_spec["weight"])),
                    "success": bool(res.get("success")),
                    "partial_score": ps_val,
                    "excluded": bool(res.get("excluded", False)),
                    "exclusion_reason": str(res.get("exclusion_reason") or "").strip(),
                    "status": st,
                    "attempts": int(entry.get("attempts") or 0),
                }
            else:
                row = {
                    "episode_id": eid, "category": ep_spec["category"], "weight": ep_spec["weight"],
                    "success": False, "partial_score": 0.0, "excluded": True, "exclusion_reason": st,
                    "status": st, "attempts": int(entry.get("attempts") or 0),
                }
            collected[eid] = row
            ep_rows.append(row)

        agg = compute_episode_aggregates(collected, weights=spec["eval_config"]["aggregation_weights"])
        summary: dict[str, Any] = {
            "schema": RUN_SCHEMA, "eval_id": eval_id, "problem_id": pid,
            "adapter": spec["adapter"], "config_file": cfg_path.name,
            "spec_digest": cur_digest, "elapsed_seconds": float(qdoc.get("elapsed_seconds") or 0.0),
            "actor": actor, "granted_by": granted_by, "ts": time.time(),
            "adapter_status": ADAPTER_STATUS, "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
            "verification_scope": verification_scope(),
            "track": spec["eval_config"]["track"],
            "submission_frozen": spec["eval_config"]["submission_frozen"],
            "recovery_unit": "episode", "agent_memory_isolation": "per_episode",
            "single_runner_lock_verified": True, "isolation": "unverified_host",
            "isolation_unverified": True,
            "reassigned_interrupted": reassigned_interrupted,
            "executed_this_call": executed_ids, "skipped_already_done": skipped_ids,
            "episode_counts": {"total": len(ep_rows), **counts},
            "raw_episode_mean": agg["raw_episode_mean"],
            "benchmark_weighted_mean": agg["benchmark_weighted_mean"],
            "aggregation": agg, "episodes": ep_rows,
        }
        _atomic_json(queue.root / "summary.json", summary)
        return summary


def list_robodojo_evals(
    home: Path | str, problem_id: str | None = None, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    root = evals_dir(home)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("*/summary.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            if errors is None:
                raise RobodojoError("corrupt_robodojo_summary", f"Corrupt RoboDojo summary {p}: {err}") from err
            errors.append({"path": str(p), "error": f"{type(err).__name__}: {err}"})
            continue
        if isinstance(doc, dict) and doc.get("schema") == RUN_SCHEMA:
            if problem_id is None or doc.get("problem_id") == problem_id:
                out.append(doc)
    out.sort(key=lambda r: float(r.get("ts") or 0.0))
    return out


def register_cli(subparsers: Any) -> None:
    rd = subparsers.add_parser(
        "robodojo", help="external RoboDojo adapter (experimental): check, parity, run, resume",
    ).add_subparsers(dest="rd_cmd", required=True)
    p_chk = rd.add_parser("check", help="validate adapter spec without executing any command")
    p_chk.add_argument("config")
    p_par = rd.add_parser("parity", help="compare external RoboDojo results vs AutoLab adapter results")
    p_par.add_argument("--external", required=True)
    p_par.add_argument("--adapter", required=True)
    for cname in ("run", "resume"):
        p_r = rd.add_parser(cname, help=f"{cname} RoboDojo episodes with single-runner flock & per-episode memory")
        p_r.add_argument("config")
        p_r.add_argument("--eval-id", required=True, dest="eval_id")
        p_r.add_argument("--granted-by", required=True, dest="granted_by")
        p_r.add_argument("--problem", dest="problem_id")


def dispatch_cli(lab: pipeline.PhysLab | None, args: Any) -> dict[str, Any]:
    if args.rd_cmd == "check":
        return check_robodojo_adapter(args.config)
    if args.rd_cmd == "parity":
        return compare_robodojo_parity(args.external, args.adapter)
    assert lab is not None
    return run_robodojo_episodes(
        lab, args.config, eval_id=args.eval_id, granted_by=args.granted_by,
        resume=(args.rd_cmd == "resume"), problem_id=args.problem_id, actor="cli:autolab-p",
    )
