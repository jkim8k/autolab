"""Machine-free Physical AI environment specs and immutable environment@v pin registry.

MODULE_VERSION 1.2 (1.1: <=256 KiB inline UTF-8 assets; 1.2: sync_env_assets SHA-256 helper)
"""

import hashlib
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path

import yaml
from autolab.digest import canonical, digest_of

MODULE_VERSION = "1.2"
ENV_SCHEMA = "autolab_p.environment.v1"
RECORD_SCHEMA = "autolab_p.environment_record.v1"
ENV_PARAM_KEY = "autolab_p_env"
MAX_INLINE_ASSET_BYTES = 262144

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
VER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
PIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}@[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
REL_FILE_RE = re.compile(r"^(?!/)(?!.*(^|/)\.\.(/|$))[A-Za-z0-9_./-]{1,200}$")
SHA_REF_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

MODES = ("sim", "hardware_in_loop", "real_robot")
TIERS = ("real", "smoke", "dryrun")
VIOLATION_ACTIONS = ("stop", "clamp", "e_stop")
FORBIDDEN_KEYS = {
    "host",
    "hostname",
    "node",
    "node_name",
    "gpu",
    "gpu_uuid",
    "target",
    "target_id",
    "local_path",
    "serial",
    "serial_number",
    "ip",
    "ip_address",
    "mac_address",
    "device_path",
    "usb_port",
}


class EnvError(RuntimeError):
    def __init__(self, reason, message, problems=None):
        self.reason = reason
        self.problems = list(problems or [])
        super().__init__(message)


def _num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _pos_num(val):
    return _num(val) and val > 0


def _pos_int(val):
    return type(val) is int and val >= 1


def env_dir(home):
    return Path(home) / "environments"


def _scan_forbidden(obj, where, problems):
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(key, str) and key.lower() in FORBIDDEN_KEYS:
                problems.append(f"{where}.{key}: forbidden machine-identity field")
            _scan_forbidden(val, f"{where}.{key}", problems)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_forbidden(item, f"{where}[{idx}]", problems)


def _check_keys(obj, allowed, required, where, problems):
    if not isinstance(obj, dict):
        problems.append(f"{where}: must be an object")
        return False
    extra = sorted(set(obj) - set(allowed))
    missing = [key for key in required if key not in obj]
    if extra:
        problems.append(f"{where}: unknown keys {extra}")
    if missing:
        problems.append(f"{where}: missing required keys {missing}")
    return not extra and not missing


def validate_env(doc):
    if not isinstance(doc, dict):
        raise EnvError("invalid_environment", "environment must be an object", ["$: must be an object"])
    problems = []
    _scan_forbidden(doc, "$", problems)
    top_keys = (
        "schema",
        "name",
        "version",
        "description",
        "evidence_tier",
        "mode",
        "simulator",
        "embodiment",
        "safety",
        "params",
        "assets",
    )
    top_req = ("schema", "name", "version", "mode", "simulator", "embodiment", "safety")
    _check_keys(doc, top_keys, top_req, "$", problems)
    if doc.get("schema") != ENV_SCHEMA:
        problems.append(f"$.schema: must be {ENV_SCHEMA}")
    if not isinstance(doc.get("name"), str) or not NAME_RE.match(doc["name"]):
        problems.append("$.name: invalid environment name")
    if not isinstance(doc.get("version"), str) or not VER_RE.match(doc["version"]):
        problems.append("$.version: invalid version")
    if doc.get("mode") not in MODES:
        problems.append(f"$.mode: must be one of {MODES}")
    if "evidence_tier" in doc and doc["evidence_tier"] not in TIERS:
        problems.append(f"$.evidence_tier: must be one of {TIERS}")
    if "description" in doc and (not isinstance(doc["description"], str) or len(doc["description"]) > 2000):
        problems.append("$.description: must be a string <= 2000 chars")

    sim = doc.get("simulator")
    sim_keys = ("engine", "version", "timestep_s", "max_episode_steps", "domain_randomization")
    if _check_keys(sim, sim_keys, ("engine",), "$.simulator", problems):
        if not isinstance(sim["engine"], str) or not 1 <= len(sim["engine"]) <= 64:
            problems.append("$.simulator.engine: invalid")
        if "version" in sim and (not isinstance(sim["version"], str) or len(sim["version"]) > 64):
            problems.append("$.simulator.version: invalid")
        if "timestep_s" in sim and not _pos_num(sim["timestep_s"]):
            problems.append("$.simulator.timestep_s: must be > 0")
        if "max_episode_steps" in sim and not _pos_int(sim["max_episode_steps"]):
            problems.append("$.simulator.max_episode_steps: must be >= 1")
        if "domain_randomization" in sim and not isinstance(sim["domain_randomization"], dict):
            problems.append("$.simulator.domain_randomization: must be object")

    emb = doc.get("embodiment")
    if _check_keys(emb, ("kind", "dof", "sensors"), ("kind",), "$.embodiment", problems):
        if not isinstance(emb["kind"], str) or not 1 <= len(emb["kind"]) <= 64:
            problems.append("$.embodiment.kind: invalid")
        if "dof" in emb and not _pos_int(emb["dof"]):
            problems.append("$.embodiment.dof: must be >= 1")
        if "sensors" in emb:
            slist = emb["sensors"]
            if not isinstance(slist, list) or not all(isinstance(s, str) and 1 <= len(s) <= 64 for s in slist):
                problems.append("$.embodiment.sensors: must be list of strings")

    saf = doc.get("safety")
    saf_keys = (
        "workspace_bounds",
        "max_joint_vel",
        "max_force_n",
        "max_steps",
        "watchdog_s",
        "on_violation",
        "require_clearance",
    )
    if _check_keys(saf, saf_keys, ("on_violation",), "$.safety", problems):
        if saf["on_violation"] not in VIOLATION_ACTIONS:
            problems.append(f"$.safety.on_violation: must be one of {VIOLATION_ACTIONS}")
        if "workspace_bounds" in saf and _check_keys(
            saf["workspace_bounds"], ("low", "high"), ("low", "high"), "$.safety.workspace_bounds", problems
        ):
            lo, hi = saf["workspace_bounds"]["low"], saf["workspace_bounds"]["high"]
            bad_wb = (
                not isinstance(lo, list)
                or not isinstance(hi, list)
                or not lo
                or len(lo) != len(hi)
                or not all(map(_num, lo + hi))
            )
            if bad_wb:
                problems.append("$.safety.workspace_bounds: low and high must be equal-length finite arrays")
            elif any(a >= b for a, b in zip(lo, hi)):
                problems.append("$.safety.workspace_bounds: every low[i] must be < high[i]")
        for key in ("max_joint_vel", "max_force_n", "watchdog_s"):
            if key in saf and not _pos_num(saf[key]):
                problems.append(f"$.safety.{key}: must be > 0")
        if "max_steps" in saf and not _pos_int(saf["max_steps"]):
            problems.append("$.safety.max_steps: must be >= 1")
        if "require_clearance" in saf and not isinstance(saf["require_clearance"], bool):
            problems.append("$.safety.require_clearance: must be boolean")

    if "params" in doc and not isinstance(doc["params"], dict):
        problems.append("$.params: must be an object")
    if "assets" in doc:
        if not isinstance(doc["assets"], list):
            problems.append("$.assets: must be a list")
        else:
            seen = set()
            for idx, item in enumerate(doc["assets"]):
                where = f"$.assets[{idx}]"
                if _check_keys(item, ("name", "digest", "file"), ("name", "digest", "file"), where, problems):
                    if not isinstance(item["name"], str) or not NAME_RE.match(item["name"]):
                        problems.append(f"{where}.name: invalid asset name")
                    elif item["name"] in seen:
                        problems.append(f"{where}.name: duplicate asset {item['name']}")
                    seen.add(item["name"])
                    if not isinstance(item["digest"], str) or not SHA_REF_RE.match(item["digest"]):
                        problems.append(f"{where}.digest: must be sha256:<64 hex>")
                    if not isinstance(item["file"], str) or not REL_FILE_RE.match(item["file"]):
                        problems.append(f"{where}.file: must be a safe relative path")

    if problems:
        raise EnvError("invalid_environment", "; ".join(problems), problems)
    try:
        raw = json.dumps(doc, allow_nan=False)
    except (TypeError, ValueError) as err:
        raise EnvError("invalid_environment", f"non-JSON or non-finite value in environment spec: {err}") from err
    return json.loads(raw)


def load_env(source):
    if isinstance(source, dict):
        return validate_env(source), None
    path = Path(source)
    if not path.is_file():
        raise EnvError("missing_environment_file", f"environment file not found: {path}")
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise EnvError("invalid_environment", f"cannot parse {path}: {err}")
    return validate_env(doc), path.resolve().parent


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(target, data, mode=0o444):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _atomic_write_ro(target, data):
    _atomic_write(target, data, mode=0o444)


def sync_env_assets(source):
    path = Path(source)
    if not path.is_file():
        raise EnvError("missing_environment_file", f"environment file not found: {path}")
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise EnvError("invalid_environment", f"cannot parse {path}: {err}")
    if not isinstance(doc, dict) or doc.get("schema") != ENV_SCHEMA:
        raise EnvError("invalid_environment", f"{path}: expected {ENV_SCHEMA} mapping")
    base_dir, assets, updated = path.resolve().parent, doc.get("assets"), []
    if assets is not None:
        if not isinstance(assets, list):
            raise EnvError("invalid_environment", "$.assets: must be a list")
        for idx, item in enumerate(assets):
            if not isinstance(item, dict) or not isinstance(item.get("file"), str):
                raise EnvError("invalid_environment", f"$.assets[{idx}]: must contain string 'file'")
            rel = item["file"]
            if not REL_FILE_RE.match(rel):
                raise EnvError("unsafe_asset_path", f"$.assets[{idx}].file: unsafe path {rel!r}")
            ap = base_dir / rel
            if ap.is_symlink() or not ap.is_file():
                raise EnvError("missing_asset", f"asset file missing or symlink: {rel}")
            resolved = ap.resolve()
            try:
                resolved.relative_to(base_dir)
            except ValueError:
                raise EnvError("unsafe_asset_path", f"asset escapes spec directory: {rel}")
            old_digest, new_digest = item.get("digest"), f"sha256:{_sha256_file(resolved)}"
            item["digest"] = new_digest
            updated.append({
                "name": item.get("name"),
                "file": rel,
                "old_digest": old_digest,
                "digest": new_digest,
                "changed": old_digest != new_digest,
            })
    validate_env(doc)
    changed = any(u["changed"] for u in updated)
    if changed:
        mode = path.stat().st_mode & 0o777
        _atomic_write(path, yaml.safe_dump(doc, sort_keys=False).encode("utf-8"), mode=mode or 0o644)
    return {"path": str(path), "pin": f"{doc['name']}@{doc['version']}", "updated": updated, "changed": changed}


def register_env(home, source):
    spec, base_dir = load_env(source)
    pin, root, files = f"{spec['name']}@{spec['version']}", env_dir(home), []
    blobs = root / "blobs"
    for asset in spec.get("assets") or []:
        if base_dir is None:
            raise EnvError("asset_base_required", f"asset {asset['name']} requires a file-backed environment spec")
        ap = base_dir / asset["file"]
        if ap.is_symlink() or not ap.is_file():
            raise EnvError("missing_asset", f"asset file missing or symlink: {asset['file']}")
        resolved = ap.resolve()
        try:
            resolved.relative_to(base_dir)
        except ValueError:
            raise EnvError("unsafe_asset_path", f"asset escapes spec directory: {asset['file']}")
        sha, want = _sha256_file(resolved), asset["digest"].split(":", 1)[1]
        if sha != want:
            raise EnvError("asset_digest_mismatch", f"asset {asset['name']}: expected {want}, got {sha}")
        if not (blobs / sha).exists():
            _atomic_write_ro(blobs / sha, resolved.read_bytes())
        files.append({"name": asset["name"], "path": asset["file"], "sha256": sha, "size": resolved.stat().st_size})
    files.sort(key=lambda item: item["name"])
    digest, rec_path = digest_of({"spec": spec, "files": files}), root / f"{pin}.json"
    if rec_path.exists():
        existing = _read_verified(home, pin, rec_path)
        if existing["digest"] != digest:
            raise EnvError("pin_conflict", f"environment {pin} is already registered with different content")
        return {**existing, "already_registered": True}
    record = {
        "schema": RECORD_SCHEMA,
        "pin": pin,
        "digest": digest,
        "spec": spec,
        "files": files,
        "registered_at": time.time(),
    }
    _atomic_write_ro(rec_path, canonical(record))
    return {**record, "already_registered": False}


def _read_verified(home, pin, rec_path):
    try:
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise EnvError("env_tampered", f"environment {pin}: unreadable record ({err})")
    if not isinstance(rec, dict) or rec.get("schema") != RECORD_SCHEMA or rec.get("pin") != pin:
        raise EnvError("env_tampered", f"environment {pin}: malformed record header")
    if rec.get("digest") != digest_of({"spec": rec.get("spec"), "files": rec.get("files")}):
        raise EnvError("env_tampered", f"environment {pin}: digest mismatch")
    blobs = env_dir(home) / "blobs"
    for item in rec.get("files") or []:
        blob = blobs / item["sha256"]
        if not blob.is_file() or _sha256_file(blob) != item["sha256"]:
            raise EnvError("env_tampered", f"environment {pin}: asset blob {item['name']} missing or modified")
    return rec


def resolve_env(home, pin):
    if not isinstance(pin, str) or not PIN_RE.match(pin):
        raise EnvError("bad_pin", f"environment reference {pin!r} must be name@version")
    rec_path = env_dir(home) / f"{pin}.json"
    if not rec_path.is_file():
        raise EnvError("unknown_environment", f"environment {pin} is not registered")
    return _read_verified(home, pin, rec_path)


def list_envs(home):
    root = env_dir(home)
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.glob("*.json")):
        rec = _read_verified(home, path.stem, path)
        spec, saf = rec["spec"], rec["spec"]["safety"]
        out.append(
            {
                "pin": rec["pin"],
                "digest": rec["digest"],
                "mode": spec["mode"],
                "simulator": spec["simulator"]["engine"],
                "embodiment": spec["embodiment"]["kind"],
                "on_violation": saf["on_violation"],
                "evidence_tier": spec.get("evidence_tier", "real"),
                "require_clearance": bool(saf.get("require_clearance") or spec["mode"] != "sim"),
                "registered_at": rec["registered_at"],
            }
        )
    return out


