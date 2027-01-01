"""Immutable local Chimera storage, file locking, atomic JSON I/O, snapshots, AST/anti-gaming gates & envelopes.

INPUT : (home, ids/paths/files, Python source maps)
OUTPUT: Verified immutable artifacts under <home>/chimera/ + autolab.message.v1 envelopes (ZERO direct SQLite)
MODULE_VERSION 1.1
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from autolab import envelope as envelope_module
from autolab.digest import digest_of
from autolab.store import file_sha256

MODULE_VERSION = "1.1"
DEFAULT_TRACE = "chimera"
MAX_FILE_DEPTH = 8
MAX_FILE_BYTES = 8 * 1024 * 1024
ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
SLOT_RE = re.compile(r"\A[a-z][a-z0-9_]{0,31}\Z")
COMP_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,47}\Z")
PIN_RE = re.compile(r"\A([a-z][a-z0-9_]{0,31}):([a-z0-9][a-z0-9._-]{0,47})@([1-9][0-9]{0,5})\Z")
SAFE_PART_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
SECRET_RE = re.compile(
    r"(?:^\.env(?:\.|$)|^id_[a-z0-9]+|\.pem$|\.key$|\.p12$|\.pfx$|credential|secret|"
    r"(?:^|[._-])token(?:$|[._-])|password|^known_hosts$|^authorized_keys$|^\.netrc$|^\.pgpass$|kubeconfig)",
    re.I,
)
CLAUDE_RE = re.compile(r"(?:claude|anthropic)", re.I)
DEFAULT_FORBIDDEN_IMPORTS = frozenset({"anthropic", "claude", "claude_agent_sdk"})
CHEAT_TOKENS = (
    "../data", "..\\data", "benchmark/data", "benchmark/score",
    "autolab-job.json", "job/data", "job\\data",
    "final_certification", "held_out", "held_out.json",
    "perturbed.json", "trap.json", "AUTOLAB_EVAL_SCOPE",
    "gt_split", "privileged_state", "sim_handle",
)
_BLOCKED_CALL_NAMES = frozenset({"__import__", "eval", "exec"})
_BLOCKED_ATTR_UNCONDITIONAL = frozenset({
    "_getframe", "_current_frames", "getouterframes",
    "__subclasses__", "__globals__", "__builtins__",
})
_SENSITIVE_GETATTR_NAMES = frozenset({
    "modules", "_getframe", "_current_frames", "stack", "currentframe",
    "getouterframes", "__import__", "__builtins__", "__subclasses__", "__globals__", "exec", "eval",
})

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_LOCAL = threading.local()


class ChimeraError(RuntimeError):
    """Structured fail-closed error for AutoLab Chimera operations."""

    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def chimera_dir(home: Path | str) -> Path:
    return Path(home) / "chimera"


def sources_dir(home: Path | str) -> Path:
    return chimera_dir(home) / "sources"


def components_dir(home: Path | str) -> Path:
    return chimera_dir(home) / "components"


def combinations_dir(home: Path | str) -> Path:
    return chimera_dir(home) / "combinations"


def tournaments_dir(home: Path | str) -> Path:
    return chimera_dir(home) / "tournaments"


def validate_id(val: Any, *, field: str = "id") -> str:
    if not isinstance(val, str) or not ID_RE.fullmatch(val):
        raise ChimeraError(
            f"invalid_{field}",
            f"invalid {field} {val!r}: must match ^[a-z0-9][a-z0-9._-]{{0,63}}$",
            {field: val},
        )
    return val


def validate_slot(slot: Any) -> str:
    if not isinstance(slot, str) or not SLOT_RE.fullmatch(slot):
        raise ChimeraError(
            "invalid_slot", f"invalid slot {slot!r}: must match ^[a-z][a-z0-9_]{{0,31}}$", {"slot": slot}
        )
    return slot


def validate_comp_name(name: Any) -> str:
    if not isinstance(name, str) or not COMP_NAME_RE.fullmatch(name):
        raise ChimeraError(
            "invalid_component_name",
            f"invalid component name {name!r}: must match ^[a-z0-9][a-z0-9._-]{{0,47}}$",
            {"name": name},
        )
    return name


def validate_version(version: Any) -> int:
    if isinstance(version, bool) or not isinstance(version, int) or version < 1 or version > 999999:
        raise ChimeraError("invalid_version", f"version must be positive integer, got {version!r}")
    return version


def parse_pin(pin: Any) -> tuple[str, str, int]:
    if not isinstance(pin, str):
        raise ChimeraError("invalid_pin", f"component pin must be string, got {pin!r}")
    m = PIN_RE.fullmatch(pin.strip())
    if not m:
        raise ChimeraError("invalid_pin", f"malformed component pin {pin!r} (expected <slot>:<name>@<version>)")
    return m.group(1), m.group(2), int(m.group(3))


def safe_pin_slug(slot: str, name: str, version: int) -> str:
    return f"{validate_slot(slot)}__{validate_comp_name(name)}__v{validate_version(version)}"


def _walk_claude_check(val: Any, field: str) -> None:
    if isinstance(val, str):
        if CLAUDE_RE.search(val):
            raise ChimeraError(
                "claude_prohibited",
                f"MITNC-1.0 policy prohibits Claude/Anthropic in {field}: {val!r}",
                {"field": field},
            )
    elif isinstance(val, dict):
        for k, v in val.items():
            _walk_claude_check(k, field)
            _walk_claude_check(v, field)
    elif isinstance(val, (list, tuple, set, frozenset)):
        for item in val:
            _walk_claude_check(item, field)


def assert_not_claude(*values: Any, field: str = "input") -> None:
    for val in values:
        _walk_claude_check(val, field)


def validate_trace_subject(trace_subject: str | None) -> str:
    if trace_subject is not None and not isinstance(trace_subject, str):
        raise ChimeraError("invalid_trace_id", f"trace_id must be a string, got {type(trace_subject).__name__}")
    try:
        return envelope_module.trace_id_for(trace_subject or DEFAULT_TRACE)
    except envelope_module.EnvelopeError as err:
        raise ChimeraError("invalid_trace_id", f"invalid trace_id {trace_subject!r}: {err}") from err


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _lock_slug(lock_name: str) -> str:
    if not isinstance(lock_name, str) or not lock_name.strip():
        raise ChimeraError("invalid_lock_name", f"invalid lock_name: {lock_name!r}")
    slug = re.sub(r"[^a-z0-9._-]+", "-", lock_name.strip().lower()).strip("._-")
    if not slug or not slug[0].isalnum():
        slug = f"lk-{slug or 'lock'}"
    if len(slug) > 64:
        slug = f"{slug[:47].rstrip('._-')}-{digest_of(lock_name)[:16]}"
    return validate_id(slug, field="lock_name")


@contextmanager
def chimera_lock(home: Path | str, lock_name: str):
    """Re-entrant thread + flock lock under <home>/chimera/.locks/ (supports long IDs, O_NOFOLLOW)."""
    clean = _lock_slug(lock_name)
    if Path(home).is_symlink():
        raise ChimeraError("symlink_forbidden", f"Symlink home directory forbidden: {home}")
    cdir = chimera_dir(home)
    if cdir.is_symlink():
        raise ChimeraError("symlink_forbidden", f"Symlink chimera directory forbidden: {cdir}")
    ldir = cdir / ".locks"
    if ldir.is_symlink():
        raise ChimeraError("symlink_forbidden", f"Symlink lock directory forbidden: {ldir}")
    ldir.mkdir(parents=True, exist_ok=True)
    raw_lpath = ldir / f"{clean}.lock"
    if raw_lpath.is_symlink():
        raise ChimeraError("symlink_forbidden", f"Symlink lock file forbidden: {raw_lpath}")
    lpath = raw_lpath.resolve()
    key = str(lpath)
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
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(raw_lpath), flags, 0o644)
        except OSError as err:
            raise ChimeraError("lock_open_failed", f"Cannot open lock file {raw_lpath}: {err}") from err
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


def atomic_write_json(target: Path, doc: dict[str, Any]) -> None:
    if target.is_symlink():
        raise ChimeraError("symlink_forbidden", f"Refusing symlink write target: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".chimera-", dir=str(target.parent))
    try:
        raw = (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ChimeraError("symlink_forbidden", f"Refusing symlink JSON record: {path}", {"path": str(path)})
    if not path.is_file():
        raise ChimeraError("record_not_found", f"Record not found: {path}", {"path": str(path)})
    try:
        doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, ValueError) as err:
        raise ChimeraError("corrupt_record", f"Corrupt record {path}: {err}", {"path": str(path)}) from err
    if not isinstance(doc, dict):
        raise ChimeraError("corrupt_record", f"Record {path} must be a JSON object", {"path": str(path)})
    return doc


def check_rel_path(rel: str) -> str:
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        raise ChimeraError("invalid_rel_path", f"Unsafe relative file path: {rel!r}")
    parts = rel.split("/")
    if len(parts) > MAX_FILE_DEPTH:
        raise ChimeraError("path_too_deep", f"File path exceeds depth {MAX_FILE_DEPTH}: {rel!r}")
    for part in parts:
        if part in ("", ".", ".."):
            raise ChimeraError("invalid_rel_path", f"Unsafe path segment {part!r} in {rel!r}")
        if SECRET_RE.search(part):
            raise ChimeraError("secret_file_forbidden", f"Secret/credential file forbidden: {rel!r}", {"path": rel})
        if not SAFE_PART_RE.fullmatch(part):
            raise ChimeraError("invalid_rel_path", f"Unsafe path segment {part!r} in {rel!r}")
    return "/".join(parts)


def copy_regular_bounded(src: Path, dst: Path, *, max_bytes: int = MAX_FILE_BYTES) -> int:
    """Copy a regular non-symlink file with bounded read (rejects FIFOs/devices/TOCTOU size growth)."""
    try:
        lst = os.lstat(src)
    except OSError as err:
        raise ChimeraError("file_not_found", f"Cannot stat source file {src}: {err}") from err
    if stat.S_ISLNK(lst.st_mode):
        raise ChimeraError("symlink_forbidden", f"Symlinks are forbidden: {src}", {"path": str(src)})
    if not stat.S_ISREG(lst.st_mode):
        raise ChimeraError("non_regular_file", f"Non-regular file forbidden (FIFO/device/socket): {src}")
    if lst.st_size > max_bytes:
        raise ChimeraError("file_too_large", f"File exceeds {max_bytes} bytes: {src}")
    rflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        rfd = os.open(str(src), rflags)
    except OSError as err:
        raise ChimeraError("symlink_forbidden", f"Refusing unsafe open of {src}: {err}") from err
    try:
        fst = os.fstat(rfd)
        if not stat.S_ISREG(fst.st_mode):
            raise ChimeraError("non_regular_file", f"Non-regular file forbidden: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        with os.fdopen(rfd, "rb") as fin:
            rfd = -1
            with dst.open("wb") as fout:
                while True:
                    chunk = fin.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ChimeraError("file_too_large", f"File grew past {max_bytes} bytes during copy: {src}")
                    fout.write(chunk)
        return dst.stat().st_size
    except Exception:
        dst.unlink(missing_ok=True)
        raise
    finally:
        if rfd >= 0:
            os.close(rfd)


def _iter_source_entries(paths: list[Path | str]) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for raw in paths:
        if not isinstance(raw, (str, Path)) or "\x00" in str(raw) or not str(raw).strip():
            raise ChimeraError("invalid_path", f"Invalid or empty file path: {raw!r}")
        p = Path(raw)
        try:
            st = os.lstat(p)
        except OSError as err:
            raise ChimeraError("file_not_found", f"Path does not exist: {p}") from err
        if stat.S_ISLNK(st.st_mode):
            raise ChimeraError("symlink_forbidden", f"Symlinks are forbidden: {p}", {"path": str(p)})
        if stat.S_ISREG(st.st_mode):
            rel = check_rel_path(p.name)
            if rel in seen:
                raise ChimeraError("duplicate_file", f"Duplicate relative file path: {rel!r}")
            seen.add(rel)
            entries.append((rel, p))
        elif stat.S_ISDIR(st.st_mode):
            for root_s, dirs, files in os.walk(p, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                rp = Path(root_s)
                for d in dirs:
                    dp = rp / d
                    if dp.is_symlink():
                        raise ChimeraError("symlink_forbidden", f"Symlink directory forbidden: {dp}", {"path": str(dp)})
                for fn in sorted(files):
                    fp = rp / fn
                    fst = os.lstat(fp)
                    if stat.S_ISLNK(fst.st_mode):
                        raise ChimeraError("symlink_forbidden", f"Symlink file forbidden: {fp}", {"path": str(fp)})
                    if not stat.S_ISREG(fst.st_mode):
                        raise ChimeraError("non_regular_file", f"Non-regular file forbidden: {fp}")
                    rel = check_rel_path(fp.relative_to(p).as_posix())
                    if rel in seen:
                        raise ChimeraError("duplicate_file", f"Duplicate relative file path: {rel!r}")
                    seen.add(rel)
                    entries.append((rel, fp))
        else:
            raise ChimeraError("non_regular_file", f"Non-regular path forbidden: {p}")
    return entries


def snapshot_files(paths: list[Path | str], dest_dir: Path) -> tuple[dict[str, dict[str, Any]], str]:
    """Copy validated files/dirs into dest_dir atomically (0-write on error) with SHA-256 manifest."""
    entries = _iter_source_entries(paths)
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".snap-", dir=str(dest_dir.parent)))
    manifest: dict[str, dict[str, Any]] = {}
    try:
        for rel, src in entries:
            dst = tmp_dir / rel
            written = copy_regular_bounded(src, dst)
            os.chmod(dst, 0o444)
            manifest[rel] = {"sha256": file_sha256(dst), "size": written}
        if dest_dir.exists() or dest_dir.is_symlink():
            raise ChimeraError("snapshot_exists", f"Snapshot target already exists: {dest_dir}")
        os.replace(tmp_dir, dest_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return manifest, "sha256:" + digest_of(manifest)


def verify_snapshot(files_map: Any, snap_dir: Path) -> None:
    """Strictly verify snapshot directory: no symlinks, no extra files, exact size & SHA-256."""
    if not isinstance(files_map, dict):
        raise ChimeraError("corrupt_snapshot", f"Snapshot files manifest must be a mapping: {snap_dir}")
    if not files_map:
        if snap_dir.exists() or snap_dir.is_symlink():
            raise ChimeraError("snapshot_tampered", f"Unexpected snapshot directory for empty manifest: {snap_dir}")
        return
    if snap_dir.is_symlink() or not snap_dir.is_dir():
        raise ChimeraError("corrupt_snapshot", f"Missing or symlink snapshot dir: {snap_dir}")
    base = snap_dir.resolve()
    disk_files: set[str] = set()
    for root_s, dirs, files in os.walk(snap_dir, followlinks=False):
        rp = Path(root_s)
        for d in sorted(dirs):
            dp = rp / d
            if dp.is_symlink():
                raise ChimeraError("symlink_forbidden", f"Symlink directory in snapshot: {dp}")
        for fn in sorted(files):
            fp = rp / fn
            st = os.lstat(fp)
            if stat.S_ISLNK(st.st_mode):
                raise ChimeraError("symlink_forbidden", f"Symlink file in snapshot: {fp}")
            if not stat.S_ISREG(st.st_mode):
                raise ChimeraError("corrupt_snapshot", f"Non-regular file in snapshot: {fp}")
            try:
                fp.resolve().relative_to(base)
            except ValueError as err:
                raise ChimeraError("corrupt_snapshot", f"Snapshot file escapes root: {fp}") from err
            disk_files.add(fp.relative_to(snap_dir).as_posix())
    expected: dict[str, dict[str, Any]] = {}
    for rel, meta in sorted(files_map.items()):
        clean = check_rel_path(rel)
        if not isinstance(meta, dict):
            raise ChimeraError("corrupt_snapshot", f"Malformed snapshot entry for {clean!r}")
        sz, sha = meta.get("size"), meta.get("sha256")
        if isinstance(sz, bool) or not isinstance(sz, int) or sz < 0 or not isinstance(sha, str) or len(sha) != 64:
            raise ChimeraError("corrupt_snapshot", f"Malformed size/sha256 for {clean!r}")
        expected[clean] = {"size": sz, "sha256": sha}
    extras = sorted(disk_files - set(expected))
    if extras:
        raise ChimeraError("snapshot_tampered", f"Unregistered file(s) in snapshot: {extras[:5]}", {"extras": extras})
    missing = sorted(set(expected) - disk_files)
    if missing:
        raise ChimeraError("corrupt_snapshot", f"Missing snapshot file(s): {missing[:5]}", {"missing": missing})
    for clean, meta in expected.items():
        fp = snap_dir / clean
        if fp.stat().st_size != meta["size"] or file_sha256(fp) != meta["sha256"]:
            raise ChimeraError("snapshot_tampered", f"SHA-256 mismatch in snapshot file: {clean}", {"path": clean})


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left), _const_str(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            sub = _const_str(val.value) if isinstance(val, ast.FormattedValue) else _const_str(val)
            if sub is None:
                return None
            parts.append(sub)
        return "".join(parts)
    return None


def check_python_files(files_text: dict[str, str], *, forbidden_imports: tuple[str, ...] = ()) -> None:
    """Fail-closed static gate: AST syntax, anti-gaming tokens/introspection & forbidden imports."""
    forb = set(DEFAULT_FORBIDDEN_IMPORTS) | {
        m.strip().split(".", 1)[0] for m in forbidden_imports if isinstance(m, str) and m.strip()
    }
    for rel, src in sorted(files_text.items()):
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as err:
            raise ChimeraError("syntax_error", f"SyntaxError in {rel}:{err.lineno}: {err.msg}", {"path": rel}) from err
        inspect_aliases, sys_aliases, importlib_aliases, builtins_aliases = (
            {"inspect"}, {"sys"}, {"importlib"}, {"builtins", "__builtins__"},
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    top = a.name.split(".", 1)[0]
                    if top in forb or CLAUDE_RE.search(a.name):
                        raise ChimeraError("forbidden_import", f"{rel}:{node.lineno} imports forbidden {a.name!r}")
                    bound = a.asname or a.name
                    if a.name == "inspect":
                        inspect_aliases.add(bound)
                    elif a.name == "sys":
                        sys_aliases.add(bound)
                    elif a.name == "importlib":
                        importlib_aliases.add(bound)
                    elif a.name == "builtins":
                        builtins_aliases.add(bound)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".", 1)[0]
                if top in forb or CLAUDE_RE.search(mod):
                    raise ChimeraError("forbidden_import", f"{rel}:{node.lineno} imports forbidden {mod!r}")
                for a in node.names:
                    if CLAUDE_RE.search(a.name):
                        raise ChimeraError("forbidden_import", f"{rel}:{node.lineno} imports forbidden {a.name!r}")
                if mod in ("inspect", "sys"):
                    if any(a.name == "*" for a in node.names):
                        raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} wildcard import from {mod}")
                    bad = [a.name for a in node.names if a.name in (
                        "stack", "currentframe", "getouterframes", "_getframe", "_current_frames", "modules",
                    )]
                    if bad:
                        raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} imports {mod}.{bad[0]}")
                elif mod == "importlib" and any(a.name in ("*", "import_module") for a in node.names):
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} imports importlib.import_module")
                elif mod == "builtins" and any(a.name in ("*", "__import__", "eval", "exec") for a in node.names):
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} imports blocked builtin")
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for tok in CHEAT_TOKENS:
                    if tok in node.value:
                        raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden token {tok!r}")
            elif isinstance(node, (ast.BinOp, ast.JoinedStr)):
                folded = _const_str(node)
                if folded is not None:
                    for tok in CHEAT_TOKENS:
                        if tok in folded:
                            raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} folded token {tok!r}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
                dec = node.value.decode("utf-8", errors="ignore")
                for tok in CHEAT_TOKENS:
                    if tok in dec:
                        raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden bytes {tok!r}")
            elif isinstance(node, ast.Attribute):
                if node.attr in _BLOCKED_ATTR_UNCONDITIONAL:
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden .{node.attr}")
                base = node.value.id if isinstance(node.value, ast.Name) else ""
                if (base in inspect_aliases and node.attr in ("stack", "currentframe")) or (
                    base in sys_aliases and node.attr in ("_getframe", "_current_frames", "modules")
                ) or (base in importlib_aliases and node.attr == "import_module") or (
                    base in builtins_aliases and node.attr in ("__import__", "eval", "exec")
                ):
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden {base}.{node.attr}")
            elif isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id in _BLOCKED_CALL_NAMES:
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden call {fn.id}()")
                if isinstance(fn, ast.Attribute) and fn.attr in ("import_module", "__import__"):
                    raise ChimeraError("anti_gaming_violation", f"{rel}:{node.lineno} forbidden call .{fn.attr}()")
                if (isinstance(fn, ast.Name) and fn.id == "getattr") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "getattr"
                ):
                    if len(node.args) >= 2:
                        attr_s = _const_str(node.args[1])
                        target_is_builtins = isinstance(node.args[0], ast.Name) and node.args[0].id in builtins_aliases
                        if attr_s in _SENSITIVE_GETATTR_NAMES or (target_is_builtins and attr_s == "eval"):
                            raise ChimeraError(
                                "anti_gaming_violation", f"{rel}:{node.lineno} forbidden getattr(..., {attr_s!r})",
                            )


def verify_entrypoint(
    files_text: dict[str, str], entrypoint: str, required_params: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Verify '<rel_file.py>:<symbol>' exists in AST and matches required_params if callable."""
    if not isinstance(entrypoint, str) or ":" not in entrypoint:
        raise ChimeraError("invalid_entrypoint", f"entrypoint must be '<file.py>:<symbol>', got {entrypoint!r}")
    rel_raw, sym = entrypoint.split(":", 1)
    rel = check_rel_path(rel_raw.strip())
    sym = sym.strip()
    if not rel.endswith(".py") or not sym.isidentifier():
        raise ChimeraError("invalid_entrypoint", f"invalid entrypoint {entrypoint!r}")
    if rel not in files_text:
        raise ChimeraError("missing_entrypoint", f"entrypoint file {rel!r} not in component files")
    tree = ast.parse(files_text[rel], filename=rel)
    found = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == sym:
            found = node
            break
    if found is None:
        raise ChimeraError("missing_entrypoint", f"symbol {sym!r} not found at top level of {rel!r}")
    if isinstance(found, (ast.FunctionDef, ast.AsyncFunctionDef)) and required_params:
        has_kw = found.args.kwarg is not None
        names = {a.arg for a in (*found.args.posonlyargs, *found.args.args, *found.args.kwonlyargs)}
        missing = [p for p in required_params if p not in names]
        if missing and not has_kw:
            raise ChimeraError(
                "entrypoint_signature_mismatch",
                f"{entrypoint} missing required params {missing}",
                {"missing": missing},
            )
    return rel, sym


def emit_chimera_message(
    home: Path | str,
    *,
    trace_subject: str | None,
    producer: str,
    kind: str,
    subject_id: str,
    payload: dict[str, Any],
    parent_msg_id: str | None = None,
) -> dict[str, Any]:
    tid = validate_trace_subject(trace_subject)
    eff_parent: str | None = None
    if parent_msg_id:
        found = envelope_module.find_message(home, parent_msg_id)
        if found and found.get("trace_id") == tid:
            eff_parent = parent_msg_id
    return envelope_module.emit_message(
        home, trace_id=tid, producer=producer, kind=kind, subject_id=subject_id,
        payload=payload, parent_msg_id=eff_parent,
    )


def assert_not_private_home_path(
    home_or_lab: Any, path: Path | str, *, store_root: Path | str | None = None,
) -> Path:
    from . import guards
    return guards.assert_not_private_home_path(home_or_lab, path, store_root=store_root)
