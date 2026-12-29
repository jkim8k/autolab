"""Pure candidate staging sandbox & workspace scanner (P1/P3/P7/P8 — ZERO pipeline/ledger/network I/O).

INPUT : (WorkspacePath, BackendProposal | files & param_updates)
OUTPUT: Frozen WorkspaceSpecs / StagedCandidate (cand-v<N+1>/, unified_diff, exp-v<N+1>.yaml)
PURITY: Strictly filesystem staging with 0-write path-traversal, YAML-overwrite, and compile() guards
MODULE_VERSION 1.0
"""

from dataclasses import asdict, dataclass
import difflib
import re
import shutil
from pathlib import Path, PurePosixPath

import yaml

from .agent_backends import AutoModeError

MODULE_VERSION = "1.0"
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_MAX_SRC_BYTES = 24576


class _DictAccessMixin:
    def __getitem__(self, key):
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class WorkspaceSpecs(_DictAccessMixin):
    workspace: Path
    runtime: str | None
    benchmark: str | None
    evaluator: str | None
    metric: str | None
    environment: str | None
    executors: tuple[dict, ...]
    is_physical: bool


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


def sanitize_project_name(raw, fallback="my-project"):
    cand = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip("-._")[:32]
    return cand if _SAFE_NAME_RE.fullmatch(cand) else fallback


def assert_sim_only_workspace(ws=None, template_id=None, home=None):
    """Fail-closed guard refusing hardware_in_loop / real_robot / clearance-gated workspaces."""
    scan_dirs = []
    if ws and Path(ws).is_dir():
        scan_dirs.append(Path(ws))
    elif template_id:
        bases = (Path(home) / "tutorials" if home else None, Path(__file__).resolve().parents[1] / "tutorials")
        for base in bases:
            if base and (base / template_id).is_dir():
                scan_dirs.append(base / template_id)
                break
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
            req_clr = bool((doc.get("safety") or {}).get("require_clearance"))
            if mode in ("hardware_in_loop", "real_robot") or req_clr:
                pin = f"{doc.get('name')}@{doc.get('version')}"
                raise AutoModeError(
                    "auto_mode_hardware_forbidden",
                    f"Auto Mode is forbidden for {mode!r} / clearance-gated environment {pin}",
                    {"environment": pin, "mode": mode},
                )


def scan_workspace_specs(ws):
    """Pure scan: WorkspacePath -> WorkspaceSpecs (sorted executors, runtime, benchmark, optional environment)."""
    ws = Path(ws)
    rt_pin = bm_pin = bm_eval = bm_metric = env_pin = None
    entry_rt = entry_bm = entry_env = None
    mf_path = ws / "template.yaml"
    if mf_path.is_file():
        try:
            mf = yaml.safe_load(mf_path.read_text(encoding="utf-8")) or {}
            ep = ws / str(mf.get("entry_exp") or "")
            if ep.is_file():
                edoc = yaml.safe_load(ep.read_text(encoding="utf-8")) or {}
                if isinstance(edoc, dict):
                    entry_rt, entry_bm = edoc.get("runtime"), edoc.get("benchmark")
                    if isinstance(edoc.get("environment"), str):
                        entry_env = edoc.get("environment")
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError(
                "invalid_workspace_spec", f"Unreadable manifest/entry exp in {ws}: {err}", {"path": str(mf_path)}
            ) from err
    execs = []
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
        if sc == "autolab.runtime.v1" and pin and (not rt_pin or pin == entry_rt):
            rt_pin = pin
        elif sc == "autolab.benchmark.v1" and pin and (not bm_pin or pin == entry_bm):
            bm_pin = pin
            evals = doc.get("evaluators") or []
            bm_eval = evals[0]["name"] if evals else "eval"
            bm_metric = ((doc.get("metrics") or {}).get("primary") or {}).get("name") or "score"
        elif sc == "autolab_p.environment.v1" and pin and (not env_pin or pin == entry_env):
            env_pin = pin
        elif sc == "autolab.executor.v1" and pin:
            ver_s = str(doc.get("version") or "1")
            ver_i = int(ver_s) if ver_s.isdigit() else 1
            execs.append({"dir": yp.parent, "yaml": yp, "doc": doc, "name": doc["name"], "version": ver_i, "pin": pin})
    execs.sort(key=lambda x: (x["version"], x["pin"]))
    return WorkspaceSpecs(
        workspace=ws, runtime=rt_pin, benchmark=bm_pin, evaluator=bm_eval, metric=bm_metric,
        environment=env_pin, executors=tuple(execs), is_physical=bool(env_pin),
    )


