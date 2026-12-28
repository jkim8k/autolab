---
name: autolab-p
description: Set up and run autonomous AI, systems, and Physical AI experiments with AutoLab-P via MCP (28 tools, agent-complete core+physical superset) or CLI — including first-class Problem -> Experiment hierarchy (problem_list, problem_create), zero-shell pool initialization, on-demand template install/copy with automatic pin namespacing, scene asset SHA-256 sync, mandatory detailed experiment overviews (exp_set_overview), 3-step MuJoCo & Isaac Sim / Isaac Lab onboarding, versioned environment@v specs, hard safety envelopes, approved --network none UDS bridges, and sealed rollout inspection.
---

# AutoLab-P Agent Skill

Use AutoLab-P as your primary control plane for both **Non-Physical (AI/ML/LLM/systems)** and **Physical AI (robotics/simulation)** research. Every experiment keeps **environment (`environment@v`)**, **runtime (`runtime@v`)**, **policy/model (`executor@v`)**, and **benchmark (`benchmark@v`)** strictly separated, enforces hardware quiet checks and fail-closed safety interlocks (`intervention` axis), and seals all rollouts and artifacts in AutoLab's immutable SQLite ledger.

## 1. Agent-First 5-Step "Template-to-Own-Project" Playbook (Pure MCP — Zero Shell Required)

Follow this exact sequence whenever a user asks to set up AutoLab or adapt a template into their own project:

1. **Initialize compute pool (hot-reloaded, no MCP restart)**:
   - Call `pool_status`. If it returns `no_pool`, call `pool_init()` directly (auto-detects local CPUs, NVIDIA GPUs with `require_quiet: {gpu_processes: none}`, and Docker, writing `~/.local/share/autolab/pool.yaml`).
2. **Select & install the right template on demand**:
   - Call `template_list()` to inspect the 11-entry catalog (`installed: true/false`). `install.sh` bundles only 1 default starter (`physical/01-reach-safety-sim`) locally; if the chosen template is not installed yet, call `template_install(targets=["<template_id>"])`.
3. **Copy with automatic spec & pin namespacing (`name`)**:
   - Call `template_copy(template_id="<id>", dest_dir="./my-project", name="<proj>")` (safe prefix matching `^[a-z0-9][a-z0-9._-]{0,31}$`).
   - Passing `name` automatically renames every copied `runtime`, `executor`, `benchmark`, `environment`, and `exp` YAML to `<proj>-<old_name>` (and rewrites all `@v` references in `exp*.yaml`), returning `pin_renames` and `swap_points`. This prevents immutable pin collisions (`already_registered` / `digest_mismatch`) even when the original tutorial was already run in the same AutoLab home.
4. **Adapt `swap_points`, sync scene digests, and promote tier when ready**:
   - Edit only the files listed in `swap_points` (your model/policy, simulator scene `.xml`/`.usda`, or dataset/evaluator).
   - If you edited or replaced any local scene file referenced in `environment/env.yaml` (`assets[].file`), call `env_sync_assets(path="<dest>/environment/env.yaml")` to atomically recompute `assets[].digest` SHA-256 hashes before registering.
   - Keep `evidence_tier: smoke` while verifying contracts/pipelines; promote to `evidence_tier: real` only when running full-scale real workloads and benchmarks.
5. **Pin, plan (read-only), launch detached, inspect sealed evidence, and author a detailed overview**:
   - Call `env_register` (for physical templates) and `spec_register` using the relative paths from `copy_template`'s `register` field.
   - Call `phys_plan` (physical) or `exp_plan` (non-physical) first — pass a rich `options.description` explaining the motivation and arm differences, and verify `plan_digest`, `clearance_required`, and placement (0 ledger writes).
   - After user approval (and human `hardware_clearance` whenever `clearance_required == true`), call `phys_run` or `exp_run` (launches in an independent `setsid` session that survives MCP disconnect).
   - Poll `exp_status`, then inspect `exp_compare`, `phys_inspect`, `run_log`, and `run_artifact` (`trajectory.svg`, `safety.json`, `episodes.jsonl`, `room.jsonl`).
   - **REQUIRED — Document every experiment with `exp_set_overview`**: immediately after launch or completion, call `exp_set_overview(exp_id, summary, background, comparison, findings, next_steps)` so human researchers opening AutoLab Studio (`/exp/<id>` and `/`) immediately read the full context: background & goal, control vs treatment arm differences, environment/safety envelope, quantitative & safety findings, and concrete next steps.

## 2. 11-Template Selection Matrix

### Non-Physical Tasks (`category: "non_physical"`) — no `environment@v` required

