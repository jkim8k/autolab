"""Stage 3 (Recombine): Declarative multi-parent slot recombination, executor synthesis & 0-exec verification gate.

INPUT : (home, combo_id, component_pins, harness_path, ...) or matrix YAML spec
OUTPUT: Immutable autolab_chimera.combination.v1 record + staged autolab.executor.v1 + combination_recombined envelope
MODULE_VERSION 1.1
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from autolab import spec as core_spec
from autolab.digest import digest_of
from autolab.store import file_sha256

from . import collect, components, guards, store

MODULE_VERSION = "1.3"
COMBINATION_SCHEMA = "autolab_chimera.combination.v1"

_RUNTIME_HELPER_PY = '''"""Auto-generated Chimera slot loader (isolated slot packages & sibling imports)."""

import importlib.machinery
import importlib.util
import json
import sys
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SLOT_CACHE = {}


def load_manifest():
    return json.loads((_HERE / "chimera_manifest.json").read_text(encoding="utf-8"))


def _ensure_pkg(name, search_dir):
    if name in sys.modules:
        return sys.modules[name]
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(search_dir)]
    spec = importlib.machinery.ModuleSpec(name, loader=None, is_package=True)
    spec.submodule_search_locations = [str(search_dir)]
    pkg.__spec__ = spec
    sys.modules[name] = pkg
    return pkg


def load_slot(slot_name):
    if slot_name in _SLOT_CACHE:
        return _SLOT_CACHE[slot_name]
    manifest = load_manifest()
    slots = manifest.get("slots") or {}
    if slot_name not in slots:
        raise KeyError(f"unknown chimera slot: {slot_name!r}")
    info = slots[slot_name]
    slot_root = (_HERE / "components" / slot_name).resolve()
    mod_path = (_HERE / info["staged_file"]).resolve()
    rel = mod_path.relative_to(slot_root)
    pkg_name = f"_chimera_slot_{slot_name}"
    _ensure_pkg(pkg_name, slot_root)
    cur_pkg, cur_dir = pkg_name, slot_root
    for part in rel.parts[:-1]:
        cur_pkg = f"{cur_pkg}.{part}"
        cur_dir = cur_dir / part
        _ensure_pkg(cur_pkg, cur_dir)
    mod_name = f"{cur_pkg}.{rel.stem}"
    spec = importlib.util.spec_from_file_location(mod_name, str(mod_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load slot {slot_name!r} from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = cur_pkg
    sys.modules[mod_name] = mod
    sib_names = {p.stem for p in slot_root.glob("*.py") if p.is_file()}
    saved = {k: sys.modules.pop(k) for k in list(sib_names) if k in sys.modules}
    sys.path.insert(0, str(slot_root))
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    finally:
        if sys.path and sys.path[0] == str(slot_root):
            sys.path.pop(0)
        for k in sib_names:
            sys.modules.pop(k, None)
        sys.modules.update(saved)
    sym = getattr(mod, info["symbol"])
    _SLOT_CACHE[slot_name] = sym
    return sym


def load_slots():
    manifest = load_manifest()
    return {slot: load_slot(slot) for slot in sorted((manifest.get("slots") or {}).keys())}
'''

_ENTRY_BOOT_PY = '''"""Auto-generated Chimera isolated-mode entrypoint (supports python -I -B)."""

import pathlib
import runpy
import sys

_HERE = pathlib.Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

runpy.run_path(str(_HERE / "run.py"), run_name="__main__")
'''

_DEFAULT_HARNESS_PY = '''"""Auto-synthesized sequential slot pipeline harness (AutoLab Chimera default_harness)."""

import json
import os
import pathlib

import chimera_runtime


def main():
    cfg = json.loads(pathlib.Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    out = pathlib.Path(os.environ["AUTOLAB_OUTPUT"])
    out.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((pathlib.Path(__file__).resolve().parent / "chimera_manifest.json").read_text("utf-8"))
    slots = chimera_runtime.load_slots()
    order = manifest.get("slot_order") or sorted(slots)
    state = {"seed": int(cfg.get("seed", 1)), "params": dict(cfg.get("params") or {}), "arm": cfg.get("arm")}
    for slot in order:
        res = slots[slot](state)
        if isinstance(res, dict):
            state = res
        elif res is not None:
            state = {**state, slot: res}
    out_name = str(manifest.get("output_file") or "pred.json")
    (out / out_name).write_text(
        json.dumps(state, sort_keys=True, default=str, allow_nan=False), encoding="utf-8",
    )


if __name__ == "__main__":
    main()
'''


def _validate_output_file(raw: Any) -> str:
    if not isinstance(raw, str):
        raise store.ChimeraError("invalid_output_file", f"output_file must be a string, got {type(raw).__name__}")
    if not raw or raw != raw.strip() or "\x00" in raw or "/" in raw or "\\" in raw:
        raise store.ChimeraError("invalid_output_file", f"output_file must be a single relative filename: {raw!r}")
    if raw in (".", "..") or ".." in raw or Path(raw).is_absolute():
        raise store.ChimeraError("invalid_output_file", f"output_file path traversal/absolute forbidden: {raw!r}")
    store.assert_not_claude(raw, field="output_file")
    return raw


def _default_harness_source(output_file: str = "pred.json") -> str:
    out_file = _validate_output_file(output_file)
    return _DEFAULT_HARNESS_PY.replace('"pred.json"', json.dumps(out_file), 1)


def combination_record_path(home: Path | str, combo_id: str) -> Path:
    cid = store.validate_id(combo_id, field="combo_id")
    return store.combinations_dir(home) / f"{cid}.json"


def combination_executor_dir(home: Path | str, combo_id: str) -> Path:
    cid = store.validate_id(combo_id, field="combo_id")
    return store.combinations_dir(home) / f"{cid}_executor"


def _derive_exec_name(combo_id: str, display_name: str | None = None) -> str:
    raw = display_name if isinstance(display_name, str) and display_name.strip() else combo_id
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw.strip().lower()).strip("._-")
    if not slug or not slug[0].isalnum():
        slug = f"combo-{slug or 'c'}"
    suffix = digest_of({"combo_id": combo_id})[:8]
    body = slug[:48].rstrip("._-") or "combo"
    return f"ch-{body}-{suffix}"[:64]


def _stage_harness(harness_path: Path | str, stage_dir: Path) -> list[str]:
    if not isinstance(harness_path, (str, Path)) or "\x00" in str(harness_path) or not str(harness_path).strip():
        raise store.ChimeraError("invalid_path", f"Invalid harness path: {harness_path!r}")
    hp = Path(harness_path)
    try:
        hst = os.lstat(hp)
    except OSError as err:
        raise store.ChimeraError("missing_harness", f"Harness path does not exist: {hp}") from err
    if stat.S_ISLNK(hst.st_mode):
        raise store.ChimeraError("symlink_forbidden", f"Symlink harness path forbidden: {hp}")
    added: list[str] = []
    if stat.S_ISREG(hst.st_mode):
        store.check_rel_path(hp.name)
        store.copy_regular_bounded(hp, stage_dir / "run.py")
        added.append("run.py")
        return added
    if stat.S_ISDIR(hst.st_mode):
        for root_s, dirs, files in os.walk(hp, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            rp = Path(root_s)
            for d in dirs:
                if (rp / d).is_symlink():
                    raise store.ChimeraError("symlink_forbidden", f"Symlink directory in harness: {rp / d}")
            for fn in sorted(files):
                fp = rp / fn
                fst = os.lstat(fp)
                if stat.S_ISLNK(fst.st_mode):
                    raise store.ChimeraError("symlink_forbidden", f"Symlink file in harness: {fp}")
                if not stat.S_ISREG(fst.st_mode):
                    raise store.ChimeraError("non_regular_file", f"Non-regular file in harness: {fp}")
                rel = store.check_rel_path(fp.relative_to(hp).as_posix())
                if rel in ("chimera_entry.py", "chimera_manifest.json", "chimera_runtime.py", "executor.yaml"):
                    continue
                if rel.startswith("components/"):
                    raise store.ChimeraError("harness_slot_collision", f"Harness file collides with components/: {rel}")
                store.copy_regular_bounded(fp, stage_dir / rel)
                added.append(rel)
        if "run.py" not in added:
            raise store.ChimeraError("missing_harness_entry", f"Harness directory {hp} must contain run.py")
        return sorted(added)
    raise store.ChimeraError("non_regular_file", f"Non-regular harness path forbidden: {hp}")


def _collect_staged_py_texts(stage_dir: Path, rel_paths: list[str]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for rel in sorted(rel_paths):
        if rel.endswith(".py"):
            try:
                texts[rel] = (stage_dir / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as err:
                raise store.ChimeraError("unreadable_python", f"Cannot read staged {rel}: {err}") from err
    return texts


def _copy_executor_out_atomic(src_dir: Path, out_p: Path) -> None:
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_parent = Path(tempfile.mkdtemp(prefix=".chimera-out-", dir=str(out_p.parent)))
    tmp_dst = tmp_parent / "exec"
    try:
        shutil.copytree(src_dir, tmp_dst, symlinks=False)
        if out_p.exists() or out_p.is_symlink():
            raise store.ChimeraError("executor_out_exists", f"executor_out already exists: {out_p}")
        os.replace(tmp_dst, out_p)
    finally:
        shutil.rmtree(tmp_parent, ignore_errors=True)


def recombine_components(
    home: Path | str,
    *,
    combo_id: str,
    component_pins: list[str] | tuple[str, ...],
    harness_path: Path | str | None = None,
    name: str | None = None,
    executor_out: Path | str | None = None,
    params: dict[str, Any] | None = None,
    outputs: list[dict[str, Any]] | None = None,
    output_file: str = "pred.json",
    requires: dict[str, Any] | None = None,
    evidence_tier: str = "smoke",
    trace_id: str | None = None,
    dry_run: bool = False,
    store_root: Path | str | None = None,
) -> dict[str, Any]:
    """Declaratively recombine verified slot components into a staged autolab.executor.v1 bundle."""
    guards.assert_no_symlink_ancestors(home, "chimera", "combinations")
    cid = store.validate_id(combo_id, field="combo_id")
    if not isinstance(component_pins, (list, tuple)) or not component_pins:
        raise store.ChimeraError("missing_components", "recombine requires at least one component pin")
    if evidence_tier not in ("real", "smoke", "dryrun"):
        raise store.ChimeraError("invalid_evidence_tier", f"invalid evidence_tier: {evidence_tier!r}")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise store.ChimeraError("invalid_name", "combination name must be a non-empty string")
    if params is not None and not isinstance(params, dict):
        raise store.ChimeraError("invalid_spec", "params must be a mapping")
    if outputs is not None and not isinstance(outputs, list):
        raise store.ChimeraError("invalid_spec", "outputs must be a list")
    if requires is not None and not isinstance(requires, dict):
        raise store.ChimeraError("invalid_spec", "requires must be a mapping")
    out_p: Path | None = None
    if executor_out is not None:
        if not isinstance(executor_out, (str, Path)) or "\x00" in str(executor_out):
            raise store.ChimeraError("invalid_path", f"Invalid executor_out path: {executor_out!r}")
        store.assert_not_claude(str(executor_out), field="executor_out")
        store.assert_not_private_home_path(home, executor_out, store_root=store_root)
        out_p = Path(executor_out)
        if out_p.is_symlink():
            raise store.ChimeraError("symlink_forbidden", f"Symlink executor_out forbidden: {out_p}")
        if out_p.exists():
            raise store.ChimeraError("executor_out_exists", f"executor_out already exists: {out_p}")
    if harness_path is not None:
        store.assert_not_claude(str(harness_path), field="harness_path")
        store.assert_not_private_home_path(home, harness_path, store_root=store_root)
        guards.check_disk_files_not_claude([harness_path])

    loaded: list[dict[str, Any]] = []
    slot_map: dict[str, dict[str, Any]] = {}
    sources_by_id: dict[str, dict[str, Any]] = {}
    for raw_pin in component_pins:
        comp = components.get_component(home, raw_pin, verify_files=True)
        sl = comp["slot"]
        if sl in slot_map:
            raise store.ChimeraError(
                "duplicate_slot",
                f"duplicate component for slot {sl!r}: {slot_map[sl]['pin']} vs {comp['pin']}",
                {"slot": sl},
            )
        src = collect.get_source(home, comp["derived_from"], verify_files=True)
        slot_map[sl] = comp
        sources_by_id[src["source_id"]] = src
        loaded.append(comp)

    composed_from = [slot_map[sl]["pin"] for sl in sorted(slot_map)]
    parent_sources = sorted(sources_by_id)
    licenses = sorted({s["license"] for s in sources_by_id.values()})
    parent_msg_ids = [slot_map[sl]["msg_id"] for sl in sorted(slot_map) if slot_map[sl].get("msg_id")]
    eff_out_file = _validate_output_file(output_file)
    if outputs is not None:
        eff_outputs = list(outputs)
        if eff_out_file == "pred.json" and harness_path is None and eff_outputs:
            names = [o.get("name") for o in eff_outputs if isinstance(o, dict) and isinstance(o.get("name"), str)]
            if names and "pred.json" not in names:
                eff_out_file = _validate_output_file(names[0])
    else:
        eff_outputs = [{"name": eff_out_file, "kind": "file", "required": True}]
    eff_requires = dict(requires) if requires is not None else {
        "runtime_provides": ["python3"], "compute": {"kind": "cpu"},
    }
    eff_params = dict(params) if params is not None else {}
    store.assert_not_claude(
        cid, name or "", composed_from, licenses, eff_params, eff_outputs, eff_requires, trace_id, field="combination",
    )
    eff_trace = trace_id or next((c.get("trace_id") for c in loaded if c.get("trace_id")), None)
    store.validate_trace_subject(eff_trace)

    exec_name = _derive_exec_name(cid, name)
    exec_pin = f"{exec_name}@1"
    rec_path = combination_record_path(home, cid)
    final_exec_dir = combination_executor_dir(home, cid)

    def _build_and_gate(stage_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any], str]:
        user_files: list[str] = []
        comp_root = stage_dir / "components"
        comp_root.mkdir(parents=True, exist_ok=True)

        manifest_slots: dict[str, Any] = {}
        for sl in sorted(slot_map):
            comp = slot_map[sl]
            sl_dir = comp_root / sl
            sl_dir.mkdir(parents=True, exist_ok=True)
            c_src_dir = components.component_files_dir(home, comp["slot"], comp["name"], int(comp["version"]))
            for rel in sorted(comp.get("files") or ()):
                dst_rel = store.check_rel_path(f"components/{sl}/{rel}")
                store.copy_regular_bounded(c_src_dir / rel, stage_dir / dst_rel)
                user_files.append(dst_rel)
            ep_file, ep_sym = comp["entrypoint"].split(":", 1)
            manifest_slots[sl] = {
                "pin": comp["pin"], "slot": sl, "staged_file": f"components/{sl}/{ep_file}",
                "symbol": ep_sym, "derived_from": comp["derived_from"],
                "license": comp["license"], "content_digest": comp["content_digest"],
            }

        if harness_path is None:
            (stage_dir / "run.py").write_text(_default_harness_source(eff_out_file), encoding="utf-8")
            user_files.append("run.py")
        else:
            user_files.extend(_stage_harness(harness_path, stage_dir))
        user_unique = sorted(set(user_files))

        # 0-exec pre-flight verification gate on EVERY user-supplied Python file BEFORE adding trusted runtime
        user_py = _collect_staged_py_texts(stage_dir, user_unique)
        store.check_python_files(user_py)
        for sl in sorted(slot_map):
            comp = slot_map[sl]
            sl_forb = tuple((comp.get("contract") or {}).get("forbidden_imports") or ())
            if sl_forb:
                sl_prefix = f"components/{sl}/"
                sl_py = {k: v for k, v in user_py.items() if k.startswith(sl_prefix)}
                store.check_python_files(sl_py, forbidden_imports=sl_forb)
            ep_file, ep_sym = comp["entrypoint"].split(":", 1)
            req_p = tuple((comp.get("contract") or {}).get("required_params") or ())
            store.verify_entrypoint(user_py, f"components/{sl}/{ep_file}:{ep_sym}", required_params=req_p)

        # Write trusted generated runtime wrappers AFTER user-code static verification
        (stage_dir / "chimera_entry.py").write_text(_ENTRY_BOOT_PY, encoding="utf-8")
        (stage_dir / "chimera_runtime.py").write_text(_RUNTIME_HELPER_PY, encoding="utf-8")
        manifest_doc = {
            "schema": "autolab_chimera.manifest.v1",
            "combo_id": cid,
            "executor_pin": exec_pin,
            "composed_from": composed_from,
            "parent_sources": parent_sources,
            "licenses": licenses,
            "slot_order": [comp["slot"] for comp in loaded],
            "default_harness": harness_path is None,
            "output_file": eff_out_file,
            "slots": manifest_slots,
        }
        (stage_dir / "chimera_manifest.json").write_text(
            json.dumps(manifest_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8",
        )
        unique_files = sorted(set(user_unique + ["chimera_entry.py", "chimera_runtime.py", "chimera_manifest.json"]))

        exec_doc: dict[str, Any] = {
            "schema": "autolab.executor.v1",
            "name": exec_name,
            "version": "1",
            "evidence_tier": evidence_tier,
            "entry": "chimera_entry.py",
            "files": unique_files,
            "params": eff_params,
            "outputs": eff_outputs,
            "requires": eff_requires,
        }
        core_spec.validate(exec_doc, "executor")
        (stage_dir / "executor.yaml").write_text(
            yaml.safe_dump(exec_doc, sort_keys=False, allow_unicode=True), encoding="utf-8",
        )

        files_meta = {
            rel: {"sha256": file_sha256(stage_dir / rel), "size": (stage_dir / rel).stat().st_size}
            for rel in sorted(unique_files + ["executor.yaml"])
        }
        return files_meta, exec_doc, "sha256:" + digest_of(files_meta)

    if dry_run:
        tmp_parent = str(Path(home).parent) if Path(home).parent.exists() else None
        with tempfile.TemporaryDirectory(prefix=".chimera-dry-", dir=tmp_parent) as td:
            files_meta, exec_doc, content_digest = _build_and_gate(Path(td))
            return {
                "schema": COMBINATION_SCHEMA,
                "dry_run": True,
                "gate_ok": True,
                "combo_id": cid,
                "executor_pin": exec_pin,
                "composed_from": composed_from,
                "slot_map": {sl: slot_map[sl]["pin"] for sl in sorted(slot_map)},
                "parent_sources": parent_sources,
                "licenses": licenses,
                "output_file": eff_out_file,
                "files": files_meta,
                "content_digest": content_digest,
                "executor_spec": exec_doc,
            }

    with store.chimera_lock(home, f"combo-{cid}"):
        if rec_path.exists() or rec_path.is_symlink():
            raise store.ChimeraError(
                "combination_exists", f"combination {cid!r} already exists (immutable)", {"combo_id": cid},
            )
        store.combinations_dir(home).mkdir(parents=True, exist_ok=True)
        stage_parent = Path(tempfile.mkdtemp(prefix=".combo-stage-", dir=str(store.combinations_dir(home))))
        stage_dir = stage_parent / "exec"
        stage_dir.mkdir()
        out_created = False
        try:
            files_meta, _, content_digest = _build_and_gate(stage_dir)
            if final_exec_dir.exists() or final_exec_dir.is_symlink():
                raise store.ChimeraError("combination_exists", f"combination dir already exists: {final_exec_dir}")
            stage_dir.replace(final_exec_dir)
            if out_p is not None:
                _copy_executor_out_atomic(final_exec_dir, out_p)
                out_created = True
            primary_parent = parent_msg_ids[0] if parent_msg_ids else None
            env = store.emit_chimera_message(
                home,
                trace_subject=eff_trace,
                producer="autolab_chimera.recombine",
                kind="combination_recombined",
                subject_id=cid,
                payload={
                    "combo_id": cid, "executor_pin": exec_pin,
                    "composed_from": composed_from, "parent_sources": parent_sources,
                    "licenses": licenses, "parent_msg_ids": parent_msg_ids,
                    "content_digest": content_digest,
                },
                parent_msg_id=primary_parent,
            )
            record: dict[str, Any] = {
                "schema": COMBINATION_SCHEMA,
                "combo_id": cid,
                "name": name.strip() if isinstance(name, str) else cid,
                "executor_name": exec_name,
                "executor_pin": exec_pin,
                "executor_dir": str(final_exec_dir),
                "executor_yaml": str(final_exec_dir / "executor.yaml"),
                "composed_from": composed_from,
                "slot_map": {sl: slot_map[sl]["pin"] for sl in sorted(slot_map)},
                "parent_sources": parent_sources,
                "licenses": licenses,
                "parent_msg_ids": parent_msg_ids,
                "evidence_tier": evidence_tier,
                "default_harness": harness_path is None,
                "output_file": eff_out_file,
                "slot_order": [c["slot"] for c in loaded],
                "files": files_meta,
                "content_digest": content_digest,
                "msg_id": env["msg_id"],
                "parent_msg_id": env["parent_msg_id"],
                "trace_id": env["trace_id"],
                "created_at": time.time(),
            }
            store.atomic_write_json(rec_path, record)
            return record
        except Exception:
            if out_created and out_p is not None and not rec_path.exists() and not out_p.is_symlink():
                shutil.rmtree(out_p, ignore_errors=True)
            if final_exec_dir.exists() and not rec_path.exists():
                shutil.rmtree(final_exec_dir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(stage_parent, ignore_errors=True)


def recombine_from_matrix(
    home: Path | str,
    matrix_path: Path | str,
    *,
    dry_run: bool = False,
    trace_id: str | None = None,
    store_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Expand a declarative matrix YAML (with full dry-run pre-pass) into immutable combinations."""
    if not isinstance(matrix_path, (str, Path)) or "\x00" in str(matrix_path):
        raise store.ChimeraError("invalid_spec", f"invalid matrix path: {matrix_path!r}")
    store.assert_not_private_home_path(home, matrix_path, store_root=store_root)
    mp = Path(matrix_path)
    if mp.is_symlink() or not mp.is_file():
        raise store.ChimeraError("missing_spec", f"matrix spec not found: {mp}")
    try:
        doc = yaml.safe_load(mp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as err:
        raise store.ChimeraError("invalid_spec", f"unreadable matrix spec {mp}: {err}") from err
    if not isinstance(doc, dict):
        raise store.ChimeraError("invalid_spec", f"matrix spec {mp} must be a YAML mapping")
    raw_h = doc.get("harness")
    if raw_h is None:
        h_path: Path | None = None
    elif isinstance(raw_h, str) and raw_h.strip() and "\x00" not in raw_h:
        h_path = Path(raw_h) if Path(raw_h).is_absolute() else (mp.parent / raw_h)
    else:
        raise store.ChimeraError("invalid_spec", "matrix spec 'harness' must be a non-empty path string or omitted")
    prefix = doc.get("id_prefix", "combo")
    if not isinstance(prefix, str) or not prefix.strip():
        raise store.ChimeraError("invalid_spec", "matrix spec 'id_prefix' must be a non-empty string")
    prefix = prefix.strip()
    common_kw = {
        "harness_path": h_path, "params": doc.get("params"), "outputs": doc.get("outputs"),
        "output_file": doc.get("output_file") if doc.get("output_file") is not None else "pred.json",
        "requires": doc.get("requires"), "evidence_tier": str(doc.get("evidence_tier") or "smoke"),
        "trace_id": trace_id or doc.get("trace_id"), "store_root": store_root,
    }
    planned: list[tuple[str, list[str], str | None]] = []
    seen_ids: set[str] = set()
    if "combinations" in doc:
        raw_combos = doc["combinations"]
        if not isinstance(raw_combos, list) or not raw_combos:
            raise store.ChimeraError("invalid_spec", "matrix spec 'combinations' must be a non-empty list")
        for item in raw_combos:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not isinstance(item.get("components"), list)
                or not item["components"]
                or not all(isinstance(p, str) for p in item["components"])
            ):
                raise store.ChimeraError(
                    "invalid_spec", "each combination requires string 'id' and string list 'components'",
                )
            cid = store.validate_id(item["id"], field="combo_id")
            if cid in seen_ids:
                raise store.ChimeraError("duplicate_combo_id", f"duplicate combo_id in matrix: {cid!r}")
            seen_ids.add(cid)
            planned.append((cid, list(item["components"]), item.get("name")))
    else:
        slots_cfg = doc.get("slots")
        if not isinstance(slots_cfg, dict) or not slots_cfg:
            raise store.ChimeraError("invalid_spec", "matrix spec requires 'combinations' list or 'slots' mapping")
        pin_lists: list[list[str]] = []
        for s in slots_cfg:
            vals = slots_cfg[s]
            if not isinstance(vals, list) or not vals or not all(isinstance(p, str) for p in vals):
                raise store.ChimeraError("invalid_spec", f"matrix slot {s!r} must be a non-empty list of pin strings")
            pin_lists.append(list(vals))
        for idx, combo_pins in enumerate(itertools.product(*pin_lists), 1):
            cid = store.validate_id(f"{prefix}-{idx:02d}", field="combo_id")
            seen_ids.add(cid)
            planned.append((cid, list(combo_pins), None))

    # Full dry-run pre-pass ensures 0-write atomicity if any entry in the matrix is invalid or already exists
    dry_results: list[dict[str, Any]] = []
    for cid, pins, disp in planned:
        if not dry_run:
            rp = combination_record_path(home, cid)
            if rp.exists() or rp.is_symlink():
                raise store.ChimeraError("combination_exists", f"combination {cid!r} already exists (immutable)")
        dry_results.append(recombine_components(
            home, combo_id=cid, component_pins=pins, name=disp, dry_run=True, **common_kw,
        ))
    if dry_run:
        return dry_results
    return [
        recombine_components(home, combo_id=cid, component_pins=pins, name=disp, dry_run=False, **common_kw)
        for cid, pins, disp in planned
    ]


