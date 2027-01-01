"""Specs: stdlib JSON Schema validation, pinned file registration, compose, plan, stages and jobs.

MODULE_VERSION 1.7 (1.6: \\A..\\Z regex & eval pass_env isolation; 1.7: immutable params in eval job config)
"""

import itertools
import json
import math
import re
from functools import lru_cache
from pathlib import Path, PurePosixPath

from .digest import canonical, digest_of, sealed

MODULE_VERSION = "1.8"
DEFAULT_SECONDS = 600
MAX_FILE_DEPTH = 8
BRIDGE_NAME = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,31}\Z")
_ARM_KEY = re.compile(r"\A[a-z0-9_-]{1,64}\Z")
_FILE_PART = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SECRET_PART = re.compile(
    r"(^\.env$|^id_[a-z0-9]+|\.pem$|\.key$|\.p12$|\.pfx$|credential|secret|"
    r"(^|[._-])token($|[._-])|password|^known_hosts$|^authorized_keys$|^\.netrc$|^\.pgpass$|kubeconfig)",
    re.I,
)
PASS_ENV_NAME = re.compile(r"\A[A-Z][A-Z0-9_]{1,63}\Z")
_PASS_ENV_EXACT_DENY = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "TEMP", "TMP", "PWD", "OLDPWD",
    "IFS", "ENV", "BASH_ENV", "PROMPT_COMMAND", "CDPATH", "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "KUBECONFIG", "PGPASSWORD", "DOCKER_CONFIG",
    "GOOGLE_APPLICATION_CREDENTIALS", "AUTOLAB_CONFIG", "AUTOLAB_SEED", "AUTOLAB_RUN",
    "AUTOLAB_OUTPUT", "AUTOLAB_HOME", "AUTOLAB_ARTIFACTS", "AUTOLAB_POOL",
})
_PASS_ENV_PREFIX_DENY = (
    "LD_", "DYLD_", "PYTHON", "GIT_", "SSH_", "DOCKER_", "AWS_", "GITHUB_", "GH_",
    "AZURE_", "GCP_", "CLAUDE", "ANTHROPIC", "AUTOLAB_BRIDGE_",
)
_PASS_ENV_SUBSTR_DENY = ("SECRET", "PASSWORD", "PASSWD", "PRIVATE_KEY", "CREDENTIAL", "_TOKEN", "CLAUDE", "ANTHROPIC")


def check_pass_env_name(name):
    if not isinstance(name, str) or not PASS_ENV_NAME.fullmatch(name):
        return f"invalid pass_env name {name!r}"
    if (
        name in _PASS_ENV_EXACT_DENY
        or name.startswith(_PASS_ENV_PREFIX_DENY)
        or any(tok in name for tok in _PASS_ENV_SUBSTR_DENY)
    ):
        return f"forbidden pass_env variable {name!r}"
    return None
SCHEMAS = Path(__file__).parent / "schemas"
KINDS = ("runtime", "executor", "benchmark", "exp", "pool")
REGISTERED = ("runtime", "executor", "benchmark")
TIER_ORDER = ("dryrun", "smoke", "real")
KEYWORDS = {
    "$id",
    "description",
    "type",
    "const",
    "enum",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "minItems",
    "uniqueItems",
    "items",
    "properties",
    "required",
    "additionalProperties",
    "default",
}
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
CONFIG = "autolab-config.json"
ENV = "autolab-env.json"
MODULE_KEYS = ("runtime", "executor", "arms", "benchmark")
OPTION_KEYS = (
    "name",
    "version",
    "design",
    "description",
    "params",
    "arm_params",
    "seeds",
    "tier",
    "evaluator",
    "metric",
    "supported_if",
    "not_supported_if",
    "max_seconds",
)


class SpecError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        self.reason = "spec_error"
        super().__init__("; ".join(self.problems))


@lru_cache(maxsize=None)
def schema(kind):
    return json.loads((SCHEMAS / f"{kind}.json").read_text(encoding="utf-8"))


def _is(val, name):
    if name == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if name == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)
    return isinstance(val, TYPES[name])


def _pattern_match(pattern, val):
    if pattern.startswith("^") and pattern.endswith("$") and not pattern.endswith(r"\$"):
        return re.fullmatch(pattern[:-1] + r"\Z", val) is not None
    return re.search(pattern, val) is not None


