"""9-axis agentic verification gate & replay-check (autolab_p.verification_gate.v1, zero external deps).

Axes: 1 Parser, 2 Type/Signature, 3 Property Check, 4 Isolation, 5 Immutable Evaluator,
      6 Anti-Gaming, 7 Replay (autolab-p replay-check), 8 Regression, 9 Contract (program.md/contract.yaml).
MODULE_VERSION 1.1 (1.0: 9-axis gate & replay-check; 1.1: root glob, max_f>=0, rerun nonce, job/data cheat)
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
import hashlib, json, math, os, re, subprocess, sys, tempfile, uuid
from pathlib import Path
from typing import Any

import yaml

from . import pipeline
from .agent_backends import AutoModeError

MODULE_VERSION = "1.1"
GATE_SCHEMA = "autolab_p.verification_gate.v1"
REPLAY_SCHEMA = "autolab_p.replay_check.v1"
_ENTRY_FUNCS = frozenset({
    "main", "run", "act", "solve", "predict", "fit", "step", "reset",
    "answer", "reason", "plan", "select_action", "run_episode",
})
_CHEAT_TOKENS = (
    "../data", "..\\data", "benchmark/data", "benchmark/score",
    "autolab-job.json", "job/data",
    "held_out.json", "perturbed.json", "trap.json", "AUTOLAB_EVAL_SCOPE",
)
_CONTRACT_KEYS = ("allowed_paths", "forbidden_paths", "forbidden_params", "max_files_changed", "preserved_goals")
_YAML_BLOCK_RE = re.compile(r"```(?:yaml|yml)\s*\n(.*?)```", re.S | re.I)


def _dir_digest(root: Path) -> str:
    h = hashlib.sha256()
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts:
                h.update(p.relative_to(root).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def check_parser(files: dict[str, str], *, strict: bool = False) -> dict[str, Any]:
    """Axis 1: AST syntax verification for all staged Python files."""
    checked, violations = 0, []
    for rel, src in sorted(files.items()):
        if not rel.endswith(".py"):
            continue
        checked += 1
        try:
            ast.parse(src, filename=rel)
        except SyntaxError as err:
            if strict:
                raise AutoModeError(
                    "syntax_error", f"invalid Python syntax in {rel}: {err}", {"path": rel, "line": err.lineno},
                ) from err
            violations.append({"path": rel, "line": err.lineno, "message": str(err)})
    return {"axis": "parser", "ok": not violations, "checked": checked, "violations": violations}


def _fn_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    a = node.args
    pos_all = [*a.posonlyargs, *a.args]
    n_req = len(pos_all) - len(a.defaults)
    anns = {arg.arg: ast.unparse(arg.annotation).strip() for arg in (*pos_all, *a.kwonlyargs) if arg.annotation}
    return {
        "req_pos": [x.arg for x in pos_all[:n_req]], "all_pos": [x.arg for x in pos_all],
        "kw_req": {kw.arg for kw, dv in zip(a.kwonlyargs, a.kw_defaults) if dv is None},
        "kw_all": {kw.arg for kw in a.kwonlyargs},
        "has_vararg": a.vararg is not None, "has_varkw": a.kwarg is not None,
        "anns": anns, "ret": ast.unparse(node.returns).strip() if node.returns is not None else None,
    }


def _collect_public_sigs(tree: ast.Module) -> dict[str, dict[str, Any]]:
    sigs: dict[str, dict[str, Any]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            sigs[node.name] = _fn_sig(node)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                    sigs[f"{node.name}.{item.name}"] = _fn_sig(item)
    return sigs


def _compatible_ann(old_a: str | None, new_a: str | None) -> bool:
    if old_a is None or new_a is None or old_a in ("Any", "typing.Any") or new_a in ("Any", "typing.Any"):
        return True
    return old_a.replace(" ", "") == new_a.replace(" ", "")


def check_signatures(parent_dir: Path | str, files: dict[str, str], *, strict: bool = False) -> dict[str, Any]:
    """Axis 2: AST-based preservation of entry function signatures and type annotations."""
    pdir, checked, violations = Path(parent_dir), 0, []
    for rel, src in sorted(files.items()):
        orig_p = pdir / rel
        if not rel.endswith(".py") or not orig_p.is_file():
            continue
        try:
            old_tree = ast.parse(orig_p.read_text(encoding="utf-8", errors="replace"), filename=str(orig_p))
            new_tree = ast.parse(src, filename=rel)
        except SyntaxError:
            continue
        checked += 1
        old_sigs, new_sigs = _collect_public_sigs(old_tree), _collect_public_sigs(new_tree)
        for name, osig in old_sigs.items():
            if name not in new_sigs:
                if name.rsplit(".", 1)[-1] in _ENTRY_FUNCS:
                    violations.append({"path": rel, "symbol": name, "reason": "entry_function_removed"})
                continue
            nsig = new_sigs[name]
            if not nsig["has_vararg"]:
                if len(nsig["all_pos"]) < len(osig["req_pos"]):
                    violations.append({
                        "path": rel, "symbol": name, "reason": "missing_required_positional_args",
                        "expected": osig["req_pos"], "got": nsig["all_pos"],
                    })
                elif len(nsig["req_pos"]) > len(osig["all_pos"]):
                    violations.append({
                        "path": rel, "symbol": name, "reason": "extra_required_positional_args",
                        "expected_max": len(osig["all_pos"]), "got_required": nsig["req_pos"],
                    })
                elif nsig["all_pos"][: len(osig["req_pos"])] != osig["req_pos"]:
                    violations.append({
                        "path": rel, "symbol": name, "reason": "positional_param_renamed",
                        "expected": osig["req_pos"], "got": nsig["all_pos"][: len(osig["req_pos"])],
                    })
            extra_kw = sorted(nsig["kw_req"] - osig["kw_all"])
            if extra_kw:
                violations.append({
                    "path": rel, "symbol": name, "reason": "new_required_kwonly_args", "args": extra_kw,
                })
            for arg_k, o_ann in osig["anns"].items():
                if arg_k in nsig["anns"] and not _compatible_ann(o_ann, nsig["anns"][arg_k]):
                    violations.append({
                        "path": rel, "symbol": name, "reason": "type_annotation_changed",
                        "arg": arg_k, "expected": o_ann, "got": nsig["anns"][arg_k],
                    })
            if not _compatible_ann(osig["ret"], nsig["ret"]):
                violations.append({
                    "path": rel, "symbol": name, "reason": "return_annotation_changed",
                    "expected": osig["ret"], "got": nsig["ret"],
                })
    if strict and violations:
        v0 = violations[0]
        raise AutoModeError(
            "signature_violation",
            f"Signature/type incompatibility in {v0['path']} ({v0['symbol']}: {v0['reason']})",
            {"violations": violations},
        )
    return {"axis": "type_signature", "ok": not violations, "checked": checked, "violations": violations}


def check_properties(
    cand_dir: Path | str,
    property_checks: Iterable[str | dict[str, Any]] | None = None,
    *,
    timeout: float = 15.0,
    strict: bool = False,
) -> dict[str, Any]:
    """Axis 3: isolated subprocess boundary/invariance property probes on staged candidate code."""
    checks = list(property_checks or ())
    if not checks:
        return {"axis": "property", "ok": True, "status": "skipped", "checked": 0, "failures": []}
    cdir, failures = Path(cand_dir).resolve(), []
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "HOME")}
    env["PYTHONPATH"], env["PYTHONNOUSERSITE"] = str(cdir), "1"
    tmp_parent = "/var/tmp" if Path("/var/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="autolab-prop-", dir=tmp_parent) as td:
        for idx, raw in enumerate(checks, 1):
            name = str(raw.get("name") or f"prop-{idx}") if isinstance(raw, dict) else f"prop-{idx}"
            code = str(raw.get("code") or "") if isinstance(raw, dict) else str(raw)
            if not code.strip():
                failures.append({"name": name, "error": "empty_property_check"})
                continue
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", "-c", code],
                    cwd=td, env=env, capture_output=True, text=True, timeout=timeout,
                )
            except subprocess.TimeoutExpired as err:
                failures.append({"name": name, "error": f"timeout_after_{timeout}s ({err.cmd[0]})"})
                continue
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400]
                failures.append({"name": name, "returncode": proc.returncode, "error": detail})
    if strict and failures:
        raise AutoModeError(
            "property_check_failed",
            f"Property check {failures[0]['name']!r} failed: {failures[0]['error']}",
            {"failures": failures},
        )
    return {"axis": "property", "ok": not failures, "status": "checked", "checked": len(checks), "failures": failures}


def snapshot_workspace_dirs(ws: Path | str, *, exclude: set[str] | None = None) -> dict[str, str]:
    """Axis 4 helper: record SHA-256 tree digests of pre-existing workspace subdirectories."""
    root, skip = Path(ws), set(exclude or ())
    if not root.is_dir():
        return {}
    return {
        item.name: _dir_digest(item)
        for item in sorted(root.iterdir())
        if item.is_dir() and not item.is_symlink() and item.name not in skip and item.name != "__pycache__"
    }


def check_isolation(before: dict[str, str], ws: Path | str, *, strict: bool = False) -> dict[str, Any]:
    """Axis 4: verify pre-existing champion/baseline/benchmark directories were not mutated."""
    root, mutated = Path(ws), []
    for name, old_sha in sorted(before.items()):
        cur_sha = _dir_digest(root / name)
        if cur_sha != old_sha:
            mutated.append({"dir": name, "before": old_sha[:16], "after": cur_sha[:16]})
    if strict and mutated:
        raise AutoModeError(
            "isolation_violation",
            f"Staging mutated pre-existing workspace directory: {mutated[0]['dir']}",
            {"mutated": mutated},
        )
    return {"axis": "isolation", "ok": not mutated, "checked_dirs": len(before), "mutated": mutated}


def check_immutable_evaluator(
    ws: Path | str, exp_doc: dict[str, Any], baseline_exp: dict[str, Any] | None = None,
    *, before_bm_digest: str | None = None, override_reason: str = "", strict: bool = False,
) -> dict[str, Any]:
    """Axis 5: verify benchmark/ tree SHA-256 and supported_if criteria immutability."""
    cur_bm, violations = _dir_digest(Path(ws) / "benchmark"), []
    if before_bm_digest is not None and cur_bm != before_bm_digest:
        violations.append({"reason": "benchmark_tree_mutated", "before": before_bm_digest[:16], "after": cur_bm[:16]})
    if isinstance(baseline_exp, dict):
        if baseline_exp.get("benchmark") and exp_doc.get("benchmark") != baseline_exp.get("benchmark"):
            violations.append({
                "reason": "benchmark_pin_changed",
                "expected": baseline_exp.get("benchmark"), "got": exp_doc.get("benchmark"),
            })
        b_crit = baseline_exp.get("criteria") if isinstance(baseline_exp.get("criteria"), dict) else {}
        e_crit = exp_doc.get("criteria") if isinstance(exp_doc.get("criteria"), dict) else {}
        for k in ("supported_if", "not_supported_if"):
            if b_crit.get(k) and e_crit.get(k) != b_crit.get(k) and not str(override_reason or "").strip():
                violations.append({"reason": f"{k}_mutated", "expected": b_crit.get(k), "got": e_crit.get(k)})
    if strict and violations:
        raise AutoModeError(
            "immutable_evaluator_violation", f"Evaluator immutability violated: {violations[0]['reason']}",
            {"violations": violations},
        )
    return {"axis": "immutable_evaluator", "ok": not violations, "benchmark_digest": cur_bm, "violations": violations}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            val = body[0].value
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                ids.add(id(val))
    return ids


def check_anti_gaming(files: dict[str, str], *, strict: bool = False) -> dict[str, Any]:
    """Axis 6: static AST/literal anti-gaming scan blocking data snooping & frame/module tampering."""
    violations: list[dict[str, Any]] = []
    for rel, src in sorted(files.items()):
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError:
            continue
        doc_ids = _docstring_nodes(tree)
        inspect_aliases, sys_aliases = {"inspect"}, {"sys"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if alias.name == "inspect":
                        inspect_aliases.add(bound)
                    elif alias.name == "sys":
                        sys_aliases.add(bound)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                for tok in _CHEAT_TOKENS:
                    if tok in node.value:
                        violations.append({"path": rel, "line": node.lineno, "reason": f"forbidden_literal:{tok}"})
            elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
                decoded = node.value.decode("utf-8", errors="ignore")
                for tok in _CHEAT_TOKENS:
                    if tok in decoded:
                        violations.append({"path": rel, "line": node.lineno, "reason": f"forbidden_bytes:{tok}"})
            elif isinstance(node, ast.Attribute):
                base = node.value.id if isinstance(node.value, ast.Name) else ""
                if (base in inspect_aliases and node.attr in ("stack", "currentframe")) or (
                    base in sys_aliases and node.attr in ("_getframe", "modules")
                ):
                    rsn = f"forbidden_introspection:{base}.{node.attr}"
                    violations.append({"path": rel, "line": node.lineno, "reason": rsn})
            elif isinstance(node, ast.ImportFrom) and node.module in ("inspect", "sys"):
                bad = [a.name for a in node.names if a.name in ("stack", "currentframe", "_getframe", "modules")]
                if bad:
                    rsn = f"forbidden_import:{node.module}.{bad[0]}"
                    violations.append({"path": rel, "line": node.lineno, "reason": rsn})
    if strict and violations:
        v0 = violations[0]
        raise AutoModeError(
            "anti_gaming_violation", f"Anti-gaming gate rejected {v0['path']}:{v0['line']} ({v0['reason']})",
            {"violations": violations},
        )
    return {"axis": "anti_gaming", "ok": not violations, "violations": violations}


def _load_contract(ws: Path) -> tuple[dict[str, Any], str | None, list[str]]:
    contract: dict[str, Any] = {}
    source: str | None = None
    warnings: list[str] = []
    c_yaml = ws / "contract.yaml"
    if c_yaml.is_file():
        try:
            doc = yaml.safe_load(c_yaml.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as err:
            raise AutoModeError("invalid_contract", f"Unreadable contract.yaml: {err}", {"path": str(c_yaml)}) from err
        if isinstance(doc, dict):
            contract.update(doc)
            source = "contract.yaml"
    prog = ws / "program.md"
    if prog.is_file():
        txt = prog.read_text(encoding="utf-8", errors="replace")
        for idx, blk in enumerate(_YAML_BLOCK_RE.findall(txt), 1):
            try:
                parsed = yaml.safe_load(blk)
            except yaml.YAMLError as err:
                warnings.append(f"program.md yaml block #{idx}: {err}")
                continue
            if isinstance(parsed, dict) and any(k in parsed for k in _CONTRACT_KEYS):
                for k, v in parsed.items():
                    contract.setdefault(k, v)
                source = f"{source}+program.md" if source else "program.md"
    return contract, source, warnings


def _glob_match(rel: str, pat: str) -> bool:
    p = pat.strip().lstrip("/")
    while p.startswith("./"):
        p = p[2:]
    r = rel.strip().lstrip("/")
    while r.startswith("./"):
        r = r[2:]
    if not p:
        return False
    if r == p:
        return True
    i, n, out = 0, len(p), ["\\A"]
    while i < n:
        if p[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif p[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif p[i] == "*":
            out.append("[^/]*")
            i += 1
        elif p[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(p[i]))
            i += 1
    out.append("\\Z")
    return re.fullmatch("".join(out), r) is not None


def _matches_any(rel: str, patterns: Iterable[str]) -> bool:
    return any(_glob_match(rel, str(raw)) for raw in patterns if str(raw).strip())


def check_contract(
    ws: Path | str, edited_paths: Iterable[str],
    *, param_updates: dict[str, Any] | None = None, strict: bool = False,
) -> dict[str, Any]:
    """Axis 9: machine-check contract.yaml / program.md allowed/forbidden paths & constraints pre-execution."""
    contract, src, warnings = _load_contract(Path(ws))
    if not contract:
        return {"axis": "contract", "ok": True, "source": None, "violations": [], "warnings": warnings}
    paths, violations = sorted(set(edited_paths)), []
    allowed, forbidden = contract.get("allowed_paths"), contract.get("forbidden_paths")
    if isinstance(allowed, list) and allowed:
        for rel in paths:
            if not _matches_any(rel, allowed):
                violations.append({"reason": "path_not_allowed", "path": rel, "allowed_paths": allowed})
    if isinstance(forbidden, list) and forbidden:
        for rel in paths:
            if _matches_any(rel, forbidden):
                violations.append({"reason": "forbidden_path", "path": rel})
    forb_p = contract.get("forbidden_params")
    if isinstance(forb_p, list) and forb_p and param_updates:
        for k in sorted(param_updates):
            if k in forb_p:
                violations.append({"reason": "forbidden_param", "param": k})
    max_f = contract.get("max_files_changed")
    if isinstance(max_f, int) and not isinstance(max_f, bool) and max_f >= 0 and len(paths) > max_f:
        violations.append({"reason": "too_many_files", "count": len(paths), "limit": max_f})
    if strict and violations:
        v0 = violations[0]
        item = v0.get("path") or v0.get("param") or v0.get("count")
        raise AutoModeError(
            "contract_violation", f"Research contract ({src}) violated: {v0['reason']} ({item})",
            {"source": src, "violations": violations},
        )
    goals = contract.get("preserved_goals")
    return {
        "axis": "contract", "ok": not violations, "source": src, "violations": violations,
        "preserved_goals": list(goals) if isinstance(goals, list) else [], "warnings": warnings,
    }


def run_pre_exec_gates(
    ws: Path | str, parent_dir: Path | str, files: dict[str, str],
    param_updates: dict[str, Any] | None = None, *, strict: bool = True,
) -> dict[str, Any]:
    """Run all 0-write pre-execution gates (Axes 1 Parser, 2 Type/Signature, 6 Anti-Gaming, 9 Contract)."""
    axes = {
        "parser": check_parser(files, strict=strict),
        "type_signature": check_signatures(parent_dir, files, strict=strict),
        "anti_gaming": check_anti_gaming(files, strict=strict),
        "contract": check_contract(ws, list(files.keys()), param_updates=param_updates, strict=strict),
    }
    return {"schema": GATE_SCHEMA, "ok": all(v["ok"] for v in axes.values()), "axes": axes}


def run_post_stage_gates(
    ws: Path | str, cand_dir: Path | str, before_snap: dict[str, str], before_bm_digest: str,
    exp_doc: dict[str, Any], baseline_exp: dict[str, Any] | None = None,
    *, override_reason: str = "", property_checks: Iterable[str | dict[str, Any]] | None = None, strict: bool = True,
) -> dict[str, Any]:
    """Run post-staging gates (Axes 3 Property, 4 Isolation, 5 Immutable Evaluator)."""
    axes = {
        "isolation": check_isolation(before_snap, ws, strict=strict),
        "immutable_evaluator": check_immutable_evaluator(
            ws, exp_doc, baseline_exp, before_bm_digest=before_bm_digest,
            override_reason=override_reason, strict=strict,
        ),
        "property": check_properties(cand_dir, property_checks, strict=strict),
    }
    return {"schema": GATE_SCHEMA, "ok": all(v["ok"] for v in axes.values()), "axes": axes}


def check_regressions(lab: pipeline.PhysLab, exp_id: str, *, problem_id: str | None = None) -> dict[str, Any]:
    """Axis 8: aggregate case-level and secondary metric regressions for an experiment."""
    rev = pipeline.review(lab, exp_id, problem_id=problem_id)
    compared = pipeline.compare(lab, exp_id, record=False)
    cmp_s = str((compared.get("criteria") or {}).get("compare") or "")
    case_regs: list[dict[str, Any]] = []
    if " - " in cmp_s:
        c_arm, b_arm = [x.strip() for x in cmp_s.split(" - ", 1)]
        base_c = pipeline.exp_case_outcomes(lab, exp_id, arm=b_arm)
        cand_c = pipeline.exp_case_outcomes(lab, exp_id, arm=c_arm)
        for cid in sorted(set(base_c) & set(cand_c)):
            if base_c[cid].get("passed") and not cand_c[cid].get("passed"):
                case_regs.append({
                    "case_id": cid, "baseline_passed": True, "candidate_passed": False,
                    "detail": cand_c[cid].get("detail") or "failed",
                })
    metric_regs = [
        {"key": r["key"], "delta": r.get("delta"), "baseline": r.get("baseline"), "candidate": r.get("candidate")}
        for r in (rev.get("metrics") or ()) if not r.get("primary") and r.get("outcome_label") == "regressed"
    ]
    c_viols = list(rev.get("constraint_violations") or ())
    return {
        "axis": "regression", "ok": not case_regs and not metric_regs and not c_viols,
        "case_regressions": case_regs, "metric_regressions": metric_regs, "constraint_violations": c_viols,
    }


def _check_replay_env_spec(spec: Any) -> None:
    if isinstance(spec, dict) and (
        spec.get("mode") in ("hardware_in_loop", "real_robot")
        or bool((spec.get("safety") or {}).get("require_clearance"))
    ):
        raise AutoModeError(
            "replay_hardware_forbidden",
            "replay-check --rerun is blocked for hardware_in_loop / real_robot / clearance-gated runs",
        )


def _assert_replay_safe(
    lab: pipeline.PhysLab, exp_doc: dict[str, Any], exp_info: dict[str, Any] | None = None,
) -> None:
    env_pins: set[str] = set()
    raw_env = exp_doc.get("environment")
    if isinstance(raw_env, str) and raw_env.strip():
        env_pins.add(raw_env.strip())
    elif isinstance(raw_env, dict):
        for v in raw_env.values():
            if isinstance(v, str) and v.strip():
                env_pins.add(v.strip())
    design = exp_doc.get("design") if isinstance(exp_doc.get("design"), dict) else {}
    blobs: list[Any] = []
    if isinstance(design.get("params"), dict) and "autolab_p_env" in design["params"]:
        blobs.append(design["params"]["autolab_p_env"])
    for cfg in (design.get("arms") or {}).values():
        if isinstance(cfg, dict) and isinstance(cfg.get("params"), dict) and "autolab_p_env" in cfg["params"]:
            blobs.append(cfg["params"]["autolab_p_env"])
    grid = design.get("grid") if isinstance(design.get("grid"), dict) else {}
    if "autolab_p_env" in grid:
        gval = grid["autolab_p_env"]
        blobs.extend(gval if isinstance(gval, (list, tuple)) else [gval])
    for comp in ((exp_info or {}).get("compositions") or {}).values():
        if isinstance(comp, dict) and isinstance(comp.get("params"), dict) and "autolab_p_env" in comp["params"]:
            blobs.append(comp["params"]["autolab_p_env"])
    for raw in blobs:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        try:
            doc = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError) as err:
            raise AutoModeError("invalid_env_param", f"Unreadable autolab_p_env in replay exp: {err}") from err
        if not isinstance(doc, dict):
            raise AutoModeError("invalid_env_param", "Malformed autolab_p_env in replay exp")
        if isinstance(doc.get("pin"), str) and doc["pin"].strip():
            env_pins.add(doc["pin"].strip())
        _check_replay_env_spec(doc.get("spec"))
    for pin in sorted(env_pins):
        rec = pipeline.resolve_env(lab, pin)
        _check_replay_env_spec(rec.get("spec"))


def replay_verify(
    lab: pipeline.PhysLab, exp_id: str,
    *, rerun: bool = False, max_drift_tol: float = 1e-6, granted_by: str = "owner",
) -> dict[str, Any]:
    """Axis 7: verify reproducibility via sealed digest check or exact same-seed rerun."""
    orig_cmp = pipeline.compare(lab, exp_id, record=False)
    orig_tr = pipeline.trace(lab, exp_id)
    rec = orig_tr.get("conclusion") if isinstance(orig_tr.get("conclusion"), dict) else None
    max_drift = 0.0
    if rec and isinstance(rec.get("delta"), dict) and isinstance(orig_cmp.get("delta"), dict):
        rm, om = rec["delta"].get("mean"), orig_cmp["delta"].get("mean")
        if isinstance(rm, (int, float)) and isinstance(om, (int, float)):
            max_drift = max(max_drift, abs(float(rm) - float(om)))
    replay_exp_id, verdict_match, seed_diffs = None, True, []
    if rerun:
        exp_info = pipeline.exp_document(lab, exp_id)
        exp_doc = json.loads(json.dumps(exp_info["exp"]))
        _assert_replay_safe(lab, exp_doc, exp_info)
        bname = re.sub(r"[^a-z0-9._-]+", "-", str(exp_doc.get("name") or "exp").lower()).strip("-")[:39]
        exp_doc["name"] = f"{bname or 'exp'}-rp-{uuid.uuid4().hex[:6]}"
        planned = pipeline.core_plan(lab, exp_doc)
        ran = pipeline.core_run(
            lab, exp_doc, planned["plan_digest"], granted_by,
            detach=False, actor="verifier:replay-check", surface=f"autolab-p verifier {MODULE_VERSION}",
            allow_exec_reuse=False, extra_env={"AUTOLAB_EVAL_SCOPE": "dev"},
        )
        replay_exp_id = str(ran["exp_id"])
        rep_cmp = pipeline.compare(lab, replay_exp_id, record=False)
        verdict_match = orig_cmp.get("verdict") == rep_cmp.get("verdict")
        o_arms, r_arms = orig_cmp.get("arms") or {}, rep_cmp.get("arms") or {}
        for arm in sorted(set(o_arms) | set(r_arms)):
            ov, rv = (o_arms.get(arm) or {}).get("values") or {}, (r_arms.get(arm) or {}).get("values") or {}
            for sd in sorted(set(ov) | set(rv)):
                a, b = ov.get(sd), rv.get(sd)
                both_ok = (
                    isinstance(a, (int, float)) and isinstance(b, (int, float))
                    and math.isfinite(a) and math.isfinite(b)
                )
                if both_ok:
                    diff = abs(float(a) - float(b))
                    max_drift = max(max_drift, diff)
                    seed_diffs.append({"arm": arm, "seed": sd, "orig": a, "replay": b, "drift": diff})
                else:
                    verdict_match = False
                    seed_diffs.append({"arm": arm, "seed": sd, "orig": a, "replay": b, "drift": None})
        od, rd = (orig_cmp.get("delta") or {}).get("mean"), (rep_cmp.get("delta") or {}).get("mean")
        if isinstance(od, (int, float)) and isinstance(rd, (int, float)):
            max_drift = max(max_drift, abs(float(od) - float(rd)))
    reg = check_regressions(lab, exp_id)
    consistent = bool(verdict_match and max_drift <= float(max_drift_tol) and not orig_cmp.get("problems"))
    return {
        "schema": REPLAY_SCHEMA, "axis": "replay", "exp_id": exp_id, "rerun": bool(rerun),
        "replay_exp_id": replay_exp_id, "orig_verdict": orig_cmp.get("verdict"), "verdict_match": verdict_match,
        "max_drift": round(max_drift, 12), "max_drift_tol": float(max_drift_tol),
        "replay_consistent": consistent, "seed_diffs": seed_diffs, "regression_gate": reg, "ok": consistent,
    }


def register_cli(subparsers: Any) -> None:
    rc = subparsers.add_parser("replay-check", help="verify experiment reproducibility & regression gate")
    rc.add_argument("exp_id")
    rc.add_argument("--rerun", action="store_true", help="re-execute pinned experiment with identical seeds")
    rc.add_argument("--max-drift", type=float, default=1e-6, dest="max_drift")
    rc.add_argument("--granted-by", default="owner", dest="granted_by")


def dispatch_cli(lab: pipeline.PhysLab, args: Any) -> dict[str, Any]:
    return replay_verify(
        lab, args.exp_id, rerun=bool(args.rerun),
        max_drift_tol=float(args.max_drift), granted_by=str(args.granted_by),
    )
