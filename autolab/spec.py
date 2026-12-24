"""Specs: schema validation (standard library subset), registration with pinned files, plan, stages and jobs.

- validate(document, kind): against autolab/schemas/<kind>.json. Supported JSON Schema subset: type, const, enum,
  pattern, minLength, maxLength, minimum, maximum, exclusiveMinimum, minItems, uniqueItems, items, properties,
  required, additionalProperties; any other keyword is an error. Numbers exclude booleans, NaN and infinities.
- register(store, path): every file a spec names passes one check (_expand: inside the spec folder, no
  '..', no symlink, no missing file); bytes go to the store, the pipeline writes the record {spec, files} under its pin.
  A pin never changes content (bump the version).
- compose(ledger, base, modules, options): the one exp document of a launch: base (an exp file) with the given
  module pins put in, or, without a base, a document made from pins and options (02-iagent-launch.md §1).
- plan(ledger, exp): exact pins, design -> slots (arm x seed), composition digests, tiers, limits; no writes.
- stages(plan, slot) and job(...): what one stage runs, with its own placement need (exec: executor's, eval:
  benchmark's) and its stage key (reuse identity).

MODULE_VERSION 1.2 (1.1: compose, catalog; 1.2: options overrides on base exp, arm_params, single measurement design)
  compose(ledger, base, modules, options)  IN exp document or None, modules {runtime, executor, arms, benchmark},
      options {name, version, design, params, arm_params, seeds, tier, evaluator, metric, supported_if,
      not_supported_if, max_seconds}   OUT exp document (validated; writes 0) | SpecError
  catalog(ledger, kind)          IN kind or None            OUT [{kind, pin, digest, registered_at, summary}]
  register(store, path)          IN spec file (YAML/JSON)   OUT {kind, pin, digest, spec, files} (bytes in the store)
  plan(ledger, exp)              IN exp document           OUT Planned {plan_digest, slots, compositions, needs, criteria} (writes 0)
  stages(planned, slot)          IN Planned, slot           OUT [{stage, evaluator, phase, need, body}] exec first
  stage_key(stage, input_evidence) IN stage, evidence digest OUT hex digest (reuse identity, no slot, no placement)
  job(ledger, store, stage, binding, node, inputs)  IN stage, binding, sealed exec manifest  OUT {files: {path: {sha256, size}}, entry, digest}
"""

import itertools
import json
import math
import re
from functools import lru_cache
from pathlib import Path, PurePosixPath

from .digest import canonical, digest_of, sealed

MODULE_VERSION = "1.2"

SCHEMAS = Path(__file__).parent / "schemas"
KINDS = ("runtime", "executor", "benchmark", "exp", "pool")
REGISTERED = ("runtime", "executor", "benchmark")
TIER_ORDER = ("dryrun", "smoke", "real")
KEYWORDS = {"$id", "description", "type", "const", "enum", "pattern", "minLength", "maxLength", "minimum", "maximum",
            "exclusiveMinimum", "minItems", "uniqueItems", "items", "properties", "required", "additionalProperties",
            "default"}
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
CONFIG, ENV = "autolab-config.json", "autolab-env.json"


class SpecError(ValueError):
    def __init__(self, problems):
        self.problems, self.reason = list(problems), "spec_error"
        super().__init__("; ".join(self.problems))


@lru_cache(maxsize=None)
def schema(kind):
    return json.loads((SCHEMAS / f"{kind}.json").read_text(encoding="utf-8"))


def _is(value, name):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return isinstance(value, TYPES[name])


