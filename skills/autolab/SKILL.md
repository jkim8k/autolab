---
name: autolab
description: Plan, launch, monitor, and audit reproducible AI and systems experiments with AutoLab via MCP (8 tools) or CLI, including pin-based launches, fail-closed GPU targeting, read-only web UI inspection, and backup verification.
---

# AutoLab Agent Skill

Use AutoLab whenever you need auditable, reproducible experiments with pinned specs (`runtime`, `executor`, `benchmark`), fail-closed device placement, sealed evaluation, and a single SQLite ledger (`autolab.sqlite`).

## 1. One-Line Install & Claude Code Connection

Install the `autolab` and `autolab-mcp` commands (Python 3.10+, only `PyYAML>=6.0`):

```sh
uv tool install git+https://github.com/jkim8k/autolab.git
# or: pip install git+https://github.com/jkim8k/autolab.git
```

Connect the MCP server to Claude Code:

```sh
claude mcp add autolab -- autolab-mcp --pool /path/to/pool.yaml --caller owner
```

Default home is `~/.local/share/autolab` (override with `--home` or `AUTOLAB_HOME`; override pool with `--pool` or `AUTOLAB_POOL`).

## 2. MCP Server (Primary Agent Interface — 8 Tools over `stdio`)

Start with `autolab-mcp --pool /path/to/pool.yaml --caller owner` (or `python3 -m autolab.mcp ...`). All 8 tools wrap `autolab.pipeline` directly:

| Tool | Purpose |
|---|---|
| `pool_status` | Probe configured nodes, accelerators, and quiet status |
| `spec_list` | List registered `runtime` / `executor` / `benchmark` pins |
| `exp_plan` | Compose and plan (`exp`, `modules`, `options`, `require_modules`, `target`); writes nothing |
| `exp_run` | Launch experiment with reviewed `plan_digest` (server `--caller` is recorded as `granted_by`) |
| `exp_status` | Poll experiment state, slot progress, and conclusion (`wait_seconds` optional) |
| `exp_cancel` | Request cancellation of a running experiment or run |
| `exp_compare` | Recompute arm comparison without mutating SQLite (`record_conclusion` optional) |
| `exp_trace` | Retrieve full provenance, 5 axes, environment, and module versions |

## 3. Recommended Natural-Language Workflow

1. Inspect available hardware and specs (`pool_status`, `spec_list`).
2. Plan first (`exp_plan`) with either an `exp` file/document or pinned `modules` + `options` + optional `target` (`{node, gpu}`). Present the `plan_digest`, slot count, timeout limits, and target device to the user.
3. After approval, launch (`exp_run`) passing the exact `plan_digest`.
4. Track progress (`exp_status` with `wait_seconds`), then verify verdict and sealed artifacts (`exp_compare`, `exp_trace`).

## 4. CLI Reference (Registration, Provisioning, Backup, and Pin Launches)

Spec registration, offline runtime/cache provisioning, backup/verify, and web UI are operator/CLI operations:

1. **Register immutable specs** (each spec becomes `name@version` with a content digest):
   ```sh
   autolab register runtime.yaml executor.yaml benchmark.yaml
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
     --require-module pipeline=1.3 --require-module pool=1.2 \
     --node local --gpu cpu0 --granted-by owner --plan-digest <plan_digest> --detach
   ```
   - `--detach` returns JSON `{exp_id, plan_digest, pid, target, modules, log, started}` only after preflight succeeds and the child holds the home lock.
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
