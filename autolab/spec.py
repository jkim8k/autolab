"""Specs: stdlib JSON Schema validation, pinned file registration, compose, plan, stages and jobs.

MODULE_VERSION 1.3 (1.1: compose/catalog; 1.2: options overrides, arm_params, single; 1.3: bridge validation/needs)
"""

import itertools, json, math, re
from functools import lru_cache
from pathlib import Path, PurePosixPath
from .digest import canonical, digest_of, sealed

MODULE_VERSION = "1.3"
BRIDGE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SCHEMAS = Path(__file__).parent / "schemas"
KINDS, REGISTERED, TIER_ORDER = ("runtime", "executor", "benchmark", "exp", "pool"), ("runtime", "executor", "benchmark"), ("dryrun", "smoke", "real")
KEYWORDS = {"$id", "description", "type", "const", "enum", "pattern", "minLength", "maxLength", "minimum", "maximum",
            "exclusiveMinimum", "minItems", "uniqueItems", "items", "properties", "required", "additionalProperties", "default"}
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
CONFIG, ENV = "autolab-config.json", "autolab-env.json"
MODULE_KEYS = ("runtime", "executor", "arms", "benchmark")
OPTION_KEYS = ("name", "version", "design", "params", "arm_params", "seeds", "tier", "evaluator", "metric", "supported_if", "not_supported_if", "max_seconds")


class SpecError(ValueError):
    def __init__(self, problems):
        self.problems, self.reason = list(problems), "spec_error"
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

def check(val, rules, where="$"):
    if set(rules) - KEYWORDS:
        raise SpecError([f"schema at {where} uses unsupported keywords {sorted(set(rules) - KEYWORDS)}"])
    if "type" in rules:
        names = rules["type"] if isinstance(rules["type"], list) else [rules["type"]]
        if not any(_is(val, n) for n in names):
            return [f"{where}: expected {' or '.join(names)}"]
    problems = []
    if "const" in rules and val != rules["const"]:
        problems.append(f"{where}: must be {rules['const']!r}")
    if "enum" in rules and val not in rules["enum"]:
        problems.append(f"{where}: must be one of {rules['enum']}")
    if isinstance(val, str):
        if "pattern" in rules and not re.search(rules["pattern"], val):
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
        props, extra = rules.get("properties", {}), rules.get("additionalProperties", True)
        problems += [f"{where}: missing {n}" for n in rules.get("required", []) if n not in val]
        for name, item in val.items():
            if name in props:
                problems += check(item, props[name], f"{where}.{name}")
            elif extra is False:
                problems.append(f"{where}: unknown field {name}")
            elif isinstance(extra, dict):
                problems += check(item, extra, f"{where}.{name}")
    return problems

def validate(doc, kind=None):
    if not isinstance(doc, dict):
        raise SpecError(["a spec is a mapping"])
    dec = doc.get("schema", "")
    found = dec[8:-3] if isinstance(dec, str) and dec.startswith("autolab.") and dec.endswith(".v1") else None
    if found not in KINDS:
        raise SpecError([f"schema must be autolab.<{'|'.join(KINDS)}>.v1"])
    if kind is not None and found != kind:
        raise SpecError([f"expected a {kind} spec, found {found}"])
    problems = check(doc, schema(found))
    if found == "pool" and isinstance(doc.get("nodes"), list):
        problems += [f"$.nodes[{i}].allow_bridges.{b}: invalid bridge name"
                     for i, n in enumerate(doc["nodes"]) if isinstance(n, dict) and isinstance(n.get("allow_bridges"), dict)
                     for b in sorted(n["allow_bridges"]) if not isinstance(b, str) or not BRIDGE_NAME.match(b)]
    if problems:
        raise SpecError(problems)
    return doc

def load(path, kind=None):
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix in (".yaml", ".yml"):
            import yaml
            doc = yaml.safe_load(text)
        elif path.suffix == ".json":
            doc = json.loads(text, parse_constant=lambda n: (_ for _ in ()).throw(ValueError(n)))
        else:
            raise SpecError([f"{path.name}: a spec file is .yaml, .yml or .json"])
    except (ValueError, ImportError) as err:
        raise SpecError([f"{path.name}: not readable: {err}"]) from err
    except Exception as err:
        raise SpecError([f"{path.name}: not valid YAML: {err}"]) from err
    return validate(doc, kind)

