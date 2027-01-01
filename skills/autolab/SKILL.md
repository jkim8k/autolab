---
name: autolab
description: Set up and run autonomous, reproducible AI and systems research loops with AutoLab via MCP (12 tools) or CLI — including automatic first-time pool.yaml creation, bundled tutorials, registering new spec variants, parallel detached multi-GPU launches, live/recorded log and artifact inspection, read-only web UI, and backup verification.
---

# AutoLab Agent Skill

Use AutoLab to run consistent, auditable, multi-iteration research experiments where `runtime`, `executor`, and `benchmark` stay cleanly separated, can be assembled on demand onto different idle GPUs in parallel, and produce tamper-evident verdicts in one SQLite ledger (`autolab.sqlite`).

## 1. First-Time Setup (Auto-Create `pool.yaml`)

When `pool_status` returns `no_pool`, or when the user asks to set up AutoLab on a machine, **create `~/.local/share/autolab/pool.yaml` automatically** (or `$AUTOLAB_HOME/pool.yaml` if `AUTOLAB_HOME` is set):

1. **Inspect hardware read-only**:
   - Check OS/arch (`uname -sm`), disk space (`df -h ~ /tmp`), and NVIDIA GPUs if available (`nvidia-smi -L`).
2. **Confirm preferences only when ambiguous**:
   - On a CPU-only machine, proceed directly with `accelerators: [cpu]`.
   - On a multi-GPU machine (or if the user mentions shared GPUs or SSH nodes), ask which GPU UUID(s) to place in `allow_gpus` and whether to add any SSH nodes. Always default to `require_quiet: {gpu_processes: none}` on GPU nodes so runs never collide with occupied GPUs.
3. **Write `~/.local/share/autolab/pool.yaml`** using the `autolab.pool.v1` schema:
   ```yaml
   schema: autolab.pool.v1
   name: local-lab
   version: "1"
   nodes:
     - name: local
       transport: local
       accelerators: [cpu, nvidia]        # use [cpu] if no NVIDIA GPU
       runtimes: [host]
       allow_gpus: [GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx]  # omit on CPU-only
       root: /path/to/scratch/autolab-node
       require_quiet: {gpu_processes: none}                    # omit on CPU-only
   approval:
     default: owner
   ```
   - Never commit or publish local `pool.yaml` files (they hold machine paths and GPU UUIDs).
4. **Verify immediately (no MCP restart required)**:
   - Call `pool_status` right after writing `pool.yaml`. AutoLab hot-loads `pool.yaml` automatically; report the detected CPUs/GPUs and quiet status to the user.

### One-Line Reinstall / Bootstrap (if not installed yet)

```sh
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash
```

## 2. MCP Server (Primary Agent Interface — 12 Tools over `stdio`)

`install.sh` registers both `autolab-p-mcp --caller owner` (43 tools, a complete superset of the 12 core tools below including one-shot `setup_problem`, atomic `problem_observe` with optional `include_sources=false`, `candidate_stage`/`candidate_run`, `exp_review`, `exp_failures`, `replay_check`, `message_trace`, `decision_list`/`decision_draft`, `research_resume`, `results_import`/`project_check`, `robodojo_check`/`robodojo_parity`, `problem_list`/`problem_create`, `exp_plan`/`exp_run`, `exp_set_overview`, `pool_init`, `template_*`, and `env_sync_assets`) and `autolab-chimera-mcp --caller owner` (12 tools for recombination, `chimera_brief`, and `chimera_verify`) in **OpenAI Codex CLI (`codex`)** and **Google Gemini CLI (`gemini`)** using `--` argument separators with non-fatal fallbacks (Claude Code is prohibited under `LicenseRef-MITNC-1.0`), automatically runs `autolab-p pool init`, and installs 3 default templates (`starters/03-reach-safety-sim` + `benchmarks/01-swe-agent-harness` + `benchmarks/05-astra-robodojo-isaac-bench`) plus the 50/50 index guides into `~/.local/share/autolab/tutorials/` (install any other templates on demand via `autolab-p template install <id|starters|benchmarks|all>`). Standalone `autolab-mcp` remains available for core-only setups. AutoLab defaults to `~/.local/share/autolab` and hot-loads `~/.local/share/autolab/pool.yaml` (override with `--home`/`AUTOLAB_HOME` or `--pool`/`AUTOLAB_POOL`). All 12 tools wrap `autolab.pipeline` directly:

