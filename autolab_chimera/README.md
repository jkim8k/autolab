# `autolab_chimera/` — AutoLab Chimera Recombination Engine (Tier 2)

## Purpose

`autolab_chimera/` implements the standalone **Collect -> Decompose -> Recombine -> Fair Competition & Marginal Ablation** pipeline. Coding agents and researchers register immutable multi-source snippets or repositories, decompose them into typed slot components (`<slot>:<name>@<ver>`), recombine components across parents into executable `autolab.executor.v1` bundles, run fair same-environment `dev`-only grid/tournament/ablation comparisons, compute single-slot marginal deltas, and freeze/export adoptable winners.

---

## Tier & Import Boundaries

- **Tier**: **Tier 2 (Standalone Recombination Extension)**
- **Allowed imports**: `autolab_chimera.*`, public `autolab.*` APIs (`pipeline`, `envelope`, `digest`, `store`, `spec`, `rpc`, `pool`), stdlib, `PyYAML>=6.0`.
- **Strictly forbidden imports (enforced by [`../tests/test_module_contracts.py`](../tests/test_module_contracts.py))**:
  - **`sqlite3` and `autolab.ledger`** (ZERO direct SQLite access; all read paths create 0 `.sqlite` files).
  - **`autolab_p`** (strictly unidirectional: Tier 3 may call Tier 2 read-only adapters like `ui_view` and `ops`, never the reverse).
- **Module size cap**: Every `autolab_chimera/*.py` module must remain `<= 1,500` lines ([`../docs/interfaces.md`](../docs/interfaces.md)).

### Internal Data Flow

```text
store + guards (locking, atomic JSON, private-path firewall, hardware gate, MITNC-1.0)
   ├──> collect     (Stage 1: immutable source snapshot + SPDX check)
   ├──> components  (Stage 2: slot component extraction via files | inline_files | source_files)
   ├──> recombine   (Stage 3: multi-parent recombination + optional default_harness synthesis)
   ├──> compete     (Stage 4: dev-only grid/tournament/ablation + marginal deltas via autolab.pipeline)
   ├──> brief       (1-call RO LLM briefing + Problem pin inheritance + untried_combinations)
   ├──> ops         (verify_chimera_home, export_winner, HTML/CSV/JSON report, backup/restore)
   ├──> demo        (100% offline CPU 2x2 Hybrid Retrieval & Verification demo)
   └──> Surfaces: cli (14 subcommands), mcp (12 tools), ui_view (Studio /chimera RO adapter)
```

---