def check(val, rules, where="$"):
    extra_keywords = set(rules) - KEYWORDS
    if extra_keywords:
        raise SpecError([f"schema at {where} uses unsupported keywords {sorted(extra_keywords)}"])
    if "type" in rules:
        names = rules["type"] if isinstance(rules["type"], list) else [rules["type"]]
        if not any(_is(val, name) for name in names):
            return [f"{where}: expected {' or '.join(names)}"]
    problems = []
    if "const" in rules and val != rules["const"]:
        problems.append(f"{where}: must be {rules['const']!r}")
    if "enum" in rules and val not in rules["enum"]:
        problems.append(f"{where}: must be one of {rules['enum']}")
    if isinstance(val, str):
        if "pattern" in rules and not _pattern_match(rules["pattern"], val):
            problems.append(f"{where}: does not match {rules['pattern']}")
        if not rules.get("minLength", 0) <= len(val) <= rules.get("maxLength", math.inf):
            problems.append(f"{where}: length out of range")
    if _is(val, "number"):
        if val < rules.get("minimum", -math.inf) or val > rules.get("maximum", math.inf):
            problems.append(f"{where}: out of range")
        if "exclusiveMinimum" in rules and val <= rules["exclusiveMinimum"]:
            problems.append(f"{where}: must be above {rules['exclusiveMinimum']}")
    if isinstance(val, list):
        if len(val) < rules.get("minItems", 0):
            problems.append(f"{where}: needs at least {rules['minItems']} items")
        if rules.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in val}) != len(val):
            problems.append(f"{where}: items must be unique")
        for idx, item in enumerate(val if "items" in rules else []):
            problems += check(item, rules["items"], f"{where}[{idx}]")
    if isinstance(val, dict):
        props = rules.get("properties", {})
        extra = rules.get("additionalProperties", True)
        problems += [f"{where}: missing {name}" for name in rules.get("required", []) if name not in val]
        for name, item in val.items():
            if name in props:
                problems += check(item, props[name], f"{where}.{name}")
            elif extra is False:
                problems.append(f"{where}: unknown field {name}")
            elif isinstance(extra, dict):
                problems += check(item, extra, f"{where}.{name}")
    return problems


def _check_json_native(val, where="$"):
    if val is None or isinstance(val, (bool, int, float, str)):
        return []
    if isinstance(val, list):
        out = []
        for idx, item in enumerate(val):
            out += _check_json_native(item, f"{where}[{idx}]")
        return out
    if isinstance(val, dict):
        out = []
        for key, item in val.items():
            if not isinstance(key, str):
                out.append(f"{where}: mapping key must be a string, got {type(key).__name__}")
                continue
            out += _check_json_native(item, f"{where}.{key}")
        return out
    return [f"{where}: non-JSON value of type {type(val).__name__} is not allowed in specs"]


def validate(doc, kind=None):
    if not isinstance(doc, dict):
        raise SpecError(["a spec is a mapping"])
    native_errs = _check_json_native(doc)
    if native_errs:
        raise SpecError(native_errs)
    declared = doc.get("schema", "")
    is_valid_prefix = isinstance(declared, str) and declared.startswith("autolab.") and declared.endswith(".v1")
    found = declared[8:-3] if is_valid_prefix else None
    if found not in KINDS:
        raise SpecError([f"schema must be autolab.<{'|'.join(KINDS)}>.v1"])
    if kind is not None and found != kind:
        raise SpecError([f"expected a {kind} spec, found {found}"])
    problems = check(doc, schema(found))
    if found == "pool" and isinstance(doc.get("nodes"), list):
        seen_nodes = set()
        for idx, node in enumerate(doc["nodes"]):
            if isinstance(node, dict):
                nname = node.get("name")
                if isinstance(nname, str):
                    if nname in seen_nodes:
                        problems.append(f"$.nodes[{idx}].name: duplicate node name {nname!r}")
                    seen_nodes.add(nname)
                if isinstance(node.get("allow_bridges"), dict):
                    for bridge in sorted(node["allow_bridges"]):
                        if not isinstance(bridge, str) or not BRIDGE_NAME.match(bridge):
                            problems.append(f"$.nodes[{idx}].allow_bridges.{bridge}: invalid bridge name")
    if found == "exp" and isinstance((doc.get("design") or {}).get("arms"), dict):
        for arm_name in sorted(doc["design"]["arms"]):
            if not _ARM_KEY.fullmatch(arm_name):
                problems.append(f"$.design.arms.{arm_name}: arm name must match ^[a-z0-9_-]{{1,64}}$")
    if found in ("executor", "benchmark") and isinstance(doc.get("pass_env"), list):
        for idx, var in enumerate(doc["pass_env"]):
            err = check_pass_env_name(var)
            if err:
                problems.append(f"$.pass_env[{idx}]: {err}")
    if problems:
        raise SpecError(problems)
    return doc


