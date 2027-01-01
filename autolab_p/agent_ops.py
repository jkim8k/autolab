"""Shared research helper operations for agent_loop (history, workspace prep, dev excerpts, latest-run aggregation).

MODULE_VERSION 1.2 (1.1: writable_lab preserves artifacts/_pool_static; 1.2: agent cert-isolation guards)
"""

from __future__ import annotations

import json, math, os, tempfile
from pathlib import Path
from typing import Any

import yaml

from . import pipeline
from .agent_backends import AutoModeError
from .agent_sandbox import WorkspaceSpecs, benchmark_tree_digest, sanitize_dev_record

MODULE_VERSION = "1.2"
CHAT_FILE = "studio_chat.jsonl"
_MAX_EXCERPT_BYTES = 4096


def chat_path(home: Path | str) -> Path:
    return Path(home) / CHAT_FILE


def auto_dir(home: Path | str) -> Path:
    return Path(home) / "auto_runs"


def jobs_dir(home: Path | str) -> Path:
    return Path(home) / "jobs"


def atomic_json(target: Path, doc: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ag-", dir=str(target.parent))
    try:
        raw = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_history(home: Path | str, limit: int = 40) -> list[dict[str, Any]]:
    path = chat_path(home)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as err:
            raise AutoModeError(
                "corrupt_chat_history", f"Corrupt JSON at {path}:{lineno}: {err}", {"path": str(path), "line": lineno}
            ) from err
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            rows.append(item)
    return rows[-limit:] if limit else rows


def append_history(home: Path | str, entry: dict[str, Any]) -> None:
    path = chat_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def clear_history(home: Path | str) -> dict[str, Any]:
    path = chat_path(home)
    if path.is_file():
        path.unlink()
    return {"cleared": True, "path": str(path)}


def writable_lab(lab: pipeline.PhysLab) -> pipeline.PhysLab:
    if lab.core._pool_static is not None:
        pool_arg: Any = lab.core._pool_static
    elif getattr(lab.core, "_pool_explicit", False):
        pool_arg = lab.core._pool_path
    else:
        pool_arg = None
        if not (Path(lab.home) / "pool.yaml").is_file():
            pipeline.pool_init(lab.home)
    return pipeline.PhysLab(lab.home, pool_arg, lab.core.store.root)


def ledger_executor_versions(lab: pipeline.PhysLab, specs: WorkspaceSpecs) -> list[int]:
    """Return integer versions already registered in ledger for executor names present in workspace."""
    if not pipeline.has_ledger(lab):
        return []
    names = {e["name"] for e in specs.executors}
    vers: list[int] = []
    for row in pipeline.specs(lab, "executor"):
        pin = str(row.get("pin") or "")
        if "@" not in pin:
            continue
        nm, ver = pin.rsplit("@", 1)
        if nm in names and ver.isdigit():
            vers.append(int(ver))
    return vers


def rejected_pins(lab: pipeline.PhysLab, problem_id: str) -> set[str]:
    latest: dict[str, str] = {}
    for dec in pipeline.list_decisions(lab, problem_id, include_drafts=False):
        tpin = dec.get("target_pin")
        if isinstance(tpin, str) and tpin.strip():
            latest[tpin.strip()] = str(dec.get("action") or "")
    return {pin for pin, act in latest.items() if act == "reject"}


def cert_exp_ids(home: Path | str) -> set[str]:
    root = Path(home) / "certifications"
    if not root.is_dir():
        return set()
    out: set[str] = set()
    for p in sorted(root.glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            raise AutoModeError("corrupt_certification_record", f"Corrupt {p}: {err}", {"path": str(p)}) from err
        if isinstance(doc, dict) and doc.get("exp_id"):
            out.add(str(doc["exp_id"]))
    return out


def filter_non_cert_experiments(lab: pipeline.PhysLab, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    c_eids = cert_exp_ids(lab.home)
    if not c_eids:
        return list(rows)
    return [r for r in rows if r.get("exp_id") not in c_eids]


def assert_not_cert_target(lab: pipeline.PhysLab, target: Any) -> None:
    """Fail-closed guard blocking agent inspection of final_certification experiments or their runs."""
    if not isinstance(target, str) or not target.strip():
        return
    tid = target.strip()
    c_eids = cert_exp_ids(lab.home)
    if not c_eids:
        return
    if tid in c_eids:
        raise AutoModeError(
            "private_split_forbidden",
            f"Access to final_certification experiment {tid!r} is forbidden for agents",
            {"target": tid},
        )
    if pipeline.has_ledger(lab):
        try:
            tr = pipeline.trace(lab, tid)
        except Exception as err:
            if getattr(err, "reason", None) in ("unknown_run", "unknown_experiment"):
                return
            raise
        eid = (tr.get("run") or {}).get("exp_id") if "run" in tr else tr.get("exp_id")
        if isinstance(eid, str) and eid in c_eids:
            raise AutoModeError(
                "private_split_forbidden",
                f"Access to run {tid!r} of final_certification experiment {eid!r} is forbidden for agents",
                {"target": tid, "exp_id": eid},
            )


def register_workspace_base(writer: pipeline.PhysLab, ws: Path | str) -> None:
    """Register base workspace specs (excluding cand-v* dirs to prevent stale candidate pin conflicts)."""
    ws = Path(ws)
    env_files, core_files = [], []
    for yp in sorted(ws.rglob("*.yaml")):
        rel_parts = yp.relative_to(ws).parts
        if any(part.startswith("cand-v") for part in rel_parts):
            continue
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError("invalid_workspace_spec", f"Unreadable YAML {yp}: {err}", {"path": str(yp)}) from err
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        if sc == "autolab_p.environment.v1":
            env_files.append(yp)
        elif sc in ("autolab.runtime.v1", "autolab.executor.v1", "autolab.benchmark.v1"):
            core_files.append(yp)
    if env_files:
        pipeline.register_env(writer, env_files)
    if core_files:
        pipeline.register(writer, core_files)


def prepare_problem_workspace(
    lab: pipeline.PhysLab, *, problem_id: str | None = None, register: bool = True,
) -> tuple[pipeline.PhysLab, dict[str, Any], Path]:
    writer = writable_lab(lab) if register else lab
    prob = None
    if problem_id:
        try:
            prob = pipeline.get_problem(writer, problem_id)
        except pipeline.PhysError as err:
            if err.reason != "unknown_problem":
                raise
            raise AutoModeError(
                "unknown_problem",
                f"Problem {problem_id!r} was not found. Create it first in Codex CLI or Gemini CLI.",
            ) from err
    else:
        prob = next(
            (i for i in pipeline.list_problems(writer) if i.get("workspace_dir") and Path(i["workspace_dir"]).is_dir()),
            None,
        )
    if prob and prob.get("workspace_dir") and Path(prob["workspace_dir"]).is_dir():
        ws = Path(prob["workspace_dir"])
        if register:
            register_workspace_base(writer, ws)
        return writer, prob, ws
    raise AutoModeError(
        "no_problem_workspace",
        "No problem workspace found. Create one first in Codex CLI or Gemini CLI via setup_problem / problem_create.",
    )


def latest_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    picked: dict[tuple[Any, ...], tuple[int, int, dict[str, Any]]] = {}
    for order, r in enumerate(runs or ()):
        if r.get("state") == "refused":
            continue
        slot = str(r.get("slot") or "")
        key: tuple[Any, ...] = (
            (slot, str(r.get("stage") or ""), str(r.get("evaluator") or ""), str(r.get("phase") or ""))
            if slot else ("__run__", str(r.get("run_id") or order))
        )
        raw_att = r.get("attempt")
        att = int(raw_att) if isinstance(raw_att, int) and not isinstance(raw_att, bool) else -1
        prev = picked.get(key)
        if prev is None or (att, order) >= (prev[0], prev[1]):
            picked[key] = (att, order, r)
    return [entry[2] for entry in sorted(picked.values(), key=lambda x: x[1])]


def arm_matches(run: dict[str, Any], arm: str) -> bool:
    slot, phase = str(run.get("slot") or ""), str(run.get("phase") or "")
    return phase == arm if phase else slot.startswith(f"{arm}/")


def extract_generalization(
    lab: pipeline.PhysLab, exp_id: str, target_arm: str | None = None,
) -> dict[str, Any]:
    """Aggregate secondary metrics strictly from latest attempts of target_arm (NO other-arm fallback)."""
    tr = pipeline.trace(lab, exp_id)
    if target_arm is None:
        conc = tr.get("conclusion") if isinstance(tr.get("conclusion"), dict) else {}
        crit = conc.get("criteria") if isinstance(conc.get("criteria"), dict) else None
        if crit is None:
            crit = (pipeline.compare(lab, exp_id, record=False) or {}).get("criteria") or {}
        cmp_s = str(crit.get("compare") or "")
        target_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else None
    evals = [
        r for r in latest_runs(tr.get("runs") or [])
        if r.get("stage") == "eval" and isinstance((r.get("metrics") or {}).get("secondary"), dict)
    ]
    if target_arm:
        evals = [r for r in evals if arm_matches(r, target_arm)]
        if not evals:
            return {
                "dev_score": None, "held_out_score": None, "generalization_gap": None,
                "secondary": {}, "reason": "target_arm_absent", "target_arm": target_arm,
            }
    buckets: dict[str, list[float]] = {}
    for r in evals:
        for k, v in (r["metrics"]["secondary"] or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                buckets.setdefault(k, []).append(float(v))
    sec = {k: round(sum(vs) / len(vs), 4) for k, vs in buckets.items() if vs}
    ho_keys = ("held_out_score", "held_out_resolve_rate", "perturbed_accuracy", "held_out_success", "held_out_f1")
    dev_keys = ("dev_score", "dev_resolve_rate", "dev_accuracy", "dev_success", "dev_f1")
    return {
        "dev_score": next((sec[k] for k in dev_keys if k in sec), None),
        "held_out_score": next((sec[k] for k in ho_keys if k in sec), None),
        "generalization_gap": sec.get("generalization_gap"),
        "secondary": sec,
    }


def persuasiveness_note(gen: dict[str, Any], lang: str = "ko") -> str:
    ho, gap = gen.get("held_out_score"), gen.get("generalization_gap")
    if ho is None or gap is None:
        return ""
    ko = lang == "ko"
    if ho < 0.2:
        return (
            f"저성능 미입증 경고: 미공개 평가 점수가 {ho:.3f}(격차 {gap:+.3f})로 낮아 가설 효과가 입증되지 않았습니다." if ko
            else f"Low-performance warning: held-out score is only {ho:.3f} (gap {gap:+.3f}); not persuasive yet."
        )
    if gap > 0.15:
        return (
            f"과적합 주의: 미공개 평가({ho:.3f})의 일반화 격차가 {gap:+.3f}로 큽니다 — 일반화 구조를 보강하세요." if ko
            else f"Generalization warning: unseen held-out ({ho:.3f}) lags dev by {gap:+.3f}; tighten generalization."
        )
    return (
        f"가설 설득력 확인: 미공개 평가 점수 {ho:.3f}, 일반화 격차 {gap:+.3f}로 과적합 없이 일반화되었습니다." if ko
        else f"Hypothesis persuasive: unseen held-out {ho:.3f} with tight generalization gap {gap:+.3f}."
    )


def benchmark_digest(
    lab: pipeline.PhysLab, bm_pin: str | None, ws: Path | str | None = None,
) -> tuple[str | None, str]:
    ledger_d = next((s.get("digest") for s in pipeline.specs(lab, "benchmark") if s.get("pin") == bm_pin), None)
    disk_d = benchmark_tree_digest(ws) if ws else ""
    return ledger_d, disk_d


def failure_excerpt(lab: pipeline.PhysLab, exp_id: str, target_arm: str | None = None) -> str:
    """Strict split=='dev' whitelist + recursive sanitizer + target-arm filter (blocks raw safety.json dumps)."""
    tr = pipeline.trace(lab, exp_id)
    if target_arm is None:
        conc = tr.get("conclusion") if isinstance(tr.get("conclusion"), dict) else {}
        crit = conc.get("criteria") if isinstance(conc.get("criteria"), dict) else {}
        cmp_s = str(crit.get("compare") or "")
        target_arm = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else None
    runs = latest_runs(tr.get("runs") or [])
    if target_arm:
        runs = [r for r in runs if arm_matches(r, target_arm)]
    for r in reversed(runs):
        rid = r.get("run_id")
        if not rid:
            continue
        arts = {f["path"] for f in (pipeline.artifact_read(lab, rid).get("files") or [])}
        if "eval_report.json" in arts:
            art = pipeline.artifact_read(lab, rid, path="eval_report.json", max_bytes=131072)
            if not art.get("is_binary") and art.get("text") and not art.get("truncated"):
                doc = json.loads(art["text"])
                raw_recs = doc.get("dev_records") if isinstance(doc, dict) else None
                if not isinstance(raw_recs, list) and isinstance(doc, dict) and isinstance(doc.get("records"), list):
                    raw_recs = doc["records"]
                if isinstance(raw_recs, list):
                    safe = [
                        sanitize_dev_record(x) for x in raw_recs
                        if isinstance(x, dict) and x.get("split") == "dev"
                    ]
                    if safe:
                        txt = json.dumps({"dev_records": safe}, ensure_ascii=False, indent=1)
                        return f"[{r.get('slot')}/eval_report.json:dev]\n" + txt[:_MAX_EXCERPT_BYTES]
        if "episodes.jsonl" in arts:
            art = pipeline.artifact_read(lab, rid, path="episodes.jsonl", max_bytes=32768)
            if not art.get("is_binary") and art.get("text"):
                lines = art["text"].splitlines()
                if art.get("truncated") and lines and not art["text"].endswith(("\n", "\r")):
                    lines = lines[:-1]
                safe_eps = [
                    sanitize_dev_record(ep) for ln in lines if ln.strip()
                    for ep in (json.loads(ln),)
                    if isinstance(ep, dict) and ep.get("split") == "dev"
                ]
                if safe_eps:
                    txt = "\n".join(json.dumps(e, ensure_ascii=False) for e in safe_eps)
                    return f"[{r.get('slot')}/episodes.jsonl:dev]\n" + txt[:_MAX_EXCERPT_BYTES]
    return ""


def compose_detailed_overview(lab: pipeline.PhysLab, exp_id: str, lang: str = "ko") -> dict[str, str]:
    return pipeline.compose_detailed_overview(lab, exp_id, lambda _eid, _lg: "", lang=lang)


_PRIVATE_SPLITS = frozenset({"held_out", "perturbed", "trap", "final_certification"})
_PRIVATE_PATH_TOKENS = ("held_out", "perturbed", "trap", "final_certification")
_ORACLE_TEXT_TOKENS = (
    "held_out", "perturbed", "final_certification", "gt_split",
    "gt_obstacle_center", "privileged_state", "sim_handle",
)


def _strip_private_json(obj: Any) -> Any:
    if isinstance(obj, list):
        kept = [
            x for x in obj
            if not (isinstance(x, dict) and str(x.get("split") or "").strip().lower() in _PRIVATE_SPLITS)
        ]
        return [_strip_private_json(x) for x in kept]
    if isinstance(obj, dict):
        sp = str(obj.get("split") or "").strip().lower()
        sc = str(obj.get("evaluation_scope") or "").strip().lower()
        if sp in _PRIVATE_SPLITS or sc == "final_certification":
            raise AutoModeError("private_split_forbidden", "Private split content is forbidden via MCP")
        return {k: _strip_private_json(v) for k, v in obj.items()}
    return obj


def safe_mcp_artifact(lab: pipeline.PhysLab, run_id: str, path: str | None, max_bytes: int = 32768) -> dict[str, Any]:
    """Read a run artifact for MCP with recursive private-split filtering and fail-closed truncation/text guards."""
    assert_not_cert_target(lab, run_id)
    if path is None:
        doc = pipeline.artifact_read(lab, run_id, path=None, max_bytes=max_bytes)
        if isinstance(doc, dict) and isinstance(doc.get("files"), list):
            doc = {
                **doc,
                "files": [
                    f for f in doc["files"]
                    if not any(tok in str(f.get("path") or "").lower() for tok in _PRIVATE_PATH_TOKENS)
                ],
            }
        return doc
    low_p = str(path).lower()
    if any(tok in low_p for tok in _PRIVATE_PATH_TOKENS):
        raise AutoModeError("private_split_forbidden", f"Access to private split artifact {path!r} is forbidden")
    read_lim = max(max_bytes, 131072) if low_p.endswith((".json", ".jsonl")) else max_bytes
    art = pipeline.artifact_read(lab, run_id, path=path, max_bytes=read_lim)
    if art.get("is_binary") or not isinstance(art.get("text"), str):
        return art
    txt = art["text"]
    if low_p.endswith(".json"):
        if art.get("truncated"):
            raise AutoModeError(
                "private_split_forbidden",
                f"JSON artifact {path!r} exceeds safe sanitization limit; refusing partial raw read",
            )
        try:
            obj = json.loads(txt)
        except ValueError as err:
            raise AutoModeError("private_split_forbidden", f"Unparseable JSON artifact {path!r}: {err}") from err
        clean = _strip_private_json(sanitize_dev_record(obj))
        clean_txt = json.dumps(clean, indent=1, sort_keys=True, ensure_ascii=False)
        return {**art, "text": clean_txt[:max_bytes], "truncated": len(clean_txt) > max_bytes, "sanitized": True}
    if low_p.endswith(".jsonl"):
        lines = txt.splitlines()
        if art.get("truncated") and lines and not txt.endswith(("\n", "\r")):
            lines = lines[:-1]
        kept = []
        for ln in lines:
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
            except ValueError:
                if any(tok in ln.lower() for tok in _ORACLE_TEXT_TOKENS):
                    continue
                kept.append(ln)
                continue
            if isinstance(rec, dict) and (
                str(rec.get("split") or "").strip().lower() in _PRIVATE_SPLITS
                or str(rec.get("evaluation_scope") or "").strip().lower() == "final_certification"
            ):
                continue
            kept.append(json.dumps(_strip_private_json(sanitize_dev_record(rec)), ensure_ascii=False))
        clean_txt = "\n".join(kept)
        return {**art, "text": clean_txt[:max_bytes], "truncated": len(clean_txt) > max_bytes, "sanitized": True}
    low_txt = txt.lower()
    if any(tok in low_txt for tok in _ORACLE_TEXT_TOKENS):
        raise AutoModeError(
            "private_split_forbidden", f"Artifact {path!r} contains private-split or oracle markers forbidden via MCP",
        )
    return art


def assert_inside_workspace(path: Path, ws: Path, label: str) -> Path:
    resolved, ws_res = path.resolve(), ws.resolve()
    try:
        resolved.relative_to(ws_res)
    except ValueError as err:
        raise AutoModeError(
            "sandbox_path_violation", f"{label} escapes problem workspace {ws_res}: {resolved}", {"path": str(path)}
        ) from err
    return resolved