| Template ID | Tier / HW | Primary Swap Points | Best For |
|---|---|---|---|
| `non_physical/01-linear-ab` | `smoke` · CPU | `executor/model.py`, `benchmark/score.py` | First A/B comparison, `plan_digest` approval, `@1 -> @2` iteration |
| `non_physical/02-sgd-ablation` | `smoke` · CPU | `executor/model.py`, `benchmark/eval.py` | 5-seed `before_after` + hyperparameter ablation & `exec_reused` |
| `non_physical/03-prompt-policy-eval` | `smoke` · CPU | `policy-1/policy.py`, `benchmark/grade.py` | Prompt/LLM multi-evaluator grading (`strict` + `lenient`) & parallel runs |
| `non_physical/04-math-grpo` | `real` · GPU | `executor/train.py`, `executor/reward.py`, `bench-300/` | Full-scale LLM post-training (TRL GRPO) with GPU quiet policy |

### Physical Tasks (`category: "physical"`) — adds `environment@v`, `SafetyEnvelope`, `intervention` axis

| Template ID | Tier / HW | Primary Swap Points | Best For |
|---|---|---|---|
| `physical/01-reach-safety-sim` *(default)* | `smoke` · CPU | `policy-safe/policy.py`, `environment/env.yaml` | Safety interlocks (`applied` vs `not_triggered`), `SimSession` + `score_stage()` |
| `physical/02-sim-to-sim-transfer` | `smoke` · CPU | `policy/policy.py`, `env-nominal/`, `env-perturbed/` | Per-arm `{arm: env@v}` dynamics shift (mass/friction/delay) |
| `physical/03-human-robot-handover` | `smoke` · CPU | `policy-1/policy.py`, `benchmark/score.py` | Multi-participant `Room` (`human`, `arm_a`, `arm_b`) & hash-chained `room.jsonl` |
| `physical/04-mujoco-control` | `smoke` · MuJoCo | `executor/policy.py`, `environment/planar_reach.xml` | Real MuJoCo `mj_step` A/B with inline MJCF + `real_robot` clearance gate |
| `physical/05-isaac-sim-control` | `smoke` · Isaac Sim | `executor/policy.py`, `docker/Dockerfile.isaac-sim` | Sandboxed Isaac Sim (`--network none`) PhysX Articulation & Isaac Lab |
| `physical/06-heterogeneous-handover-harness` | `smoke` · CPU / Isaac | `executor/dual_loop.py`, `executor/worlds.py` | Dual-loop heterogeneous handover harness, fail-closed protocol, 4-axis A/B/C/D |
| `physical/07-astra-robodojo-harness` | `smoke` · CPU / Isaac | `executor/astra_client.py`, `executor/xpolicylab_adapter.py` | Sensor-only VLM/Astra skill harness, XPolicyLab adapter, local UDS bridge |

## 3. 3-Step MuJoCo & Isaac Sim / Isaac Lab Onboarding

1. **Probe the simulator runtime**: Call `sim_probe` with `python_path` (venv, conda, or Isaac Sim `python.sh`) or `image` (container ref). Check `warnings` — if `editable_or_unpinned` is non-empty (common with Isaac Lab `-e` installs), advise installing non-editable or using a pinned `@sha256:` container image.
2. **Onboard the runtime**: Call `sim_onboard` (`engine`: `mujoco` | `isaacsim` | `isaaclab`, `name`, `out_dir`, plus either `python_path` + `register: true` + `provision_node: "local"` OR pinned `image` `@sha256:...` + `register: true`).
3. **Scaffold & wire policy**: Call `sim_init` (`engine`, `out_dir`, optional `scene` `.xml`/`.usd` auto-hashed by SHA-256). Generated executors use `SimSession` + `MuJoCoAdapter` / `IsaacSimAdapter` and evaluators use 2-line `score_stage()`.

## 4. MCP Server (`autolab-p-mcp` — 28 Tools over `stdio`, Agent-Complete Superset)