def _reject_constant(name):
    raise ValueError(name)


def load(path, kind=None):
    path = Path(path)
    if path.suffix not in (".yaml", ".yml", ".json"):
        raise SpecError([f"{path.name}: a spec file is .yaml, .yml or .json"])
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix in (".yaml", ".yml"):
            import yaml

            try:
                doc = yaml.safe_load(text)
            except yaml.YAMLError as err:
                raise SpecError([f"{path.name}: not valid YAML: {err}"]) from err
        else:
            doc = json.loads(text, parse_constant=_reject_constant)
    except SpecError:
        raise
    except (OSError, ValueError, ImportError) as err:
        raise SpecError([f"{path.name}: not readable: {err}"]) from err
    return validate(doc, kind)


def param_ok(kind, val):
    if kind in ("integer", "number"):
        return _is(val, kind)
    return isinstance(val, {"string": str, "boolean": bool}[kind])


def data_digest(files):
    return "sha256:" + digest_of({item["path"]: item["sha256"] for item in files})


def _expand(base, patterns, label):
    base = Path(base).resolve()
    found = []
    for pat in patterns:
        posix = PurePosixPath(pat)
        if posix.is_absolute() or ".." in posix.parts:
            raise SpecError([f"{label}: {pat} leaves the spec folder"])
        raw_matches = sorted(base.glob(pat)) if any(ch in pat for ch in "*?[") else [base / pat]
        matches = [m for m in raw_matches if not m.is_dir() or m.is_symlink()]
        if not matches:
            raise SpecError([f"{label}: {pat} names no file"])
        for match in matches:
            if match.is_symlink() or not match.is_file() or base not in match.resolve().parents:
                raise SpecError([f"{label}: {match.name} is missing, not a regular file or outside the folder"])
            rel = match.relative_to(base)
            if len(rel.parts) > MAX_FILE_DEPTH:
                raise SpecError([f"{label}: {rel.as_posix()} exceeds max nesting depth {MAX_FILE_DEPTH}"])
            for part in rel.parts:
                if _SECRET_PART.search(part):
                    raise SpecError([f"{label}: secret-like file {rel.as_posix()} cannot be registered"])
                if not _FILE_PART.match(part):
                    raise SpecError([f"{label}: unsafe file name {rel.as_posix()}"])
            found.append(rel.as_posix())
    return sorted(set(found))


def register(store, path):
    doc = load(path)
    kind = doc["schema"].split(".")[1]
    if kind not in REGISTERED:
        raise SpecError([f"a {kind} spec is not registered"])
    base = Path(path).parent
    problems = []
    names = []
    if kind == "runtime":
        caches = [entry["name"] for entry in doc.get("caches") or []]
        if len(set(caches)) != len(caches):
            problems.append("cache names must be unique")
        for idx, var in enumerate(doc["variants"]):
            if var["kind"] == "venv":
                if "lock" not in var or "image" in var or "gpu_access" in var:
                    problems.append(f"variants[{idx}]: a venv variant has a lock and no image")
                else:
                    names += _expand(base, [var["lock"]], f"variants[{idx}].lock")
            elif "image" not in var or "lock" in var:
                problems.append(f"variants[{idx}]: a container variant has an image pinned by digest, no lock")
    elif kind == "executor":
        names = _expand(base, doc["files"], "files")
        if doc["entry"] not in names:
            problems.append("entry is not one of the executor's files")
        for param_name, rule in (doc.get("params") or {}).items():
            if "default" in rule and not param_ok(rule["type"], rule["default"]):
                problems.append(f"params.{param_name}: default is not a {rule['type']}")
    else:
        eval_names = [ev["name"] for ev in doc["evaluators"]]
        if len(set(eval_names)) != len(eval_names):
            problems.append("evaluator names must be unique")
        names = _expand(base, doc["data"]["files"], "data.files")
        for idx, ev in enumerate(doc["evaluators"]):
            names += _expand(base, [ev["entry"], *ev.get("files", [])], f"evaluators[{idx}]")
    if kind != "runtime" and any(n.startswith("inputs/") or n in (CONFIG, ENV) for n in names):
        problems.append(f"{kind} files use a reserved job path (inputs/, autolab-*.json)")
    if problems:
        raise SpecError(problems)

    files = []
    for name in sorted(set(names)):
        data = (base / name).read_bytes()
        files.append({"path": name, "sha256": store.put_bytes(data), "size": len(data)})
    if kind == "benchmark":
        data_set = set(_expand(base, doc["data"]["files"], "data.files"))
        got = data_digest([item for item in files if item["path"] in data_set])
        if got != doc["data"]["digest"]:
            raise SpecError([f"data.digest does not match the data files (they digest to {got})"])
    return {
        "kind": kind,
        "pin": f"{kind}:{doc['name']}@{doc['version']}",
        "digest": digest_of({"spec": doc, "files": files}),
        "spec": doc,
        "files": files,
    }