| Tool | Purpose |
|---|---|
| `pool_status` | Probe configured nodes, accelerators, and quiet status |
| `spec_list` | List registered `runtime` / `executor` / `benchmark` pins |
| `spec_register` | Validate and pin new immutable `runtime` / `executor` / `benchmark` spec files |
| `exp_list` | List past and running experiments (filterable by `state`, `verdict`, `limit`) |
| `exp_plan` | Assemble and plan (`exp`, `modules`, `options`, `require_modules`, `target`); writes nothing |
| `exp_run` | Launch an approved plan (`plan_digest`) in an independent detached session (`setsid`, survives MCP exit); distinct experiments run in parallel across GPUs |
| `exp_status` | Poll experiment state, slot progress, and conclusion (`wait_seconds` optional) |
| `exp_cancel` | Request cancellation of a running experiment or run |
| `exp_compare` | Recompute arm comparison without mutating SQLite (`record_conclusion` optional) |
| `exp_trace` | Retrieve full provenance, 5 axes, environment, and module versions |
| `run_log` | Read-only log tail of a run (live `job.log` while running, ledger `log_tail` after exit) plus exit status and 5 axes |
| `run_artifact` | List sealed outputs of a run (omit `path`) or read one SHA-256 verified artifact by exact manifest path |

## 3. Autonomous Research Loop (Natural-Language Workflow)

1. **Survey state & prior evidence**: Call `pool_status`, `exp_list`, and `spec_list`. If `no_pool`, run Section 1 first (or call `autolab-p setup benchmarks/01-swe-agent-harness --run-baseline` for one-shot setup). For quick demos or starting a new project without cloning the repo, use `~/.local/share/autolab/tutorials/starters/` or `benchmarks/` (e.g., `autolab-p template copy starters/01-linear-ab ./my-project`).
2. **Analyze & formulate the next hypothesis**: Inspect prior results with `exp_compare`, `exp_trace`, `run_log`, and `run_artifact`. If a new method or variant is needed, author a new versioned executor (or benchmark) spec without modifying previous versions, and pin it via `spec_register`.
3. **Assemble & plan (zero side effects)**: Call `exp_plan` combining pinned `runtime`, `executor`, and `benchmark` with `options` (`design` `ab`/`before_after`/`single`, `params`, `arm_params`, `seeds`, `supported_if`, `not_supported_if`, `tier`) — or override `options` directly on top of an existing `exp` file — plus an optional `target` (`{node, gpu}`). For `single` baseline measurements, `executor` and thresholds are optional (`verdict: "measured"`). Present the `plan_digest`, slots, timeout limits, and target device to the user.
4. **Launch across idle GPUs in parallel**: After approval, call `exp_run` passing the exact `plan_digest`. Each launch runs in an independent `setsid` controller process that survives Codex CLI / Gemini CLI disconnects; multiple distinct experiments run concurrently on different GPUs/nodes.
5. **Verify & iterate**: Poll `exp_status`, tail progress with `run_log`, inspect `exp_compare`, `exp_trace`, and `run_artifact`, check `verdict`, `final`, `problems`, and `tier`, and propose the next hypothesis grounded in verified evidence.

## 4. CLI Reference (Provisioning, Backup, Listing, and Pin Launches)

Offline runtime/cache provisioning, backup/verify, and web UI are operator/CLI operations (spec registration and experiment listing are also available via CLI):

1. **Register specs & list experiments**:
   ```sh
   autolab register runtime.yaml executor.yaml benchmark.yaml
   autolab list [--state done] [--verdict supported] [--limit 20]
   ```
2. **Fast capture & provisioning (operator boundary; network access happens here only)**:
   ```sh
   # Capture an existing Python venv or local model folder into machine-free pinned specs
   autolab capture runtime --name my-rt --python /path/to/venv/bin/python --accelerator nvidia --out ./rt
   autolab capture cache --name my-model --ref org/model --from /path/to/model_dir --out ./rt/cache.json

   # Provision from offline pip_index OR adopt an existing verified venv (re-checked via freeze_digest at launch)
   autolab provision runtime <runtime@v> --node <node_name> [--variant <idx>] [--from-python /path/to/venv/bin/python]
   autolab provision cache <runtime@v> <cache_name> --node <node_name> --from <dir> [--skip-hidden]
   ```
