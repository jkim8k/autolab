# AutoLab v2

AutoLab registers versioned **runtime / executor / benchmark** specs, plans an experiment, runs every stage on a CPU or GPU node of a pool, seals the outputs in a content-addressed store, and records one auditable comparison verdict in a 6-table SQLite ledger.

```mermaid
flowchart LR
  subgraph Surfaces["Surfaces (I4: pipeline calls only)"]
    CLI["CLI (autolab)"]
    MCP["MCP stdio (8 tools)"]
    UI["Read-Only UI (ui 1.1)\nGET/HEAD · mode=ro · Strict CSP"]
  end

  subgraph Core["Single Linear Pipeline (autolab/pipeline.py)"]
    PIPE["Steps [0]-[10]\ncompose -> plan -> lock -> place -> run -> seal -> judge -> record"]
  end

  subgraph Specs["3-Spec Separation (I5: no machine IDs)"]
    RT["runtime@v\nvenv / container / cache"]
    EX["executor@v\nproduces outputs only"]
    BM["benchmark@v\nsealed data + evaluators"]
    PL["pool.yaml\nnodes · allow_gpus · quiet"]
  end

  subgraph Exec["Execution & Evidence"]
    NODE["node.py (stdlib only)\nlocal or SSH"]
    STORE["Content Store\nartifacts/sha256/"]
    DB["autolab.sqlite (I1)\n6 tables · WAL · FK"]
    JUDGE["judge.py (pure)\n5 independent axes (I7)"]
  end

  CLI --> PIPE
  MCP --> PIPE
  UI -. "read-only" .-> PIPE
  RT & EX & BM --> PIPE
  PL --> PIPE
  PIPE --> NODE
  NODE --> STORE
  STORE --> JUDGE
  PIPE --> DB
  JUDGE --> PIPE
```

Licensed under AGPL-3.0-only (`LICENSE`, `CREDITS.md`).

## Documentation Map

- **[`docs/concepts.md`](docs/concepts.md)** — Visual concept diagrams (3-spec separation, linear pipeline `[0]–[10]`, sealed exec→eval boundary, 6-table ER diagram, module dependency layers & UI security boundary) and 5-axis / evidence-tier reference.
- **[`docs/design.md`](docs/design.md)** — Technical architecture, ledger schema, launch contract, read-only UI specification, and full `I1`–`I16` invariant rules.
- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Agent skill guide for installing, planning, launching by pins/target device, and verifying experiments via CLI or MCP.
- **[`examples/README.md`](examples/README.md)** — Synthetic CPU examples (`examples/linear/`).
- **[`plugins/math-grpo/`](plugins/math-grpo/)** — Real GPU/CPU plug-in (Qwen2.5-0.5B GRPO on synthetic arithmetic).

## Key Guarantees

- **Machine-independent specs (`I5`)**: `runtime`, `executor`, `benchmark`, and `exp` declare requirements only — never hostnames, paths, or GPU UUIDs. The same experiment yields the exact same `plan_digest` across CPU, local GPU, and remote container nodes.
- **Sealed evaluation (`I6`)**: Executors produce content-addressed outputs and never score themselves; evaluators read only immutable sealed copies from `artifacts/sha256/`.
- **Five independent axes (`I7`)**: Every run records `launch`, `collection`, `task`, `official`, and `intervention` separately; missing or failed judgements are never collapsed to `0`.
- **Fail-closed placement**: A launch target (`--node`, `--gpu`) narrows placement strictly and never silently falls back to another device or node.
- **Read-only web UI (`ui 1.1`, `I16`)**: Opens `autolab.sqlite` with `mode=ro`, serves GET/HEAD on loopback only, renders inline SVG charts under a strict hashed-style CSP (zero JavaScript, zero inline `style=` attributes), and stays under 15% of core lines.
- **Mechanical invariant gate (`I1`–`I16`)**: `tools/check_invariants.py` (standard library only) mechanically verifies store isolation, import direction, banned core names, schemas, module versions, and UI share.