def resolve(ledger, kind, ref):
    if not isinstance(ref, str) or ref.count("@") != 1:
        raise SpecError([f"{kind} reference {ref!r} must be name@version"])
    row = ledger.spec(f"{kind}:{ref}")
    if row is None:
        raise SpecError([f"{kind} {ref} is not registered"])
    body = json.loads(row["body"])
    files = json.loads(row["files"])
    if digest_of({"spec": body, "files": files}) != row["digest"]:
        raise SpecError([f"{kind} {ref}: stored record does not match its digest"])
    return {"pin": ref, "digest": row["digest"], "spec": body, "files": files}


def _apply_params(exp, params=None, arm_params=None):
    kind = exp["design"]["kind"]
    if params is not None:
        if not isinstance(params, dict):
            raise SpecError([f"options.params must be an object, not {type(params).__name__}"])
        if params:
            if kind == "ab":
                arms = exp["design"].get("arms") or {}
                left = (exp.get("criteria") or {}).get("compare", "").split(" - ")[0]
                target = "treat" if "treat" in arms else (left if left in arms else None)
                if not target:
                    raise SpecError(["options.params on ab needs a 'treat' or compared arm"])
                arms[target]["params"] = {**(arms[target].get("params") or {}), **params}
            else:
                exp["design"]["params"] = {**(exp["design"].get("params") or {}), **params}
    if arm_params is not None:
        if not isinstance(arm_params, dict):
            raise SpecError([f"options.arm_params must be an object, not {type(arm_params).__name__}"])
        if arm_params:
            arms = (exp.get("design") or {}).get("arms") or {}
            bad_arms = set(arm_params) - set(arms)
            if kind != "ab" or bad_arms:
                shown = sorted(bad_arms) or sorted(arm_params)
                raise SpecError([f"arm_params {shown} are not arms of this ab design"])
            for arm, vals in arm_params.items():
                if not isinstance(vals, dict):
                    raise SpecError([f"options.arm_params.{arm} must be an object"])
                arms[arm]["params"] = {**(arms[arm].get("params") or {}), **vals}