def check(value, rules, where="$"):
    unknown = set(rules) - KEYWORDS
    if unknown:
        raise SpecError([f"schema at {where} uses unsupported keywords {sorted(unknown)}"])
    if "type" in rules:
        names = rules["type"] if isinstance(rules["type"], list) else [rules["type"]]
        if not any(_is(value, n) for n in names):
            return [f"{where}: expected {' or '.join(names)}"]
    problems = []
    if "const" in rules and value != rules["const"]:
        problems.append(f"{where}: must be {rules['const']!r}")
    if "enum" in rules and value not in rules["enum"]:
        problems.append(f"{where}: must be one of {rules['enum']}")
    if isinstance(value, str):
        if "pattern" in rules and not re.search(rules["pattern"], value):
            problems.append(f"{where}: does not match {rules['pattern']}")
        if not rules.get("minLength", 0) <= len(value) <= rules.get("maxLength", math.inf):
            problems.append(f"{where}: length out of range")
    if _is(value, "number"):
        if value < rules.get("minimum", -math.inf) or value > rules.get("maximum", math.inf):
            problems.append(f"{where}: out of range")
        if "exclusiveMinimum" in rules and value <= rules["exclusiveMinimum"]:
            problems.append(f"{where}: must be above {rules['exclusiveMinimum']}")
    if isinstance(value, list):
        if len(value) < rules.get("minItems", 0):
            problems.append(f"{where}: needs at least {rules['minItems']} items")
        if rules.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            problems.append(f"{where}: items must be unique")
        for index, item in enumerate(value if "items" in rules else []):
            problems += check(item, rules["items"], f"{where}[{index}]")
    if isinstance(value, dict):
        properties, extra = rules.get("properties", {}), rules.get("additionalProperties", True)
        problems += [f"{where}: missing {name}" for name in rules.get("required", []) if name not in value]
        for name, item in value.items():
            if name in properties:
                problems += check(item, properties[name], f"{where}.{name}")
            elif extra is False:
                problems.append(f"{where}: unknown field {name}")
            elif isinstance(extra, dict):
                problems += check(item, extra, f"{where}.{name}")
    return problems


def validate(document, kind=None):
    if not isinstance(document, dict):
        raise SpecError(["a spec is a mapping"])
    declared = document.get("schema", "")
    found = declared[8:-3] if isinstance(declared, str) and declared.startswith("autolab.") and \
        declared.endswith(".v1") else None
    if found not in KINDS:
        raise SpecError([f"schema must be autolab.<{'|'.join(KINDS)}>.v1"])
    if kind is not None and found != kind:
        raise SpecError([f"expected a {kind} spec, found {found}"])
    problems = check(document, schema(found))
    if problems:
        raise SpecError(problems)
    return document


def load(path, kind=None):
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix in (".yaml", ".yml"):
            import yaml
            document = yaml.safe_load(text)
        elif path.suffix == ".json":
            document = json.loads(text, parse_constant=lambda name: (_ for _ in ()).throw(ValueError(name)))
        else:
            raise SpecError([f"{path.name}: a spec file is .yaml, .yml or .json"])
    except (ValueError, ImportError) as error:
        raise SpecError([f"{path.name}: not readable: {error}"]) from error
    except Exception as error:                       # yaml.YAMLError
        raise SpecError([f"{path.name}: not valid YAML: {error}"]) from error
    return validate(document, kind)


def param_ok(kind, value):
    return _is(value, kind) if kind in ("integer", "number") else isinstance(value, {"string": str,
                                                                                     "boolean": bool}[kind])


def data_digest(files):
    return "sha256:" + digest_of({item["path"]: item["sha256"] for item in files})


def _expand(base, patterns, label):
    """Files named by patterns: regular files inside the spec folder (no '..', absolute path or symlink)."""
    base, found = Path(base).resolve(), []
    for pattern in patterns:
        if PurePosixPath(pattern).is_absolute() or ".." in PurePosixPath(pattern).parts:
            raise SpecError([f"{label}: {pattern} leaves the spec folder"])
        matches = sorted(base.glob(pattern)) if any(c in pattern for c in "*?[") else [base / pattern]
        matches = [m for m in matches if not m.is_dir() or m.is_symlink()]
        if not matches:
            raise SpecError([f"{label}: {pattern} names no file"])
        for match in matches:
            if match.is_symlink() or not match.is_file() or base not in match.resolve().parents:
                raise SpecError([f"{label}: {match.name} is missing, not a regular file or outside the folder"])
            found.append(match.relative_to(base).as_posix())
    return sorted(set(found))


