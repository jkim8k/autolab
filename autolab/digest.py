"""Canonical JSON and content digests: UTF-8, sorted keys, compact separators, no NaN/Inf.

MODULE_VERSION 1.1 (1.1: anchor SHA256 with \\A.. \\Z against trailing-newline bypass)
"""

import hashlib
import json
import re

MODULE_VERSION = "1.1"
SHA256 = re.compile(r"\A[0-9a-f]{64}\Z")


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest_of(value):
    return digest_bytes(canonical(value))


def sealed(body, key):
    return {**body, key: digest_of(body)}


def check_sealed(record, key):
    body = {k: v for k, v in record.items() if k != key}
    return record.get(key) == digest_of(body)