def get_combination(home: Path | str, combo_id: str, *, verify_files: bool = True) -> dict[str, Any]:
    guards.assert_no_symlink_ancestors(home, "chimera", "combinations")
    cid = store.validate_id(combo_id, field="combo_id")
    rec_path = combination_record_path(home, cid)
    if not rec_path.exists():
        raise store.ChimeraError("unknown_combination", f"combination {cid!r} is not registered", {"combo_id": cid})
    doc = store.read_json(rec_path)
    guards.validate_combination_record(doc, cid, rec_path)
    files_map = doc["files"]
    if doc.get("content_digest") != "sha256:" + digest_of(files_map):
        raise store.ChimeraError(
            "snapshot_tampered", f"content_digest mismatch in combination {cid!r}", {"combo_id": cid},
        )
    if verify_files:
        store.verify_snapshot(files_map, combination_executor_dir(home, cid))
    return doc


def list_combinations(home: Path | str) -> list[dict[str, Any]]:
    cdir = guards.assert_no_symlink_ancestors(home, "chimera", "combinations")
    if not cdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(cdir.glob("*.json")):
        doc = store.read_json(p)
        if doc.get("schema") == COMBINATION_SCHEMA:
            out.append(doc)
    out.sort(key=lambda r: (float(r.get("created_at") or 0.0), str(r.get("combo_id") or "")))
    return out
