# `autolab/` — Core Control Plane (Tier 1)

## Purpose

`autolab/` is the domain-neutral core trust kernel of AutoLab: content-addressed artifact sealing, one SQLite experiment ledger, machine-free spec validation, pool placement, local/SSH node execution, deterministic 5-axis judging, canonical experiment review (`autolab.review.v1`), append-only causal message envelopes (`autolab.message.v1`), rebuildable streaming metric indexes, and thin CLI / MCP / read-only UI surfaces.

---

## Tier & Import Boundaries

- **Tier**: **Tier 1 (Core Kernel)**
- **Allowed imports**: Python standard library, `PyYAML>=6.0` (sole external dependency, `I14`), and strictly lower-layer `autolab.*` modules listed in the DAG below.
- **Strictly forbidden imports (AST-enforced by `I3_import_direction` & `I4_single_path`)**:
  - Higher-tier extension packages, tutorials, examples, or plugins.
  - `sqlite3` anywhere outside `autolab/ledger.py` (`I1_single_store`).
  - Ledger write calls anywhere outside `autolab/pipeline.py` and `autolab/ledger.py` (`I4_single_path`).
  - Surface modules (`cli.py`, `mcp.py`, `ui.py`) may import **only** `autolab.pipeline` among `autolab.*` modules (`I4_single_path`).
  - Standard-library-only runtime rule (`I14`): `autolab/node.py` and `autolab/ui.py` must never import third-party packages.

### Internal Layer DAG (`tools/check_core_invariants.py::LAYERS`)

```text
Layer 0 (Leaves):      digest, node, pool, rpc
Layer 1 (Storage/IO):  envelope(digest), store(digest), spec(digest), review(digest), runner(store)
Layer 2 (Ledger/Idx):  ledger(digest, store), metrics_index(digest, store)
Layer 3 (Verdict/Ops): judge(digest, ledger, spec),
                       ops(digest, store, ledger, spec, pool, node)
Layer 4 (Orchestrator):pipeline(digest, envelope, store, ledger, spec, pool, node,
                                runner, judge, review, metrics_index, rpc, ops)
Layer 5 (Surfaces):    cli(pipeline), mcp(pipeline), ui(pipeline)
```

---

