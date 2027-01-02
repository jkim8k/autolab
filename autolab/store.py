"""Content-addressed store (<root>/sha256/<hash>, write-once, read-only) and run evidence manifests (I1, I3).

MODULE_VERSION 1.0
"""

import hashlib
import os
import tempfile
from pathlib import Path

from .digest import SHA256, check_sealed, sealed

MODULE_VERSION = "1.1"
CHUNK = 4 * 1024 * 1024


class StoreError(RuntimeError):
    """Raised when content-addressed storage verification or bounds fail."""


def _iter_chunks(handle):
    return iter(lambda: handle.read(CHUNK), b"")


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in _iter_chunks(handle):
            digest.update(block)
    return digest.hexdigest()


class Store:
    def __init__(self, root):
        self.root = Path(root)

    def path(self, sha):
        if not isinstance(sha, str) or not SHA256.fullmatch(sha):
            raise StoreError(f"not a sha256 address: {sha!r}")
        return self.root / "sha256" / sha

    def has(self, sha, size=None):
        target = self.path(sha)
        return not target.is_symlink() and target.is_file() and (size is None or target.stat().st_size == size)

    def verify(self, sha, size):
        return self.has(sha, size) and file_sha256(self.path(sha)) == sha

    def put_bytes(self, data):
        return self.put_stream([data], hashlib.sha256(data).hexdigest(), len(data))

    def put_file(self, path):
        sha = file_sha256(path)
        size = Path(path).stat().st_size
        with open(path, "rb") as handle:
            self.put_stream(_iter_chunks(handle), sha, size)
        return sha, size

    def put_stream(self, chunks, sha, size, limit=None):
        final = self.path(sha)
        if self.verify(sha, size):
            for _ in chunks:
                pass
            return sha
        final.parent.mkdir(parents=True, exist_ok=True)
        fd, partial = tempfile.mkstemp(dir=final.parent, prefix=f".{sha}.", suffix=".part")
        digest = hashlib.sha256()
        total = 0
        try:
            with os.fdopen(fd, "wb") as handle:
                for chunk in chunks:
                    total += len(chunk)
                    if total > size or (limit is not None and total > limit):
                        raise StoreError(f"more bytes than declared for {sha}")
                    handle.write(chunk)
                    digest.update(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if total != size or digest.hexdigest() != sha:
                raise StoreError(f"content does not match its address {sha}")
            os.chmod(partial, 0o444)
            try:
                os.link(partial, final)
            except FileExistsError:
                if final.is_symlink() or not self.verify(sha, size):
                    os.replace(partial, final)
        finally:
            Path(partial).unlink(missing_ok=True)
        return sha

    def read_bytes(self, sha):
        target = self.path(sha)
        if target.is_symlink() or not target.is_file():
            raise StoreError(f"artifact {sha} missing or symlink")
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise StoreError(f"artifact {sha} changed")
        return data


def seal(run_id, composition_digest, outputs):
    files = [{"path": path, "sha256": item["sha256"], "size": item["size"]} for path, item in sorted(outputs.items())]
    body = {"run_id": run_id, "composition_digest": composition_digest, "files": files}
    return sealed(body, "evidence_digest")


def audit(store, manifest):
    if not isinstance(manifest, dict) or not check_sealed(manifest, "evidence_digest"):
        return False
    files = manifest.get("files")
    if not isinstance(files, list):
        return False
    try:
        for item in files:
            if not isinstance(item, dict):
                return False
            sha, size = item.get("sha256"), item.get("size")
            if not isinstance(sha, str) or isinstance(size, bool) or not isinstance(size, int) or size < 0:
                return False
            if not store.verify(sha, size):
                return False
    except (KeyError, TypeError, StoreError):
        return False
    return True
