"""Modular 50/50 template catalog (5 starters + 5 famous benchmark harnesses), on-demand install, and copy.

MODULE_VERSION 1.3 (1.2: 10-template starters/benchmarks catalog; 1.3: explicit 2D smoke scope metadata for RoboDojo)
"""

import hashlib
import os
import re
import shlex
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

import yaml

MODULE_VERSION = "1.3"
TEMPLATE_SCHEMA = "autolab.template.v1"
TEMPLATE_CATEGORIES = ("starters", "benchmarks")
TEMPLATE_DOMAINS = ("non_physical", "physical")
DEFAULT_TEMPLATE_IDS = (
    "starters/03-reach-safety-sim",
    "benchmarks/01-swe-agent-harness",
    "benchmarks/05-astra-robodojo-isaac-bench",
)
DEFAULT_TEMPLATE_ID = DEFAULT_TEMPLATE_IDS[0]
DEFAULT_ARCHIVE_URL = "https://github.com/jkim8k/autolab/archive/{ref}.tar.gz"
_TPL_ID_RE = re.compile(r"^(starters|benchmarks)/[a-z0-9][a-z0-9-]*$")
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


def _cat(tid, domain, name, family, est_s, anti_max, tier, hw, entry, *, scope_tag=None, promote_note=None):
    out = {
        "id": tid,
        "category": tid.split("/", 1)[0],
        "domain": domain,
        "name": name,
        "benchmark_family": family,
        "est_seconds": est_s,
        "anti_maxing": anti_max,
        "evidence_tier": tier,
        "hardware": hw,
        "entry_exp": entry,
    }
    if scope_tag:
        out["example_scope"] = scope_tag
    if promote_note:
        out["promotion_restriction"] = promote_note
    return out


TEMPLATE_CATALOG = (
    # Part A: Easy Starters (5)
    _cat(
        "starters/01-linear-ab", "non_physical", "Linear A/B Comparison & Iteration",
        "Starter · Regression A/B", 2,
        "Fixed held-out evaluation points + 3 fixed seeds + strict/lenient evaluators",
        "smoke", "cpu", "exp-ab.yaml",
    ),
    _cat(
        "starters/02-sgd-ablation", "non_physical", "Multi-Seed SGD Ablation & Stage Reuse",
        "Starter · Ablation & Reuse", 3,
        "5-seed before_after paired evaluation + immutable stage reuse",
        "smoke", "cpu", "exp-before-after.yaml",
    ),
    _cat(
        "starters/03-reach-safety-sim", "physical", "2-DOF Reach Safety Interlock & Auto Mode Starter",
        "Starter · Physical AI Safety", 5,
        "Hard SafetyEnvelope workspace/velocity interlock + 5th intervention axis",
        "smoke", "cpu", "exp-safety-ab.yaml",
    ),
    _cat(
        "starters/04-mujoco-control", "physical", "MuJoCo Rigid-Body Control & Real-Robot Clearance Gate",
        "Starter · MuJoCo Physics", 5,
        "Inline SHA-256 MJCF asset pin + fail-closed real_robot clearance gate",
        "smoke", "mujoco", "exp-mujoco-ab.yaml",
    ),
    _cat(
        "starters/05-isaac-sim-control", "physical", "Isaac Sim PhysX World, USD Articulation & Isaac Lab",
        "Starter · Isaac Sim / PhysX", 5,
        "Sandboxed --network none container + pinned USD articulation world",
        "smoke", "isaac_sim", "exp-isaac-ab.yaml",
    ),
    # Part B: Famous Benchmark Harnesses (5, fast local scoring 5-8s + dev/held_out anti-maxing)
    _cat(
        "benchmarks/01-swe-agent-harness", "non_physical", "SWE-bench Style Coding Agent Harness",
        "SWE-bench", 6,
        "6 dev + 6 held_out real Python bug tasks with generalization_gap & avg_tool_calls",
        "smoke", "cpu", "exp-swe-ab.yaml",
    ),
    _cat(
        "benchmarks/02-math-reasoning-harness", "non_physical", "GSM8K / MATH Reasoning & Verifier Harness",
        "GSM8K / MATH", 5,
        "16 paired original + perturbed problems measuring generalization_gap & verified_ratio",
        "smoke", "cpu", "exp-math-ab.yaml",
    ),
    _cat(
        "benchmarks/03-tool-use-agent-bench", "non_physical", "BFCL / Tau-bench Tool-Use & Policy Guardrail Harness",
        "BFCL / Tau-bench", 6,
        "16 multi-turn DB/API scenarios (normal + policy traps) tracking held_out_success & policy_compliance",
        "smoke", "cpu", "exp-tool-ab.yaml",
    ),
    _cat(
        "benchmarks/04-rag-qa-harness", "non_physical", "HotpotQA Multi-Hop RAG & Groundedness Harness",
        "HotpotQA", 5,
        "Multi-hop dev/held_out + unanswerable trap questions tracking groundedness & ungrounded_rate",
        "smoke", "cpu", "exp-rag-ab.yaml",
    ),
    _cat(
        "benchmarks/05-astra-robodojo-isaac-bench", "physical",
        "RoboDojo Benchmark · Astra Harness (Self-contained 2D example · smoke)",
        "Self-contained 2D example (smoke)", 8,
        "5-capability 2D smoke scoring across 6 dev + 6 held_out scenes + sensor-only Astra gate + SafetyEnvelope",
        "smoke", "isaac_sim", "exp-robodojo-ab.yaml",
        scope_tag="self_contained_2d_smoke",
        promote_note="Self-contained 2D example (smoke): never promoted to real eval without external simulator.",
    ),
)
_CATALOG_BY_ID = {item["id"]: item for item in TEMPLATE_CATALOG}