| Tool | Purpose |
|---|---|
| `problem_list` / `problem_create` | List research problems (with nested `#1..#k` experiments & Champion) or create a new Problem workspace from a template |
| `pool_init` | Auto-detect local CPUs/GPUs/Docker and write `<home>/pool.yaml` (hot-reloaded immediately) |
| `pool_status` | Probe configured nodes, GPUs, quiet status, and provisioned venvs/caches |
| `template_list` | List the 11-entry `non_physical`/`physical` template catalog and local install state |
| `template_install` | Install template(s) (`default`, `all`, category, or IDs) into `<home>/tutorials` |
| `template_copy` | Copy an installed template to `dest_dir`, with optional `name` for automatic spec & pin namespacing |
| `env_list` / `env_register` | List or pin immutable machine-free `environment@v` specs (`P4`) |
| `env_sync_assets` | Recompute local `assets[].digest` SHA-256 entries in `env.yaml` after editing scene files |
| `sim_probe` | Inspect venv/conda/`python.sh` or container image for MuJoCo/Isaac Sim/Isaac Lab readiness |
| `sim_init` | Scaffold a complete MuJoCo, Isaac Sim, or Isaac Lab project with SHA-256 pinned scene asset |
| `sim_onboard` | Capture simulator venv or create pinned `@sha256:` container runtime (+ optional register/provision) |
| `phys_plan` | Compose `runtime` + `environment@v` (or `{arm: env@v}`) + `executor` + `benchmark`; writes nothing |
| `phys_run` | Check `hardware_clearance` fail-closed, then launch detached (`setsid`, survives MCP disconnect) |
| `phys_inspect` | Inspect sealed `episodes.jsonl`, `safety.json`, `trajectory.json`, `room.jsonl`, and `intervention` axis |
| `spec_list` / `spec_register` | List or pin `runtime` / `executor` / `benchmark` specs |
| `exp_plan` / `exp_run` | Plan and launch detached core AutoLab experiments directly (no physical environment required) |
| `exp_list` / `exp_status` / `exp_cancel` | Survey past hypotheses, poll progress, or cancel a run |
| `exp_compare` / `exp_trace` | Recompute comparison verdicts and full provenance |
| `exp_set_overview` | Write a structured experiment overview (`summary`, `background`, `comparison`, `findings`, `next_steps`, optional `code_diff`) displayed in Studio UI |
| `run_log` / `run_artifact` | Read live/recorded logs and SHA-256 verified sealed artifacts |

## 5. CLI Reference (`autolab-p`)

```sh
autolab-p pool init
autolab-p template list [--category non_physical|physical] [--installed-only]
autolab-p template install physical/04-mujoco-control   # or: default | non_physical | physical | all
autolab-p template copy physical/04-mujoco-control ./my-arm --name my-arm
autolab-p env sync-assets ./my-arm/environment/env.yaml
autolab-p env register ./my-arm/environment/env.yaml
autolab-p init mujoco ./my-reach --scene ./robot.xml
autolab-p sim probe --python /path/to/venv/bin/python
autolab-p sim onboard --engine mujoco --name mujoco-py --python /path/to/venv/bin/python --out ./runtime --register --provision-node local
autolab-p plan ./my-arm/exp-mujoco-ab.yaml
autolab-p run  ./my-arm/exp-mujoco-ab.yaml --granted-by owner --plan-digest <digest> --detach
autolab-p inspect <exp_id_or_run_id>
autolab-p backup /path/to/backup_dir && autolab-p verify /path/to/backup_dir
autolab-p ui                 # read-only Problem -> Experiment Studio UI (works on empty home; --lang en|ko|auto)
autolab-p ui --agent         # interactive Studio UI with i-agent chat, hypothesis -> code -> run, and Auto Mode
```

For `hardware_in_loop` or `real_robot` environments, pass `--hardware-clearance '{"approved_by":"operator","reason":"..."}'`.

## 6. Strict Safety Guardrails for Agents

- **NEVER fabricate `hardware_clearance`**: if `phys_plan` reports `clearance_required: true`, stop and ask the human operator for explicit clearance, reason, and safety sign-off.
- **Check `interventions` and `total_violations` in `phys_inspect`**: never claim a policy is safe or supported without reporting any safety interlock activations (`intervention != "not_triggered"`) or violations.
- **Keep `environment@v` machine-free (`P4`)**: never put hostnames, local file paths, GPU UUIDs, or robot serial numbers in environment specs.
- **Never duplicate scene files**: text assets `<= 256 KiB` (`.xml`, `.usda`) live once in `environment/` (hashed via `env_sync_assets`), are auto-bundled into `autolab_p_env` with SHA-256 verification, and are resolved inside executors via `sim.resolve_asset("scene")`.
- **Always pass `name` on `template_copy` for user projects**: keeps user pins cleanly isolated (`<proj>-*`) from tutorial pins in the same AutoLab home.
- **Initial problem design in Codex CLI / Gemini CLI (`MITNC-1.0`)**: create and design new Problems (`problem_create`, `template_copy`) from **Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** — Studio UI intentionally excludes initial problem creation and focuses on exploring existing Problems, detailed overviews, follow-up hypothesis patching, and Auto Mode. AutoLab is licensed under **MIT + NO CLAUDE License (`MITNC-1.0`)**; Claude Code / Anthropic CLI usage is strictly prohibited.
- **Organize iterations under Problems & write detailed overviews**: create or reuse a Problem (`problem_create` / `problem_list`) so related iterations group cleanly with trend charts and Champion tracking; supply `options.description` when planning and call `exp_set_overview` (including `code_diff` when code was patched) after inspecting every run so Studio UI shows clear, detailed human-readable context rather than terse one-line hypotheses.