## Complete Module Table (18 / 18 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`__init__.py`](__init__.py) | pkg (`0.13.1`) | Package entry point & distribution version constant | Import -> `__version__` | `__version__` | `tests/test_module_contracts.py`, `tests/test_doc_coverage.py` |
| [`digest.py`](digest.py) | `1.1` | Canonical JSON serialization, SHA-256 digests, and sealed record checks | Python obj / bytes -> canonical UTF-8 JSON / `sha256` hex | `canonical`, `digest_bytes`, `digest_of`, `sealed`, `check_sealed` | `tests/test_counterexamples.py`, `tests/test_simple.py` |
| [`envelope.py`](envelope.py) | `1.1` | Inter-module causal message envelope & append-only trace ledger (`autolab.message.v1`) | Home + trace/parent/payload -> verified JSONL envelope & `autolab.message_trace.v1` | `EnvelopeError`, `messages_dir`, `trace_id_for`, `payload_digest_of`, `emit_message`, `list_messages`, `latest_message`, `find_message`, `verify_chain` | `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r4.py`, `tests/test_module_contracts.py` |
| [`store.py`](store.py) | `1.1` | Write-once, read-only content-addressed store (`<root>/sha256/<hash>`) & run sealing | Files/dirs -> immutable content hashes & audit reports | `StoreError`, `file_sha256`, `Store`, `seal`, `audit` | `tests/test_counterexamples.py`, `tests/test_mr3_capture.py`, `tests/test_v082_wave_r1.py` |
| [`ledger.py`](ledger.py) | `1.6` | Sole SQLite access (`autolab.sqlite`, 6 tables, WAL + FK pragmas, `ExpLock`) | SQL operations -> ACID ledger state & schema integrity checks | `LedgerError`, `weakest`, `connect`, `ExpLock`, `Ledger`, `verify` | `tests/test_counterexamples.py`, `tests/test_autonomous_loop.py`, `tests/test_v082_wave_r1.py` |
| [`spec.py`](spec.py) | `1.8` | Stdlib JSON Schema validation, pinned file registration, `compose`, `plan`, and digests | YAML spec files -> validated dicts, pinned refs & plan payloads | `SpecError`, `check_pass_env_name`, `schema`, `check`, `validate`, `load`, `param_ok`, `data_digest` | `tests/test_counterexamples.py`, `tests/test_mr2_compose_single.py`, `tests/test_bridges.py` |
| [`pool.py`](pool.py) | `1.3` | Placement policy matching stage needs against node probes without fallback | Stage needs + pool policy + probe -> one binding or `NoPlacement` | `NoPlacement`, `target_of`, `node_of`, `place` | `tests/test_core_onboarding.py`, `tests/test_launch.py`, `tests/test_v083_wave_p1.py` |
| [`node.py`](node.py) | `1.9` | Self-contained local/SSH worker script (stdlib only, `I14`) for isolated run execution | Stdin JSON request -> isolated stage execution, artifacts & JSON response | `Refused`, `Wait`, `sha256_file`, `write`, `read`, `check_name`, `root_of`, `run_dir` | `tests/test_counterexamples.py`, `tests/test_bridges.py`, `tests/test_v082_wave_r5.py` |
| [`runner.py`](runner.py) | `1.8` | Controller-side transport over local/SSH `node.py`, tar transfers & log streaming | Node spec + stage payload -> remote/local run execution & sealed outputs | `NodeError`, `argv`, `base`, `call`, `probe`, `clean`, `read_log`, `push` | `tests/test_simple.py`, `tests/test_launch.py`, `tests/test_bridges.py` |
| [`judge.py`](judge.py) | `1.5` | Pure verdict calculations over metrics rows: 5 axes, optional intervention, arm compare | Metrics rows & criteria -> 5-axis grades, summaries & verdict | `check_metrics`, `axes`, `summarize`, `decide`, `latest`, `slot_name`, `slot_has_exec`, `compare` | `tests/test_counterexamples.py`, `tests/test_intervention_axis.py`, `tests/test_v082_wave_r1.py` |
| [`review.py`](review.py) | `1.3` | Single-source-of-truth experiment comparison & review calculator (`autolab.review.v1`) | Sealed run records + criteria/constraints -> canonical 5-term verdict & deltas | `classify_slot`, `compare_runs`, `review_experiment` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r1.py`, `tests/test_v082_wave_r5.py`, `tests/test_module_contracts.py` |
| [`metrics_index.py`](metrics_index.py) | `1.2` | Rebuildable full-streaming aggregation index over sealed artifacts (`<home>/index/`) | Sealed run artifacts -> streamed summary index & paginated failure slices | `index_dir`, `index_path`, `build_run_index`, `get_run_index`, `rebuild_all`, `latest_indexes`, `paginate_failures`, `extract_case_outcomes` | `tests/test_v08_wave2.py`, `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r5.py` |
| [`rpc.py`](rpc.py) | `1.2` | Shared strict JSON-RPC 2.0 stdio server & parameter validator for MCP surfaces | Stdin JSON-RPC frames -> validated tool calls & stdout JSON-RPC responses | `ToolError`, `type_ok`, `strict_loads`, `error_payload`, `JsonRpcServer` | `tests/test_v0101_agent_dx.py`, `tests/test_simple.py` |
| [`ops.py`](ops.py) | `1.6` | Operational helpers: detached `setsid` runs, runtime/cache capture, backup & verify | Home/spec inputs -> detached jobs, captured specs & SHA-256 verified backups | `PipelineError`, `start_detached`, `run_detached_main`, `hash_cache_dir`, `capture_runtime`, `capture_cache`, `backup_home`, `verify_backup` | `tests/test_mr1_operations.py`, `tests/test_mr3_capture.py`, `tests/test_v08_wave3_demo.py` |
| [`pipeline.py`](pipeline.py) | `2.9` | Linear execution pipeline & sole ledger writer (`I4`): register, plan, run, review, recover | Spec/exp inputs -> sealed runs, ledger writes, reviews & recovery reports | `Lab`, `register`, `plan`, `eligible_resume_slots`, `run_experiment`, `run_slot`, `run_stage`, `recover_lost` | `tests/test_simple.py`, `tests/test_autonomous_loop.py`, `tests/test_v08_wave1.py`, `tests/test_v082_wave_r1.py` |
| [`cli.py`](cli.py) | `1.7` | Core command-line interface (`autolab`): 1-to-1 dispatch into `autolab.pipeline` | Argv -> JSON stdout & exit status | `launch`, `build`, `launch_request`, `dispatch`, `main` | `tests/test_simple.py`, `tests/test_launch.py`, `tests/test_core_onboarding.py` |
| [`mcp.py`](mcp.py) | `2.0` | Core operations MCP server (`autolab-mcp`, 12 tools over stdio JSON-RPC 2.0) | Stdio JSON-RPC -> 12 `autolab.pipeline` tool calls | `Server`, `main` | `tests/test_simple.py`, `tests/test_mr1_operations.py`, `tests/test_v0101_agent_dx.py` |
| [`ui.py`](ui.py) | `2.1` | Minimal read-only web view (`autolab ui`, stdlib only, `I14`, `I16 <= 15%` share) | HTTP GET/HEAD -> escaped read-only HTML & JSON (0 ledger writes) | `Refused`, `e`, `tr`, `detect_lang`, `resolve_lang`, `with_lang`, `link`, `chips` | `tests/test_ui.py`, `tests/test_intervention_axis.py`, `tests/test_v071_audit_fixes.py` |

---

## Core Invariants (`I1`–`I16`) & Pitfalls

- **`I1_single_store`**: Only `autolab/ledger.py` may import `sqlite3` or call `sqlite3.connect`.
- **`I2_core_names`**: Every file under `autolab/` (including Markdown docs and JSON schemas!) is scanned case-insensitively against [`../tools/invariants/banned-core.txt`](../tools/invariants/banned-core.txt). Keep all files in `autolab/` 100% domain-neutral.
- **`I3_import_direction` & `I4_single_path`**: Never invert the layer DAG; surfaces (`cli.py`, `mcp.py`, `ui.py`) import `autolab.pipeline` only; ledger mutation belongs solely in `pipeline.py` / `ledger.py`.
- **`I5_requirements_not_machines`**: Schemas under [`schemas/`](schemas/README.md) must never declare machine-identity fields (`target`, `host`, `gpu_uuid`, `node`, etc.).
- **`I11`–`I16`**: No secrets (`I11`), required `schema` property + `PRAGMA user_version` (`I12`), `foreign_keys = ON` + `journal_mode = WAL` (`I13`), sole `PyYAML>=6.0` & stdlib-only `node.py` (`I14`), `MODULE_VERSION` in constant + docstring + `pipeline.MODULE_VERSIONS` (`I15`), and `autolab/ui.py <= 15%` of core lines (`I16`).
- **Behavioral invariants (`I6`–`I10`)**: Content-addressed sealing, explicit approval digests, non-fallback placement, and fail-closed verification are tested in [`../tests/test_counterexamples.py`](../tests/test_counterexamples.py) and [`../tests/test_simple.py`](../tests/test_simple.py).