def register(store, path):
    """The resolved record of a runtime, executor or benchmark file (bytes in the store); the pipeline writes it."""
    document = load(path)
    kind = document["schema"].split(".")[1]
    if kind not in REGISTERED:
        raise SpecError([f"a {kind} spec is not registered"])
    base, problems, names = Path(path).parent, [], []
    if kind == "runtime":
        caches = [c["name"] for c in document.get("caches") or []]
        if len(set(caches)) != len(caches):
            problems.append("cache names must be unique")
        for index, variant in enumerate(document["variants"]):
            if variant["kind"] == "venv":
                if "lock" not in variant or "image" in variant or "gpu_access" in variant:
                    problems.append(f"variants[{index}]: a venv variant has a lock and no image")
                else:
                    names += _expand(base, [variant["lock"]], f"variants[{index}].lock")
            elif "image" not in variant or "lock" in variant:
                problems.append(f"variants[{index}]: a container variant has an image pinned by digest, no lock")
    elif kind == "executor":
        names = _expand(base, document["files"], "files")
        if document["entry"] not in names:
            problems.append("entry is not one of the executor's files")
        if any(n.startswith("inputs/") or n in (CONFIG, ENV) for n in names):
            problems.append("executor files use a reserved job path (inputs/, autolab-*.json)")
        for name, rule in (document.get("params") or {}).items():
            if "default" in rule and not param_ok(rule["type"], rule["default"]):
                problems.append(f"params.{name}: default is not a {rule['type']}")
    else:
        evaluators = [e["name"] for e in document["evaluators"]]
        if len(set(evaluators)) != len(evaluators):
            problems.append("evaluator names must be unique")
        names = _expand(base, document["data"]["files"], "data.files")
        for index, evaluator in enumerate(document["evaluators"]):
            names += _expand(base, [evaluator["entry"], *evaluator.get("files", [])], f"evaluators[{index}]")
        if any(n.startswith("inputs/") or n in (CONFIG, ENV) for n in names):
            problems.append("benchmark files use a reserved job path (inputs/, autolab-*.json)")
    if problems:
        raise SpecError(problems)
    files = []
    for name in sorted(set(names)):
        data = (base / name).read_bytes()
        files.append({"path": name, "sha256": store.put_bytes(data), "size": len(data)})
    if kind == "benchmark":
        data = [f for f in files if f["path"] in set(_expand(base, document["data"]["files"], "data.files"))]
        if data_digest(data) != document["data"]["digest"]:
            raise SpecError([f"data.digest does not match the data files (they digest to {data_digest(data)})"])
    pin = f"{kind}:{document['name']}@{document['version']}"
    digest = digest_of({"spec": document, "files": files})
    return {"kind": kind, "pin": pin, "digest": digest, "spec": document, "files": files}


def resolve(ledger, kind, ref):
    if not isinstance(ref, str) or ref.count("@") != 1:
        raise SpecError([f"{kind} reference {ref!r} must be name@version"])
    row = ledger.spec(f"{kind}:{ref}")
    if row is None:
        raise SpecError([f"{kind} {ref} is not registered"])
    body, files = json.loads(row["body"]), json.loads(row["files"])
    if digest_of({"spec": body, "files": files}) != row["digest"]:
        raise SpecError([f"{kind} {ref}: stored record does not match its digest"])
    return {"pin": ref, "digest": row["digest"], "spec": body, "files": files}


MODULE_KEYS = ("runtime", "executor", "arms", "benchmark")
OPTION_KEYS = ("name", "version", "design", "params", "arm_params", "seeds", "tier", "evaluator", "metric",
               "supported_if", "not_supported_if", "max_seconds")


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
            if kind != "ab" or set(arm_params) - set(arms):
                raise SpecError([f"arm_params {sorted(set(arm_params) - set(arms)) or sorted(arm_params)} "
                                 "are not arms of this ab design"])
            for arm, values in arm_params.items():
                if not isinstance(values, dict):
                    raise SpecError([f"options.arm_params.{arm} must be an object"])
                arms[arm]["params"] = {**(arms[arm].get("params") or {}), **values}