3. **Plan first (writes nothing, prints `plan_digest`)**:
   ```sh
   autolab plan exp.yaml [--node <node>] [--gpu <uuid|index|cpu0>]
   ```
4. **Run with explicit approval and `plan_digest` lock**:
   ```sh
   autolab run exp.yaml --granted-by owner --plan-digest <plan_digest> [--node <node> --gpu <device>] [--detach]
   ```
5. **Pin-based launch (no `exp.yaml` required)**:
   ```sh
   autolab plan \
     --runtime cpu-python@1 --executor fit-linear@1 --benchmark linear-check@1 \
     --name my-ab-check --supported-if '>= 0.05' --not-supported-if '< 0.0' --tier smoke \
     --node local --gpu cpu0

   autolab run \
     --runtime cpu-python@1 --executor fit-linear@1 --benchmark linear-check@1 \
     --name my-ab-check --supported-if '>= 0.05' --not-supported-if '< 0.0' --tier smoke \
     --require-module pipeline=1.7 --require-module pool=1.2 \
     --node local --gpu cpu0 --granted-by owner --plan-digest <plan_digest> --detach
   ```
   - `--detach` returns JSON `{exp_id, plan_digest, pid, target, modules, log, started}` only after preflight succeeds and the child holds the experiment lock.
   - `--require-module m=v` refuses version mismatches before writing anything.
   - Default `--tier` is `real`; set `--tier smoke` when running smoke specs, otherwise a `real` experiment yields `inconclusive`.
6. **Inspect logs, sealed artifacts, compare, trace, and back up**:
   ```sh
   autolab status <exp_id> [--wait 10]
   autolab log <run_id> [--tail 16384]
   autolab artifact <run_id> [path] [--max-bytes 32768]
   autolab compare <exp_id>
   autolab trace <exp_id>
   autolab backup /path/to/backup_dir && autolab verify /path/to/backup_dir
   ```

## 5. Read-Only Web UI (`autolab ui`)

```sh
autolab ui --host 127.0.0.1 --port 8787
```

- Opens `autolab.sqlite` read-only (`mode=ro`) and never mutates the database.
- Answers `GET`/`HEAD` only (`405` on mutating methods), checks loopback `Host` header, and enforces a strict hashed-style CSP (zero JS, zero `style=` attributes, inline SVG arm charts and progress bars).
- Views: `/` (Experiments leaderboard & filters), `/pool` (Compute Pool), `/specs` (Registered Specs), `/exp/<exp_id>`, and `/run/<run_id>` (live/ledger logs & SHA-256 verified sealed artifacts).
- JSON endpoints: `/api/experiments`, `/api/pool`, `/api/specs`, `/api/exp/<exp_id>`, `/api/run/<run_id>`, `/api/run/<run_id>/log`, `/api/run/<run_id>/artifact`.

## 6. Development & Invariant Checks

From a repository checkout:

```sh
python3 -B tools/check_invariants.py [--workdir "$AUTOLAB_HOME"]
python3 -B -W error::ResourceWarning -m unittest discover -s tests -t tests
```

## 7. Guardrails for Agents

- **Never put machine identities in specs (`I5`)**: hostnames, paths, and GPU UUIDs belong only in `pool.yaml` or `--node`/`--gpu` launch flags. Keep local `pool.yaml` files out of published repositories.
- **Always lock `plan_digest`**: run `plan` (`exp_plan`) first and pass its `plan_digest` into `run` (`exp_run`) so the executed graph matches the reviewed plan byte-for-byte.
- **Check `problems`, `final`, and `tier`**: never claim a hypothesis is supported unless `verdict == "supported"`, `final == true`, `problems == []`, and `tier` matches the claim.
- **Never bypass fail-closed refusals**: if `pool.place` refuses due to `allow_gpus`, VRAM, memory, or `require_quiet`, stop and diagnose rather than overriding safety checks.
