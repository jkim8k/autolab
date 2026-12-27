"""Content-addressed store (<root>/sha256/<hash>, write-once, read-only) and run evidence manifests (I1, I3).

MODULE_VERSION 1.0
"""

import hashlib, os, tempfile
from pathlib import Path
from .digest import SHA256, check_sealed, sealed

MODULE_VERSION = "1.0"
CHUNK = 4 * 1024 * 1024

class StoreError(RuntimeError): pass

def _iter_chunks(handle): return iter(lambda: handle.read(CHUNK), b"")

def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in _iter_chunks(handle):
            digest.update(block)
    return digest.hexdigest()

class Store:
    def __init__(self, root): self.root = Path(root)

    def path(self, sha):
        if not isinstance(sha, str) or not SHA256.match(sha):
            raise StoreError(f"not a sha256 address: {sha!r}")
        return self.root / "sha256" / sha

    def has(self, sha, size=None):
        p = self.path(sha)
        return p.is_file() and (size is None or p.stat().st_size == size)

    def verify(self, sha, size): return self.has(sha, size) and file_sha256(self.path(sha)) == sha
    def put_bytes(self, data): return self.put_stream([data], hashlib.sha256(data).hexdigest(), len(data))

    def put_file(self, path):
        sha, size = file_sha256(path), Path(path).stat().st_size
        with open(path, "rb") as handle:
            self.put_stream(_iter_chunks(handle), sha, size)
        return sha, size

    def put_stream(self, chunks, sha, size, limit=None):
        final = self.path(sha)
        if self.has(sha, size):
            for _ in chunks: pass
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
            try: os.link(partial, final)
            except FileExistsError: pass
        finally:
            os.unlink(partial)
        return sha

    def read_bytes(self, sha):
        data = self.path(sha).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise StoreError(f"artifact {sha} changed")
        return data

def seal(run_id, composition_digest, outputs):
    files = [{"path": p, "sha256": item["sha256"], "size": item["size"]} for p, item in sorted(outputs.items())]
    return sealed({"run_id": run_id, "composition_digest": composition_digest, "files": files}, "evidence_digest")

def audit(store, manifest):
    return bool(manifest) and check_sealed(manifest, "evidence_digest") and all(store.verify(f["sha256"], f["size"]) for f in manifest["files"])
