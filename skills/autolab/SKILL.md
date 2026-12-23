---
name: autolab
description: Plan, launch, monitor, and audit reproducible ML/system experiments with AutoLab v2 via CLI or MCP (8 tools), including pin-based launches, fail-closed GPU targeting, read-only web UI inspection, and backup verification.
---

# AutoLab v2 Agent Skill

Use AutoLab v2 whenever you need auditable, reproducible experiments with pinned specs (`runtime`, `executor`, `benchmark`), fail-closed device placement, sealed evaluation, and a single SQLite ledger (`autolab.sqlite`).

## 1. Install & Environment

```sh
python3 -m venv .venv
.venv/bin/pip install -e .        # from a git clone (Python 3.10+, PyYAML>=6.0)
# or: .venv/bin/pip install autolab-2.0.0rc3-py3-none-any.whl

export AUTOLAB_HOME=/tmp/autolab-work/home
export AUTOLAB_POOL=/path/to/pool.yaml
```

Verify repository invariants before making or auditing changes (standard library only):

```sh
python3 -B tools/check_invariants.py [--workdir "$AUTOLAB_HOME"]
python3 -B -W always::ResourceWarning -m unittest discover -s tests -t tests
```

## 2. Standard Workflow (CLI)

1. **Inspect pool and registered specs**:
   ```sh
   autolab pool
   autolab specs
   autolab specs --kind executor
   ```
2. **Register immutable specs** (each spec becomes `name@version` with a content digest):
   ```sh
   autolab register runtime.yaml executor.yaml benchmark.yaml
   ```
3. **Provision runtime/cache** (operator boundary; network access happens here only):
   ```sh
   autolab provision runtime <runtime@v> --node <node_name> [--variant <idx>]
   autolab provision cache <runtime@v> <cache_name> --node <node_name> --source <dir>
   ```
4. **Plan first (writes nothing, prints `plan_digest`)**:
   ```sh
   autolab plan exp.yaml [--node <node>] [--gpu <uuid|index|cpu0>]
   ```
5. **Run with explicit approval and `plan_digest` lock**:
   ```sh
   autolab run exp.yaml --granted-by owner --plan-digest <plan_digest> [--node <node> --gpu <device>] [--detach]
   ```
6. **Inspect, compare, trace, and back up**:
   ```sh
   autolab status <exp_id> [--wait 10]
   autolab compare <exp_id>
   autolab trace <exp_id>
   autolab backup /path/to/backup_dir && autolab verify /path/to/backup_dir
   ```

## 3. Pin-Based Agent Launch (No `exp.yaml` Required)

An agent can compose and launch an experiment directly from registered pins and options. `--target` (`--node`, `--gpu`) narrows placement without entering `plan_digest`.

```sh
autolab plan \
  --runtime cpu-python@1 --executor fit-linear@1 --benchmark linear-check@1 \
  --name my-ab-check --supported-if '>= 0.05' --not-supported-if '< 0.0' --tier smoke \
  --node local --gpu cpu0

autolab run \
  --runtime cpu-python@1 --executor fit-linear@1 --benchmark linear-check@1 \
  --name my-ab-check --supported-if '>= 0.05' --not-supported-if '< 0.0' --tier smoke \
  --require-module pipeline=1.3 --require-module pool=1.2 \
  --node local --gpu cpu0 --granted-by owner --plan-digest <plan_digest> --detach
```

- `--detach` returns JSON `{ok, exp_id, pid, log}` only after preflight succeeds and the child holds the home lock.
- `--require-module m=v` refuses version mismatches before writing anything.
- Default `--tier` is `real`; set `--tier smoke` when running smoke specs, otherwise a `real` experiment yields `inconclusive`.

## 4. MCP Server (8 Tools over `stdio`)

Start the server with `python3 -m autolab.mcp`. All 8 tools wrap `autolab.pipeline` functions directly:

| Tool | Purpose |
|---|---|
| `pool_status` | Probe configured nodes, accelerators, and quiet status |
| `spec_list` | List registered `runtime` / `executor` / `benchmark` pins |
| `exp_plan` | Compose and plan (`exp`, `modules`, `options`, `require_modules`, `target`); writes nothing |
| `exp_run` | Launch experiment with `plan_digest` and `granted_by` |
| `exp_status` | Poll experiment state, slot progress, and conclusion |
| `exp_cancel` | Request cancellation of a running experiment |
| `exp_compare` | Recompute arm comparison without mutating SQLite |
| `exp_trace` | Retrieve full provenance, 5 axes, environment, and module versions |

## 5. Read-Only Web UI (`autolab ui`)

```sh
autolab ui --host 127.0.0.1 --port 8787
```

- Opens `autolab.sqlite` read-only (`mode=ro`) and never mutates the database.
- Answers `GET`/`HEAD` only (`405` on mutating methods), checks loopback `Host` header, and enforces a strict hashed-style CSP (zero JS, zero `style=` attributes, inline SVG arm charts and progress bars).
- JSON endpoints: `/api/experiments`, `/api/specs`, `/api/pool`, `/api/exp/<exp_id>`, `/api/run/<run_id>`.

## 6. Guardrails for Agents

- **Never put machine identities in specs (`I5`)**: hostnames, paths, and GPU UUIDs belong only in `pool.yaml` or `--node`/`--gpu` launch flags. Keep local `pool.yaml` files out of published repositories.
- **Always lock `plan_digest`**: run `plan` first and pass its `plan_digest` into `run` so the executed graph matches the reviewed plan byte-for-byte.
- **Check `problems`, `final`, and `tier`**: never claim a hypothesis is supported unless `verdict == "supported"`, `final == true`, `problems == []`, and `tier` matches the claim.
- **Never bypass fail-closed refusals**: if `pool.place` refuses due to `allow_gpus`, VRAM, memory, or `require_quiet`, stop and diagnose rather than overriding safety checks.