def param_ok(kind, val):
    return _is(val, kind) if kind in ("integer", "number") else isinstance(val, {"string": str, "boolean": bool}[kind])

def data_digest(files):
    return "sha256:" + digest_of({i["path"]: i["sha256"] for i in files})

def _expand(base, patterns, label):
    base, found = Path(base).resolve(), []
    for pat in patterns:
        if PurePosixPath(pat).is_absolute() or ".." in PurePosixPath(pat).parts:
            raise SpecError([f"{label}: {pat} leaves the spec folder"])
        matches = [m for m in (sorted(base.glob(pat)) if any(c in pat for c in "*?[") else [base / pat]) if not m.is_dir() or m.is_symlink()]
        if not matches:
            raise SpecError([f"{label}: {pat} names no file"])
        for m in matches:
            if m.is_symlink() or not m.is_file() or base not in m.resolve().parents:
                raise SpecError([f"{label}: {m.name} is missing, not a regular file or outside the folder"])
            found.append(m.relative_to(base).as_posix())
    return sorted(set(found))

def register(store, path):
    doc = load(path)
    kind = doc["schema"].split(".")[1]
    if kind not in REGISTERED:
        raise SpecError([f"a {kind} spec is not registered"])
    base, problems, names = Path(path).parent, [], []
    if kind == "runtime":
        caches = [c["name"] for c in doc.get("caches") or []]
        if len(set(caches)) != len(caches):
            problems.append("cache names must be unique")
        for i, v in enumerate(doc["variants"]):
            if v["kind"] == "venv":
                if "lock" not in v or "image" in v or "gpu_access" in v:
                    problems.append(f"variants[{i}]: a venv variant has a lock and no image")
                else:
                    names += _expand(base, [v["lock"]], f"variants[{i}].lock")
            elif "image" not in v or "lock" in v:
                problems.append(f"variants[{i}]: a container variant has an image pinned by digest, no lock")
    elif kind == "executor":
        names = _expand(base, doc["files"], "files")
        if doc["entry"] not in names:
            problems.append("entry is not one of the executor's files")
        problems += [f"params.{n}: default is not a {r['type']}" for n, r in (doc.get("params") or {}).items() if "default" in r and not param_ok(r["type"], r["default"])]
    else:
        evs = [e["name"] for e in doc["evaluators"]]
        if len(set(evs)) != len(evs):
            problems.append("evaluator names must be unique")
        names = _expand(base, doc["data"]["files"], "data.files")
        for i, ev in enumerate(doc["evaluators"]):
            names += _expand(base, [ev["entry"], *ev.get("files", [])], f"evaluators[{i}]")
    if kind != "runtime" and any(n.startswith("inputs/") or n in (CONFIG, ENV) for n in names):
        problems.append(f"{kind} files use a reserved job path (inputs/, autolab-*.json)")
    if problems:
        raise SpecError(problems)
    files = [{"path": n, "sha256": store.put_bytes(d), "size": len(d)} for n in sorted(set(names)) for d in [(base / n).read_bytes()]]
    if kind == "benchmark":
        dset = set(_expand(base, doc["data"]["files"], "data.files"))
        got = data_digest([f for f in files if f["path"] in dset])
        if got != doc["data"]["digest"]:
            raise SpecError([f"data.digest does not match the data files (they digest to {got})"])
    return {"kind": kind, "pin": f"{kind}:{doc['name']}@{doc['version']}", "digest": digest_of({"spec": doc, "files": files}), "spec": doc, "files": files}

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
                raise SpecError([f"arm_params {sorted(set(arm_params) - set(arms)) or sorted(arm_params)} are not arms of this ab design"])
            for arm, vals in arm_params.items():
                if not isinstance(vals, dict):
                    raise SpecError([f"options.arm_params.{arm} must be an object"])
                arms[arm]["params"] = {**(arms[arm].get("params") or {}), **vals}

