# AutoLab Inter-Module Interface Contracts

This document is the authoritative, CI-enforced specification for boundaries, versioned schemas, verdict vocabulary, return payloads, and public Python signatures across AutoLab's three package tiers. All contracts here are mechanically verified on every test run by [`tests/test_module_contracts.py`](../tests/test_module_contracts.py) and [`tools/check_invariants.py`](../tools/check_invariants.py).

---

## 1. Three-Tier Unidirectional Dependency Architecture

AutoLab enforces a strict, acyclic 3-tier dependency hierarchy:

```text
autolab  (Tier 1: Domain-neutral core trust kernel · SQLite ledger · review.v1 · message.v1)
   ▲
   │ imports public core APIs only (ZERO sqlite3, ZERO autolab.ledger)
   │
autolab_chimera  (Tier 2: Standalone Collect -> Decompose -> Recombine -> Fair Dev Competition)
   ▲
   │ imports read-only UI/backup adapters only
   │
autolab_p  (Tier 3: Physical AI · Research Orchestration · MCP · Studio UI v4.1)
```

| Tier | Package | Allowed Internal Imports | Strictly Forbidden Imports (AST-Enforced) |
|---|---|---|---|
| **Tier 1** | `autolab/` | `autolab.*` + stdlib + `PyYAML>=6.0` | `autolab_p`, `autolab_chimera` |
| **Tier 2** | `autolab_chimera/` | `autolab_chimera.*`, public `autolab.*` (`pipeline`, `envelope`, `digest`, `store`, `spec`, `rpc`, `pool`, `errors`) + stdlib + `PyYAML>=6.0` | `autolab_p`, `sqlite3`, `autolab.ledger` |
| **Tier 3** | `autolab_p/` | `autolab_p.*`, `autolab.*`, read-only `autolab_chimera` adapters (`ui_view`, `ops` backup/restore) + stdlib + `PyYAML>=6.0` | External trackers, non-std/non-PyYAML runtime deps |

Global structural guarantees:
- **Sole runtime dependency**: `PyYAML>=6.0`.
- **License policy (`MITNC-1.0`)**: MIT + NO CLAUDE enforced across all CLI, MCP, UI, harness, and Chimera entry points.
- **Module size bound**: Every `autolab_p/*.py` and `autolab_chimera/*.py` module is bounded to `<= 1500` lines (`P7`).
- **Fail-loud / Fail-closed (`P11`)**: Zero silent `except Exception: pass` swallowing.

---

## 2. Versioned Schemas

### 2.1 Core (`autolab`)
| Schema ID | Storage / Producer | Purpose |
|---|---|---|
| `autolab.review.v1` | `autolab.review` / `autolab.pipeline.review` | Single canonical comparison & verdict engine across CLI, MCP, Studio UI, and Chimera |
| `autolab.message.v1` | `autolab.envelope.emit_message` (`<home>/messages/<trace_id>.jsonl`) | Append-only causal message envelope (`msg_id`, `trace_id`, `parent_msg_id`, `kind`, `producer`, `subject_id`, `payload_digest`, `created_at`) |
| `autolab.message_trace.v1` | `autolab.envelope.verify_chain` | Causal chain verification summary for a `trace_id` |

### 2.2 Physical & Research Layer (`autolab_p`)
| Schema ID | Storage / Producer | Purpose |
|---|---|---|
| `autolab_p.environment.v1` | User / template YAML | Physical or simulator environment declaration (`mode`, `simulator`, `embodiment`, `safety`) |
| `autolab_p.environment_record.v1` | `<home>/environments/<pin>.json` | Immutable SHA-256 verified environment record |
| `autolab_p.problem.v1` | `<home>/problems/<problem_id>.json` | Research problem definition & role pointers |
| `autolab_p.decision.v1` | `<home>/decisions/<problem_id>.jsonl` | Append-only human baseline decision ledger (`adopt`, `hold`, `reject`) |

