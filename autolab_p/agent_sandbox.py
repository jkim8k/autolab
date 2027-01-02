"""Pure candidate staging sandbox & workspace scanner (P1/P3/P7/P8 — ZERO pipeline/ledger/network I/O).

INPUT : (WorkspacePath, BackendProposal | files, patches & param_updates)
OUTPUT: Frozen WorkspaceSpecs / StagedCandidate (cand-v<N+1>/, unified_diff, exp-v<N+1>.yaml)
PURITY: Strictly filesystem staging with 0-write path-traversal, patch-match, YAML-overwrite, and compile() guards
MODULE_VERSION 1.4 (1.3: 5-role split; 1.4: EV-02 criteria preserve, strict param coercion, AU-01 baseline split)
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
import difflib, hashlib, json, math, os, re, shutil, tempfile, time
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from .agent_backends import AutoModeError, BackendProposal
from . import verifier

MODULE_VERSION = "1.6"
CHAMPION_FILE = ".autolab_champion.json"
CHARTER_FILE = "program.md"
STAGE_MANIFEST_FILE = "stage_manifest.json"
STAGE_MANIFEST_SCHEMA = "autolab_p.stage_manifest.v1"
_SAFE_STAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
DEFAULT_SLOT_SECONDS = 600
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_MAX_SRC_BYTES = 65536
_MAX_CHARTER_BYTES = 16384
_FORBIDDEN_DEV_KEYS = frozenset({
    "gold", "expect", "expected", "answer", "full_test",
    "gt_split", "gt_obstacle_center", "privileged_state", "sim_handle",
    "held_out_summary",
})
_LEAK_KEY_SUBSTRS = ("held_out", "perturbed", "generalization_gap")


class _DictAccessMixin:
    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkspaceSpecs(_DictAccessMixin):
    workspace: Path
    runtime: str | None
    benchmark: str | None
    evaluator: str | None
    metric: str | None
    environment: str | None
    executors: tuple[dict[str, Any], ...]
    is_physical: bool
    higher_is_better: bool = True
    baseline_exp: dict[str, Any] | None = None
    baseline_champion_pin: str | None = None


@dataclass(frozen=True)
class StagedCandidate(_DictAccessMixin):
    cand_dir: Path
    cand_yaml: Path
    exp_yaml: Path
    prev_pin: str
    new_pin: str
    version: int
    code_diff: str
    edit_summary: str
    is_physical: bool
    code_parent: str = ""
    baseline_pin: str = ""
    candidate_pin: str = ""
    stage_id: str = ""
    stage_manifest: Path | None = None
    verification: dict[str, Any] | None = None


def sanitize_project_name(raw: str | None, fallback: str = "my-project") -> str:
    cand = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip("-._")[:32]
    return cand if _SAFE_NAME_RE.fullmatch(cand) else fallback


def truncate_text(text: Any, max_chars: int, suffix: str = "\n... [truncated]") -> str:
    s = str(text or "")
    if len(s) <= max_chars:
        return s
    keep = max(0, max_chars - len(suffix))
    return (s[:keep] + suffix)[:max_chars]


def sanitize_dev_record(obj: Any) -> Any:
    """Recursively strip forbidden gold/oracle keys and held_out/perturbed/generalization_gap fields."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            kl = ks.lower()
            if ks in _FORBIDDEN_DEV_KEYS or any(sub in kl for sub in _LEAK_KEY_SUBSTRS):
                continue
            out[k] = sanitize_dev_record(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [sanitize_dev_record(x) for x in obj]
    return obj


def benchmark_tree_digest(ws: Path | str) -> str:
    """SHA-256 over all actual files under <ws>/benchmark/ on disk to catch silent disk mutations."""
    bm_root = Path(ws) / "benchmark"
    h = hashlib.sha256()
    if bm_root.is_dir():
        for p in sorted(bm_root.rglob("*")):
            if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts:
                rel = p.relative_to(bm_root).as_posix()
                h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def assert_sim_only_workspace(
    ws: Path | str | None = None, template_id: str | None = None, home: Path | str | None = None,
) -> None:
    """Fail-closed guard refusing hardware_in_loop / real_robot / clearance-gated workspaces."""
    scan_dirs: list[Path] = []
    if ws and Path(ws).is_dir():
        scan_dirs.append(Path(ws))
    elif template_id:
        bases = (Path(home) / "tutorials" if home else None, Path(__file__).resolve().parents[1] / "tutorials")
        for base in bases:
            if base and (base / template_id).is_dir():
                scan_dirs.append(base / template_id)
                break
        if not scan_dirs:
            raise AutoModeError(
                "unknown_template",
                f"Template {template_id!r} not found in installed or bundled tutorials; refusing unverified Auto Mode",
                {"template_id": template_id},
            )
    for root in scan_dirs:
        for yp in sorted(root.rglob("*.yaml")):
            try:
                doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as err:
                raise AutoModeError(
                    "invalid_workspace_spec", f"Unreadable YAML during safety check {yp}: {err}", {"path": str(yp)}
                ) from err
            if not isinstance(doc, dict) or doc.get("schema") != "autolab_p.environment.v1":
                continue
            mode = doc.get("mode")
            if mode in ("hardware_in_loop", "real_robot") or bool((doc.get("safety") or {}).get("require_clearance")):
                pin = f"{doc.get('name')}@{doc.get('version')}"
                raise AutoModeError(
                    "auto_mode_hardware_forbidden",
                    f"Auto Mode is forbidden for {mode!r} / clearance-gated environment {pin}",
                    {"environment": pin, "mode": mode},
                )


def _baseline_champ_from_exp(edoc: Any) -> str | None:
    if not isinstance(edoc, dict):
        return None
    design = edoc.get("design") or {}
    if design.get("kind") == "ab":
        arms = design.get("arms") or {}
        cmp_s = str((edoc.get("criteria") or {}).get("compare") or "")
        left = cmp_s.split(" - ")[0].strip() if " - " in cmp_s else ""
        if left and isinstance(arms.get(left), dict) and arms[left].get("executor"):
            return str(arms[left]["executor"])
    return str(edoc["executor"]) if edoc.get("executor") else None


def scan_workspace_specs(ws: Path | str) -> WorkspaceSpecs:
    """Pure scan: WorkspacePath -> WorkspaceSpecs (prefers baseline_exp pins even without template.yaml)."""
    ws = Path(ws)
    entry_rt = entry_bm = entry_env = None
    baseline_exp = None
    mf_path = ws / "template.yaml"
    if mf_path.is_file():
        try:
            mf = yaml.safe_load(mf_path.read_text(encoding="utf-8")) or {}
            ep = ws / str(mf.get("entry_exp") or "")
            if ep.is_file():
                edoc = yaml.safe_load(ep.read_text(encoding="utf-8")) or {}
                if isinstance(edoc, dict):
                    baseline_exp = edoc
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError(
                "invalid_workspace_spec", f"Unreadable manifest/entry exp in {ws}: {err}", {"path": str(mf_path)}
            ) from err
    rts: list[str] = []
    bms: list[tuple[str, dict[str, Any]]] = []
    envs: list[str] = []
    execs: list[dict[str, Any]] = []
    for yp in sorted(ws.rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError(
                "invalid_workspace_spec", f"Unreadable workspace YAML {yp}: {err}", {"path": str(yp)}
            ) from err
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        pin = f"{doc.get('name')}@{doc.get('version')}" if doc.get("name") and doc.get("version") else None
        if sc == "autolab.exp.v1" and baseline_exp is None and not yp.name.startswith("exp-v"):
            baseline_exp = doc
        elif sc == "autolab.runtime.v1" and pin:
            rts.append(pin)
        elif sc == "autolab.benchmark.v1" and pin:
            bms.append((pin, doc))
        elif sc == "autolab_p.environment.v1" and pin:
            envs.append(pin)
        elif sc == "autolab.executor.v1" and pin:
            ver_s = str(doc.get("version") or "1")
            ver_i = int(ver_s) if ver_s.isdigit() else 1
            execs.append({"dir": yp.parent, "yaml": yp, "doc": doc, "name": doc["name"], "version": ver_i, "pin": pin})
    if isinstance(baseline_exp, dict):
        entry_rt = baseline_exp.get("runtime")
        entry_bm = baseline_exp.get("benchmark")
        if isinstance(baseline_exp.get("environment"), str):
            entry_env = baseline_exp.get("environment")
    rt_pin = entry_rt if (entry_rt and entry_rt in rts) else (rts[0] if rts else None)
    bm_sel = next(((p, d) for p, d in bms if p == entry_bm), bms[0] if bms else None)
    bm_pin = bm_eval = bm_metric = None
    higher_is_better = True
    if bm_sel is not None:
        bm_pin, bdoc = bm_sel
        evals, prim = bdoc.get("evaluators") or [], (bdoc.get("metrics") or {}).get("primary") or {}
        bm_eval = evals[0]["name"] if evals else "eval"
        bm_metric, higher_is_better = prim.get("name") or "score", bool(prim.get("higher_is_better", True))
    env_pin = entry_env if (entry_env and entry_env in envs) else (envs[0] if envs else None)
    execs.sort(key=lambda x: (x["version"], x["pin"]))
    return WorkspaceSpecs(
        workspace=ws, runtime=rt_pin, benchmark=bm_pin, evaluator=bm_eval, metric=bm_metric,
        environment=env_pin, executors=tuple(execs), is_physical=bool(env_pin),
        higher_is_better=higher_is_better, baseline_exp=baseline_exp,
        baseline_champion_pin=_baseline_champ_from_exp(baseline_exp),
    )


workspace_specs = scan_workspace_specs


def record_workspace_champion(ws: Path | str, pin: str, exp_id: str | None = None) -> str:
    """Atomically persist the verified winning exploration leader pin inside the workspace."""
    ws = Path(ws)
    target = ws / CHAMPION_FILE
    ws.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".champ-", dir=str(ws))
    try:
        raw = json.dumps({"champion_pin": str(pin), "exp_id": exp_id}, indent=2, sort_keys=True) + "\n"
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
    return str(pin)


def load_workspace_champion(ws: Path | str) -> str | None:
    target = Path(ws) / CHAMPION_FILE
    if not target.is_file():
        return None
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AutoModeError(
            "corrupt_champion_record", f"Corrupt champion record {target}: {err}", {"path": str(target)},
        ) from err
    if not isinstance(doc, dict) or not isinstance(doc.get("champion_pin"), str):
        raise AutoModeError(
            "corrupt_champion_record", f"Champion record {target} must contain string champion_pin",
            {"path": str(target)},
        )
    return doc["champion_pin"]


def read_research_charter(ws: Path | str, *, max_bytes: int = _MAX_CHARTER_BYTES) -> str:
    """Read optional workspace-root program.md (capped at 16 KiB UTF-8); returns '' when absent."""
    target = Path(ws) / CHARTER_FILE
    if not target.is_file():
        return ""
    raw = target.read_bytes()[:max_bytes]
    return raw.decode("utf-8", errors="ignore").strip()


def resolve_executor_by_pin(specs: WorkspaceSpecs, pin: str) -> dict[str, Any]:
    """Fail-closed exact lookup of an executor pin in the workspace."""
    by_pin = {e["pin"]: e for e in specs.executors}
    if pin not in by_pin:
        raise AutoModeError(
            "unknown_executor_pin",
            f"executor pin {pin!r} not found in workspace {specs.workspace} (available: {sorted(by_pin)})",
            {"pin": pin, "available": sorted(by_pin)},
        )
    return by_pin[pin]


def resolve_champion_executor(
    specs: WorkspaceSpecs, champion_pin: str | None = None, *, excluded_pins: Iterable[str] = (),
) -> dict[str, Any]:
    """Resolve verified champion executor, skipping explicitly rejected pins."""
    if not specs.executors:
        raise AutoModeError("incomplete_workspace", f"workspace {specs.workspace} has no executor specs")
    excluded = set(excluded_pins or ())
    by_pin = {e["pin"]: e for e in specs.executors}
    bpin = specs.baseline_champion_pin
    for cand in (champion_pin, load_workspace_champion(specs.workspace), bpin):
        if cand and cand in by_pin and cand not in excluded:
            return by_pin[cand]
    non_cand = [e for e in specs.executors if not e["dir"].name.startswith("cand-v") and e["pin"] not in excluded]
    if non_cand:
        return non_cand[-1]
    avail = [e for e in specs.executors if e["pin"] not in excluded]
    return avail[-1] if avail else specs.executors[-1]


def _read_executor_entry_sources(
    entry: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    cdir, src_files, truncated_files, used = entry["dir"], {}, [], 0
    for rel in list(entry["doc"].get("files") or []):
        fp = cdir / rel
        if not fp.is_file():
            continue
        txt = fp.read_text(encoding="utf-8", errors="replace")
        orig_len, remaining = len(txt), max(0, _MAX_SRC_BYTES - used)
        if remaining <= 0:
            truncated_files.append({"path": rel, "original_bytes": orig_len, "included_bytes": 0})
            continue
        take = txt[:remaining]
        if len(take) < orig_len:
            truncated_files.append({"path": rel, "original_bytes": orig_len, "included_bytes": len(take)})
        src_files[rel], used = take, used + len(take)
    declared = {
        k: v for k, v in (entry["doc"].get("params") or {}).items()
        if k != "autolab_p_env" and isinstance(v, dict)
    }
    return entry["pin"], declared, src_files, truncated_files


def read_executor_sources_detail(
    specs: WorkspaceSpecs, pin: str,
) -> tuple[str, dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    """Pure read of an explicitly requested executor pin (even if not the current leader)."""
    if not specs.executors or not specs.runtime or not specs.benchmark:
        raise AutoModeError("incomplete_workspace", f"workspace {specs.workspace} missing runtime/executor/benchmark")
    entry = resolve_executor_by_pin(specs, pin)
    return _read_executor_entry_sources(entry)


def read_champion_sources_detail(
    specs: WorkspaceSpecs, champion_pin: str | None = None, *, excluded_pins: Iterable[str] = (),
) -> tuple[str, dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    """Pure read: WorkspaceSpecs -> (champion_pin, declared_params, source_files, truncated_files)."""
    if not specs.executors or not specs.runtime or not specs.benchmark:
        raise AutoModeError("incomplete_workspace", f"workspace {specs.workspace} missing runtime/executor/benchmark")
    champ = resolve_champion_executor(specs, champion_pin, excluded_pins=excluded_pins)
    return _read_executor_entry_sources(champ)


def read_champion_sources(
    specs: WorkspaceSpecs, champion_pin: str | None = None, *, excluded_pins: Iterable[str] = (),
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Pure read: WorkspaceSpecs -> (champion_pin, declared_params, source_files)."""
    pin, declared, src_files, _ = read_champion_sources_detail(
        specs, champion_pin=champion_pin, excluded_pins=excluded_pins,
    )
    return pin, declared, src_files


def champion_params(ws: Path | str | None, champion_pin: str | None = None) -> dict[str, Any] | None:
    if not ws or not Path(ws).is_dir():
        return None
    specs = scan_workspace_specs(ws)
    if not specs.executors:
        return None
    champ = resolve_champion_executor(specs, champion_pin)
    raw_p = champ["doc"].get("params") or {}
    clean = {
        k: v.get("default") for k, v in raw_p.items()
        if k != "autolab_p_env" and isinstance(v, dict) and "default" in v
    }
    return {"pin": champ["pin"], "params": clean, "is_physical": specs.is_physical}


def _coerce_param(val: Any, schema: dict[str, Any] | None) -> Any:
    ptype = (schema or {}).get("type")
    if ptype == "boolean":
        if isinstance(val, bool):
            return val
        if isinstance(val, str) and val.lower() in ("true", "false"):
            return val.lower() == "true"
        raise AutoModeError("bad_param_update", f"expected boolean, got {val!r}")
    if ptype == "integer":
        if isinstance(val, bool):
            raise AutoModeError("bad_param_update", f"expected integer, got bool {val!r}")
        if isinstance(val, int):
            return val
        if isinstance(val, float) and math.isfinite(val) and val.is_integer():
            return int(val)
        if isinstance(val, str):
            try:
                return int(val.strip())
            except ValueError as err:
                raise AutoModeError("bad_param_update", f"expected integer, got {val!r}") from err
        raise AutoModeError("bad_param_update", f"expected finite integer, got {val!r}")
    if ptype == "number":
        if isinstance(val, bool):
            raise AutoModeError("bad_param_update", f"expected number, got bool {val!r}")
        try:
            fval = float(val)
        except (TypeError, ValueError) as err:
            raise AutoModeError("bad_param_update", f"expected number, got {val!r}") from err
        if not math.isfinite(fval):
            raise AutoModeError("bad_param_update", f"expected finite number, got {val!r}")
        return fval
    if ptype == "string" and not isinstance(val, str):
        raise AutoModeError("bad_param_update", f"expected string, got {val!r}")
    return val


def _validate_rel_path(rel: Any, cand_dir: Path, cand_resolved: Path) -> str:
    if not isinstance(rel, str) or not rel.strip() or "\\" in rel or rel.startswith("/"):
        raise AutoModeError("sandbox_path_violation", f"illegal candidate path: {rel!r}", {"path": rel})
    parts = PurePosixPath(rel).parts
    if not parts or ".." in parts or parts[0] in ("/", "."):
        raise AutoModeError("sandbox_path_violation", f"path traversal outside candidate dir: {rel!r}", {"path": rel})
    if rel == "executor.yaml" or rel.endswith((".yaml", ".yml")):
        raise AutoModeError(
            "sandbox_path_violation",
            f"direct YAML overwrite forbidden ({rel!r}); use param_updates", {"path": rel},
        )
    target = (cand_dir / Path(*parts)).resolve()
    try:
        target.relative_to(cand_resolved)
    except ValueError as err:
        raise AutoModeError(
            "sandbox_path_violation", f"path escapes candidate sandbox: {rel!r}", {"path": rel},
        ) from err
    return PurePosixPath(*parts).as_posix()


def _apply_search_replace(rel: str, champ_dir: Path, hunks: Any) -> str:
    if not isinstance(hunks, (list, tuple)) or not hunks:
        raise AutoModeError(
            "patch_mismatch", f"{rel}: patches must be a non-empty list of {{old, new}} hunks", {"path": rel},
        )
    src = (champ_dir / rel).resolve()
    try:
        src.relative_to(champ_dir.resolve())
    except ValueError as err:
        raise AutoModeError(
            "sandbox_path_violation", f"patch target escapes champion dir: {rel!r}", {"path": rel},
        ) from err
    if not src.is_file():
        raise AutoModeError("patch_mismatch", f"patch target file does not exist in champion: {rel!r}", {"path": rel})
    text = src.read_text(encoding="utf-8")
    for idx, hunk in enumerate(hunks, 1):
        valid_hunk = (
            isinstance(hunk, dict) and isinstance(hunk.get("old"), str)
            and bool(hunk["old"]) and isinstance(hunk.get("new"), str)
        )
        if not valid_hunk:
            raise AutoModeError(
                "patch_mismatch",
                f"{rel}: hunk #{idx} must specify non-empty string 'old' and string 'new'",
                {"path": rel, "hunk": idx},
            )
        old, new = hunk["old"], hunk["new"]
        matches = text.count(old)
        if matches != 1:
            raise AutoModeError(
                "patch_mismatch",
                f"{rel}: hunk #{idx} matched {matches} time(s); expected exactly 1 unique match",
                {"path": rel, "hunk": idx, "matches": matches},
            )
        text = text.replace(old, new, 1)
    return text


def stage_candidate(
    ws: Path | str, specs: WorkspaceSpecs | None = None, *, proposal: BackendProposal | dict[str, Any] | None = None,
    files: dict[str, str] | None = None, patches: dict[str, list[dict[str, str]]] | None = None,
    param_updates: dict[str, Any] | None = None, hypothesis: str = "", round_idx: int = 1,
    champion_pin: str | None = None, parent_pin: str | None = None, baseline_pin: str | None = None,
    approved_baseline: str | None = None, existing_versions: Iterable[int] | None = None,
    excluded_pins: Iterable[str] = (),
    override_supported_if: str | None = None, override_not_supported_if: str | None = None,
    override_reason: str = "", property_checks: Iterable[str | dict[str, Any]] | None = None,
) -> StagedCandidate:
    """Atomic pure staging with 9-axis pre/post verification gates (EV-02, AU-01, e0299f4e, 0-write on reject)."""
    ws = Path(ws)
    specs = specs or scan_workspace_specs(ws)
    if not specs.executors or not specs.runtime or not specs.benchmark:
        raise AutoModeError("incomplete_workspace", f"workspace {ws} is missing runtime/executor/benchmark specs")
    if proposal is not None:
        files = proposal.get("files") if files is None else files
        patches = proposal.get("patches") if patches is None else patches
        param_updates = proposal.get("param_updates") if param_updates is None else param_updates
        hypothesis = hypothesis or str(proposal.get("hypothesis") or "")
    by_pin = {e["pin"]: e for e in specs.executors}
    champ = (
        resolve_executor_by_pin(specs, parent_pin)
        if parent_pin else resolve_champion_executor(specs, champion_pin, excluded_pins=excluded_pins)
    )
    if baseline_pin:
        base_exec = resolve_executor_by_pin(specs, baseline_pin)
    elif approved_baseline and approved_baseline in by_pin:
        base_exec = by_pin[approved_baseline]
    else:
        base_exec = resolve_champion_executor(specs, champion_pin, excluded_pins=excluded_pins)
    extra_vers = [int(v) for v in (existing_versions or ()) if isinstance(v, int)]
    next_ver = max([e["version"] for e in specs.executors] + extra_vers) + 1
    cand_dir = ws / f"cand-v{next_ver}"
    cand_resolved = cand_dir.resolve()
    files_map, patches_map, param_map = dict(files or {}), dict(patches or {}), dict(param_updates or {})

    # Phase 1: Fail-closed path, search-replace, syntax, criteria override, and param checks (0 disk writes)
    if (override_supported_if is not None or override_not_supported_if is not None) and (
        not isinstance(override_reason, str) or not override_reason.strip()
    ):
        raise AutoModeError("override_reason_required", "Overriding supported_if requires a non-empty override_reason")
    validated_files, patched_paths, full_paths = {}, [], []
    for rel, content in files_map.items():
        norm_rel = _validate_rel_path(rel, cand_dir, cand_resolved)
        if not isinstance(content, str):
            raise AutoModeError("invalid_ai_patch_response", f"file content for {rel!r} must be a string")
        validated_files[norm_rel] = content
        full_paths.append(norm_rel)
    for rel, hunks in patches_map.items():
        norm_rel = _validate_rel_path(rel, cand_dir, cand_resolved)
        if norm_rel in validated_files:
            raise AutoModeError(
                "patch_conflict", f"path {norm_rel!r} cannot appear in both 'files' and 'patches'", {"path": norm_rel},
            )
        validated_files[norm_rel] = _apply_search_replace(norm_rel, champ["dir"], hunks)
        patched_paths.append(norm_rel)
    old_yml_txt = champ["yaml"].read_text(encoding="utf-8")
    doc = yaml.safe_load(old_yml_txt)
    declared = doc.get("params") or {}
    applied_params: dict[str, tuple[Any, Any]] = {}
    for key, val in param_map.items():
        if key == "autolab_p_env" or key not in declared or not isinstance(declared[key], dict):
            raise AutoModeError(
                "bad_param_update", f"undeclared or forbidden parameter: {key!r}", {"param": key},
            )
        coerced = _coerce_param(val, declared[key])
        old_val = declared[key].get("default")
        if type(coerced) is type(old_val) and coerced == old_val:
            continue
        applied_params[key] = (old_val, coerced)
        declared[key]["default"] = coerced
    pre_gate = verifier.run_pre_exec_gates(ws, champ["dir"], validated_files, applied_params, strict=True)
    if not validated_files and not applied_params:
        if param_map:
            raise AutoModeError("noop_param_update", "All param_updates matched existing defaults (no-op rejected)")
        raise AutoModeError("empty_patch", "No valid file edits, patches, or declared param_updates were produced")

    # Phase 2: All checks passed -> snapshot existing dirs, clone parent to cand-v<N+1>/ and rollback on gate error
    before_snap, before_bm = verifier.snapshot_workspace_dirs(ws, exclude={cand_dir.name}), benchmark_tree_digest(ws)
    if cand_dir.exists():
        shutil.rmtree(cand_dir)
    created_exp_yaml: Path | None = None
    try:
        shutil.copytree(champ["dir"], cand_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for sib in (*cand_dir.glob("*.yaml"), *cand_dir.glob("*.yml")):
            if sib.name != "executor.yaml":
                sd = yaml.safe_load(sib.read_text(encoding="utf-8"))
                if isinstance(sd, dict) and sd.get("schema") == "autolab.executor.v1":
                    sib.unlink()
        diffs, file_list = [], list(doc.get("files") or [])
        for rel, content in sorted(validated_files.items()):
            dst = cand_dir / rel
            old_txt = dst.read_text(encoding="utf-8", errors="replace") if dst.is_file() else ""
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
            if rel not in file_list:
                file_list.append(rel)
            diffs.append("".join(difflib.unified_diff(
                old_txt.splitlines(keepends=True), content.splitlines(keepends=True),
                fromfile=f"a/{rel}", tofile=f"b/cand-v{next_ver}/{rel}",
            )))
        doc["version"], doc["files"] = str(next_ver), file_list
        new_yml_txt, cand_yaml = yaml.safe_dump(doc, sort_keys=False), cand_dir / "executor.yaml"
        cand_yaml.write_text(new_yml_txt, encoding="utf-8")
        diffs.append("".join(difflib.unified_diff(
            old_yml_txt.splitlines(keepends=True), new_yml_txt.splitlines(keepends=True),
            fromfile="a/executor.yaml", tofile=f"b/cand-v{next_ver}/executor.yaml",
        )))
        code_diff = "\n".join(d for d in diffs if d).strip()
        parent_used, base_used = champ["pin"], base_exec["pin"]
        prev_pin, new_pin, suf = base_used, f"{doc['name']}@{next_ver}", f"-v{next_ver}-ab"
        parts_s = ([f"files={sorted(full_paths)}"] if full_paths else []) + (
            [f"patches={sorted(patched_paths)}"] if patched_paths else []
        ) + ([", ".join(f"{k}={o}->{n}" for k, (o, n) in sorted(applied_params.items()))] if applied_params else [])
        edit_summary = "; ".join(parts_s)
        exp_name = (sanitize_project_name(doc["name"], "exp")[: max(1, 32 - len(suf))].rstrip("._-") or "exp") + suf
        base_exp = specs.baseline_exp if isinstance(specs.baseline_exp, dict) else {}
        tier, seeds = str(base_exp.get("evidence_tier") or "smoke"), list(base_exp.get("seeds") or [1, 2, 3])
        raw_compute = base_exp.get("compute")
        compute_doc = dict(raw_compute) if isinstance(raw_compute, dict) else {"max_seconds_per_run": 60}
        raw_per = compute_doc.get("max_seconds_per_run")
        per_slot_s = float(raw_per) if raw_per is not None else float(DEFAULT_SLOT_SECONDS)
        base_lim, n_slots = dict(base_exp.get("limits") or {}), len(seeds) * 2
        limits_doc = {
            "total_seconds": max(math.ceil(per_slot_s * n_slots), math.ceil(float(base_lim.get("total_seconds") or 0))),
            "max_runs": max(n_slots, int(base_lim.get("max_runs") or 0)),
        }
        base_crit = base_exp.get("criteria") if isinstance(base_exp.get("criteria"), dict) else {}
        default_sup = str(base_crit.get("supported_if") or ("> 0.0" if specs.higher_is_better else "< 0.0"))
        default_not_sup = str(base_crit.get("not_supported_if") or ("< 0.0" if specs.higher_is_better else "> 0.0"))
        sup_rule = str(override_supported_if).strip() if override_supported_if is not None else default_sup
        not_sup_rule = (
            str(override_not_supported_if).strip() if override_not_supported_if is not None else default_not_sup
        )
        ov_note = (
            f" [criteria_override: supported_if={sup_rule!r}, not_supported_if={not_sup_rule!r}, "
            f"reason={override_reason.strip()}]"
            if (override_supported_if is not None or override_not_supported_if is not None) else ""
        )
        desc_s = truncate_text(
            f"Candidate {new_pin} (from {parent_used}) vs {base_used} ({edit_summary}).{ov_note}", 4000,
        )
        base_arm_name = "baseline" if baseline_pin else "champion"
        exp_doc: dict[str, Any] = {
            "schema": "autolab.exp.v1",
            "name": exp_name,
            "version": "1",
            "evidence_tier": tier,
            "hypothesis": (hypothesis or f"Candidate {new_pin}")[:1800],
            "description": desc_s,
            "runtime": specs.runtime,
            "benchmark": specs.benchmark,
            "design": {
                "kind": "ab",
                "arms": {
                    base_arm_name: {"executor": base_used},
                    "candidate": {"executor": new_pin},
                },
            },
            "seeds": seeds,
            "criteria": {
                "evaluator": specs.evaluator,
                "metric": specs.metric,
                "compare": f"candidate - {base_arm_name}",
                "supported_if": sup_rule,
                "not_supported_if": not_sup_rule,
            },
            "compute": compute_doc,
            "limits": limits_doc,
        }
        if specs.environment:
            exp_doc["environment"] = specs.environment
        exp_yaml = ws / f"exp-v{next_ver}.yaml"
        exp_yaml.write_text(yaml.safe_dump(exp_doc, sort_keys=False), encoding="utf-8")
        created_exp_yaml = exp_yaml
        post_gate = verifier.run_post_stage_gates(
            ws, cand_dir, before_snap, before_bm, exp_doc, specs.baseline_exp,
            override_reason=override_reason, property_checks=property_checks, strict=True,
        )
        stage_digest = hashlib.sha256(f"{new_pin}|{code_diff}".encode("utf-8")).hexdigest()[:10]
        stage_id = f"stage-v{next_ver}-{stage_digest}"
        manifest_path = cand_dir / STAGE_MANIFEST_FILE
        manifest_doc: dict[str, Any] = {
            "schema": STAGE_MANIFEST_SCHEMA,
            "stage_id": stage_id,
            "cand_dir": str(cand_dir),
            "cand_yaml": str(cand_yaml),
            "exp_yaml": str(exp_yaml),
            "prev_pin": prev_pin,
            "new_pin": new_pin,
            "code_parent": parent_used,
            "baseline_pin": base_used,
            "candidate_pin": new_pin,
            "version": next_ver,
            "edit_summary": edit_summary,
            "code_diff": code_diff,
            "is_physical": specs.is_physical,
            "hypothesis": (hypothesis or f"Candidate {new_pin}")[:1800],
            "created_at": time.time(),
        }
        _write_json_atomic(manifest_path, manifest_doc)
    except BaseException:
        shutil.rmtree(cand_dir, ignore_errors=True)
        if created_exp_yaml is not None:
            created_exp_yaml.unlink(missing_ok=True)
        raise
    gate_doc = {"schema": verifier.GATE_SCHEMA, "ok": True, "axes": {**pre_gate["axes"], **post_gate["axes"]}}
    return StagedCandidate(
        cand_dir=cand_dir, cand_yaml=cand_yaml, exp_yaml=exp_yaml,
        prev_pin=prev_pin, new_pin=new_pin, version=next_ver,
        code_diff=code_diff, edit_summary=edit_summary, is_physical=specs.is_physical,
        code_parent=parent_used, baseline_pin=base_used, candidate_pin=new_pin,
        stage_id=stage_id, stage_manifest=manifest_path, verification=gate_doc,
    )


def _write_json_atomic(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".stg-", dir=str(target.parent))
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


def _read_stage_manifest_file(manifest_path: Path) -> dict[str, Any]:
    if manifest_path.is_symlink():
        raise AutoModeError("sandbox_path_violation", f"Symlink stage manifest forbidden: {manifest_path}")
    try:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AutoModeError(
            "corrupt_stage_manifest", f"Unreadable stage manifest {manifest_path}: {err}", {"path": str(manifest_path)},
        ) from err
    if not isinstance(doc, dict) or doc.get("schema") != STAGE_MANIFEST_SCHEMA:
        raise AutoModeError(
            "corrupt_stage_manifest", f"Invalid stage manifest schema in {manifest_path}", {"path": str(manifest_path)},
        )
    return doc


def update_stage_manifest(manifest_path: Path | str, updates: dict[str, Any]) -> dict[str, Any]:
    """Atomically attach extra metadata (such as causal msg_id/trace_id) to a stage_manifest.json."""
    mp = Path(manifest_path)
    doc = _read_stage_manifest_file(mp)
    merged = {**doc, **updates}
    _write_json_atomic(mp, merged)
    return merged


def load_stage_manifest(
    ws: Path | str, *, cand_yaml: Path | str | None = None, stage_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve stage_manifest.json by stage_id or sibling cand_yaml inside workspace (fail-closed)."""
    ws_resolved = Path(ws).resolve()
    if stage_id is not None:
        clean_id = str(stage_id).strip()
        if not _SAFE_STAGE_ID_RE.fullmatch(clean_id):
            raise AutoModeError(
                "invalid_stage_id", f"Invalid stage_id {stage_id!r}; expected slug like 'stage-v3-...'",
                {"stage_id": stage_id},
            )
        for cand_dir in sorted(ws_resolved.glob("cand-v*")):
            if cand_dir.is_symlink() or not cand_dir.is_dir():
                continue
            mp = cand_dir / STAGE_MANIFEST_FILE
            if not mp.exists() and not mp.is_symlink():
                continue
            doc = _read_stage_manifest_file(mp)
            if doc.get("stage_id") == clean_id:
                return doc
        raise AutoModeError(
            "unknown_stage_id",
            f"stage_id {clean_id!r} was not found under workspace {ws_resolved}",
            {"stage_id": clean_id},
        )
    if cand_yaml is not None:
        cp = Path(cand_yaml).resolve()
        try:
            cp.relative_to(ws_resolved)
        except ValueError as err:
            raise AutoModeError(
                "sandbox_path_violation", f"cand_yaml escapes workspace {ws_resolved}: {cp}", {"path": str(cand_yaml)},
            ) from err
        mp = cp.parent / STAGE_MANIFEST_FILE
        if mp.exists() or mp.is_symlink():
            return _read_stage_manifest_file(mp)
    return None


sandbox_apply_patch = stage_candidate