## Structure: one pipeline over 11 core modules + read-only UI

`autolab/pipeline.py` is the only execution script. An experiment runs there from top to bottom, and it is the only module that writes the ledger. Its header lists steps `[0]`–`[10]` with each module's `IN -> OUT`, and each module call carries the same comment.

| module | version | role |
|---|---|---|
| `digest` | 1.0 | canonical JSON digests |
| `store` | 1.0 | content-addressed artifact store, seal and audit |
| `ledger` | 1.0 | 6 tables (`PRAGMA user_version 1`), home lock, backup and verify |
| `spec` | 1.1 | schema checks, register and pin, compose, plan, stage keys, jobs |
| `pool` | 1.2 | placement of a stage on a node (fail-closed; a launch target narrows, never falls back) |
| `node` | 1.1 | node script: lock, residual, quiet, environment, launch, cleanup (stdlib only) |
| `runner` | 1.1 | calls `node.py` (local or ssh) synchronously |
| `judge` | 1.0 | metrics, five axes, comparison (pure) |
| `pipeline` | 1.3 | the linear script, `MODULE_VERSIONS` |
| `cli` | 1.2 | surface; calls pipeline functions only (`autolab ui` runs the UI) |
| `mcp` | 1.1 | surface; calls pipeline functions only |
| `ui` | 1.1 | read-only web view (stdlib `http.server`, GET/HEAD, loopback); calls pipeline reads only |

Every module declares `MODULE_VERSION`. The versions are recorded with each run, and `plan` and `trace` show them. They never enter `plan_digest`, `composition_digest`, or `stage_key`.

## Install and use

```sh
python3 -m venv .venv && .venv/bin/pip install autolab-2.0.0rc3-py3-none-any.whl   # Python 3.10+, PyYAML
# or from a git clone: .venv/bin/pip install -e .
export AUTOLAB_HOME=/tmp/autolab-demo/home AUTOLAB_POOL=examples/pool-local-cpu.yaml
autolab register examples/runtime/cpu-python.yaml examples/linear/executor/executor.yaml \
  examples/linear/benchmark/benchmark.yaml
autolab plan examples/linear/exp-ab.yaml                     # writes nothing; prints plan_digest
autolab run examples/linear/exp-ab.yaml --granted-by owner --plan-digest <digest>
autolab compare <exp_id>; autolab trace <exp_id>
# agent launch: pins and a device as parameters, no exp file (docs/design.md, launch)
autolab specs --kind executor
autolab run --runtime cpu-python@1 --executor fit-linear@1 --benchmark linear-check@1 --name my-test \
  --supported-if '>= 0.05' --not-supported-if '< 0.0' --tier smoke --node local --gpu cpu0 --granted-by owner --detach
# --tier: the evidence the experiment expects (default real); smoke specs under a real experiment are inconclusive
autolab ui --port 0                                          # read-only web view on 127.0.0.1
autolab backup OUT && autolab verify OUT
```

To see every command, run `autolab --help` (or `python -m autolab.cli --help` from a checkout). The MCP server (`python -m autolab.mcp`) offers 8 tools over the same pipeline functions (`pool_status`, `spec_list`, `exp_plan`, `exp_run`, `exp_status`, `exp_cancel`, `exp_compare`, `exp_trace`).

## Checks

```sh
python -B -W always::ResourceWarning -m unittest discover -s tests -t tests   # Python 3.10 and 3.12
python -B tools/check_invariants.py [--workdir HOME]                          # I1-I5, I11-I16
```

The examples (`examples/`) run on the CPU with synthetic data; see `examples/README.md`.

## Plugins

`plugins/math-grpo/` holds the first real plug-in: Qwen2.5-0.5B GRPO on synthetic arithmetic, on a CPU, an x86_64 NVIDIA GPU, or an aarch64 GPU container. Start from its `pool.example.yaml`. A pool file holds your machine's paths and GPU UUIDs: keep your own pools out of anything you publish.
