"""Modular non-physical and physical project template catalog, on-demand install, and copy.

MODULE_VERSION 1.1 (1.0: catalog/install/copy; 1.1: copy --name spec & pin namespacing)
"""

import hashlib
import os
import re
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath

import yaml

MODULE_VERSION = "1.1"
TEMPLATE_SCHEMA = "autolab.template.v1"
TEMPLATE_CATEGORIES = ("non_physical", "physical")
DEFAULT_TEMPLATE_ID = "physical/01-reach-safety-sim"
DEFAULT_ARCHIVE_URL = "https://github.com/jkim8k/autolab/archive/{ref}.tar.gz"
_TPL_ID_RE = re.compile(r"^(non_physical|physical)/[a-z0-9][a-z0-9-]*$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_PROJ_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_SPEC_SCHEMAS = frozenset({
    "autolab.runtime.v1",
    "autolab.executor.v1",
    "autolab.benchmark.v1",
    "autolab_p.environment.v1",
})


class SimError(RuntimeError):
    """Structured error shared by templates, scaffolding, and simulator bridges."""

    def __init__(self, reason, message, detail=None):
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def _cat(tid, name, tier, hw, entry):
    return {"id": tid, "category": tid.split("/", 1)[0], "name": name,
            "evidence_tier": tier, "hardware": hw, "entry_exp": entry}


TEMPLATE_CATALOG = (
    _cat("non_physical/01-linear-ab", "Linear A/B Comparison & Iteration", "smoke", "cpu", "exp-ab.yaml"),
    _cat("non_physical/02-sgd-ablation", "Multi-Seed SGD Ablation & Stage Reuse", "smoke", "cpu",
         "exp-before-after.yaml"),
    _cat("non_physical/03-prompt-policy-eval", "Prompt & Policy Multi-Evaluator Benchmark", "smoke", "cpu",
         "exp-policy-ab.yaml"),
    _cat("non_physical/04-math-grpo", "Real LLM Post-Training (TRL GRPO)", "real", "gpu", "exp-t12.yaml"),
    _cat("physical/01-reach-safety-sim", "2-DOF Reach Safety Interlock & Intervention Axis", "smoke", "cpu",
         "exp-safety-ab.yaml"),
    _cat("physical/02-sim-to-sim-transfer", "Sim-to-Sim Dynamics Transfer (Per-Arm Environments)", "smoke", "cpu",
         "exp-sim2sim-ab.yaml"),
    _cat("physical/03-human-robot-handover", "Multi-Participant Room & Human-Robot Handover", "smoke", "cpu",
         "exp-handover-ab.yaml"),
    _cat("physical/04-mujoco-control", "MuJoCo Rigid-Body Control & Real-Robot Clearance Gate", "smoke", "mujoco",
         "exp-mujoco-ab.yaml"),
    _cat("physical/05-isaac-sim-control", "Isaac Sim PhysX World, USD Articulation & Isaac Lab", "smoke", "isaac_sim",
         "exp-isaac-ab.yaml"),
    _cat("physical/06-heterogeneous-handover-harness", "Dual-Loop Heterogeneous Handover Harness (4-Axis A/B/C/D)",
         "smoke", "cpu", "exp-handover-ab.yaml"),
    _cat("physical/07-astra-robodojo-harness", "Sensor-Only Astra Harness, XPolicyLab & Local UDS Bridge",
         "smoke", "cpu", "exp-robodojo-ab.yaml"),
)
_CATALOG_BY_ID = {item["id"]: item for item in TEMPLATE_CATALOG}


def _find_template_root(source=None, home=None, *, required=True):
    if source is not None:
        root = Path(source)
        if not root.is_dir():
            raise SimError("templates_not_found", f"templates source directory not found: {root}")
        return root
    home_dir = Path(home) if home else (Path.home() / ".local" / "share" / "autolab")
    cands = [Path(e) for e in (os.environ.get("AUTOLAB_TUTORIALS_DIR"),) if e]
    cands.extend([home_dir / "tutorials", Path(__file__).resolve().parents[1] / "tutorials"])
    for path in cands:
        if path.is_dir() and any((path / cat).is_dir() for cat in TEMPLATE_CATEGORIES):
            return path
    if required:
        raise SimError(
            "templates_not_found", "tutorials directory not found; pass --source or set AUTOLAB_TUTORIALS_DIR"
        )
    return None