### 2.3 Recombination Layer (`autolab_chimera`)
| Schema ID | Storage / Producer | Purpose |
|---|---|---|
| `autolab_chimera.source.v1` | `<home>/chimera/sources/<id>.json` | Immutable source snapshot with SPDX license & SHA-256 digest |
| `autolab_chimera.component.v1` | `<home>/chimera/components/<slug>.json` | Reusable slot component (`<slot>:<name>@<ver>`) linked to a parent source |
| `autolab_chimera.combination.v1` | `<home>/chimera/combinations/<cid>.json` | Multi-parent declarative combination staged as `autolab.executor.v1` |
| `autolab_chimera.tournament.v1` | `<home>/chimera/tournaments/<tid>.json` | Fair dev-only competition leaderboard, adoptability gate & marginal ablation deltas |
| `autolab_chimera.brief.v1` | `autolab_chimera.brief.chimera_brief` | Single-call compact LLM briefing (slots, combos, ablation ranking, untried set) |
| `autolab_chimera.winner_export.v1` | `<out_dir>/chimera_winner_manifest.json` | Fail-closed frozen export bundle for an adoptable winner |
| `autolab_chimera.report.v1` | `autolab_chimera.ops.export_tournament_report` | Self-contained Zero-JS HTML, formula-safe CSV, or canonical JSON tournament report |
| `autolab_chimera.verify.v1` | `autolab_chimera.ops.verify_chimera_home` | Zero-SQLite full integrity audit report of `<home>/chimera/` & linked message traces |
| `autolab_chimera.backup.v1` | `<backup_dir>/chimera_manifest.json` | SHA-256 verified migration manifest for `<home>/chimera/` |

---

## 3. Canonical `autolab.review.v1` Verdict Vocabulary (5 Terms)

Every verdict produced by `autolab.review` MUST be mapped symmetrically (EN + KO, with a semantic tone — never fallback `"na"`) in both Studio UI (`autolab_p/ui_assets/i18n.json`) and Chimera views/reports (`autolab_chimera/ui_view.py`, `autolab_chimera/ops.py`):

| `autolab.review.v1` Verdict | `autolab_p` `i18n.json` Key | Studio EN / KO | `autolab_chimera/ui_view.py` Key | Chimera EN / KO | Semantic Tone |
|---|---|---|---|---|---|
| `improved` | `b_improved` | `Improved` / `개선` | `v_improved` | `Improved` / `향상됨` | `ok` |
| `regressed` | `b_regressed` | `Regressed` / `악화` | `v_regressed` | `Regressed` / `하락함` | `bad` |
| `tied` | `b_tied` | `Tied` / `동점` | `v_tied` | `Tied` / `동일함` | `info` |
| `constraint_violated` | `b_constraint_violated` | `Constraint violated` / `제약 위반` | `v_constraint_violated` | `Constraint Violated` / `제약 위반` | `bad` |
| `inconclusive` | `b_inconclusive` | `Inconclusive` / `판단 보류` | `v_inconclusive` | `Inconclusive` / `판단 보류` | `warn` |

Canonical adoptability predicate (`autolab_chimera.guards.is_adoptable_winner(winner)`):
- `isinstance(winner, dict)`
- `winner.get("can_propose_adopt") is True`
- `winner.get("constraints_ok") is True`
- `not winner.get("incomplete")`
- finite numeric `winner.get("primary_score")`

---

## 4. Return Payload Contracts

### 4.1 `autolab.envelope.verify_chain(home, trace_id)`
Always returns a JSON-serializable `dict` containing at least:
- `schema`: `"autolab.message_trace.v1"`
- `ok`: `bool` (`True` iff `problems` is empty)
- `trace_id`: validated `str`
- `count`: `int` (number of envelopes in the chain)
- `roots`: `list[str]` (envelope `msg_id`s with `parent_msg_id is None`)
- `heads`: `list[str]` (leaf `msg_id`s not referenced as any parent)
- `problems`: `list[str]` (empty when valid)
- `messages`: `list[dict]` (ordered verified envelopes)

### 4.2 `autolab_p.env.resolve_env(home, pin)` vs `autolab_p.env.list_envs(home)`
These two functions deliberately expose distinct, non-interchangeable shapes:
- **`resolve_env(home, pin)`** returns the full verified `autolab_p.environment_record.v1` `dict`:
  - Required keys: `schema`, `pin`, `digest`, `spec`, `files`, `registered_at`.