def compose(ledger, base, modules=None, options=None):
    arm_map = (modules or {}).get("arms") if isinstance(modules, dict) else None
    for label, val in (("modules", modules), ("options", options), ("modules.arms", arm_map)):
        if val is not None and not isinstance(val, dict):
            raise SpecError([f"{label} must be an object, not {type(val).__name__}"])
    modules = dict(modules or {})
    options = dict(options or {})
    unknown = sorted(set(modules) - set(MODULE_KEYS)) + sorted(set(options) - set(OPTION_KEYS))
    if unknown:
        raise SpecError([f"unknown module or option keys {unknown}"])
    if base is not None:
        exp = json.loads(json.dumps(base))
        if options.get("design") is not None and options["design"] != (exp.get("design") or {}).get("kind"):
            raise SpecError(["options.design cannot change design.kind of an exp file; omit exp for a new design"])
    else:
        design = options.get("design", "ab")
        if design not in ("ab", "before_after", "single"):
            msg = f"design {design!r}: without an exp file only ab, before_after and single (grid needs a file)"
            raise SpecError([msg])
        need_cmp = design in ("ab", "before_after")
        missing = [key for key in ("runtime", "benchmark") if not modules.get(key)]
        if not options.get("name"):
            missing.append("name")
        if need_cmp:
            missing += [key for key in ("supported_if", "not_supported_if") if not options.get(key)]
            if not modules.get("executor"):
                missing.append("executor")
        if missing:
            raise SpecError([f"without an exp file these are required: {', '.join(missing)}"])
        bm = resolve(ledger, "benchmark", modules["benchmark"])["spec"]
        if design == "ab":
            design_doc = {"kind": "ab", "arms": {"base": {"executor": None}, "treat": {"params": {}}}}
        elif design == "before_after":
            design_doc = {"kind": "before_after", "params": {}}
        else:
            design_doc = {"kind": "single"}
        criteria_doc = {
            "evaluator": bm["evaluators"][0]["name"],
            "metric": bm["metrics"]["primary"]["name"],
        }
        if need_cmp:
            criteria_doc["compare"] = "treat - base" if design == "ab" else "after - before"
        exp = {
            "schema": "autolab.exp.v1",
            "name": options["name"],
            "version": "1",
            "runtime": modules["runtime"],
            "benchmark": modules["benchmark"],
            "seeds": [1],
            "design": design_doc,
            "criteria": criteria_doc,
        }

    if options.get("name") is not None:
        exp["name"] = options["name"]
    if options.get("version") is not None:
        exp["version"] = str(options["version"])
    if options.get("description") is not None:
        exp["description"] = options["description"]
    if options.get("seeds") is not None:
        exp["seeds"] = options["seeds"] if isinstance(options["seeds"], list) else [options["seeds"]]
    if options.get("tier") is not None:
        exp["evidence_tier"] = options["tier"]
    if options.get("max_seconds") is not None:
        ms = options["max_seconds"]
        if not _is(ms, "number") or ms < 1 or ms > 604800:
            raise SpecError([f"options.max_seconds must be a finite number in [1, 604800], got {ms!r}"])
        exp.setdefault("compute", {})["max_seconds_per_run"] = ms
        for arm in ((exp.get("design") or {}).get("arms") or {}).values():
            cur = arm.get("max_seconds_per_run") if isinstance(arm, dict) else None
            if _is(cur, "number") and cur > ms:
                arm["max_seconds_per_run"] = ms
    for key in ("evaluator", "metric", "supported_if", "not_supported_if"):
        if options.get(key) is not None:
            exp.setdefault("criteria", {})[key] = options[key]
    _apply_params(exp, options.get("params"), options.get("arm_params"))
    for key in ("runtime", "executor", "benchmark"):
        if modules.get(key):
            exp[key] = modules[key]
    arms = modules.get("arms") or {}
    if arms:
        present = (exp.get("design") or {}).get("arms") or {}
        bad_arms = set(arms) - set(present)
        if exp.get("design", {}).get("kind") != "ab" or bad_arms:
            shown = sorted(bad_arms) or sorted(arms)
            raise SpecError([f"arms {shown} are not arms of this ab design"])
        for arm, pin in arms.items():
            exp["design"]["arms"][arm]["executor"] = pin
    return validate(exp, "exp")


def catalog(ledger, kind=None):
    out = []
    for row in ledger.rows("SELECT pin, kind, digest, body, registered_at FROM specs ORDER BY pin"):
        if kind and row["kind"] != kind:
            continue
        body = json.loads(row["body"]) if isinstance(row["body"], str) else row["body"]
        if row["kind"] == "runtime":
            summary = {"variants": [v["match"] for v in body["variants"]], "provides": body.get("provides", [])}
        elif row["kind"] == "executor":
            summary = {"params": body.get("params", {}), "requires": body.get("requires", {})}
        else:
            summary = {
                "evaluators": [e["name"] for e in body["evaluators"]],
                "metrics": body["metrics"],
                "evidence_tier": body.get("evidence_tier"),
            }
        out.append(
            {
                "kind": row["kind"],
                "pin": row["pin"].split(":", 1)[1],
                "digest": row["digest"],
                "registered_at": row["registered_at"],
                "summary": summary,
            }
        )
    return out


