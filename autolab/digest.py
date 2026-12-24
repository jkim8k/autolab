"""Canonical JSON and content digests: the one definition every layer uses.

canonical(value): UTF-8, sorted keys, compact separators. Floats use Python's shortest round-trip form; NaN and
infinities are refused. A digest is the lowercase hex SHA-256 of bytes.

MODULE_VERSION 1.0
  canonical(value)      IN any JSON value       OUT bytes (sorted keys, compact, no NaN)
  digest_of(value)      IN any JSON value       OUT hex sha256 of canonical(value)
  sealed(body, key)     IN dict, key name       OUT dict + {key: digest_of(body)}
"""

import hashlib
import json
import re

MODULE_VERSION = "1.0"

SHA256 = re.compile(r"^[0-9a-f]{64}$")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest_of(value):
    return digest_bytes(canonical(value))


def sealed(body, key):
    """body plus key = digest_of(body)."""
    return {**body, key: digest_of(body)}


def check_sealed(record, key):
    """True when record[key] is the digest of the rest of the record."""
    body = {name: value for name, value in record.items() if name != key}
    return record.get(key) == digest_of(body)
