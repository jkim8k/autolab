# AutoLab Design

> **Visual overview & interface contracts**: For architecture and lifecycle diagrams (3-spec separation, linear pipeline `[0]–[10]`, sealed exec→eval boundary, 6-table ER schema, module dependency layers), see [`docs/concepts.md`](concepts.md). For CI-enforced 3-tier dependency boundaries, versioned schemas, 5-term verdict symmetry, and public signatures, see [`docs/interfaces.md`](interfaces.md). For agent CLI/MCP workflows, see [`skills/autolab/SKILL.md`](../skills/autolab/SKILL.md) and [`skills/autolab-p/SKILL.md`](../skills/autolab-p/SKILL.md).

AutoLab registers versioned **runtime**, **executor** and **benchmark** specs, plans an experiment from them,
runs every stage on a node of a pool, seals each stage's outputs in a content-addressed store, and records one
comparison verdict in a single SQLite ledger. Everything an experiment did can be traced back from the ledger.

## Specs

| kind | says | example |
|---|---|---|
| runtime | how to get an environment: venv variants (hash-pinned lock) or container variants (image by digest), caches (pinned model files) | `examples/runtime/cpu-python.yaml` |
| executor | the code that produces outputs (a model, a checkpoint); optional domain-neutral `pass_env` names forwarded from the host without recording values; it never scores | `examples/linear/executor/executor.yaml` |
| benchmark | data (pinned by digest) and evaluators that turn sealed outputs into `metrics.json` | `examples/linear/benchmark/benchmark.yaml` |
| exp | a hypothesis, arms (ab, before_after, grid, single), seeds, a metric and criteria (supported/not supported, or measured for single) | `examples/linear/exp-ab.yaml` |
| pool | nodes (local or ssh), their accelerators, allowed GPUs, roots, quiet rules and approval | `examples/pool-local-cpu.yaml` |

A spec is registered once and pinned as `name@version` with a digest. A pinned spec never changes: a change is
a new version. Specs state requirements only (I5); which node and which GPU is the pool's decision. Operators can
bootstrap machine-free specs from an existing environment or model directory via `autolab capture runtime` and
`autolab capture cache`, then bind them with `autolab provision runtime --from-python` (re-verified by
`freeze_digest` on every launch) and `autolab provision cache --skip-hidden`.

## One pipeline

`autolab/pipeline.py` is the only execution script and the only module that writes the ledger (I4). Its header
lists each step with its module, IN and OUT:

| step | module | does |
|---|---|---|
| [0]-[1] | spec | compose the exp document (from a file and/or pins), plan: slots (arm x seed), composition and plan digests |
| [2] | ledger | per-experiment lock (`exp_lock`): one active run per `exp_id`; distinct experiments run in parallel across devices |
| [3] | pool | place a stage on a node: fail-closed, a launch target narrows and never falls back |
| [4] | spec | the job: files with their sha256, entry point, digest |
| [5] | runner, node | run the stage synchronously on the node (`node.py`, standard library only, sent as source) |
| [6] | store | seal the outputs: manifest and evidence digest |
| [7]-[8] | judge, ledger | metrics, Student-t95 (`t95-over-seeds`) seed intervals, and the five axes; one write per run |
| [9]-[10] | judge, ledger | compare the arms and record the conclusion with an aggregate digest |

A stage whose controller died is found by the next run (recovery), cleaned on its node and recorded lost; it runs
once more as attempt 2. An exec stage with the same stage key and a sealed, clean result is reused.

## Modules

`digest`, `store`, `ledger`, `spec`, `pool`, `node`, `runner`, `judge`, `review`, `metrics_index`, `envelope`,
`rpc`, `ops`, `pipeline`, and the surfaces `cli`, `mcp`, `ui`. Every module declares `MODULE_VERSION`; the versions
are recorded with every run and never enter a digest. `review.py` provides the single-source comparison kernel
(`autolab.review.v1`) shared across CLI, MCP, and Studio; `metrics_index.py` builds rebuildable SHA-256-verified
streaming aggregation caches (`<home>/index/<run_id>.json`) that separate full aggregation totals from paged display;
`envelope.py` emits and verifies inter-module causal message chains (`autolab.message.v1`). The layers import only
downward; the surfaces import `autolab.pipeline` only. Independent extensions (`autolab_p/` with 43 MCP tools on `autolab-p-mcp` and `autolab_chimera/` with CLI
`autolab-chimera`, 12 MCP tools on `autolab-chimera-mcp`, and read-only Studio `/chimera` views) sit strictly above
the core (`I3` enforces zero imports of `autolab_p` or `autolab_chimera` inside `autolab/`) and access the ledger
exclusively through public `autolab.pipeline` APIs (zero direct SQLite).

## Ledger