def requirement(*parts):
    merged = {}
    for part in parts:
        for key, val in (part or {}).items():
            if key == "kind":
                if merged.get("kind", val) != val:
                    raise SpecError(["requirements ask for both gpu and cpu"])
                merged["kind"] = val
            elif key in ("min_vram_gb", "min_memory_gb"):
                merged[key] = max(merged.get(key, 0), val)
    return merged


def _params(executor, given, where):
    if executor is None:
        if given:
            raise SpecError([f"{where}: params without an executor"])
        return {}
    rules = executor["spec"].get("params") or {}
    problems = [f"{where}: unknown param {name}" for name in sorted(set(given) - set(rules))]
    resolved = {}
    for name, rule in sorted(rules.items()):
        if name not in given and "default" not in rule:
            problems.append(f"{where}: param {name} has no value and no default")
            continue
        resolved[name] = given.get(name, rule.get("default"))
        if not param_ok(rule["type"], resolved[name]):
            problems.append(f"{where}: param {name} must be a {rule['type']}")
    if problems:
        raise SpecError(problems)
    return resolved


def _arms(exp, ledger, default_ex):
    design = exp["design"]
    limit = (exp.get("compute") or {}).get("max_seconds_per_run")
    fixed = design.get("params") or {}
    kind = design["kind"]
    if kind == "ab":
        arms = design.get("arms") or {}
        if len(arms) < 2 or "grid" in design or "params" in design:
            raise SpecError(["design ab needs at least two arms, no grid and no design params (arms carry params)"])
        out = {}
        for name, arm in sorted(arms.items()):
            if "executor" in arm:
                ex = resolve(ledger, "executor", arm["executor"]) if arm["executor"] else None
            else:
                ex = default_ex
            sec = arm.get("max_seconds_per_run", limit)
            if "max_seconds_per_run" in arm and (limit is None or sec > limit):
                raise SpecError(
                    [f"arm {name}: max_seconds_per_run needs compute.max_seconds_per_run and may not exceed it"]
                )
            out[name] = (ex, arm.get("params") or {}, None, sec)
        return out
    if kind == "before_after":
        if design.get("arms") or design.get("grid") or default_ex is None:
            raise SpecError(["design before_after needs an executor and no arms or grid"])
        return {"before_after": (default_ex, fixed, ["before", "after"], limit)}
    if kind == "single":
        if design.get("arms") or design.get("grid"):
            raise SpecError(["design single takes no arms or grid"])
        if default_ex is None and fixed:
            raise SpecError(["design single: params require an executor"])
        return {"run": (default_ex, fixed, None, limit)}
    grid = design.get("grid") or {}
    if not grid or design.get("arms") or default_ex is None:
        raise SpecError(["design grid needs an executor and a grid of params, no arms"])
    overlap = set(grid) & set(fixed)
    if overlap:
        raise SpecError([f"design params {sorted(overlap)} are also grid axes"])
    names = sorted(grid)
    combos = itertools.product(*(grid[name] for name in names))
    return {
        f"g{idx}": (default_ex, {**fixed, **dict(zip(names, vals))}, None, limit)
        for idx, vals in enumerate(combos, 1)
    }