def compose(ledger, base, modules=None, options=None):
    for label, val in (("modules", modules), ("options", options), ("modules.arms", (modules or {}).get("arms") if isinstance(modules, dict) else None)):
        if val is not None and not isinstance(val, dict):
            raise SpecError([f"{label} must be an object, not {type(val).__name__}"])
    modules, options = dict(modules or {}), dict(options or {})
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
            raise SpecError([f"design {design!r}: without an exp file only ab, before_after and single (grid needs a file)"])
        need_cmp = design in ("ab", "before_after")
        missing = ([k for k in ("runtime", "benchmark") if not modules.get(k)] + (["name"] if not options.get("name") else [])
                   + ([k for k in ("supported_if", "not_supported_if") if not options.get(k)] if need_cmp else [])
                   + (["executor"] if need_cmp and not modules.get("executor") else []))
        if missing:
            raise SpecError([f"without an exp file these are required: {', '.join(missing)}"])
        bm = resolve(ledger, "benchmark", modules["benchmark"])["spec"]
        design_doc = ({"kind": "ab", "arms": {"base": {"executor": None}, "treat": {"params": {}}}} if design == "ab"
                      else {"kind": "before_after", "params": {}} if design == "before_after" else {"kind": "single"})
        criteria_doc = {"evaluator": bm["evaluators"][0]["name"], "metric": bm["metrics"]["primary"]["name"],
                        **({"compare": "treat - base" if design == "ab" else "after - before"} if need_cmp else {})}
        exp = {"schema": "autolab.exp.v1", "name": options["name"], "version": "1", "runtime": modules["runtime"],
               "benchmark": modules["benchmark"], "seeds": [1], "design": design_doc, "criteria": criteria_doc}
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
        if options.get(key) is not None:
            exp.setdefault("criteria", {})[key] = options[key]
    _apply_params(exp, options.get("params"), options.get("arm_params"))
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
    out = []
    for row in ledger.rows("SELECT pin, kind, digest, body, registered_at FROM specs ORDER BY pin"):
        if kind and row["kind"] != kind:
            continue
        b = json.loads(row["body"]) if isinstance(row["body"], str) else row["body"]
        summary = ({"variants": [v["match"] for v in b["variants"]], "provides": b.get("provides", [])} if row["kind"] == "runtime"
                   else {"params": b.get("params", {}), "requires": b.get("requires", {})} if row["kind"] == "executor"
                   else {"evaluators": [e["name"] for e in b["evaluators"]], "metrics": b["metrics"], "evidence_tier": b.get("evidence_tier")})
        out.append({"kind": row["kind"], "pin": row["pin"].split(":", 1)[1], "digest": row["digest"], "registered_at": row["registered_at"], "summary": summary})
    return out

def requirement(*parts):
    merged = {}
    for part in parts:
        for k, v in (part or {}).items():
            if k == "kind":
                if merged.get("kind", v) != v:
                    raise SpecError(["requirements ask for both gpu and cpu"])
                merged["kind"] = v
            elif k in ("min_vram_gb", "min_memory_gb"):
                merged[k] = max(merged.get(k, 0), v)
    return merged

def _params(executor, given, where):
    if executor is None:
        if given:
            raise SpecError([f"{where}: params without an executor"])
        return {}
    rules = executor["spec"].get("params") or {}
    problems, resolved = [f"{where}: unknown param {n}" for n in sorted(set(given) - set(rules))], {}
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
    design, limit = exp["design"], (exp.get("compute") or {}).get("max_seconds_per_run")
    fixed, kind = design.get("params") or {}, design["kind"]
    if kind == "ab":
        arms = design.get("arms") or {}
        if len(arms) < 2 or "grid" in design or "params" in design:
            raise SpecError(["design ab needs at least two arms, no grid and no design params (arms carry params)"])
        out = {}
        for name, arm in sorted(arms.items()):
            ex = (resolve(ledger, "executor", arm["executor"]) if arm["executor"] else None) if "executor" in arm else default_ex
            sec = arm.get("max_seconds_per_run", limit)
            if "max_seconds_per_run" in arm and (limit is None or sec > limit):
                raise SpecError([f"arm {name}: max_seconds_per_run needs compute.max_seconds_per_run and may not exceed it"])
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
    if set(grid) & set(fixed):
        raise SpecError([f"design params {sorted(set(grid) & set(fixed))} are also grid axes"])
    names = sorted(grid)
    return {f"g{i}": (default_ex, {**fixed, **dict(zip(names, vals))}, None, limit) for i, vals in enumerate(itertools.product(*(grid[n] for n in names)), 1)}