- **`list_envs(home)`** returns a `list[dict]` of compact summaries (omitting the raw `spec` and `files` blobs):
  - Required keys per item: `pin`, `digest`, `mode`, `simulator`, `embodiment`, `on_violation`, `evidence_tier`, `require_clearance`, `registered_at`.

---

## 5. Public Function Signature Contracts

Breaking or silently renaming any parameter below fails `tests/test_module_contracts.py`:

### 5.1 `autolab.pipeline`
- `register(lab, paths)`
- `plan(lab, exp=None, *, modules=None, options=None, target=None, require_modules=None)`
- `run_experiment(lab, exp, plan_digest, granted_by, *, ..., request_id=None, job_id=None, extra_env=None, allow_exec_reuse=True, ...)`
  - Contract defaults: `extra_env=None`, `allow_exec_reuse=True`.
- `status(lab, exp_id, wait_seconds=0)`
- `review(lab, exp_id, *, prior_holds=None, constraints=None, expected_samples=None)`
- `cancel(lab, target)`

### 5.2 `autolab_chimera`
- **`brief.chimera_brief`**: `(home, *, tournament_id=None, problem_id=None, max_untried=16, store_root=None)`
- **`brief.resolve_problem_pins`**: `(home, problem_id, *, benchmark_pin=None, runtime_pin=None, baseline=None, store_root=None)`
- **`recombine.recombine_components`**: `(home, *, combo_id, component_pins, harness_path=None, name=None, executor_out=None, params=None, outputs=None, requires=None, evidence_tier="smoke", trace_id=None, dry_run=False, store_root=None)`
- **`recombine.recombine_from_matrix`**: `(home, matrix_path, *, dry_run=False, trace_id=None, store_root=None)`
- **`recombine.get_combination`**: `(home, combo_id, *, verify_files=True)`
- **`recombine.list_combinations`**: `(home)`
- **`compete.run_competition`**: `(home, *, tournament_id, benchmark_pin=None, runtime_pin=None, baseline=None, combinations, seeds, strategy="grid", top_k=2, higher_is_better=None, evaluator=None, metric=None, max_seconds_per_run=60, granted_by="owner", pool=None, artifacts=None, extra_env=None, constraints=None, problem_id=None, trace_id=None)`
- **`compete.get_tournament` / `get_leaderboard` / `get_ablation`**: `(home, tournament_id)`
- **`ops.verify_chimera_home`**: `(home)`
- **`ops.export_winner`**: `(home, tournament_id, out_dir, *, store_root=None)`
- **`ops.export_tournament_report`**: `(home, tournament_id, *, fmt="html", lang="en", out_path=None, store_root=None)`
- **`ops.backup_chimera_tree`**: `(source_home, backup_dir)`
- **`ops.restore_chimera_tree`**: `(source_home, backup_dir, dest_home)`

---

## 6. Security & Firewall Contracts Across Boundaries

1. **Private Split Firewall (`store.assert_not_private_home_path`)**: Every filesystem read/write path in `autolab_chimera` (sources, components, harnesses, `executor_out`, `out_dir`, `out_path`, problem `workspace_dir`) rejects paths resolving inside `<home>/{private,certs,artifacts,environments,messages,problems,decisions,experiments,specs,overviews}`, `<home>/autolab.sqlite*`, and any custom `store_root`.
2. **Hardware Isolation Gate (`guards.assert_no_hardware_gate`)**: `autolab_chimera` is strictly dev/simulation-only. Any environment spec or parameter (including baseline-only combinations and JSON/Unicode-encoded strings) referencing `hardware_in_loop`, `real_robot`, or `require_clearance=true` fails closed with `chimera_hardware_forbidden`.
3. **Zero Direct SQLite in Chimera**: `autolab_chimera` never imports `sqlite3` or `autolab.ledger`; all execution goes through `autolab.pipeline`, and all read paths (`brief`, `verify`, `ui_view`, `list_*`) create zero `.sqlite` files.