def _discover_templates(root, category=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    if root is None:
        return []
    found = []
    for cat in [category] if category else TEMPLATE_CATEGORIES:
        cat_dir = root / cat
        if not cat_dir.is_dir():
            continue
        for manifest in sorted(cat_dir.glob("*/template.yaml")):
            doc = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            if (
                not isinstance(doc, dict)
                or doc.get("schema") != TEMPLATE_SCHEMA
                or doc.get("category") != cat
                or not doc.get("id")
                or not doc.get("entry_exp")
            ):
                raise SimError("invalid_template", f"invalid template manifest: {manifest}")
            found.append((manifest.parent, doc))
    return found


def list_templates(*, category=None, installed_only=False, source=None, home=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    root = _find_template_root(source=source, home=home, required=(source is not None))
    local = {doc["id"]: doc for _, doc in _discover_templates(root, category=category)}
    items, seen = [], set()
    fields = ("id", "category", "name", "evidence_tier", "hardware", "entry_exp", "installed", "default")
    for base in TEMPLATE_CATALOG:
        if category and base["category"] != category:
            continue
        tid = base["id"]
        doc = local.get(tid)
        merged = {**(doc if doc else base), "installed": tid in local, "default": tid == DEFAULT_TEMPLATE_ID}
        row = {key: merged[key] for key in fields if key in merged}
        if doc:
            row["register"], row["swap_points"] = doc.get("register"), doc.get("swap_points")
        items.append(row)
        seen.add(tid)
    for tid, doc in sorted(local.items()):
        if tid in seen:
            continue
        row = {key: doc.get(key) for key in (*fields[:-2], "register", "swap_points")}
        row["installed"], row["default"] = True, False
        items.append(row)
    if installed_only:
        items = [item for item in items if item["installed"]]
    return {
        "source": str(root) if root else None,
        "count": len(items),
        "installed_count": sum(1 for item in items if item["installed"]),
        "templates": items,
    }


def _resolve_targets(targets, source_root=None):
    raw = [targets] if isinstance(targets, str) else list(targets or [])
    tokens = [tok.strip() for item in raw for tok in str(item).split(",") if tok.strip()]
    if not tokens:
        raise SimError(
            "bad_target", "provide at least one template ID, category (non_physical|physical), default, or all"
        )
    wanted, seen = [], set()

    def add(tid):
        if tid not in seen:
            seen.add(tid)
            wanted.append(tid)

    for tok in tokens:
        if tok == "default":
            add(DEFAULT_TEMPLATE_ID)
        elif tok == "all":
            for item in TEMPLATE_CATALOG:
                add(item["id"])
        elif tok in TEMPLATE_CATEGORIES:
            for item in TEMPLATE_CATALOG:
                if item["category"] == tok:
                    add(item["id"])
        elif tok in _CATALOG_BY_ID:
            add(tok)
        elif (
            source_root is not None
            and _TPL_ID_RE.fullmatch(tok)
            and (Path(source_root) / tok / "template.yaml").is_file()
        ):
            add(tok)
        else:
            raise SimError("unknown_template", f"unknown template target: {tok}")
    return wanted


def _safe_extract_tutorials(tar_path, out_dir):
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for member in members:
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                raise SimError("unsafe_archive", f"disallowed archive entry type: {member.name}")
            parts = PurePosixPath(member.name).parts
            if member.name.startswith(("/", "\\")) or ".." in parts:
                raise SimError("unsafe_archive", f"unsafe archive path: {member.name}")
        found_root = None
        for member in members:
            parts = PurePosixPath(member.name).parts
            if "tutorials" not in parts:
                continue
            rel_parts = parts[parts.index("tutorials") + 1 :]
            if "pools" in rel_parts or "__pycache__" in rel_parts:
                continue
            found_root = out_dir
            if not rel_parts:
                continue
            dst = out_dir.joinpath(*rel_parts)
            if member.isdir():
                dst.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dst.parent.mkdir(parents=True, exist_ok=True)
                src_file = tf.extractfile(member)
                if src_file is not None:
                    with src_file:
                        dst.write_bytes(src_file.read())
                if member.mode & 0o111:
                    dst.chmod(0o755)
    if found_root is None or not any((out_dir / cat).is_dir() for cat in TEMPLATE_CATEGORIES):
        raise SimError("invalid_archive", f"tutorials/ directory not found in archive: {tar_path}")
    return out_dir


def install_templates(targets, *, source=None, archive=None, ref="main", force=False, home=None):
    wanted = _resolve_targets(targets, source_root=source)
    dest_root = (Path(home) if home else (Path.home() / ".local" / "share" / "autolab")) / "tutorials"
    with tempfile.TemporaryDirectory(prefix="autolab-tpl-inst-") as tmp:
        tmp_path = Path(tmp)
        if source is not None:
            src_root = Path(source)
            if not src_root.is_dir():
                raise SimError("templates_not_found", f"templates source directory not found: {src_root}")
        else:
            if archive is not None:
                if "://" in str(archive):
                    if not str(archive).startswith("https://"):
                        raise SimError("unsafe_archive_url", f"archive URL must use https:// scheme: {archive}")
                    tar_path = tmp_path / "repo.tar.gz"
                    with urllib.request.urlopen(str(archive), timeout=60) as resp:
                        tar_path.write_bytes(resp.read())
                else:
                    tar_path = Path(archive)
                    if not tar_path.is_file():
                        raise SimError("archive_not_found", f"archive file not found: {tar_path}")
            else:
                if not _REF_RE.fullmatch(str(ref)) or ".." in str(ref):
                    raise SimError("bad_ref", f"invalid git ref: {ref!r}")
                tar_path = tmp_path / "repo.tar.gz"
                with urllib.request.urlopen(DEFAULT_ARCHIVE_URL.format(ref=ref), timeout=60) as resp:
                    tar_path.write_bytes(resp.read())
            src_root = _safe_extract_tutorials(tar_path, tmp_path / "tutorials")
        for idx in ("README.md", "non_physical/README.md", "physical/README.md"):
            if (src_root / idx).is_file():
                (dest_root / idx).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_root / idx, dest_root / idx)
        installed, skipped = [], []
        for tid in wanted:
            src_dir = src_root / tid
            if not (src_dir / "template.yaml").is_file():
                raise SimError("unknown_template", f"template {tid!r} missing from source")
            tdest = dest_root / tid
            if tdest.exists() and not force:
                skipped.append(tid)
                continue
            tdest.parent.mkdir(parents=True, exist_ok=True)
            stage = tdest.parent / f".{tdest.name}.tmp.{os.getpid()}"
            if stage.exists():
                shutil.rmtree(stage)
            shutil.copytree(src_dir, stage, ignore=shutil.ignore_patterns("pools", "__pycache__", "*.pyc"))
            if tdest.exists():
                shutil.rmtree(tdest)
            stage.rename(tdest)
            installed.append(tid)
    first = (installed or skipped)[0]
    return {
        "installed": installed,
        "skipped": skipped,
        "tutorials_dir": str(dest_root),
        "next_commands": [f"autolab-p template copy {first} ./my-project", "autolab-p template list"],
    }


def _scoped_name(prefix, old_name):
    cand = f"{prefix}-{old_name}"
    if len(cand) <= 64:
        return cand
    tag = hashlib.sha256(old_name.encode("utf-8")).hexdigest()[:8]
    keep = max(1, 64 - len(prefix) - 10)
    return f"{prefix}-{old_name[:keep]}-{tag}"


def _rename_copied_project(dest, prefix):
    yamls = sorted(dest.rglob("*.yaml"))
    name_map, pin_renames, exp_docs = {}, {}, []
    for path in yamls:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            continue
        schema = doc.get("schema")
        if schema in _SPEC_SCHEMAS and isinstance(doc.get("name"), str):
            old_n, ver = doc["name"], doc.get("version")
            new_n = name_map.setdefault(old_n, _scoped_name(prefix, old_n))
            doc["name"] = new_n
            path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            if ver is not None:
                pin_renames[f"{old_n}@{ver}"] = f"{new_n}@{ver}"
        elif schema == "autolab.exp.v1":
            exp_docs.append((path, doc))

    def rew(val):
        if isinstance(val, str) and "@" in val:
            n, v = val.split("@", 1)
            return f"{name_map[n]}@{v}" if n in name_map else val
        return val

    for path, doc in exp_docs:
        if isinstance(doc.get("name"), str):
            doc["name"] = _scoped_name(prefix, doc["name"])
        for key in ("runtime", "executor", "benchmark"):
            if key in doc:
                doc[key] = rew(doc[key])
        if "environment" in doc:
            ev = doc["environment"]
            doc["environment"] = {a: rew(p) for a, p in ev.items()} if isinstance(ev, dict) else rew(ev)
        arms = ((doc.get("design") or {}).get("arms")) or {}
        if isinstance(arms, dict):
            for arm in arms.values():
                if isinstance(arm, dict):
                    for key in ("executor", "environment"):
                        if key in arm:
                            arm[key] = rew(arm[key])
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return dict(sorted(pin_renames.items()))


def copy_template(template_id, dest_dir, *, name=None, force=False, source=None, home=None):
    if name is not None and (not isinstance(name, str) or not _PROJ_NAME_RE.fullmatch(name)):
        raise SimError(
            "invalid_project_name",
            f"invalid project name {name!r}: must match ^[a-z0-9][a-z0-9._-]{{0,31}}$",
        )
    root = _find_template_root(source=source, home=home, required=(source is not None))
    match = next(((d, doc) for d, doc in _discover_templates(root) if doc["id"] == template_id), None)
    if match is None:
        if template_id in _CATALOG_BY_ID:
            msg = (
                f"template {template_id!r} is not installed locally; "
                f"run 'autolab-p template install {template_id}' first"
            )
            raise SimError("template_not_installed", msg, {"template_id": template_id})
        raise SimError("unknown_template", f"template not found: {template_id}")
    src_dir, doc = match
    dest = Path(dest_dir)
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        if not force:
            raise SimError("dest_exists", f"destination already exists and is not empty: {dest}")
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest)
        else:
            dest.unlink()
    elif dest.exists():
        dest.rmdir()
    shutil.copytree(src_dir, dest, ignore=shutil.ignore_patterns("pools", "__pycache__", "*.pyc"))
    pin_renames = _rename_copied_project(dest, name) if name is not None else {}
    reg = doc.get("register") or {"environments": [], "specs": []}
    envs, specs = reg.get("environments") or [], reg.get("specs") or []
    cmds = [f"cd {dest}"]
    if envs:
        cmds.append("autolab-p env register " + " ".join(envs))
    if specs:
        cmds.append("autolab-p register " + " ".join(specs))
    cmds.extend(
        [
            f"autolab-p plan {doc['entry_exp']}",
            f"autolab-p run {doc['entry_exp']} --granted-by owner --plan-digest <PLAN_DIGEST>",
        ]
    )
    return {
        "template_id": doc["id"],
        "category": doc["category"],
        "name": doc["name"],
        "project_name": name or dest.name,
        "source": str(src_dir),
        "dest": str(dest),
        "entry_exp": doc["entry_exp"],
        "register": reg,
        "pin_renames": pin_renames,
        "swap_points": doc.get("swap_points") or [],
        "next_commands": cmds,
    }
