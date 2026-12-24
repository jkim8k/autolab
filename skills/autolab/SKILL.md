---
name: autolab
description: Set up and run autonomous, reproducible AI and systems research loops with AutoLab via MCP (10 tools) or CLI — including automatic first-time pool.yaml creation, registering new spec variants, parallel multi-GPU launches, sealed evaluation, read-only web UI inspection, and backup verification.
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

## 2. MCP Server (Primary Agent Interface — 10 Tools over `stdio`)

`install.sh` registers `autolab-mcp --caller owner` in Claude Code (user scope). AutoLab defaults to `~/.local/share/autolab` and hot-loads `~/.local/share/autolab/pool.yaml` (override with `--home`/`AUTOLAB_HOME` or `--pool`/`AUTOLAB_POOL`). All 10 tools wrap `autolab.pipeline` directly:

| Tool | Purpose |
|---|---|
| `pool_status` | Probe configured nodes, accelerators, and quiet status |
| `spec_list` | List registered `runtime` / `executor` / `benchmark` pins |
| `spec_register` | Validate and pin new immutable `runtime` / `executor` / `benchmark` spec files |
| `exp_list` | List past and running experiments (filterable by `state`, `verdict`, `limit`) |
| `exp_plan` | Assemble and plan (`exp`, `modules`, `options`, `require_modules`, `target`); writes nothing |
| `exp_run` | Launch an approved plan (`plan_digest`) in background; independent experiments run in parallel across GPUs |
| `exp_status` | Poll experiment state, slot progress, and conclusion (`wait_seconds` optional) |
| `exp_cancel` | Request cancellation of a running experiment or run |
| `exp_compare` | Recompute arm comparison without mutating SQLite (`record_conclusion` optional) |
| `exp_trace` | Retrieve full provenance, 5 axes, environment, and module versions |

## 3. Autonomous Research Loop (Natural-Language Workflow)

1. **Survey state & prior evidence**: Call `pool_status`, `exp_list`, and `spec_list`. If `no_pool`, run Section 1 first.
2. **Analyze & formulate the next hypothesis**: Inspect prior results with `exp_compare` / `exp_trace`. If a new method or variant is needed, author a new versioned executor (or benchmark) spec without modifying previous versions, and pin it via `spec_register`.
3. **Assemble & plan (zero side effects)**: Call `exp_plan` combining pinned `runtime`, `executor`, and `benchmark` with `options` (`params`, `seeds`, `supported_if`, `not_supported_if`, `tier`) and an optional `target` (`{node, gpu}`). Present the `plan_digest`, slots, timeout limits, and target device to the user.
4. **Launch across idle GPUs in parallel**: After approval, call `exp_run` passing the exact `plan_digest`. Multiple distinct experiments can be launched concurrently on different GPUs/nodes; AutoLab locks each experiment and each device independently.
5. **Verify & iterate**: Poll `exp_status`, inspect `exp_compare` and `exp_trace`, check `verdict`, `final`, `problems`, and `tier`, and propose the next hypothesis grounded in the verified evidence.

## 4. CLI Reference (Provisioning, Backup, Listing, and Pin Launches)

Offline runtime/cache provisioning, backup/verify, and web UI are operator/CLI operations (spec registration and experiment listing are also available via CLI):

1. **Register specs & list experiments**:
   ```sh
   autolab register runtime.yaml executor.yaml benchmark.yaml
   autolab list [--state done] [--verdict supported] [--limit 20]
   ```
2. **Provision runtime/cache** (operator boundary; network access happens here only):
   ```sh
   autolab provision runtime <runtime@v> --node <node_name> [--variant <idx>]
   autolab provision cache <runtime@v> <cache_name> --node <node_name> --from <dir>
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
     --require-module pipeline=1.4 --require-module pool=1.2 \
     --node local --gpu cpu0 --granted-by owner --plan-digest <plan_digest> --detach
   ```
   - `--detach` returns JSON `{exp_id, plan_digest, pid, target, modules, log, started}` only after preflight succeeds and the child holds the experiment lock.
   - `--require-module m=v` refuses version mismatches before writing anything.
   - Default `--tier` is `real`; set `--tier smoke` when running smoke specs, otherwise a `real` experiment yields `inconclusive`.
6. **Inspect, compare, trace, and back up**:
   ```sh
   autolab status <exp_id> [--wait 10]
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
- JSON endpoints: `/api/experiments`, `/api/specs`, `/api/pool`, `/api/exp/<exp_id>`, `/api/run/<run_id>`.

## 6. Development & Invariant Checks

From a repository checkout:

```sh
python3 -B tools/check_invariants.py [--workdir "$AUTOLAB_HOME"]
python3 -B -W always::ResourceWarning -m unittest discover -s tests -t tests
```

## 7. Guardrails for Agents

- **Never put machine identities in specs (`I5`)**: hostnames, paths, and GPU UUIDs belong only in `pool.yaml` or `--node`/`--gpu` launch flags. Keep local `pool.yaml` files out of published repositories.
- **Always lock `plan_digest`**: run `plan` (`exp_plan`) first and pass its `plan_digest` into `run` (`exp_run`) so the executed graph matches the reviewed plan byte-for-byte.
- **Check `problems`, `final`, and `tier`**: never claim a hypothesis is supported unless `verdict == "supported"`, `final == true`, `problems == []`, and `tier` matches the claim.
- **Never bypass fail-closed refusals**: if `pool.place` refuses due to `allow_gpus`, VRAM, memory, or `require_quiet`, stop and diagnose rather than overriding safety checks.