def plan(ledger, exp):
    exp = validate(exp, "exp")
    if exp.get("environment") is not None:
        raise SpecError(["environment is reserved and must be absent"])
    runtime, bm = resolve(ledger, "runtime", exp["runtime"]), resolve(ledger, "benchmark", exp["benchmark"])
    default_ex = resolve(ledger, "executor", exp["executor"]) if exp.get("executor") else None
    arms, criteria, problems = _arms(exp, ledger, default_ex), exp["criteria"], []
    evaluators = {e["name"]: e for e in bm["spec"]["evaluators"]}
    if criteria["evaluator"] not in evaluators:
        problems.append(f"criteria.evaluator {criteria['evaluator']} is not an evaluator of {bm['pin']}")
    metrics = bm["spec"]["metrics"]
    if criteria["metric"] not in [metrics["primary"]["name"], *metrics.get("secondary", [])]:
        problems.append(f"criteria.metric {criteria['metric']} is not a metric of {bm['pin']}")
    kind, compared_arms = exp["design"]["kind"], set(arms)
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
    provides, executors = set(runtime["spec"].get("provides", [])), list({a[0]["pin"]: a[0] for a in arms.values() if a[0]}.values())
    for rec in [bm, *executors]:
        needed = set((rec["spec"].get("requires") or {}).get("runtime_provides", []))
        if not needed <= provides:
            problems.append(f"{rec['pin']} needs {sorted(needed - provides)} that {runtime['pin']} does not provide")
    if problems:
        raise SpecError(problems)
    compute, slots, tiers, compositions = exp.get("compute") or {}, [], {}, {}
    base_compute = {k: v for k, v in compute.items() if k != "max_seconds_per_run"}
    for arm, (ex, given, phases, seconds) in sorted(arms.items()):
        params = _params(ex, given, f"arm {arm}")
        tiers[arm] = min([r["spec"].get("evidence_tier", "real") for r in (runtime, bm, ex) if r], key=TIER_ORDER.index)
        for seed in exp["seeds"]:
            comp = sealed({"schema": "autolab.composition.v1", "runtime": {"pin": runtime["pin"], "digest": runtime["digest"]},
                           "executor": {"pin": ex["pin"], "digest": ex["digest"]} if ex else None,
                           "benchmark": {"pin": bm["pin"], "digest": bm["digest"]},
                           "evaluators": sorted(evaluators.values(), key=lambda e: e["name"]), "params": params, "seed": seed, "phases": phases},
                          "composition_digest")
            compositions[comp["composition_digest"]] = comp
            slots.append({"arm": arm, "seed": seed, "tier": tiers[arm], "max_seconds": seconds, "composition_digest": comp["composition_digest"]})
    compared = {tiers[a] for a in tiers if kind != "ab" or a in compared_arms}
    if len(compared) > 1:
        raise SpecError([f"the compared arms have different evidence tiers {sorted(compared)}; one comparison never mixes tiers"])
    expected_tier, limits = exp.get("evidence_tier", "real"), exp.get("limits") or {}
    if "max_runs" in limits and len(slots) > limits["max_runs"]:
        raise SpecError([f"the design has {len(slots)} slots, over limits.max_runs {limits['max_runs']}"])
    if "total_seconds" in limits and "max_seconds_per_run" in compute and sum(s["max_seconds"] for s in slots) > limits["total_seconds"]:
        raise SpecError([f"the slots' max seconds sum to {sum(s['max_seconds'] for s in slots)} s, over limits.total_seconds {limits['total_seconds']}"])
    needs = {"eval": requirement((bm["spec"].get("requires") or {}).get("compute"))}
    for ex in executors:
        req = ex["spec"].get("requires") or {}
        needs[f"exec:{ex['pin']}"] = {**requirement(base_compute, req.get("compute")), **({"bridges": sorted(req["bridges"])} if req.get("bridges") else {})}
    body = {"schema": "autolab.plan.v1", "exp": exp, "runtime_variants": runtime["spec"]["variants"], "slots": slots, "criteria": criteria,
            "evidence_tier": expected_tier, "criteria_attainable": all(TIER_ORDER.index(t) >= TIER_ORDER.index(expected_tier) for t in compared),
            "needs": needs, "max_seconds_per_run": compute.get("max_seconds_per_run")}
    return {**body, "plan_digest": digest_of(body), "compositions": compositions}

