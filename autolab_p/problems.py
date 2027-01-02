"""First-class Problem store (<home>/problems/<id>.json) and Problem -> Experiments aggregation (P1/P3 compliant).

MODULE_VERSION 1.5 (1.4: 5 independent roles; 1.5: unified problem_lock, 64-char IDs, fsync, DC-02 reconciliation)
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from . import templates

MODULE_VERSION = "1.5"
_UNSET = object()
PROBLEM_SCHEMA = "autolab_p.problem.v1"
_DECISION_SCHEMA = "autolab_p.decision.v1"
_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_PROJ_RE = _ID_RE
_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_LOCAL = threading.local()


class ProblemError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def problems_dir(home: Path | str) -> Path:
    return Path(home) / "problems"


def workspaces_dir(home: Path | str) -> Path:
    return Path(home) / "workspaces"


def slugify_problem_id(text: str | None, fallback: str = "problem") -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")[:32]
    if base and _PROJ_RE.fullmatch(base):
        return base
    return fallback


def validate_problem_id(problem_id: Any) -> str:
    if not isinstance(problem_id, str) or not _ID_RE.fullmatch(problem_id):
        raise ProblemError(
            "invalid_problem_id",
            f"invalid problem_id {problem_id!r}: must match ^[a-z0-9][a-z0-9._-]{{0,63}}$",
            {"problem_id": problem_id},
        )
    return problem_id


@contextmanager
def problem_lock(home: Path | str, problem_id: str):
    """Unified re-entrant thread-safe + flock lock (<home>/locks/problem-<id>.lock) for problems & decisions."""
    pid = validate_problem_id(problem_id)
    lock_dir = Path(home) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = (lock_dir / f"problem-{pid}.lock").resolve()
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


def _atomic_write_json(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".prob-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _latest_committed_adopt(home: Path | str, problem_id: str) -> tuple[bool, str | None]:
    dpath = Path(home) / "decisions" / f"{problem_id}.jsonl"
    if not dpath.is_file():
        return False, None
    found = False
    latest_base: str | None = None
    for lineno, raw in enumerate(dpath.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as err:
            raise ProblemError(
                "corrupt_decision_log", f"Corrupt JSON in {dpath}:{lineno}: {err}", {"path": str(dpath), "line": lineno}
            ) from err
        if not isinstance(doc, dict) or doc.get("schema") != _DECISION_SCHEMA:
            raise ProblemError(
                "corrupt_decision_log", f"Invalid decision record in {dpath}:{lineno}", {"path": str(dpath)}
            )
        if doc.get("action") == "adopt":
            found = True
            nb = doc.get("new_baseline")
            latest_base = str(nb).strip() if isinstance(nb, str) and nb.strip() else None
    return found, latest_base


def load_problem_record(home: Path | str, problem_id: str) -> dict[str, Any] | None:
    if not isinstance(problem_id, str) or not _ID_RE.fullmatch(problem_id):
        return None
    path = problems_dir(home) / f"{problem_id}.json"
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise ProblemError(
            "corrupt_problem_record", f"Corrupt problem record {path}: {err}", {"path": str(path)}
        ) from err
    if not isinstance(doc, dict) or doc.get("schema") != PROBLEM_SCHEMA or doc.get("problem_id") != problem_id:
        raise ProblemError(
            "corrupt_problem_record", f"Problem record {path} has invalid schema or problem_id", {"path": str(path)}
        )
    has_adopt, ledger_base = _latest_committed_adopt(home, problem_id)
    if has_adopt:
        doc["approved_baseline"] = ledger_base
    return doc


def list_problem_records(
    home: Path | str, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    root = problems_dir(home)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        try:
            rec = load_problem_record(home, path.stem)
        except ProblemError as err:
            if errors is None:
                raise
            errors.append({"path": str(path), "error": f"{err.reason}: {err}"})
            continue
        if rec is not None:
            out.append(rec)
    return out


def _scan_workspace_pins(ws: Path | str) -> tuple[str | None, str | None, str]:
    bm_pin, env_pin, dom = None, None, "non_physical"
    for yp in sorted(Path(ws).rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise ProblemError(
                "invalid_workspace_spec", f"Unreadable workspace YAML {yp}: {err}", {"path": str(yp)}
            ) from err
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        if sc == "autolab.benchmark.v1" and not bm_pin:
            bm_pin = f"{doc.get('name')}@{doc.get('version')}"
        elif sc == "autolab_p.environment.v1" and not env_pin:
            env_pin = f"{doc.get('name')}@{doc.get('version')}"
            dom = "physical"
    return bm_pin, env_pin, dom


def _copy_starter_workspace(
    home: Path | str, template_id: str, ws: Path, proj_name: str, source: Path | str | None = None,
) -> dict[str, Any]:
    try:
        return templates.copy_template(template_id, ws, name=proj_name, force=True, source=source, home=home)
    except templates.SimError as err:
        if err.reason != "template_not_installed" or source is not None:
            raise
        repo_tuts = Path(__file__).resolve().parents[1] / "tutorials"
        if (repo_tuts / template_id / "template.yaml").is_file():
            return templates.copy_template(
                template_id, ws, name=proj_name, force=True, source=repo_tuts, home=home,
            )
        raise


def create_problem(
    home: Path | str, title: str, goal: str = "", *, template_id: str | None = None, problem_id: str | None = None,
    description: str = "", domain: str | None = None, workspace_dir: Path | str | None = None,
    benchmark_pin: str | None = None, environment_pin: str | None = None, source: Path | str | None = None,
) -> dict[str, Any]:
    if not isinstance(title, str) or not title.strip() or len(title) > 160:
        raise ProblemError("invalid_problem", "title must be a non-empty string (<= 160 chars)")
    if not isinstance(goal, str) or len(goal) > 1000:
        raise ProblemError("invalid_problem", "goal must be a string (<= 1000 chars)")
    if not isinstance(description, str) or len(description) > 4000:
        raise ProblemError("invalid_problem", "description must be a string (<= 4000 chars)")
    if problem_id is not None:
        pid = validate_problem_id(problem_id)
    else:
        base = slugify_problem_id(title, fallback="prob")
        pid = base
        idx = 2
        while (problems_dir(home) / f"{pid}.json").exists():
            suffix = f"-{idx}"
            pid = f"{base[:64 - len(suffix)]}{suffix}"
            idx += 1

    with problem_lock(home, pid):
        if (problems_dir(home) / f"{pid}.json").exists():
            raise ProblemError("problem_exists", f"problem {pid!r} already exists")

        ws_dir, copied, eff_dom = None, None, domain
        if template_id:
            ws = workspaces_dir(home) / pid
            proj_name = (
                pid if len(pid) <= 32
                else f"{pid[:23].rstrip('._-') or 'p'}-{hashlib.sha256(pid.encode('utf-8')).hexdigest()[:8]}"
            )
            copied = _copy_starter_workspace(home, template_id, ws, proj_name, source=source)
            ws_dir = str(ws)
            bm_s, env_s, dom_s = _scan_workspace_pins(ws)
            benchmark_pin = benchmark_pin or bm_s
            environment_pin = environment_pin or env_s
            eff_dom = eff_dom or (copied.get("domain") if isinstance(copied, dict) else None) or dom_s
        elif workspace_dir:
            ws = Path(workspace_dir).expanduser().resolve()
            if not ws.is_dir():
                raise ProblemError("missing_workspace", f"workspace_dir not found: {workspace_dir}")
            ws_dir = str(ws)
            bm_s, env_s, dom_s = _scan_workspace_pins(ws)
            benchmark_pin = benchmark_pin or bm_s
            environment_pin = environment_pin or env_s
            eff_dom = eff_dom or dom_s
        if eff_dom not in ("physical", "non_physical"):
            eff_dom = "physical" if environment_pin else "non_physical"
        now = time.time()
        rec = {
            "schema": PROBLEM_SCHEMA, "problem_id": pid, "title": title.strip(),
            "goal": (goal or "").strip() or title.strip(), "description": (description or "").strip(),
            "domain": eff_dom, "template_id": template_id, "workspace_dir": ws_dir,
            "benchmark_pin": benchmark_pin, "environment_pin": environment_pin,
            "approved_baseline": None, "code_parent": None, "candidate": None,
            "experiment_ids": [], "created_at": now, "updated_at": now,
        }
        _atomic_write_json(problems_dir(home) / f"{pid}.json", rec)
        return {**rec, "copied": copied}


def set_approved_baseline(home: Path | str, problem_id: str, pin: str | None) -> dict[str, Any]:
    """Update approved_baseline (invoked exclusively by human decisions.record_decision)."""
    pid = validate_problem_id(problem_id)
    with problem_lock(home, pid):
        rec = load_problem_record(home, pid)
        if rec is None:
            raise ProblemError("unknown_problem", f"problem {pid!r} not found")
        rec["approved_baseline"] = str(pin).strip() if pin else None
        rec["updated_at"] = time.time()
        _atomic_write_json(problems_dir(home) / f"{pid}.json", rec)
        return rec


def update_problem_roles(
    home: Path | str,
    problem_id: str,
    *,
    code_parent: Any = _UNSET,
    candidate: Any = _UNSET,
) -> dict[str, Any]:
    """Update non-baseline tracking roles (code_parent, candidate); NEVER touches approved_baseline."""
    pid = validate_problem_id(problem_id)
    with problem_lock(home, pid):
        rec = load_problem_record(home, pid)
        if rec is None:
            raise ProblemError("unknown_problem", f"problem {pid!r} not found")
        changed = False
        if code_parent is not _UNSET:
            rec["code_parent"] = str(code_parent).strip() if code_parent else None
            changed = True
        if candidate is not _UNSET:
            rec["candidate"] = str(candidate).strip() if candidate else None
            changed = True
        if changed:
            rec["updated_at"] = time.time()
            _atomic_write_json(problems_dir(home) / f"{pid}.json", rec)
        return rec


def ensure_explicit_problem(home: Path | str, prob: dict[str, Any]) -> dict[str, Any]:
    """Materialize an auto-synthesized problem dict onto <home>/problems/<id>.json before recording decisions."""
    pid = validate_problem_id(prob["problem_id"])
    with problem_lock(home, pid):
        existing = load_problem_record(home, pid)
        if existing is not None:
            return existing
        now = time.time()
        exp_ids = [str(e["exp_id"]) for e in (prob.get("experiments") or []) if isinstance(e, dict) and e.get("exp_id")]
        rec = {
            "schema": PROBLEM_SCHEMA, "problem_id": pid, "title": str(prob.get("title") or pid)[:160],
            "goal": str(prob.get("goal") or prob.get("title") or pid)[:1000],
            "description": str(prob.get("description") or "")[:4000],
            "domain": prob.get("domain") if prob.get("domain") in ("physical", "non_physical") else "non_physical",
            "template_id": prob.get("template_id"), "workspace_dir": prob.get("workspace_dir"),
            "benchmark_pin": prob.get("benchmark_pin"), "environment_pin": prob.get("environment_pin"),
            "approved_baseline": prob.get("approved_baseline"), "code_parent": prob.get("code_parent"),
            "candidate": prob.get("candidate"), "experiment_ids": exp_ids,
            "created_at": prob.get("created_at") or now, "updated_at": now,
        }
        _atomic_write_json(problems_dir(home) / f"{pid}.json", rec)
        return rec


def attach_experiment(home: Path | str, problem_id: str, exp_id: str) -> dict[str, Any]:
    pid = validate_problem_id(problem_id)
    with problem_lock(home, pid):
        rec = load_problem_record(home, pid)
        if rec is None:
            raise ProblemError("unknown_problem", f"problem {pid!r} not found")
        ids = list(rec.get("experiment_ids") or [])
        if exp_id not in ids:
            ids.append(exp_id)
            rec["experiment_ids"] = ids
            rec["updated_at"] = time.time()
            _atomic_write_json(problems_dir(home) / f"{pid}.json", rec)
        return rec


def _score_of(row: dict[str, Any]) -> tuple[float | None, bool]:
    for key, is_delta in (("best_arm_mean", False), ("single_mean", False), ("delta_mean", True)):
        val = row.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val), is_delta
    return None, False


def _friendly_bm_title(bm_pin: str | None, sample_row: dict[str, Any] | None) -> str:
    base = (bm_pin or "experiment").split("@", 1)[0].replace("-", " ").replace("_", " ").strip()
    if sample_row and sample_row.get("domain") == "physical":
        return f"{base.title()} (Physical AI)" if base else "Physical AI Problem"
    return f"{base.title()}" if base else "Research Problem"


def _short_exp_title(row: dict[str, Any], idx: int) -> str:
    hyp = re.sub(r"\s+", " ", str(row.get("hypothesis") or "").strip()).replace("**", "").replace("`", "")
    hyp = re.sub(r"^(?:가설\s*[:：]|hypothesis\s*:)\s*", "", hyp, flags=re.I)
    m_ver = re.search(r"-v([0-9]+)-ab-", str(row.get("exp_id") or ""))
    v_tag = f" (@v{m_ver.group(1)})" if m_ver else ""
    if hyp:
        cut = re.split(r"(?:\.(?=\s|$)|[!?。\n])", hyp, maxsplit=1)[0].strip()
        lim = max(18, 42 - len(v_tag))
        if len(cut) > lim:
            cut = cut[:lim].rsplit(" ", 1)[0].rstrip(",·:;") + "…"
        return f"{cut}{v_tag}"
    base = re.sub(r"-[0-9a-f]{12}$", "", str(row.get("exp_id") or f"exp-{idx}"))
    return f"{base}{v_tag}"[:44]


def _bm_problem_id(bm_pin: str | None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (bm_pin or "general").lower()).strip("-")[:42]
    return f"bm-{slug or 'general'}"


def _certification_exp_ids(
    home: Path | str, *, errors: list[dict[str, Any]] | None = None,
) -> set[str]:
    """Return experiment IDs created by isolated final_certification so they never leak into exploration."""
    root = Path(home) / "certifications"
    if not root.is_dir():
        return set()
    out: set[str] = set()
    for path in sorted(root.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            if errors is None:
                raise ProblemError(
                    "corrupt_certification_record", f"Corrupt certification record {path}: {err}", {"path": str(path)}
                ) from err
            errors.append({"path": str(path), "error": f"{type(err).__name__}: {err}"})
            continue
        if isinstance(doc, dict) and doc.get("exp_id"):
            out.add(str(doc["exp_id"]))
    return out


def assemble_problems(
    home: Path | str, exp_rows: list[dict[str, Any]], *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Merge explicit <home>/problems/*.json with auto-grouped CLI experiments (zero orphans, zero cert leaks)."""
    explicit = list_problem_records(home, errors=errors)
    cert_eids = _certification_exp_ids(home, errors=errors)
    by_id: dict[str, dict[str, Any]] = {}
    bm_to_pid: dict[str, str] = {}
    exp_to_pid: dict[str, str] = {}
    for rec in explicit:
        pid = rec["problem_id"]
        by_id[pid] = {**rec, "auto_synthesized": False, "_rows": []}
        if rec.get("benchmark_pin") and rec["benchmark_pin"] not in bm_to_pid:
            bm_to_pid[rec["benchmark_pin"]] = pid
        for eid in rec.get("experiment_ids") or []:
            exp_to_pid[eid] = pid

    for row in exp_rows:
        eid = row["exp_id"]
        if eid in cert_eids:
            continue
        bm = row.get("benchmark") or "general"
        pid = exp_to_pid.get(eid) or bm_to_pid.get(bm)
        if not pid:
            pid = _bm_problem_id(bm)
            if pid not in by_id:
                envs = row.get("environments") or []
                by_id[pid] = {
                    "schema": PROBLEM_SCHEMA, "problem_id": pid, "title": _friendly_bm_title(bm, row),
                    "goal": (row.get("overview_summary") or row.get("description") or row.get("hypothesis") or bm),
                    "description": "", "domain": row.get("domain") or ("physical" if envs else "non_physical"),
                    "template_id": None, "workspace_dir": None, "benchmark_pin": bm,
                    "environment_pin": envs[0] if envs else None,
                    "approved_baseline": None, "code_parent": None, "candidate": None,
                    "experiment_ids": [],
                    "created_at": row.get("created_at") or 0, "updated_at": row.get("created_at") or 0,
                    "auto_synthesized": True, "_rows": [],
                }
        by_id[pid]["_rows"].append(row)

    assembled: list[dict[str, Any]] = []
    for item in by_id.values():
        rows = sorted(item.pop("_rows"), key=lambda r: (r.get("created_at") or 0, r["exp_id"]))
        chron: list[dict[str, Any]] = []
        best = None
        best_rank = None
        metric = None
        higher_is_better = True
        for idx, r in enumerate(rows, 1):
            sc, is_delta = _score_of(r)
            if metric is None and r.get("metric"):
                metric = r["metric"]
            if "higher_is_better" in r and r["higher_is_better"] is not None:
                higher_is_better = bool(r["higher_is_better"])
            viols = int(r.get("total_violations") or 0)
            entry = {
                "index": idx,
                "exp_id": r["exp_id"],
                "display_title": _short_exp_title(r, idx),
                "verdict": r.get("verdict"),
                "state": r.get("state"),
                "tier": r.get("tier"),
                "metric": r.get("metric"),
                "higher_is_better": bool(r.get("higher_is_better", True)),
                "compare": r.get("compare"),
                "design": r.get("design"),
                "executor": r.get("executor"),
                "benchmark": r.get("benchmark"),
                "environments": r.get("environments") or [],
                "hypothesis": r.get("hypothesis"),
                "overview_summary": r.get("overview_summary"),
                "best_arm_mean": r.get("best_arm_mean"),
                "mean_reward": r.get("mean_reward"),
                "held_out_score": r.get("held_out_score"),
                "generalization_gap": r.get("generalization_gap"),
                "secondary_metrics": r.get("secondary_metrics") or {},
                "delta_mean": r.get("delta_mean"),
                "single_mean": r.get("single_mean"),
                "score": sc,
                "score_is_delta": is_delta,
                "intervention_triggered": bool(r.get("intervention_triggered")),
                "total_violations": viols,
                "runs": r.get("runs", 0),
                "created_at": r.get("created_at"),
                "is_champion": False,
            }
            chron.append(entry)
            if sc is not None and r.get("verdict") in ("supported", "measured"):
                safe_prio = 1 if (viols == 0 and not r.get("intervention_triggered")) else 0
                v_prio = 2 if r.get("verdict") == "supported" else 1
                hib = bool(r.get("higher_is_better", True))
                directed = round(sc, 6) if hib else round(-sc, 6)
                rew_v = float(r["mean_reward"]) if isinstance(r.get("mean_reward"), (int, float)) else -1e9
                rank = (safe_prio, v_prio, directed, -viols, round(rew_v, 6), idx)
                if best_rank is None or rank > best_rank:
                    best_rank, best = rank, entry
        if best is not None:
            best["is_champion"] = True
        latest = chron[-1] if chron else None
        last_ts = max([item.get("updated_at") or 0, *(r.get("created_at") or 0 for r in chron)])
        if chron and not item.get("environment_pin"):
            envs0 = [ev for r in chron for ev in (r.get("environments") or [])]
            if envs0:
                item["environment_pin"] = envs0[0]
        best_doc = {
            "exp_id": best["exp_id"],
            "index": best["index"],
            "display_title": best["display_title"],
            "score": best["score"],
            "score_is_delta": best["score_is_delta"],
            "mean_reward": best["mean_reward"],
            "held_out_score": best["held_out_score"],
            "generalization_gap": best["generalization_gap"],
            "delta_mean": best["delta_mean"],
            "single_mean": best["single_mean"],
            "metric": best["metric"],
            "verdict": best["verdict"],
            "executor": best["executor"],
            "safe": not best["intervention_triggered"] and best["total_violations"] == 0,
        } if best else None
        latest_doc = {
            "exp_id": latest["exp_id"],
            "index": latest["index"],
            "score": latest["score"],
            "score_is_delta": latest["score_is_delta"],
            "delta_mean": latest["delta_mean"],
            "single_mean": latest["single_mean"],
            "verdict": latest["verdict"],
            "state": latest["state"],
        } if latest else None
        assembled.append({
            **item,
            "approved_baseline": item.get("approved_baseline"),
            "code_parent": item.get("code_parent"),
            "candidate": item.get("candidate"),
            "experiment_count": len(chron),
            "experiments": chron,
            "metric": metric,
            "higher_is_better": higher_is_better,
            "champion": best_doc,
            "best_observed": {**best_doc, "informational_only": True} if best_doc else None,
            "latest": latest_doc,
            "latest_run": latest_doc,
            "last_activity": last_ts,
        })
    assembled.sort(key=lambda p: (not p["auto_synthesized"], p["last_activity"], p["problem_id"]), reverse=True)
    return assembled