## Complete Module Table (13 / 13 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`__init__.py`](__init__.py) | pkg (`0.13.0`) | Package facade re-exporting public Chimera APIs & schema constants | Import -> unified public Chimera symbols & `__version__` | `ChimeraError`, `collect_source`, `decompose_component`, `recombine_components`, `run_competition`, `chimera_brief`, `verify_chimera_home`, `export_winner` | `tests/test_chimera_phase1.py`, `tests/test_studio_ui.py`, `tests/test_doc_coverage.py` |
| [`store.py`](store.py) | `1.1` | Immutable local storage (`<home>/chimera/`), file locking, atomic JSON I/O, snapshots & AST checks | Home + records/paths -> locked atomic JSON & verified content snapshots | `ChimeraError`, `chimera_dir`, `sources_dir`, `components_dir`, `combinations_dir`, `tournaments_dir`, `validate_id`, `validate_slot` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c3.py` |
| [`guards.py`](guards.py) | `1.0` | Fail-closed security guards: symlink checks, private-home firewall, hardware gate, schema & MITNC-1.0 checks | Paths / records / winner dict -> validated pass or `ChimeraError` | `is_adoptable_winner`, `assert_no_symlink_ancestors`, `assert_not_private_home_path`, `assert_no_hardware_gate`, `check_disk_files_not_claude`, `validate_component_record`, `validate_combination_record`, `validate_tournament_record` | `tests/test_chimera_phase2_c3.py`, `tests/test_v083_wave_p3.py`, `tests/test_module_contracts.py` |
| [`collect.py`](collect.py) | `1.3` | Stage 1 (Collect): register immutable local/inline/external research sources with SPDX license & SHA-256 | Source path or `inline_files` + SPDX -> `autolab_chimera.source.v1` + envelope | `snapshot_inline_files`, `source_record_path`, `source_files_dir`, `collect_source`, `get_source`, `list_sources` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py` |
| [`components.py`](components.py) | `1.3` | Stage 2 (Decompose): extract versioned slot components (`<slot>:<name>@<ver>`) via `files`, `inline_files`, or `source_files` | Source ID + slot + files/source_files -> `autolab_chimera.component.v1` + snapshot | `component_record_path`, `component_files_dir`, `decompose_component`, `decompose_from_spec`, `get_component`, `list_components` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_v0110_structural_overhaul.py` |
| [`recombine.py`](recombine.py) | `1.3` | Stage 3 (Recombine): multi-parent slot recombination, `executor.yaml` synthesis & `default_harness` generation | Component pins + optional harness/matrix -> `autolab_chimera.combination.v1` + staged `executor.yaml` | `combination_record_path`, `combination_executor_dir`, `recombine_components`, `recombine_from_matrix`, `get_combination`, `list_combinations` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_module_contracts.py` |
| [`compete.py`](compete.py) | `1.2` | Stage 4 (Compete & Ablation): fair same-env `dev`-only grid/tournament/ablation & marginal slot deltas | Benchmark/runtime/baseline/combos/seeds -> `autolab_chimera.tournament.v1` leaderboard & ablation | `tournament_record_path`, `compute_marginal_ablation`, `run_competition`, `get_tournament`, `get_leaderboard`, `get_ablation` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py` |
| [`brief.py`](brief.py) | `1.3` | Single-call RO LLM briefing (`untried_combinations`, ablation ranking, `suggested_baseline`) & Problem pin inheritance | Home + optional `tournament_id`/`problem_id` -> `autolab_chimera.brief.v1` | `resolve_problem_pins`, `chimera_brief` | `tests/test_chimera_phase2_c2.py`, `tests/test_v0101_agent_dx.py`, `tests/test_module_contracts.py` |
| [`ops.py`](ops.py) | `1.1` | Full integrity audit (`verify`), frozen winner export, Zero-JS HTML/CSV/JSON reports & backup/restore | Home / tournament ID -> verified report, winner bundle, or SHA-256 backup manifest | `verify_chimera_home`, `export_winner`, `export_tournament_report`, `backup_chimera_tree`, `restore_chimera_tree` | `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py` |
| [`demo.py`](demo.py) | `1.0` | One-command 100% offline CPU Hybrid Retrieval & Verification 2x2 Chimera demo (`autolab-chimera demo`) | Home -> seeded sources, components, 4 combos & completed tournament | `run_demo` | `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py` |
| [`cli.py`](cli.py) | `1.5` | CLI (`autolab-chimera`, 14 subcommands: `demo`, `brief`, `collect`, `decompose`, `recombine`, `compete`, etc.) | Argv -> JSON stdout & exit status | `main` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_v0110_structural_overhaul.py` |
| [`mcp.py`](mcp.py) | `1.4` | Dedicated fail-closed Chimera MCP server (`autolab-chimera-mcp`, 12 tools over stdio JSON-RPC 2.0) | Stdio JSON-RPC -> 12 Chimera operations (RO zero-SQLite) | `Server`, `main` | `tests/test_chimera_phase2_c1.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py` |
| [`ui_view.py`](ui_view.py) | `1.3` | Read-only Studio UI v5.0 `/chimera` loader, single-line pipeline flow, short pins, pure bilingual HTML renderer & CSP-safe report responder | Home + lang -> `/chimera` & `/chimera/<tid>` HTML/JSON (0 SQLite created) | `load_chimera_overview`, `render_chimera_overview`, `load_chimera_tournament`, `render_chimera_tournament`, `serve_chimera_report` | `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v0130_ux_redesign.py` |

---

## Key Contracts & Pitfalls

1. **Zero Direct SQLite**: `autolab_chimera` never opens `autolab.sqlite`; read commands (`brief`, `verify`, `list_*`, `ui_view`) work cleanly on empty homes without creating any `.sqlite` file.
2. **`source_files` Decomposition Contract (`components.py`)**: `decompose_component` supports extracting files directly from a previously collected source snapshot (`source_files=["rel/path.py"]`) in addition to external `files` or `inline_files`, rejecting path traversal and missing snapshot paths fail-closed.
3. **`default_harness` Recombination Contract (`recombine.py`)**: When `harness_path` is omitted, `recombine_components` synthesizes a deterministic default runner preserving `slot_order` across components; `recombine_from_matrix` expands declarative slot matrices into reproducible combinations.
4. **Private-Path Firewall & Hardware Gate (`guards.py`)**: Every path touching `<home>/{private,certs,artifacts,environments,messages,problems,decisions,experiments,specs,overviews}`, `<home>/autolab.sqlite*`, or custom `store_root` is rejected. Any `hardware_in_loop` / `real_robot` / `require_clearance=true` setting fails closed with `chimera_hardware_forbidden`.
5. **Adoptable Winner Predicate (`guards.is_adoptable_winner`)**: `export_winner` only succeeds when `can_propose_adopt is True`, `constraints_ok is True`, `not incomplete`, and `primary_score` is finite.
6. **Canonical 5-Term Verdict Symmetry**: `ui_view.py` and `ops.py` must symmetrically translate all 5 `autolab.review.v1` verdicts (`improved`, `regressed`, `tied`, `constraint_violated`, `inconclusive`) in EN + KO (verified by `tests/test_module_contracts.py`).