def exp_id_of(planned): return f"{planned['exp']['name']}-{planned['plan_digest'][:12]}"

def stages(planned, slot):
    comp, out = planned["compositions"][slot["composition_digest"]], []
    if comp["executor"]:
        out.append({"stage": "exec", "evaluator": "", "phase": "", "need": planned["needs"][f"exec:{comp['executor']['pin']}"],
                    "body": {"schema": "autolab.stage.v1", "stage": "exec", "runtime": comp["runtime"], "executor": comp["executor"], "params": comp["params"], "seed": slot["seed"]}})
    for ev in comp["evaluators"]:
        for phase in comp["phases"] or [""]:
            out.append({"stage": "eval", "evaluator": ev["name"], "phase": phase, "need": planned["needs"]["eval"],
                        "body": {"schema": "autolab.stage.v1", "stage": "eval", "runtime": comp["runtime"], "benchmark": comp["benchmark"], "evaluator": ev, "phase": phase, "seed": slot["seed"]}})
    return out

def stage_key(stage, input_evidence=None):
    return digest_of({**stage["body"], **({"input_evidence": input_evidence} if stage["stage"] == "eval" else {})})

def venv_of(store, runtime, variant):
    if variant["kind"] != "venv":
        return None
    item = next(f for f in runtime["files"] if f["path"] == variant["lock"])
    text = store.read_bytes(item["sha256"]).decode("utf-8", "replace")
    return item["sha256"] if any(l.strip() and not l.strip().startswith("#") for l in text.splitlines()) else None

def job(ledger, store, stage, binding, node, inputs):
    body, runtime = stage["body"], resolve(ledger, "runtime", stage["body"]["runtime"]["pin"])
    caches = {c["name"]: (f"/autolab/caches/{c['name']}" if binding["runtime"] == "container" else f"{node['cache_root']}/caches/{c['name']}@{c['digest'].split(':')[1]}")
              for c in runtime["spec"].get("caches") or []}
    if stage["stage"] == "exec":
        ex = resolve(ledger, "executor", body["executor"]["pin"])
        files, entry = ex["files"], ex["spec"]["entry"]
        config = {"schema": "autolab.job.v1", "stage": "exec", "params": body["params"], "seed": body["seed"], "outputs": ex["spec"].get("outputs", []), "caches": caches}
    else:
        bm = resolve(ledger, "benchmark", body["benchmark"]["pin"])
        files, entry = bm["files"], body["evaluator"]["entry"]
        config = {"schema": "autolab.job.v1", "stage": "eval", "evaluator": body["evaluator"]["name"], "phase": body["phase"] or None,
                  "seed": body["seed"], "inputs": "inputs" if inputs else None, "data": bm["spec"]["data"]["files"], "metrics": bm["spec"]["metrics"], "caches": caches}
    tree = {f["path"]: {"sha256": f["sha256"], "size": f["size"]} for f in files}
    for name, data in ((CONFIG, canonical(config)), (ENV, canonical({"AUTOLAB_CONFIG": CONFIG, "AUTOLAB_SEED": str(body["seed"])}))):
        tree[name] = {"sha256": store.put_bytes(data), "size": len(data)}
    for item in (inputs or {}).get("files", []):
        tree["inputs/" + item["path"]] = {"sha256": item["sha256"], "size": item["size"]}
    return {"files": tree, "entry": entry, "digest": digest_of({"files": tree, "entry": entry, "image": binding.get("image")})}
