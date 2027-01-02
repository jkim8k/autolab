# `autolab/schemas/` — Core JSON Schemas (Tier 1)

## Purpose

Contains the 5 machine-checked JSON Schema definitions loaded by [`autolab/spec.py`](../spec.py) to validate every core specification YAML/JSON document before registration, composition, planning, or execution.

---

## Tier & Invariant Boundaries

- **Tier**: **Tier 1 (Core Kernel)**
- **Loaded by**: `autolab/spec.py` (stdlib recursive validator — no external `jsonschema` dependency, `I14`).
- **Domain neutrality (`I2_core_names`)**: Every file under `autolab/schemas/` is scanned against [`../../tools/invariants/banned-core.txt`](../../tools/invariants/banned-core.txt) and must remain 100% domain-neutral.
- **Versioned schemas (`I12_versioned`)**: Every schema MUST declare a required `"schema"` property pinned to a versioned `const` string (`autolab.<kind>.v1`).
- **Machine-free rule (`I5_requirements_not_machines`)**: No schema property anywhere in `autolab/schemas/` may use the forbidden machine-identity field names:
  `target`, `target_id`, `host`, `hostname`, `gpu_uuid`, `gpu`, `node`, `node_name`.
  Experiments and component specs express **capabilities and limits**, while installation topology lives solely in `pool.yaml` (under operator control).

---

## Complete Schema Catalog (5 / 5 Schemas)

| File | Schema `const` | Responsibility | Required Fields | Optional Fields | Representative Tests |
|---|---|---|---|---|---|
| [`runtime.json`](runtime.json) | `autolab.runtime.v1` | Declares reproducible execution environments by architecture/accelerator variant (venv lock or container digest) | `schema`, `name`, `version`, `variants` | `evidence_tier`, `provides`, `caches`, `offline` | `tests/test_counterexamples.py`, `tests/test_mr3_capture.py`, `tests/test_check_invariants.py` |
| [`executor.json`](executor.json) | `autolab.executor.v1` | Declares an executable workload (`entry`, pinned `files`, declared `params`, `outputs`, env allowlist `pass_env`) | `schema`, `name`, `version`, `entry`, `files` | `evidence_tier`, `pass_env`, `requires`, `params`, `outputs` | `tests/test_simple.py`, `tests/test_launch.py`, `tests/test_adversarial_reliability.py` |
| [`benchmark.json`](benchmark.json) | `autolab.benchmark.v1` | Declares a fixed dataset, pinned evaluators, required metrics, and optional `pass_env` allowlist | `schema`, `name`, `version`, `data`, `evaluators`, `metrics` | `evidence_tier`, `consumes`, `pass_env`, `requires` | `tests/test_simple.py`, `tests/test_adversarial_reliability.py`, `tests/test_v082_wave_r1.py` |
| [`exp.json`](exp.json) | `autolab.exp.v1` | Declares one experiment: pinned specs, experimental design (arms/factors), seeds, success criteria, and limits | `schema`, `name`, `version`, `runtime`, `benchmark`, `design`, `seeds`, `criteria` | `evidence_tier`, `hypothesis`, `description`, `executor`, `compute`, `limits`, `environment` | `tests/test_mr2_compose_single.py`, `tests/test_v08_wave1.py`, `tests/test_v082_wave_r1.py` |
| [`pool.json`](pool.json) | `autolab.pool.v1` | Operator-owned machine pool policy kept separate from experiment files (`nodes` list + approval policy) | `schema`, `name`, `version`, `nodes` | `approval` | `tests/test_core_onboarding.py`, `tests/test_bridges.py`, `tests/test_v083_wave_p1.py` |

---

## Pitfalls for Coding Agents

1. **Never bypass `I5`**: When adding compute or capability fields to `exp.json`, `runtime.json`, `executor.json`, or `benchmark.json`, express resource *requirements* (such as accelerator class, count, memory, or declared bridge capability) rather than node names or device IDs.
2. **Keep `autolab/spec.py` stdlib validator in sync**: `spec.py` validates a focused JSON Schema subset (`type`, `const`, `enum`, `required`, `properties`, `additionalProperties`, `items`, `minItems`, `minimum`, `maximum`, `pattern`, `maxLength`, `oneOf`). Test new schema keywords via `tests/test_check_invariants.py` and `tests/test_counterexamples.py`.
3. **Preserve backward compatibility**: Adding optional fields to `exp.json` (like `description` or `evidence_tier`) must keep existing valid v1 experiment files passing without modification.