def catalog_entry(template_id):
    return dict(_CATALOG_BY_ID[template_id]) if template_id in _CATALOG_BY_ID else None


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


def list_templates(*, category=None, domain=None, installed_only=False, source=None, home=None):
    if category is not None and category not in TEMPLATE_CATEGORIES:
        raise SimError("bad_category", f"category must be one of {', '.join(TEMPLATE_CATEGORIES)}")
    if domain is not None and domain not in TEMPLATE_DOMAINS:
        raise SimError("bad_domain", f"domain must be one of {', '.join(TEMPLATE_DOMAINS)}")
    root = _find_template_root(source=source, home=home, required=(source is not None))
    local = {doc["id"]: doc for _, doc in _discover_templates(root, category=category)}
    items, seen = [], set()
    fields = (
        "id", "category", "domain", "name", "benchmark_family", "est_seconds",
        "anti_maxing", "evidence_tier", "hardware", "entry_exp", "installed", "default",
        "example_scope", "promotion_restriction",
    )
    for base in TEMPLATE_CATALOG:
        if category and base["category"] != category:
            continue
        if domain and base["domain"] != domain:
            continue
        tid = base["id"]
        doc = local.get(tid)
        merged = {
            **base, **(doc or {}),
            "installed": tid in local, "default": tid in DEFAULT_TEMPLATE_IDS,
        }
        row = {key: merged[key] for key in fields if key in merged}
        if doc:
            row["register"], row["swap_points"] = doc.get("register"), doc.get("swap_points")
        items.append(row)
        seen.add(tid)
    for tid, doc in sorted(local.items()):
        if tid in seen:
            continue
        if domain and doc.get("domain") != domain:
            continue
        row = {key: doc.get(key) for key in (*fields[:-2], "register", "swap_points")}
        row["installed"], row["default"] = True, tid in DEFAULT_TEMPLATE_IDS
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
            "bad_target", "provide at least one template ID, category (starters|benchmarks), default, or all"
        )
    wanted, seen = [], set()

    def add(tid):
        if tid not in seen:
            seen.add(tid)
            wanted.append(tid)

    for tok in tokens:
        if tok == "default":
            for tid in DEFAULT_TEMPLATE_IDS:
                add(tid)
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
    try:
        tf_ctx = tarfile.open(tar_path, "r:*")
    except (tarfile.TarError, OSError) as err:
        raise SimError("invalid_archive", f"unreadable template archive {tar_path}: {err}") from err
    with tf_ctx as tf:
        try:
            members = tf.getmembers()
        except (tarfile.TarError, OSError) as err:
            raise SimError("invalid_archive", f"corrupt template archive {tar_path}: {err}") from err
        tut_members = []
        for member in members:
            if "\\" in member.name or member.name.startswith("/"):
                raise SimError("unsafe_archive", f"unsafe archive path: {member.name}")
            parts = PurePosixPath(member.name).parts
            if ".." in parts:
                raise SimError("unsafe_archive", f"unsafe archive path: {member.name}")
            if "tutorials" not in parts:
                continue
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                raise SimError("unsafe_archive", f"disallowed archive entry type: {member.name}")
            tut_members.append((member, parts))
        found_root = None
        for member, parts in tut_members:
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


def _download_archive(url, tar_path):
    try:
        with urllib.request.urlopen(str(url), timeout=60) as resp:
            tar_path.write_bytes(resp.read())
    except (urllib.error.URLError, OSError) as err:
        raise SimError("download_failed", f"failed to download template archive from {url}: {err}") from err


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
                    _download_archive(str(archive), tar_path)
                else:
                    tar_path = Path(archive)
                    if not tar_path.is_file():
                        raise SimError("archive_not_found", f"archive file not found: {tar_path}")
            else:
                if not _REF_RE.fullmatch(str(ref)) or ".." in str(ref):
                    raise SimError("bad_ref", f"invalid git ref: {ref!r}")
                tar_path = tmp_path / "repo.tar.gz"
                _download_archive(DEFAULT_ARCHIVE_URL.format(ref=ref), tar_path)
            src_root = _safe_extract_tutorials(tar_path, tmp_path / "tutorials")
        for idx in ("README.md", "starters/README.md", "benchmarks/README.md"):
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
        "next_commands": [f"autolab-p setup {first} --run-baseline", "autolab-p template list"],
    }


def _scoped_name(prefix, old_name):
    pfx = prefix[:53].rstrip("._-") or "p"
    cand = f"{pfx}-{old_name}"
    if len(cand) <= 64:
        return cand
    tag = hashlib.sha256(old_name.encode("utf-8")).hexdigest()[:8]
    keep = max(1, 64 - len(pfx) - 10)
    return f"{pfx}-{old_name[:keep]}-{tag}"[:64]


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
    cmds = [f"cd {shlex.quote(str(dest))}"]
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
        "domain": doc.get("domain") or (_CATALOG_BY_ID.get(doc["id"], {}).get("domain") or "non_physical"),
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