def plan(ledger, exp):
    exp = validate(exp, "exp")
    if exp.get("environment") is not None:
        raise SpecError(["environment is reserved and must be absent"])
    runtime = resolve(ledger, "runtime", exp["runtime"])
    bm = resolve(ledger, "benchmark", exp["benchmark"])
    default_ex = resolve(ledger, "executor", exp["executor"]) if exp.get("executor") else None
    arms = _arms(exp, ledger, default_ex)
    criteria = exp["criteria"]
    problems = []

    evaluators = {ev["name"]: ev for ev in bm["spec"]["evaluators"]}
    if criteria["evaluator"] not in evaluators:
        problems.append(f"criteria.evaluator {criteria['evaluator']} is not an evaluator of {bm['pin']}")
    metrics = bm["spec"]["metrics"]
    if criteria["metric"] not in [metrics["primary"]["name"], *metrics.get("secondary", [])]:
        problems.append(f"criteria.metric {criteria['metric']} is not a metric of {bm['pin']}")
    kind = exp["design"]["kind"]
    compared_arms = set(arms)
    if kind == "single":
        if criteria.get("compare"):
            problems.append("design single must not set criteria.compare")
    elif not criteria.get("compare"):
        problems.append(f"design {kind} requires criteria.compare")
    else:
        left, right = criteria["compare"].split(" - ")
        expected = {"after", "before"} if kind == "before_after" else set(arms)
        if not {left, right} <= expected or left == right:
            problems.append(f"criteria.compare must name two of {sorted(expected)}")
        if kind == "ab":
            compared_arms = {left, right}
    if len(set(exp["seeds"])) != len(exp["seeds"]):
        problems.append("seeds must be unique")

    provides = set(runtime["spec"].get("provides", []))
    executors = list({arm[0]["pin"]: arm[0] for arm in arms.values() if arm[0]}.values())
    for rec in [bm, *executors]:
        needed = set((rec["spec"].get("requires") or {}).get("runtime_provides", []))
        if not needed <= provides:
            problems.append(f"{rec['pin']} needs {sorted(needed - provides)} that {runtime['pin']} does not provide")
    if problems:
        raise SpecError(problems)

    compute = exp.get("compute") or {}
    base_compute = {key: val for key, val in compute.items() if key != "max_seconds_per_run"}
    slots = []
    tiers = {}
    compositions = {}
    for arm, (ex, given, phases, seconds) in sorted(arms.items()):
        params = _params(ex, given, f"arm {arm}")
        tiers[arm] = min(
            [rec["spec"].get("evidence_tier", "real") for rec in (runtime, bm, ex) if rec],
            key=TIER_ORDER.index,
        )
        for seed in exp["seeds"]:
            comp = sealed(
                {
                    "schema": "autolab.composition.v1",
                    "runtime": {"pin": runtime["pin"], "digest": runtime["digest"]},
                    "executor": {"pin": ex["pin"], "digest": ex["digest"]} if ex else None,
                    "benchmark": {"pin": bm["pin"], "digest": bm["digest"]},
                    "evaluators": sorted(evaluators.values(), key=lambda ev: ev["name"]),
                    "params": params,
                    "seed": seed,
                    "phases": phases,
                },
                "composition_digest",
            )
            compositions[comp["composition_digest"]] = comp
            slots.append(
                {
                    "arm": arm,
                    "seed": seed,
                    "tier": tiers[arm],
                    "max_seconds": seconds,
                    "composition_digest": comp["composition_digest"],
                }
            )

    compared = {tiers[arm] for arm in tiers if kind != "ab" or arm in compared_arms}
    if len(compared) > 1:
        raise SpecError(
            [f"the compared arms have different evidence tiers {sorted(compared)}; one comparison never mixes tiers"]
        )
    expected_tier = exp.get("evidence_tier", "real")
    limits = exp.get("limits") or {}
    if "max_runs" in limits and len(slots) > limits["max_runs"]:
        raise SpecError([f"the design has {len(slots)} slots, over limits.max_runs {limits['max_runs']}"])
    if "total_seconds" in limits:
        total_sec = sum(
            slot["max_seconds"] if slot["max_seconds"] is not None else DEFAULT_SECONDS
            for slot in slots
        )
        if total_sec > limits["total_seconds"]:
            raise SpecError(
                [f"the slots' max seconds sum to {total_sec} s, over limits.total_seconds {limits['total_seconds']}"]
            )

    needs = {"eval": requirement((bm["spec"].get("requires") or {}).get("compute"))}
    for ex in executors:
        req = ex["spec"].get("requires") or {}
        need_entry = requirement(base_compute, req.get("compute"))
        if req.get("bridges"):
            need_entry["bridges"] = sorted(req["bridges"])
        needs[f"exec:{ex['pin']}"] = need_entry

    attainable = all(TIER_ORDER.index(tier) >= TIER_ORDER.index(expected_tier) for tier in compared)
    body = {
        "schema": "autolab.plan.v1",
        "exp": exp,
        "runtime_variants": runtime["spec"]["variants"],
        "slots": slots,
        "criteria": criteria,
        "evidence_tier": expected_tier,
        "criteria_attainable": attainable,
        "needs": needs,
        "max_seconds_per_run": compute.get("max_seconds_per_run"),
    }
    return {**body, "plan_digest": digest_of(body), "compositions": compositions}


def exp_id_of(planned):
    return f"{planned['exp']['name']}-{planned['plan_digest'][:12]}"


