# `autolab_p/schemas/` — Extension JSON Schemas (Tier 3)

## Purpose

Contains the 3 JSON Schema files used by Tier 3 `autolab_p` modules to validate Physical AI environment specs, general command-adapter project specs, and external RoboDojo adapter specs before any execution occurs (0-exec validation).

---

## Tier & Invariant Boundaries

- **Tier**: **Tier 3 (`autolab_p`)**
- **Enforced by**: `P4_machine_free_schema` in [`../../tools/check_physical_invariants.py`](../../tools/check_physical_invariants.py) and `P2_no_hardcoded_names` ([`../../tools/invariants/banned-physical.txt`](../../tools/invariants/banned-physical.txt)).
- **Required `"schema"` field (`P4`)**: Every schema in this directory MUST declare a required `"schema"` property with a versioned `const`.
- **Forbidden machine/device fields (`P4_machine_free_schema`)**: No property anywhere in `autolab_p/schemas/*.json` may be named:
  `host`, `hostname`, `node`, `node_name`, `gpu`, `gpu_uuid`, `target`, `target_id`, `local_path`, `serial`, `serial_number`, `ip`, `ip_address`, `mac_address`, `device_path`, `usb_port`.

---

## Complete Schema Catalog (3 / 3 Schemas)

| File | Schema `const` | Consumer Module | Responsibility | Required Fields | Optional Fields | Representative Tests |
|---|---|---|---|---|---|---|
| [`environment.json`](environment.json) | `autolab_p.environment.v1` | [`../env.py`](../env.py) | Declares machine-free Physical AI environment: mode (`sim` / `hardware_in_loop` / `real_robot`), simulator config, embodiment & hard safety envelope | `schema`, `name`, `version`, `mode`, `simulator`, `embodiment`, `safety` | `description`, `evidence_tier`, `params`, `assets` | `tests/test_env_and_safety.py`, `tests/test_agent_workflow.py`, `tests/test_physical_invariants.py` |
| [`project.json`](project.json) | `autolab.project.v1` | [`../projects.py`](../projects.py) | Declares general project command adapter connecting arbitrary Python/shell evaluation commands without machine identities | `schema`, `project`, `runner`, `metrics` | `description`, `baseline_result`, `fixed`, `budget`, `storage` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |
| [`robodojo_adapter.json`](robodojo_adapter.json) | `autolab_p.robodojo_adapter.v1` | [`../robodojo_spec.py`](../robodojo_spec.py) | Declares external RoboDojo adapter contract (`repo_rev`, `asset_digest`, `policy_server`, `eval_config`, `agent_memory_isolation`, `budget`) | `schema`, `adapter`, `repo_rev`, `asset_digest`, `policy_server`, `eval_config`, `runner`, `agent_memory_isolation`, `budget` | `description`, `submodule_revs` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |

---

## Pitfalls for Coding Agents

1. **Zero machine or hardware-instance identities (`P4`)**: Never add fields like `ip`, `host`, `local_path`, `serial`, or `device_path` to any schema here; local endpoints belong to operator configuration or runtime CLI arguments, not portable specs.
2. **Keep `P2` banned names out of schema files**: `check_physical_invariants.py` scans `.json` and `.md` files under `autolab_p/` against `tools/invariants/banned-physical.txt`.
3. **Preserve 0-exec validation**: `validate_env`, `project_check`, and `check_robodojo_adapter` must validate purely statically without spawning subprocesses or writing to `autolab.sqlite`.