One `autolab.sqlite` (I1) with six tables: `specs`, `experiments`, `runs`, `artifacts`, `conclusions`, `events`.
`PRAGMA user_version` is the schema version; every connection turns on foreign keys and WAL (I13). Large bytes live
in `artifacts/sha256/<hash>` only. A run row keeps five independent axes: launch, collection, task, official,
intervention. A missing judgement is never turned into 0 or a failure (I7). `backup` copies the ledger (and the
artifacts) with a manifest; `verify` checks a backup.

## Launch

An agent can override fields (`--params`, `--seeds`, `--max-seconds`, `arm_params`, etc.) on top of an exp file
or launch without an exp file (`--runtime/--executor/--benchmark PIN` plus options, including `--design single`
for baseline measurements with verdict `measured`), and aim at a target `--node NAME --gpu UUID|INDEX|cpu0`. The target is outside the plan digest: the same experiment gives the same
digest on any node. `--require-module m=v` refuses a version mismatch before any write. `--detach` and MCP
`exp_run` share `pipeline.start_detached`, spawning an independent `setsid` controller process that survives
CLI/MCP exit once it holds the experiment lock. `autolab list`, `autolab log`, and `autolab artifact` inspect
past runs, live/recorded logs, and SHA-256 verified sealed outputs. The MCP server offers twelve tools:
`pool_status`, `spec_list`, `spec_register`, `exp_list`, `exp_plan`, `exp_run`, `exp_status`, `exp_cancel`,
`exp_compare`, `exp_trace`, `run_log`, `run_artifact`, and `Lab` hot-loads `<home>/pool.yaml` by default without restarting.

## UI

`autolab ui` serves a read-only view of one home (standard library `http.server`). It opens the ledger read-only
(SQLite `mode=ro`), answers GET and HEAD only (others: 405), binds to the loopback and serves only a loopback
`Host` header, escapes every value and sends a strict Content-Security-Policy. Top-level pages: experiments
leaderboard (`/` with `?state=`/`?verdict=` filters), compute pool (`/pool`), registered specs (`/specs` with
`?kind=` filter and folded module versions), an experiment (`/exp/ID`: verdict, hypothesis/params, arm chart,
compact 5-axis slots, conclusion, trace), and a run (`/run/ID`: 5 axes, live/recorded logs, SHA-256 verified
sealed artifacts, binding, environment, audit, evidence), each also as JSON under `/api/` (including
`/api/run/ID/log` and `/api/run/ID/artifact`). An experiment page leads with the
verdict, the compared delta and its interval, progress and the pinned specs, then an arm chart; charts and bars
are inline SVG geometry styled by the single self-hosted external style sheet (`/static/style.css`, `style-src 'self'`; no script, no inline style attribute). A read-only home keeps audit results
while each artifact's size, mtime and inode stay the same; the CLI always hashes again.

## Invariants

`tools/check_invariants.py` checks them mechanically (tests check the rest):

| id | rule |
|---|---|
| I1 | one store: only `autolab/ledger.py` opens SQLite; a home holds exactly one database |
| I2 | the core names no task, model, device or host (`tools/invariants/banned-core.txt`) |
| I3 | the core never imports tutorials, plug-ins or examples; layers import only downward |
| I4 | surfaces call the pipeline only; only the pipeline writes the ledger |
| I5 | no machine identity in a spec schema |
| I6-I10 | evaluation reads sealed outputs only; five independent axes; evidence tiers from specs; tutorials and external domains need no core change; the same exp runs unchanged on CPU, a local GPU and a remote node |
| I11 | no secrets in the tree |
| I12 | versioned schemas (ledger `user_version`, a required `schema` in every spec schema) |
| I13 | foreign keys and WAL on every ledger connection |
| I14 | one runtime dependency (PyYAML); `node.py` uses the standard library only |
| I15 | every module declares `MODULE_VERSION`; the pipeline lists them |
| I16 | the UI is at most 15 % of the core's lines |

## Counterexamples

Every defect found in review is kept as a test that failed before its fix: `tests/test_counterexamples.py`,
`tests/test_launch.py`, `tests/test_ui.py`, `tests/test_adversarial_reliability.py`, the six-wave red-team
suites `tests/test_v082_wave_r1.py` through `tests/test_v082_wave_r6.py`, the v0.9.0 hardening & Chimera
suites `tests/test_v083_wave_p1.py` through `tests/test_v083_wave_p3.py` and `tests/test_chimera_phase1.py`,
and the v0.10.0–v0.13.0 Chimera Phase 2, permanent inter-module contract, Agent-DX, structural
overhaul, agent-first documentation, and Studio UI v4.2/v5.0 UX suites `tests/test_chimera_phase2_c1.py`,
`tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py`,
`tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py`, `tests/test_doc_coverage.py`,
`tests/test_v0120_ui_ux.py`, and `tests/test_v0130_ux_redesign.py`.