def encode_env_param(record, home=None):
    files, inline = record.get("files") or [], {}
    if home is not None and files:
        blobs = env_dir(home) / "blobs"
        for item in files:
            blob = blobs / item["sha256"]
            if int(item.get("size", 0)) > MAX_INLINE_ASSET_BYTES or not blob.is_file():
                continue
            raw = blob.read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise EnvError("env_tampered", f"asset blob {item['name']} modified")
            if len(raw) <= MAX_INLINE_ASSET_BYTES:
                try:
                    inline[item["name"]] = {
                        "path": item["path"],
                        "sha256": item["sha256"],
                        "text": raw.decode("utf-8"),
                    }
                except UnicodeDecodeError:
                    pass
    payload = {"pin": record["pin"], "digest": record["digest"], "spec": record["spec"], "files": files}
    if inline:
        payload["inline_assets"] = inline
    return canonical(payload).decode("utf-8")


def _reject_constant(name):
    raise ValueError(f"non-standard JSON constant {name!r}")


def decode_env_param(text):
    if not isinstance(text, str) or not text:
        raise EnvError("missing_env_param", "autolab_p_env parameter is empty")
    try:
        doc = json.loads(text, parse_constant=_reject_constant)
    except ValueError as err:
        raise EnvError("bad_env_param", f"invalid autolab_p_env JSON: {err}")
    if not isinstance(doc, dict):
        raise EnvError("bad_env_param", "autolab_p_env must be a JSON object")
    raw_files = doc.get("files")
    files = [] if raw_files is None else raw_files
    if not isinstance(files, list) or not all(
        isinstance(f, dict) and isinstance(f.get("name"), str)
        and isinstance(f.get("sha256"), str) and isinstance(f.get("path"), str)
        for f in files
    ):
        raise EnvError("env_tampered", "autolab_p_env files manifest is malformed")
    try:
        computed = digest_of({"spec": doc.get("spec"), "files": files})
    except (TypeError, ValueError) as err:
        raise EnvError("env_tampered", f"autolab_p_env digest failed: {err}") from err
    if doc.get("digest") != computed:
        raise EnvError("env_tampered", "autolab_p_env digest mismatch")
    if "inline_assets" in doc:
        inline = doc["inline_assets"]
        if not isinstance(inline, dict):
            raise EnvError("env_tampered", "inline_assets must be an object")
        by_name = {f["name"]: f for f in files}
        for name, asset in inline.items():
            meta = by_name.get(name)
            bad = (
                meta is None
                or not isinstance(asset, dict)
                or not isinstance(asset.get("text"), str)
                or asset.get("sha256") != meta["sha256"]
                or asset.get("path") != meta["path"]
                or hashlib.sha256(asset["text"].encode("utf-8")).hexdigest() != meta["sha256"]
            )
            if bad:
                raise EnvError("env_tampered", f"inline asset {name!r} invalid or sha256 mismatch")
    return doc


def from_config(config):
    return decode_env_param(((config or {}).get("params") or {}).get(ENV_PARAM_KEY, ""))
