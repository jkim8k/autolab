---
name: autolab-p
description: Set up and run autonomous AI, systems, and Physical AI experiments with AutoLab-P via MCP (20 tools, complete core+physical superset) or CLI — including 3-step MuJoCo & Isaac Sim / Isaac Lab onboarding, versioned environment@v specs, hard safety envelopes, approved --network none UDS bridges, environments-aware backup/verify, and sealed rollout inspection.
---

# AutoLab-P Agent Skill

Use AutoLab-P for Physical AI, robotics, and embodied control experiments where **environment (`environment@v`)**, **runtime (`runtime@v`)**, **policy (`executor@v`)**, and **benchmark (`benchmark@v`)** stay cleanly separated, safety interlocks are enforced and logged on AutoLab's `intervention` axis, and every rollout is sealed in AutoLab's SQLite ledger.

## 1. First-Time Setup & Bundled Tutorials

- If `pool_status` returns `no_pool`, automatically inspect hardware (`uname -sm`, `nvidia-smi -L`, disk space) and create `~/.local/share/autolab/pool.yaml` (using `autolab.pool.v1` with `require_quiet: {gpu_processes: none}` on GPUs). AutoLab hot-loads it immediately with no MCP restart.
- `install.sh` installs **1 default starter template** (`physical/01-reach-safety-sim`) plus the lightweight index guides under `~/.local/share/autolab/tutorials/` (pass `--tutorials all|non_physical|physical|none|<id,...>` or `AUTOLAB_TUTORIALS=...` to select at install time). Browse all 11 templates and install more on demand anytime with `autolab-p template list`, `autolab-p template install <id|non_physical|physical|all>`, and `autolab-p template copy <id> <dest>`.

## 2. 3-Step MuJoCo & Isaac Sim / Isaac Lab Onboarding

1. **Probe the simulator runtime**: Call `sim_probe` with `python_path` (venv, conda, or Isaac Sim `python.sh`) or `image` (container ref). Check `warnings` — if `editable_or_unpinned` is non-empty (common with Isaac Lab `-e` installs), advise installing non-editable or using a pinned container `@sha256:` image.
2. **Onboard the runtime**: Call `sim_onboard` (`engine`: `mujoco` | `isaacsim` | `isaaclab`, `name`, `out_dir`, plus either `python_path` + `register: true` + `provision_node: "local"` OR pinned `image` `@sha256:...` + `register: true`).
3. **Scaffold & wire policy**: Call `sim_init` (`engine`, `out_dir`, optional `scene` `.xml`/`.usd` auto-hashed by SHA-256). Generated executors use `SimSession` + `MuJoCoAdapter` / `IsaacSimAdapter` (~10–25 lines) and evaluators use 2-line `score_stage()`.

## 3. MCP Server (`autolab-p-mcp` — 20 Tools over `stdio`, Core + Physical Superset)

| Tool | Purpose |
|---|---|
| `sim_probe` | Inspect venv/conda/`python.sh` or container image for MuJoCo/Isaac Sim/Isaac Lab readiness & `-e` warnings |
| `sim_init` | Scaffold a complete MuJoCo, Isaac Sim, or Isaac Lab project with SHA-256 pinned scene asset |
| `sim_onboard` | Capture simulator venv or create pinned `@sha256:` container runtime (+ optional register/provision) |
| `env_list` / `env_register` | List or pin immutable machine-free `environment@v` specs (`P4`) |
| `phys_plan` | Compose `runtime` + `environment@v` (or `{arm: env@v}`) + `executor` + `benchmark`; writes nothing |
| `phys_run` | Check `hardware_clearance` fail-closed, then launch detached (`setsid`, survives MCP disconnect) |
| `phys_inspect` | Inspect sealed `episodes.jsonl`, `safety.json`, `trajectory.json`, `room.jsonl`, and `intervention` axis |
| `exp_plan` / `exp_run` | Plan and launch detached core AutoLab experiments directly (no physical environment required) |
| `pool_status` | Probe configured nodes, GPUs, quiet status, and provisioned venvs/caches |
| `spec_list` / `spec_register` | List or pin `runtime` / `executor` / `benchmark` specs |
| `exp_list` / `exp_status` / `exp_cancel` | Survey past hypotheses, poll progress, or cancel a run |
| `exp_compare` / `exp_trace` | Recompute comparison verdicts and full provenance |
| `run_log` / `run_artifact` | Read live/recorded logs and SHA-256 verified sealed artifacts |

## 4. Physical AI Autonomous Research Loop

1. **Survey state**: Call `pool_status`, `env_list`, `spec_list`, and `exp_list` (and `sim_probe` when onboarding a simulator).
2. **Design & pin**: Keep `benchmark@v` untouched; iterate on `executor@v+1` (policy) or `environment@v+1` (dynamics/randomization/safety envelope) via `spec_register` / `env_register`.
3. **Plan first**: Call `phys_plan` passing `environment` (`"env@v"` or `{arm: "env@v"}` for Sim-to-Sim `ab`), verify `plan_digest`, `clearance_required`, and device placement.
4. **Launch safely**: Obtain explicit user approval. For `hardware_in_loop` or `real_robot` environments (`clearance_required == true`), obtain explicit human operator clearance (`{approved_by, reason, ticket?, expires_at?}`) before calling `phys_run`.
5. **Inspect physical evidence**: Poll `exp_status`, then call `exp_compare`, `phys_inspect`, `run_log`, and `run_artifact` (`trajectory.svg`, `safety.json`, `episodes.jsonl`, `room.jsonl`) before proposing the next iteration.

## 5. CLI Reference (`autolab-p`)

```sh
autolab-p template list [--category non_physical|physical] [--installed-only]
autolab-p template install physical/04-mujoco-control   # or: non_physical | physical | all
autolab-p template copy physical/04-mujoco-control ./my-mujoco-robot
autolab-p init mujoco ./my-reach --scene ./robot.xml
autolab-p sim probe --python /path/to/venv/bin/python
autolab-p sim onboard --engine mujoco --name mujoco-py --python /path/to/venv/bin/python --out ./runtime --register --provision-node local
autolab-p env register path/to/env.yaml
autolab-p plan exp.yaml --env planar-reach@1
autolab-p run exp.yaml --env planar-reach@1 --granted-by owner --plan-digest <digest> --detach
autolab-p inspect <exp_id_or_run_id>
autolab-p backup /path/to/backup_dir && autolab-p verify /path/to/backup_dir
autolab-p ui    # read-only web dashboard showing 5 axes (including intervention) & sealed artifacts
```

For `hardware_in_loop` or `real_robot` environments, pass `--hardware-clearance '{"approved_by":"operator","reason":"..."}'`.

## 6. Strict Safety Guardrails for Agents

- **NEVER fabricate `hardware_clearance`**: if `phys_plan` reports `clearance_required: true`, stop and ask the human operator for explicit clearance, reason, and safety sign-off.
- **Check `interventions` and `total_violations` in `phys_inspect`**: never claim a policy is safe or supported without reporting any safety interlock activations (`intervention != "not_triggered"`) or violations.
- **Keep `environment@v` machine-free (`P4`)**: never put hostnames, local file paths, GPU UUIDs, or robot serial numbers in environment specs.
- **Executor contract**: any executor bound to an `environment@v` must declare `params.autolab_p_env: {type: string, default: ""}` and use `SimSession.from_env()` (text environment assets `<= 256 KiB` such as MJCF `.xml` or `.usda` are auto-bundled with SHA-256 verification into `autolab_p_env` and resolved via `sim.resolve_asset("scene")` — never duplicate scene files inside `executor/`).
