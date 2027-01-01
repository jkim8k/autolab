"""Shared fail-closed security guards, symlink checks, schema validators & hardware gates for Chimera.

INPUT : (home, paths, records, workspace/env metadata)
OUTPUT: Validated paths/records or fail-closed ChimeraError (ZERO direct SQLite, ZERO autolab_p import)
MODULE_VERSION 1.0
"""

from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from . import store

MODULE_VERSION = "1.0"
_ENV_SCHEMA = "autolab_p.environment.v1"
_ENV_REC_SCHEMA = "autolab_p.environment_record.v1"
_FORBIDDEN_HW_MODES = frozenset({"hardware_in_loop", "real_robot"})
_STRATEGIES = ("grid", "tournament", "ablation")


def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def is_adoptable_winner(winner: Any) -> bool:
    """Single canonical adoptable-winner gate shared across compete, ops, brief & Studio UI."""
    return bool(
        isinstance(winner, dict)
        and winner.get("can_propose_adopt") is True
        and winner.get("constraints_ok") is True
        and not winner.get("incomplete")
        and _is_finite(winner.get("primary_score"))
    )


def assert_no_symlink_ancestors(home: Path | str, *subdirs: str) -> Path:
    """Refuse symlinks on <home> and every cumulative subdirectory step in subdirs."""
    cur = Path(home)
    if cur.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink home directory forbidden: {cur}", {"path": str(cur)})
    for part in subdirs:
        cur = cur / part
        if cur.is_symlink():
            raise store.ChimeraError(
                "symlink_forbidden", f"Symlink directory forbidden: {cur}", {"path": str(cur)},
            )
        if cur.exists() and not cur.is_dir():
            raise store.ChimeraError(
                "corrupt_root", f"Expected directory, got non-directory: {cur}", {"path": str(cur)},
            )
    return cur


def _path_candidates(raw_s: str) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for text in (raw_s, raw_s.strip()):
        if not text:
            continue
        exp = os.path.expanduser(text)
        for cand in (Path(exp).resolve(), Path(os.path.abspath(exp))):
            key = str(cand)
            if key not in seen:
                seen.add(key)
                out.append(cand)
    return out


def assert_not_private_home_path(
    home_or_lab: Any, path: Path | str, *, store_root: Path | str | None = None,
) -> Path:
    """Fail-closed guard blocking private ledger subtrees, parent dirs, external store_root & sqlite."""
    if not isinstance(path, (str, Path)):
        raise store.ChimeraError("invalid_path", f"Path must be str or Path, got {type(path).__name__}")
    raw_s = str(path)
    if "\x00" in raw_s:
        raise store.ChimeraError("private_split_forbidden", "Invalid path containing NUL byte")
    if not raw_s.strip():
        raise store.ChimeraError("invalid_path", "Empty or whitespace-only path is forbidden")
    home_raw = home_or_lab if isinstance(home_or_lab, (str, Path)) else getattr(home_or_lab, "home", home_or_lab)
    base = Path(home_raw).expanduser().resolve()
    priv_dirs: list[tuple[str, Path]] = [
        ("certifications", (base / "certifications").resolve()),
        ("artifacts", (base / "artifacts").resolve()),
        ("messages", (base / "messages").resolve()),
    ]
    core = getattr(home_or_lab, "core", home_or_lab)
    eff_store = store_root if store_root is not None else getattr(getattr(core, "store", None), "root", None)
    if eff_store is None:
        env_art = (os.environ.get("AUTOLAB_ARTIFACTS") or "").strip()
        if env_art:
            eff_store = env_art
    if eff_store is not None:
        priv_dirs.append(("artifacts", Path(eff_store).expanduser().resolve()))

    candidates = _path_candidates(raw_s)
    for cand in candidates:
        for label, priv in priv_dirs:
            if cand == priv or priv in cand.parents or cand in priv.parents:
                raise store.ChimeraError(
                    "private_split_forbidden",
                    f"Accessing private ledger subtree or ancestor of {label!r} is forbidden",
                    {"subtree": label},
                )
        if cand.parent == base and (cand.name == "autolab.sqlite" or cand.name.startswith("autolab.sqlite-")):
            raise store.ChimeraError(
                "private_split_forbidden",
                "Accessing private ledger database file is forbidden",
                {"subtree": "autolab.sqlite"},
            )
    if raw_s != raw_s.strip():
        raise store.ChimeraError("invalid_path", f"Leading/trailing whitespace in path is forbidden: {raw_s!r}")
    return Path(raw_s).expanduser().resolve()