workspace_specs = scan_workspace_specs


def read_champion_sources(specs):
    """Pure read: WorkspaceSpecs -> (champion_pin, declared_params, source_files)."""
    if not specs.executors or not specs.runtime or not specs.benchmark:
        raise AutoModeError(
            "incomplete_workspace",
            f"workspace {specs.workspace} is missing runtime/executor/benchmark specs",
        )
    champ = specs.executors[-1]
    cdir = champ["dir"]
    src_files, used = {}, 0
    for rel in list(champ["doc"].get("files") or []):
        fp = cdir / rel
        if fp.is_file() and used < _MAX_SRC_BYTES:
            txt = fp.read_text(encoding="utf-8", errors="replace")
            take = txt[: max(0, _MAX_SRC_BYTES - used)]
            src_files[rel] = take
            used += len(take)
    declared = {
        k: v for k, v in (champ["doc"].get("params") or {}).items()
        if k != "autolab_p_env" and isinstance(v, dict)
    }
    return champ["pin"], declared, src_files


def champion_params(ws):
    if not ws or not Path(ws).is_dir():
        return None
    specs = scan_workspace_specs(ws)
    if not specs.executors:
        return None
    champ = specs.executors[-1]
    raw_p = champ["doc"].get("params") or {}
    clean = {
        k: v.get("default")
        for k, v in raw_p.items()
        if k != "autolab_p_env" and isinstance(v, dict) and "default" in v
    }
    return {"pin": champ["pin"], "params": clean, "is_physical": specs.is_physical}


def _coerce_param(val, schema):
    ptype = (schema or {}).get("type")
    if ptype == "boolean":
        if isinstance(val, bool):
            return val
        if isinstance(val, str) and val.lower() in ("true", "false"):
            return val.lower() == "true"
        raise AutoModeError("bad_param_update", f"expected boolean, got {val!r}")
    if ptype == "integer":
        return int(val)
    if ptype == "number":
        return float(val)
    if ptype == "string":
        return str(val)
    return val