def compose(ledger, base, modules=None, options=None):
    """The exp document of a launch. With base: given module pins and options override only those fields (base is
    never mutated). Without base: runtime, benchmark and name are required; ab and before_after also require
    executor, supported_if and not_supported_if, while single makes executor and thresholds optional."""
    for label, value in (("modules", modules), ("options", options), ("modules.arms", (modules or {}).get("arms")
                                                                          if isinstance(modules, dict) else None)):
        if value is not None and not isinstance(value, dict):
            raise SpecError([f"{label} must be an object, not {type(value).__name__}"])
    modules, options = dict(modules or {}), dict(options or {})
    unknown = sorted(set(modules) - set(MODULE_KEYS)) + sorted(set(options) - set(OPTION_KEYS))
    if unknown:
        raise SpecError([f"unknown module or option keys {unknown}"])
    if base is not None:
        exp = json.loads(json.dumps(base))
        if options.get("design") is not None and options["design"] != (exp.get("design") or {}).get("kind"):
            raise SpecError(["options.design cannot change design.kind of an exp file; omit exp for a new design"])
        if options.get("name") is not None:
            exp["name"] = options["name"]
        if options.get("version") is not None:
            exp["version"] = str(options["version"])
        if options.get("seeds") is not None:
            exp["seeds"] = options["seeds"] if isinstance(options["seeds"], list) else [options["seeds"]]
        if options.get("tier") is not None:
            exp["evidence_tier"] = options["tier"]
        if options.get("max_seconds") is not None:
            exp.setdefault("compute", {})["max_seconds_per_run"] = options["max_seconds"]
            for arm in ((exp.get("design") or {}).get("arms") or {}).values():
                if "max_seconds_per_run" in arm and arm["max_seconds_per_run"] > options["max_seconds"]:
                    arm["max_seconds_per_run"] = options["max_seconds"]
        for key in ("evaluator", "metric", "supported_if", "not_supported_if"):
            if key in options and options[key] is not None:
                exp.setdefault("criteria", {})[key] = options[key]
        _apply_params(exp, options.get("params"), options.get("arm_params"))
    else:
        design = options.get("design", "ab")
        if design not in ("ab", "before_after", "single"):
            raise SpecError([f"design {design!r}: without an exp file only ab, before_after and single "
                             "(grid needs a file)"])
        missing = [k for k in ("runtime", "benchmark") if not modules.get(k)] + \
            (["name"] if not options.get("name") else []) + \
            ([k for k in ("supported_if", "not_supported_if") if not options.get(k)]
             if design in ("ab", "before_after") else []) + \
            (["executor"] if design in ("ab", "before_after") and not modules.get("executor") else [])
        if missing:
            raise SpecError([f"without an exp file these are required: {', '.join(missing)}"])
        benchmark = resolve(ledger, "benchmark", modules["benchmark"])["spec"]
        seeds = options.get("seeds", [1])
        params = options.get("params") or {}
        if not isinstance(params, dict):
            raise SpecError([f"options.params must be an object, not {type(params).__name__}"])
        if design == "ab":
            design_doc = {"kind": "ab", "arms": {"base": {"executor": None}, "treat": {"params": params}}}
            criteria_doc = {"evaluator": options.get("evaluator") or benchmark["evaluators"][0]["name"],
                            "metric": options.get("metric") or benchmark["metrics"]["primary"]["name"],
                            "compare": "treat - base",
                            "supported_if": options["supported_if"], "not_supported_if": options["not_supported_if"]}
        elif design == "before_after":
            design_doc = {"kind": "before_after", "params": params}
            criteria_doc = {"evaluator": options.get("evaluator") or benchmark["evaluators"][0]["name"],
                            "metric": options.get("metric") or benchmark["metrics"]["primary"]["name"],
                            "compare": "after - before",
                            "supported_if": options["supported_if"], "not_supported_if": options["not_supported_if"]}
        else:
            design_doc = {"kind": "single", **({"params": params} if params else {})}
            criteria_doc = {"evaluator": options.get("evaluator") or benchmark["evaluators"][0]["name"],
                            "metric": options.get("metric") or benchmark["metrics"]["primary"]["name"],
                            **{k: options[k] for k in ("supported_if", "not_supported_if")
                               if options.get(k) is not None}}
        exp = {"schema": "autolab.exp.v1", "name": options["name"], "version": str(options.get("version", "1")),
               "runtime": modules["runtime"], "benchmark": modules["benchmark"],
               "seeds": seeds if isinstance(seeds, list) else [seeds],
               "design": design_doc, "criteria": criteria_doc}
        if options.get("arm_params"):
            _apply_params(exp, None, options.get("arm_params"))
        if options.get("tier"):
            exp["evidence_tier"] = options["tier"]
        if options.get("max_seconds") is not None:
            exp["compute"] = {"max_seconds_per_run": options["max_seconds"]}
    for key in ("runtime", "executor", "benchmark"):
        if modules.get(key):
            exp[key] = modules[key]
    arms = modules.get("arms") or {}
    if arms:
        present = (exp.get("design") or {}).get("arms") or {}
        if exp.get("design", {}).get("kind") != "ab" or set(arms) - set(present):
            raise SpecError([f"arms {sorted(set(arms) - set(present)) or sorted(arms)} are not arms of this ab design"])
        for arm, pin in arms.items():
            exp["design"]["arms"][arm]["executor"] = pin
    return validate(exp, "exp")


