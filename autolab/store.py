"""Content-addressed store for big bytes: <root>/sha256/<hash>, written once, never overwritten, read-only.

Files only: no SQLite and no ledger here (I1, I3). The ledger keeps addresses and sizes; seal() is the one
definition of a run's evidence manifest.

MODULE_VERSION 1.0
  Store(root).put_stream(chunks, sha, size)  IN byte chunks, address, size   OUT sha (bytes verified before linked)
  Store.put_bytes(data) / put_file(path)      IN bytes / file path            OUT sha / (sha, size)
  seal(run_id, composition_digest, outputs)   IN {path: {sha256, size}}       OUT manifest {run_id, ..., files, evidence_digest}
  audit(store, manifest)                      IN manifest                     OUT bool (manifest intact, every address holds its bytes)
"""

import hashlib
import os
import tempfile
from pathlib import Path

from .digest import SHA256, check_sealed, sealed

MODULE_VERSION = "1.0"

CHUNK = 4 * 1024 * 1024


class StoreError(RuntimeError):
    pass


class Store:
    def __init__(self, root):
        self.root = Path(root)

    def path(self, sha):
        if not isinstance(sha, str) or not SHA256.match(sha):
            raise StoreError(f"not a sha256 address: {sha!r}")
        return self.root / "sha256" / sha

    def has(self, sha, size=None):
        path = self.path(sha)
        return path.is_file() and (size is None or path.stat().st_size == size)

    def verify(self, sha, size):
        """Present with this size and these bytes (hashed again)."""
        return self.has(sha, size) and file_sha256(self.path(sha)) == sha

    def put_bytes(self, data):
        return self.put_stream([data], hashlib.sha256(data).hexdigest(), len(data))

    def put_file(self, path):
        """(sha, size) of a file, streamed into the store."""
        sha, size = file_sha256(path), Path(path).stat().st_size
        with open(path, "rb") as handle:
            self.put_stream(iter(lambda: handle.read(CHUNK), b""), sha, size)
        return sha, size

    def put_stream(self, chunks, sha, size, limit=None):
        """Write chunks to the address sha; the bytes are checked before they take the address."""
        final = self.path(sha)
        if self.has(sha, size):
            for _ in chunks:                       # a stream is always consumed (tar members)
                pass
            return sha
        final.parent.mkdir(parents=True, exist_ok=True)
        fd, partial = tempfile.mkstemp(dir=final.parent, prefix=f".{sha}.", suffix=".part")
        digest, total = hashlib.sha256(), 0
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
                pass
        finally:
            os.unlink(partial)
        return sha

    def read_bytes(self, sha):
        data = self.path(sha).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise StoreError(f"artifact {sha} changed")
        return data


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def seal(run_id, composition_digest, outputs):
    """The evidence manifest of a run: its outputs {path: {sha256, size}} with evidence_digest over them."""
    files = [{"path": path, "sha256": item["sha256"], "size": item["size"]} for path, item in sorted(outputs.items())]
    return sealed({"run_id": run_id, "composition_digest": composition_digest, "files": files}, "evidence_digest")


def audit(store, manifest):
    """True when the manifest is intact and every address in it still holds its bytes."""
    return bool(manifest) and check_sealed(manifest, "evidence_digest") and all(
        store.verify(f["sha256"], f["size"]) for f in manifest["files"])