def stage_candidate(ws, specs=None, *, proposal=None, files=None, param_updates=None, hypothesis="", round_idx=1):
    """Atomic pure staging: (WorkspacePath, BackendProposal|files/params) -> StagedCandidate.

    Validates every relative path (no traversal, no YAML overwrite) and Python syntax via compile()
    with ZERO writes on disk before cloning champion to cand-v<N+1>/ and writing unified_diff + exp-v<N+1>.yaml.
    """
    ws = Path(ws)
    specs = specs or scan_workspace_specs(ws)
    if not specs.executors or not specs.runtime or not specs.benchmark:
        raise AutoModeError("incomplete_workspace", f"workspace {ws} is missing runtime/executor/benchmark specs")
    if proposal is not None:
        files = proposal.get("files") if files is None else files
        param_updates = proposal.get("param_updates") if param_updates is None else param_updates
        hypothesis = hypothesis or str(proposal.get("hypothesis") or "")
    champ = specs.executors[-1]
    next_ver = champ["version"] + 1
    cand_dir = ws / f"cand-v{next_ver}"
    cand_resolved = cand_dir.resolve()
    files_map = dict(files or {})
    param_map = dict(param_updates or {})

    # Phase 1: Fail-closed path & syntax checks with ZERO disk writes
    validated_files = {}
    for rel, content in files_map.items():
        if not isinstance(rel, str) or not rel.strip() or "\\" in rel or rel.startswith("/"):
            raise AutoModeError("sandbox_path_violation", f"illegal candidate path: {rel!r}", {"path": rel})
        parts = PurePosixPath(rel).parts
        if not parts or ".." in parts or parts[0] in ("/", "."):
            raise AutoModeError(
                "sandbox_path_violation", f"path traversal outside candidate dir: {rel!r}", {"path": rel},
            )
        if rel == "executor.yaml" or rel.endswith((".yaml", ".yml")):
            raise AutoModeError(
                "sandbox_path_violation",
                f"direct YAML overwrite forbidden ({rel!r}); use param_updates",
                {"path": rel},
            )
        target = (cand_dir / Path(*parts)).resolve()
        try:
            target.relative_to(cand_resolved)
        except ValueError as err:
            raise AutoModeError(
                "sandbox_path_violation", f"path escapes candidate sandbox: {rel!r}", {"path": rel},
            ) from err
        if rel.endswith(".py"):
            try:
                compile(content, f"<cand-v{next_ver}/{rel}>", "exec")
            except SyntaxError as err:
                raise AutoModeError("syntax_error", f"invalid Python syntax in {rel}: {err}", {"path": rel}) from err
        validated_files[PurePosixPath(*parts).as_posix()] = content

    old_yml_txt = champ["yaml"].read_text(encoding="utf-8")
    doc = yaml.safe_load(old_yml_txt)
    declared = doc.get("params") or {}
    applied_params = {}
    for key, val in param_map.items():
        if key == "autolab_p_env" or key not in declared or not isinstance(declared[key], dict):
            continue
        coerced = _coerce_param(val, declared[key])
        applied_params[key] = (declared[key].get("default"), coerced)
        declared[key]["default"] = coerced
    if not validated_files and not applied_params:
        raise AutoModeError("empty_patch", "No valid file edits or declared param_updates were produced")

    # Phase 2: All checks passed -> clone champion to cand-v<N+1>/ and apply edits
    if cand_dir.exists():
        shutil.rmtree(cand_dir)
    shutil.copytree(champ["dir"], cand_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    diffs = []
    file_list = list(doc.get("files") or [])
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

    doc["version"] = str(next_ver)
    doc["files"] = file_list
    new_yml_txt = yaml.safe_dump(doc, sort_keys=False)
    cand_yaml = cand_dir / "executor.yaml"
    cand_yaml.write_text(new_yml_txt, encoding="utf-8")
    diffs.append("".join(difflib.unified_diff(
        old_yml_txt.splitlines(keepends=True), new_yml_txt.splitlines(keepends=True),
        fromfile="a/executor.yaml", tofile=f"b/cand-v{next_ver}/executor.yaml",
    )))
    code_diff = "\n".join(d for d in diffs if d).strip()
    prev_pin, new_pin = champ["pin"], f"{doc['name']}@{next_ver}"
    parts_s = [f"files={sorted(validated_files)}"] if validated_files else []
    if applied_params:
        parts_s.append(", ".join(f"{k}={o}->{n}" for k, (o, n) in sorted(applied_params.items())))
    edit_summary = "; ".join(parts_s)
    exp_name = sanitize_project_name(f"{doc['name']}-v{next_ver}-ab", f"exp-v{next_ver}")
    exp_doc = {
        "schema": "autolab.exp.v1", "name": exp_name, "version": "1", "evidence_tier": "smoke",
        "hypothesis": (hypothesis or f"Candidate {new_pin}")[:1800],
        "description": f"Candidate {new_pin} vs {prev_pin} ({edit_summary}).",
        "runtime": specs.runtime, "benchmark": specs.benchmark,
        "design": {"kind": "ab", "arms": {"champion": {"executor": prev_pin}, "candidate": {"executor": new_pin}}},
        "seeds": [1, 2, 3],
        "criteria": {
            "evaluator": specs.evaluator, "metric": specs.metric,
            "compare": "candidate - champion", "supported_if": ">= 0.0", "not_supported_if": "< -0.05",
        },
        "compute": {"max_seconds_per_run": 60}, "limits": {"total_seconds": 360, "max_runs": 6},
    }
    if specs.environment:
        exp_doc["environment"] = specs.environment
    exp_yaml = ws / f"exp-v{next_ver}.yaml"
    exp_yaml.write_text(yaml.safe_dump(exp_doc, sort_keys=False), encoding="utf-8")
    return StagedCandidate(
        cand_dir=cand_dir, cand_yaml=cand_yaml, exp_yaml=exp_yaml,
        prev_pin=prev_pin, new_pin=new_pin, version=next_ver,
        code_diff=code_diff, edit_summary=edit_summary, is_physical=specs.is_physical,
    )


sandbox_apply_patch = stage_candidate