def catalog(ledger, kind=None):
    """Registered pins with what an agent needs to choose them (read only)."""
    out = []
    for row in ledger.rows("SELECT pin, kind, digest, body, registered_at FROM specs ORDER BY pin"):
        if kind and row["kind"] != kind:
            continue
        body = json.loads(row["body"]) if isinstance(row["body"], str) else row["body"]
        summary = {"runtime": lambda: {"variants": [v["match"] for v in body["variants"]],
                                       "provides": body.get("provides", [])},
                   "executor": lambda: {"params": body.get("params", {}), "requires": body.get("requires", {})},
                   "benchmark": lambda: {"evaluators": [e["name"] for e in body["evaluators"]],
                                         "metrics": body["metrics"], "evidence_tier": body.get("evidence_tier")},
                   }[row["kind"]]()
        out.append({"kind": row["kind"], "pin": row["pin"].split(":", 1)[1], "digest": row["digest"],
                    "registered_at": row["registered_at"], "summary": summary})
    return out


def requirement(*parts):
    """Merged compute need {kind, min_vram_gb, min_memory_gb}; gpu and cpu together are a SpecError."""
    merged = {}
    for part in parts:
        for key, value in (part or {}).items():
            if key == "kind":
                if merged.get("kind", value) != value:
                    raise SpecError(["requirements ask for both gpu and cpu"])
                merged["kind"] = value
            elif key in ("min_vram_gb", "min_memory_gb"):
                merged[key] = max(merged.get(key, 0), value)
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


def _arms(exp, ledger, default_executor):
    """{arm: (executor record or None, params, phases, max seconds per run)} from the design."""
    design, limit = exp["design"], (exp.get("compute") or {}).get("max_seconds_per_run")
    fixed = design.get("params") or {}
    if design["kind"] == "ab":
        arms = design.get("arms") or {}
        if len(arms) < 2 or "grid" in design or "params" in design:
            raise SpecError(["design ab needs at least two arms, no grid and no design params (arms carry params)"])
        out = {}
        for name, arm in sorted(arms.items()):
            executor = (resolve(ledger, "executor", arm["executor"]) if arm["executor"] else None) \
                if "executor" in arm else default_executor
            seconds = arm.get("max_seconds_per_run", limit)
            if "max_seconds_per_run" in arm and (limit is None or seconds > limit):
                raise SpecError([f"arm {name}: max_seconds_per_run needs compute.max_seconds_per_run and may not "
                                 "exceed it"])
            out[name] = (executor, arm.get("params") or {}, None, seconds)
        return out
    if design["kind"] == "before_after":
        if design.get("arms") or design.get("grid") or default_executor is None:
            raise SpecError(["design before_after needs an executor and no arms or grid"])
        return {"before_after": (default_executor, fixed, ["before", "after"], limit)}
    if design["kind"] == "single":
        if design.get("arms") or design.get("grid"):
            raise SpecError(["design single takes no arms or grid"])
        if default_executor is None and fixed:
            raise SpecError(["design single: params require an executor"])
        return {"run": (default_executor, fixed, None, limit)}
    grid = design.get("grid") or {}
    if not grid or design.get("arms") or default_executor is None:
        raise SpecError(["design grid needs an executor and a grid of params, no arms"])
    if set(grid) & set(fixed):
        raise SpecError([f"design params {sorted(set(grid) & set(fixed))} are also grid axes"])
    names = sorted(grid)
    return {f"g{index}": (default_executor, {**fixed, **dict(zip(names, values))}, None, limit)
            for index, values in enumerate(itertools.product(*(grid[n] for n in names)), 1)}