def _check_env_doc_hardware(doc: Any, label: str, _depth: int = 0) -> None:
    if _depth > 8:
        raise store.ChimeraError(
            "chimera_hardware_forbidden", f"Environment spec nesting too deep ({label})", {"source": label},
        )
    if not isinstance(doc, dict):
        return
    mode = str(doc.get("mode") or "").strip().lower()
    if mode in _FORBIDDEN_HW_MODES:
        raise store.ChimeraError(
            "chimera_hardware_forbidden",
            f"Chimera competition forbids hardware mode {mode!r} ({label})",
            {"mode": mode, "source": label},
        )
    safety = doc.get("safety")
    if isinstance(safety, dict) and safety.get("require_clearance") is True:
        raise store.ChimeraError(
            "chimera_hardware_forbidden",
            f"Chimera competition forbids environment with safety.require_clearance=true ({label})",
            {"source": label},
        )
    if doc.get("require_clearance") is True or doc.get("hardware_clearance"):
        raise store.ChimeraError(
            "chimera_hardware_forbidden",
            f"Chimera competition forbids hardware clearance environment ({label})",
            {"source": label},
        )
    if isinstance(doc.get("spec"), dict):
        _check_env_doc_hardware(doc["spec"], f"{label}.spec", _depth + 1)


def _check_env_pin_in_home(home: Path | str, pin: str) -> None:
    clean = str(pin).strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or "\x00" in clean:
        raise store.ChimeraError("chimera_hardware_forbidden", f"Invalid environment pin {pin!r}")
    env_dir = assert_no_symlink_ancestors(home, "environments")
    rec_p = env_dir / f"{clean}.json"
    if rec_p.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink environment record forbidden: {rec_p}")
    if not rec_p.is_file():
        return
    try:
        doc = json.loads(rec_p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as err:
        raise store.ChimeraError(
            "chimera_hardware_forbidden", f"Corrupt environment record {rec_p}: {err}",
        ) from err
    _check_env_doc_hardware(doc, f"environments/{clean}.json")


def _scan_combo_env_value(home: Path | str, val: Any, label: str, _depth: int = 0) -> None:
    if _depth > 8:
        raise store.ChimeraError("chimera_hardware_forbidden", f"Environment parameter nesting too deep ({label})")
    if isinstance(val, str) and val.strip():
        s = val.strip()
        low = s.lower()
        if any(tok in low for tok in ("hardware_in_loop", "real_robot", "require_clearance")):
            raise store.ChimeraError(
                "chimera_hardware_forbidden", f"Hardware environment parameter forbidden ({label})",
            )
        if s.startswith(("{", "[")):
            try:
                parsed = json.loads(s)
            except ValueError as err:
                raise store.ChimeraError(
                    "chimera_hardware_forbidden", f"Unparseable JSON environment parameter ({label}): {err}",
                ) from err
            _scan_combo_env_value(home, parsed, f"{label}.json", _depth + 1)
        elif "@" in s:
            _check_env_pin_in_home(home, s)
    elif isinstance(val, dict):
        _check_env_doc_hardware(val, label, _depth)
        if "pin" in val:
            if isinstance(val["pin"], str):
                _check_env_pin_in_home(home, val["pin"])
            elif val["pin"] is not None:
                _scan_combo_env_value(home, val["pin"], f"{label}.pin", _depth + 1)
        if "default" in val:
            _scan_combo_env_value(home, val["default"], f"{label}.default", _depth + 1)
        if "spec" in val:
            _scan_combo_env_value(home, val["spec"], f"{label}.spec", _depth + 1)
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            _scan_combo_env_value(home, item, f"{label}[{idx}]", _depth + 1)


def assert_no_hardware_gate(
    home: Path | str,
    *,
    workspace_dir: Any = None,
    environment_pin: Any = None,
    combo_params: dict[str, Any] | None = None,
    store_root: Path | str | None = None,
) -> None:
    """Fail-closed block on hardware_in_loop, real_robot, or safety.require_clearance=true."""
    if isinstance(environment_pin, str) and environment_pin.strip():
        _check_env_pin_in_home(home, environment_pin)
    if isinstance(workspace_dir, str) and workspace_dir.strip() and "\x00" not in workspace_dir:
        ws = Path(workspace_dir)
        if ws.is_symlink():
            raise store.ChimeraError("symlink_forbidden", f"Symlink workspace forbidden: {ws}")
        if ws.is_dir():
            assert_not_private_home_path(home, ws, store_root=store_root)
            for root_s, dirs, files in os.walk(ws, followlinks=False):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
                rp = Path(root_s)
                for d in list(dirs):
                    if (rp / d).is_symlink():
                        dirs.remove(d)
                for fn in sorted(files):
                    if not fn.endswith((".yaml", ".yml")):
                        continue
                    fp = rp / fn
                    st = os.lstat(fp)
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        continue
                    try:
                        doc = yaml.safe_load(fp.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, yaml.YAMLError) as err:
                        raise store.ChimeraError(
                            "chimera_hardware_forbidden", f"Unreadable workspace YAML {fp}: {err}",
                        ) from err
                    if isinstance(doc, dict) and doc.get("schema") == _ENV_SCHEMA:
                        _check_env_doc_hardware(doc, str(fp))
    if isinstance(combo_params, dict):
        for key in ("autolab_p_env", "__autolab_p_env"):
            if key in combo_params:
                _scan_combo_env_value(home, combo_params[key], f"params.{key}")


def check_disk_files_not_claude(paths: list[Path | str]) -> None:
    """Scan disk file paths, relative names, and UTF-8 readable text files for Claude/Anthropic tokens."""
    for raw in paths:
        store.assert_not_claude(str(raw), field="files")
        p = Path(raw)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            continue
        targets: list[Path] = []
        if stat.S_ISREG(st.st_mode):
            targets.append(p)
        elif stat.S_ISDIR(st.st_mode):
            for root_s, dirs, files in os.walk(p, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                rp = Path(root_s)
                for d in dirs:
                    store.assert_not_claude(d, field="files")
                for fn in sorted(files):
                    store.assert_not_claude(fn, field="files")
                    fp = rp / fn
                    if not fp.is_symlink() and fp.is_file():
                        targets.append(fp)
        for fp in targets:
            try:
                fst = os.lstat(fp)
                if not stat.S_ISREG(fst.st_mode) or fst.st_size > store.MAX_FILE_BYTES:
                    continue
                raw_b = fp.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw_b:
                continue
            try:
                txt = raw_b.decode("utf-8")
            except UnicodeDecodeError:
                continue
            store.assert_not_claude(txt, field=f"file:{fp.name}")


def _req_str(doc: dict[str, Any], key: str, reason: str, path: Path) -> None:
    if not isinstance(doc.get(key), str) or not doc[key].strip():
        raise store.ChimeraError(reason, f"Missing/invalid string field {key!r} in {path}")


def _req_str_list(doc: dict[str, Any], key: str, reason: str, path: Path) -> None:
    val = doc.get(key)
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise store.ChimeraError(reason, f"Field {key!r} must be list[str] in {path}")


def validate_component_record(doc: dict[str, Any], expected_pin: str, rec_path: Path) -> None:
    r = "corrupt_component"
    if doc.get("schema") != "autolab_chimera.component.v1" or doc.get("pin") != expected_pin:
        raise store.ChimeraError(r, f"Invalid component schema/pin in {rec_path}", {"pin": expected_pin})
    for k in ("slot", "name", "derived_from", "entrypoint", "license", "content_digest"):
        _req_str(doc, k, r, rec_path)
    ver = doc.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
        raise store.ChimeraError(r, f"Invalid version in {rec_path}", {"pin": expected_pin})
    if not isinstance(doc.get("files"), dict) or not doc["files"]:
        raise store.ChimeraError(r, f"Invalid files map in {rec_path}", {"pin": expected_pin})
    if "contract" in doc and doc["contract"] is not None and not isinstance(doc["contract"], dict):
        raise store.ChimeraError(r, f"Invalid contract dict in {rec_path}", {"pin": expected_pin})


def validate_combination_record(doc: dict[str, Any], cid: str, rec_path: Path) -> None:
    r = "corrupt_combination"
    if doc.get("schema") != "autolab_chimera.combination.v1" or doc.get("combo_id") != cid:
        raise store.ChimeraError(r, f"Invalid combination schema/id in {rec_path}", {"combo_id": cid})
    for k in ("executor_pin", "executor_dir", "executor_yaml", "content_digest"):
        _req_str(doc, k, r, rec_path)
    for k in ("composed_from", "parent_sources", "licenses"):
        _req_str_list(doc, k, r, rec_path)
    smap = doc.get("slot_map")
    if not isinstance(smap, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in smap.items()):
        raise store.ChimeraError(r, f"Invalid slot_map in {rec_path}", {"combo_id": cid})
    files_map = doc.get("files")
    if not isinstance(files_map, dict) or "executor.yaml" not in files_map:
        raise store.ChimeraError(r, f"Invalid files map in {rec_path}", {"combo_id": cid})


def _is_str_list(val: Any) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)


def validate_tournament_record(doc: dict[str, Any], tid: str, rec_path: Path) -> None:
    r = "corrupt_tournament"
    if doc.get("schema") != "autolab_chimera.tournament.v1" or doc.get("tournament_id") != tid:
        raise store.ChimeraError(r, f"Invalid tournament schema/id in {rec_path}", {"tournament_id": tid})
    if doc.get("strategy") not in _STRATEGIES:
        raise store.ChimeraError(r, f"Invalid strategy {doc.get('strategy')!r} in {rec_path}", {"tournament_id": tid})
    for k in ("benchmark_pin", "runtime_pin", "primary_metric", "evaluation_scope"):
        _req_str(doc, k, r, rec_path)
    if not isinstance(doc.get("higher_is_better"), bool):
        raise store.ChimeraError(r, f"higher_is_better must be bool in {rec_path}", {"tournament_id": tid})
    if "created_at" in doc and doc["created_at"] is not None and not _is_finite(doc["created_at"]):
        raise store.ChimeraError(r, f"created_at must be finite number in {rec_path}", {"tournament_id": tid})
    winner = doc.get("winner")
    if winner is not None and (
        not isinstance(winner, dict)
        or not isinstance(winner.get("combo_id"), str)
        or not _is_str_list(winner.get("composed_from", []))
        or not _is_str_list(winner.get("licenses", []))
    ):
        raise store.ChimeraError(r, f"Invalid winner object in {rec_path}", {"tournament_id": tid})
    lb = doc.get("leaderboard")
    if not isinstance(lb, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("combo_id"), str)
        and _is_str_list(row.get("composed_from", []))
        and _is_str_list(row.get("licenses", []))
        for row in lb
    ):
        raise store.ChimeraError(r, f"Invalid leaderboard list in {rec_path}", {"tournament_id": tid})
    ab = doc.get("marginal_ablation_delta")
    if not isinstance(ab, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("slot"), str)
        and isinstance(row.get("component"), str)
        and isinstance(row.get("secondary_deltas", {}), dict)
        for row in ab
    ):
        raise store.ChimeraError(r, f"Invalid marginal_ablation_delta in {rec_path}", {"tournament_id": tid})


def csv_cell(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return val if math.isfinite(val) else ""
    text = str(val)
    if (
        text.startswith(("\t", "\r", "\n", "\v", "\f"))
        or text.lstrip(" \t\r\n\v\f").startswith(("=", "+", "-", "@"))
        or any(ln.lstrip(" \t\r\v\f").startswith(("=", "+", "-", "@")) for ln in text.splitlines()[1:])
    ):
        return "'" + text
    return text


def safe_rel_posix(raw: Any) -> str:
    if not isinstance(raw, str) or not raw or "\\" in raw or "\x00" in raw:
        raise store.ChimeraError("unsafe_manifest_path", f"Unsafe chimera manifest path: {raw!r}")
    pp = PurePosixPath(raw)
    if pp.is_absolute() or any(part in ("", ".", "..") for part in pp.parts):
        raise store.ChimeraError("unsafe_manifest_path", f"Path traversal in chimera manifest: {raw!r}")
    return pp.as_posix()
