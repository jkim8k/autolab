"""Resolve an AutoLab recipe without starting a worker."""

import hashlib
import json
import re
from pathlib import PurePosixPath


class PlanError(ValueError):
    """A recipe or release lock does not satisfy the composition contract."""


def canonical(value):
    # This version uses UTF-8, sorted keys, compact separators, and no floats.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def record(value, expected, label):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise PlanError(f"{label} must contain exactly {', '.join(expected)}")
    return value


def identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./@-]*", value):
        raise PlanError(f"{label} must be an identifier")
    return value


def pin(value, label):
    value = record(value, ("path", "sha256"), label)
    path = value["path"]
    if (not isinstance(path, str) or not path or "\\" in path or ":" in path
            or any(part in ("", ".", "..") for part in path.split("/"))
            or PurePosixPath(path).is_absolute()):
        raise PlanError(f"{label}.path must be a normalized relative path")
    sha = value["sha256"]
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise PlanError(f"{label}.sha256 must be a lowercase SHA-256 digest")
    return dict(value)


def plan(recipe, lock, *, artifact_root):
    recipe = record(recipe, ("schema", "id", "modules", "case", "execution"), "recipe")
    lock = record(lock, ("schema", "modules"), "release lock")
    if recipe["schema"] != "asci.recipe.v1" or lock["schema"] != "asci.release-lock.v1":
        raise PlanError("unsupported recipe or release lock schema")

    requested, available = recipe["modules"], lock["modules"]
    if not isinstance(requested, dict) or not requested or not isinstance(available, dict):
        raise PlanError("recipe and release lock must declare modules")
    pinned = {}
    for role, request in requested.items():
        identifier(role, "module role")
        request = record(request, ("ref", "interface_version"), f"modules.{role}")
        ref = identifier(request["ref"], f"modules.{role}.ref")
        if "@" not in ref or ref.endswith(("@latest", "@")):
            raise PlanError(f"modules.{role}.ref must include a fixed version")
        if ref not in available:
            raise PlanError(f"modules.{role} is absent from the release lock: {ref}")
        module = record(available[ref], ("kind", "interface_version", "artifact"), f"lock.{ref}")
        interface = identifier(request["interface_version"], f"modules.{role}.interface_version")
        if module["kind"] != role or module["interface_version"] != interface:
            raise PlanError(f"modules.{role}: incompatible kind or interface for {ref}")
        pinned[role] = {"ref": ref, "interface_version": interface,
                        "artifact": pin(module["artifact"], f"lock.{ref}.artifact")}

    case = record(recipe["case"], ("scenario", "task", "intervention"), "case")
    if not {"runtime", "environment", "benchmark", "evaluator"} <= set(pinned):
        raise PlanError("runtime, environment, benchmark and evaluator pins are required")
    execution = record(recipe["execution"], ("requires", "task_timeout_s"), "execution")
    requires, timeout = execution["requires"], execution["task_timeout_s"]
    if not isinstance(requires, list):
        raise PlanError("execution.requires must be a list")
    capabilities = sorted({identifier(cap, "capability") for cap in requires})
    if type(timeout) is not int or not 1 <= timeout <= 2**31 - 1:
        raise PlanError("execution.task_timeout_s must be a positive 32-bit integer")
    body = {
        "schema": "asci.experiment-spec.v1",
        "recipe_id": identifier(recipe["id"], "recipe.id"),
        "modules": pinned,
        "case": {"scenario": pin(case["scenario"], "case.scenario"),
                 "task": pin(case["task"], "case.task"),
                 "intervention": None if case["intervention"] is None else pin(case["intervention"], "case.intervention")},
        "execution": {"requires": capabilities, "task_timeout_s": timeout},
    }
    root = artifact_root.resolve()
    artifacts = [module["artifact"] for module in pinned.values()]
    artifacts.extend(artifact for artifact in body["case"].values() if artifact is not None)
    for artifact in artifacts:
        location = (root / artifact["path"]).resolve()
        try:
            location.relative_to(root)
            contents = location.read_bytes()
        except (ValueError, OSError) as error:
            raise PlanError(f"artifact unavailable inside root: {artifact['path']}") from error
        if digest_bytes(contents) != artifact["sha256"]:
            raise PlanError(f"artifact digest mismatch: {artifact['path']}")
    return {**body, "composition_digest": digest_bytes(canonical(body))}