def plan(ledger, exp):
    """The resolved plan of an experiment document; writes nothing."""
    exp = validate(exp, "exp")
    if exp.get("environment") is not None:
        raise SpecError(["environment is reserved and must be absent"])
    runtime = resolve(ledger, "runtime", exp["runtime"])
    benchmark = resolve(ledger, "benchmark", exp["benchmark"])
    default_executor = resolve(ledger, "executor", exp["executor"]) if exp.get("executor") else None
    arms, criteria, problems = _arms(exp, ledger, default_executor), exp["criteria"], []
    evaluators = {e["name"]: e for e in benchmark["spec"]["evaluators"]}
    if criteria["evaluator"] not in evaluators:
        problems.append(f"criteria.evaluator {criteria['evaluator']} is not an evaluator of {benchmark['pin']}")
    metrics = benchmark["spec"]["metrics"]
    if criteria["metric"] not in [metrics["primary"]["name"], *metrics.get("secondary", [])]:
        problems.append(f"criteria.metric {criteria['metric']} is not a metric of {benchmark['pin']}")
    kind = exp["design"]["kind"]
    if kind == "single":
        if criteria.get("compare"):
            problems.append("design single must not set criteria.compare")
        compared_arms = set(arms)
    elif not criteria.get("compare"):
        problems.append(f"design {kind} requires criteria.compare")
        compared_arms = set(arms)
    else:
        left, right = criteria["compare"].split(" - ")
        expected = {"after", "before"} if kind == "before_after" else set(arms)
        if not {left, right} <= expected or left == right:
            problems.append(f"criteria.compare must name two of {sorted(expected)}")
        compared_arms = {left, right} if kind == "ab" else set(arms)
    if len(set(exp["seeds"])) != len(exp["seeds"]):
        problems.append("seeds must be unique")
    provides = set(runtime["spec"].get("provides", []))
    executors = list({a[0]["pin"]: a[0] for a in arms.values() if a[0]}.values())
    for record in [benchmark, *executors]:
        needed = set((record["spec"].get("requires") or {}).get("runtime_provides", []))
        if not needed <= provides:
            problems.append(f"{record['pin']} needs {sorted(needed - provides)} that {runtime['pin']} does not provide")
    if problems:
        raise SpecError(problems)
    compute = exp.get("compute") or {}
    base_compute = {k: v for k, v in compute.items() if k != "max_seconds_per_run"}
    slots, tiers, compositions = [], {}, {}
    for arm, (executor, given, phases, seconds) in sorted(arms.items()):
        params = _params(executor, given, f"arm {arm}")
        tiers[arm] = min([r["spec"].get("evidence_tier", "real") for r in (runtime, benchmark, executor) if r],
                         key=TIER_ORDER.index)
        for seed in exp["seeds"]:
            composition = sealed({
                "schema": "autolab.composition.v1",
                "runtime": {"pin": runtime["pin"], "digest": runtime["digest"]},
                "executor": {"pin": executor["pin"], "digest": executor["digest"]} if executor else None,
                "benchmark": {"pin": benchmark["pin"], "digest": benchmark["digest"]},
                "evaluators": sorted(evaluators.values(), key=lambda e: e["name"]),
                "params": params, "seed": seed, "phases": phases}, "composition_digest")
            compositions[composition["composition_digest"]] = composition
            slots.append({"arm": arm, "seed": seed, "tier": tiers[arm], "max_seconds": seconds,
                          "composition_digest": composition["composition_digest"]})
    compared = {tiers[a] for a in tiers if kind != "ab" or a in compared_arms}
    if len(compared) > 1:
        raise SpecError([f"the compared arms have different evidence tiers {sorted(compared)}; one comparison never "
                         "mixes tiers"])
    expected_tier = exp.get("evidence_tier", "real")
    limits = exp.get("limits") or {}
    if "max_runs" in limits and len(slots) > limits["max_runs"]:
        raise SpecError([f"the design has {len(slots)} slots, over limits.max_runs {limits['max_runs']}"])
    if "total_seconds" in limits and "max_seconds_per_run" in compute:
        total = sum(s["max_seconds"] for s in slots)
        if total > limits["total_seconds"]:
            raise SpecError([f"the slots' max seconds sum to {total} s, over limits.total_seconds "
                             f"{limits['total_seconds']}"])
    needs = {"eval": requirement((benchmark["spec"].get("requires") or {}).get("compute"))}
    for executor in executors:                        # each executor placed on its own needs (M1-5)
        needs[f"exec:{executor['pin']}"] = requirement(base_compute,
                                                       (executor["spec"].get("requires") or {}).get("compute"))
    body = {"schema": "autolab.plan.v1", "exp": exp, "runtime_variants": runtime["spec"]["variants"],
            "slots": slots, "criteria": criteria, "evidence_tier": expected_tier,
            "criteria_attainable": all(TIER_ORDER.index(t) >= TIER_ORDER.index(expected_tier) for t in compared),
            "needs": needs, "max_seconds_per_run": compute.get("max_seconds_per_run")}
    return {**body, "plan_digest": digest_of(body), "compositions": compositions}