def stages(planned, slot):
    comp = planned["compositions"][slot["composition_digest"]]
    out = []
    if comp["executor"]:
        out.append(
            {
                "stage": "exec",
                "evaluator": "",
                "phase": "",
                "need": planned["needs"][f"exec:{comp['executor']['pin']}"],
                "body": {
                    "schema": "autolab.stage.v1",
                    "stage": "exec",
                    "runtime": comp["runtime"],
                    "executor": comp["executor"],
                    "params": comp["params"],
                    "seed": slot["seed"],
                },
            }
        )
    for ev in comp["evaluators"]:
        for phase in comp["phases"] or [""]:
            out.append(
                {
                    "stage": "eval",
                    "evaluator": ev["name"],
                    "phase": phase,
                    "need": planned["needs"]["eval"],
                    "executor_pin": comp["executor"]["pin"] if comp["executor"] else None,
                    "params": comp["params"],
                    "body": {
                        "schema": "autolab.stage.v1",
                        "stage": "eval",
                        "runtime": comp["runtime"],
                        "benchmark": comp["benchmark"],
                        "evaluator": ev,
                        "phase": phase,
                        "seed": slot["seed"],
                    },
                }
            )
    return out


def stage_key(stage, input_evidence=None):
    payload = dict(stage["body"])
    if stage["stage"] == "eval":
        payload["input_evidence"] = input_evidence
    return digest_of(payload)


def venv_of(store, runtime, variant):
    if variant["kind"] != "venv":
        return None
    item = next(entry for entry in runtime["files"] if entry["path"] == variant["lock"])
    text = store.read_bytes(item["sha256"]).decode("utf-8", "replace")
    has_pkgs = any(line.strip() and not line.strip().startswith("#") for line in text.splitlines())
    return item["sha256"] if has_pkgs else None


def job(ledger, store, stage, binding, node, inputs):
    body = stage["body"]
    runtime = resolve(ledger, "runtime", body["runtime"]["pin"])
    caches = {}
    for entry in runtime["spec"].get("caches") or []:
        if binding["runtime"] == "container":
            caches[entry["name"]] = f"/autolab/caches/{entry['name']}"
        else:
            cache_sha = entry["digest"].split(":")[1]
            caches[entry["name"]] = f"{node['cache_root']}/caches/{entry['name']}@{cache_sha}"
    if stage["stage"] == "exec":
        ex = resolve(ledger, "executor", body["executor"]["pin"])
        files = ex["files"]
        entry = ex["spec"]["entry"]
        pass_env = sorted(ex["spec"].get("pass_env") or [])
        config = {
            "schema": "autolab.job.v1",
            "stage": "exec",
            "params": body["params"],
            "seed": body["seed"],
            "outputs": ex["spec"].get("outputs", []),
            "caches": caches,
        }
    else:
        bm = resolve(ledger, "benchmark", body["benchmark"]["pin"])
        files = bm["files"]
        entry = body["evaluator"]["entry"]
        pass_env = sorted(bm["spec"].get("pass_env") or [])
        config = {
            "schema": "autolab.job.v1",
            "stage": "eval",
            "evaluator": body["evaluator"]["name"],
            "phase": body["phase"] or None,
            "seed": body["seed"],
            "inputs": "inputs" if inputs else None,
            "data": bm["spec"]["data"]["files"],
            "metrics": bm["spec"]["metrics"],
            "caches": caches,
        }
        if stage.get("params"):
            config["params"] = stage["params"]
    tree = {item["path"]: {"sha256": item["sha256"], "size": item["size"]} for item in files}
    env_doc = {"AUTOLAB_CONFIG": CONFIG, "AUTOLAB_SEED": str(body["seed"])}
    for name, data in ((CONFIG, canonical(config)), (ENV, canonical(env_doc))):
        tree[name] = {"sha256": store.put_bytes(data), "size": len(data)}
    for item in (inputs or {}).get("files", []):
        tree["inputs/" + item["path"]] = {"sha256": item["sha256"], "size": item["size"]}
    out_job = {
        "files": tree,
        "entry": entry,
        "digest": digest_of({"files": tree, "entry": entry, "image": binding.get("image")}),
    }
    if pass_env:
        out_job["pass_env"] = pass_env
    return out_job