def exp_id_of(planned):
    return f"{planned['exp']['name']}-{planned['plan_digest'][:12]}"


def stages(planned, slot):
    """The slot's stages in order: exec (if the arm has an executor), then one eval per evaluator and phase."""
    composition = planned["compositions"][slot["composition_digest"]]
    out = []
    if composition["executor"]:
        out.append({"stage": "exec", "evaluator": "", "phase": "",
                    "need": planned["needs"][f"exec:{composition['executor']['pin']}"],
                    "body": {"schema": "autolab.stage.v1", "stage": "exec", "runtime": composition["runtime"],
                             "executor": composition["executor"], "params": composition["params"],
                             "seed": slot["seed"]}})
    for evaluator in composition["evaluators"]:
        for phase in composition["phases"] or [""]:
            out.append({"stage": "eval", "evaluator": evaluator["name"], "phase": phase, "need": planned["needs"]["eval"],
                        "body": {"schema": "autolab.stage.v1", "stage": "eval", "runtime": composition["runtime"],
                                 "benchmark": composition["benchmark"], "evaluator": evaluator, "phase": phase,
                                 "seed": slot["seed"]}})
    return out


def stage_key(stage, input_evidence=None):
    return digest_of({**stage["body"], **({"input_evidence": input_evidence} if stage["stage"] == "eval" else {})})


def venv_of(store, runtime, variant):
    """sha256 of a venv variant's lock when it names packages (a provisioned venv is needed), else None."""
    if variant["kind"] != "venv":
        return None
    item = next(f for f in runtime["files"] if f["path"] == variant["lock"])
    text = store.read_bytes(item["sha256"]).decode("utf-8", "replace")
    return item["sha256"] if any(l.strip() and not l.strip().startswith("#") for l in text.splitlines()) else None


def job(ledger, store, stage, binding, node, inputs):
    """{files: {path: {sha256, size}}, entry, digest}: the stage's pinned files, its config and environment, and
    (eval) the sealed exec outputs by address under inputs/. Generated files are put in the store as well."""
    body, runtime = stage["body"], resolve(ledger, "runtime", stage["body"]["runtime"]["pin"])
    caches = {}
    for cache in runtime["spec"].get("caches") or []:
        caches[cache["name"]] = f"/autolab/caches/{cache['name']}" if binding["runtime"] == "container" else \
            f"{node['cache_root']}/caches/{cache['name']}@{cache['digest'].split(':')[1]}"
    if stage["stage"] == "exec":
        executor = resolve(ledger, "executor", body["executor"]["pin"])
        files, entry = executor["files"], executor["spec"]["entry"]
        config = {"schema": "autolab.job.v1", "stage": "exec", "params": body["params"], "seed": body["seed"],
                  "outputs": executor["spec"].get("outputs", []), "caches": caches}
    else:
        benchmark = resolve(ledger, "benchmark", body["benchmark"]["pin"])
        files, entry = benchmark["files"], body["evaluator"]["entry"]
        config = {"schema": "autolab.job.v1", "stage": "eval", "evaluator": body["evaluator"]["name"],
                  "phase": body["phase"] or None, "seed": body["seed"], "inputs": "inputs" if inputs else None,
                  "data": benchmark["spec"]["data"]["files"], "metrics": benchmark["spec"]["metrics"], "caches": caches}
    tree = {f["path"]: {"sha256": f["sha256"], "size": f["size"]} for f in files}
    for name, data in ((CONFIG, canonical(config)), (ENV, canonical({"AUTOLAB_CONFIG": CONFIG,
                                                                      "AUTOLAB_SEED": str(body["seed"])}))):
        tree[name] = {"sha256": store.put_bytes(data), "size": len(data)}
    for item in (inputs or {}).get("files", []):
        tree["inputs/" + item["path"]] = {"sha256": item["sha256"], "size": item["size"]}
    return {"files": tree, "entry": entry,
            "digest": digest_of({"files": tree, "entry": entry, "image": binding.get("image")})}
