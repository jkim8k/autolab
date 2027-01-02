# `tests/` — Verification, Contract & Adversarial Test Suite

## Purpose

Contains the offline stdlib `unittest` suite (2 shared test-helper modules + 53 `test_*.py` suites) covering Tier 1 core correctness, Tier 2 AutoLab Chimera, Tier 3 research/Physical AI/Studio UI, mechanical invariants, interface contracts, documentation coverage, and adversarial red-team regressions. All tests run offline on CPU under both Python 3.10 and Python 3.12 with `-W error::ResourceWarning`.

---

## Fast Targeted Execution Commands

```sh
# Full suite (zero ResourceWarnings)
python3 -B -W error::ResourceWarning -m unittest discover -s tests -t tests

# Fast architectural, contract & documentation gates (< 2 s)
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_check_invariants test_physical_invariants \
  test_module_contracts test_doc_coverage test_unified_doc_paths

# Core kernel & counterexamples
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_simple test_counterexamples test_launch test_ui

# Autonomous loop, agent DX & MCP profiles
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_agent_modules test_real_llm_autonomous_loop \
  test_v0101_agent_dx test_v0110_structural_overhaul

# AutoLab Chimera full suite
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_chimera_phase1 test_chimera_phase2_c1 \
  test_chimera_phase2_c2 test_chimera_phase2_c3

# Studio UI v5.0 pure renderers & HTTP security
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_ui_modules test_studio_ui test_studio_agent_chat test_v083_wave_p2 test_v0120_ui_ux test_v0130_ux_redesign
```

---

## Complete Test Inventory by Domain (55 Files: 2 Helpers + 53 Suites)

### 1. Shared Test Fixtures & Doubles (2 Files)

| File | Responsibility |
|---|---|
| [`fakes.py`](fakes.py) | Deterministic stand-ins for `nvidia-smi`, `docker`, `systemctl`, and duck-typed MuJoCo / Isaac Sim adapters |
| [`support.py`](support.py) | Shared temporary home/pool fixtures, synthetic specs, local HTTP/MCP/PhysLab harnesses & wheel helpers |

### 2. Invariants, Contracts & Documentation Gates (5 Suites)

| File | Responsibility |
|---|---|
| [`test_check_invariants.py`](test_check_invariants.py) | Positive & negative tests for core invariants (`I1`–`I16`) |
| [`test_physical_invariants.py`](test_physical_invariants.py) | Positive & adversarial negative tests for extension invariants (`P1`–`P12`) |
| [`test_module_contracts.py`](test_module_contracts.py) | Fast (<1 s) CI-enforced 3-tier boundary, signature, payload & 5-term verdict contracts ([`../docs/interfaces.md`](../docs/interfaces.md)) |
| [`test_doc_coverage.py`](test_doc_coverage.py) | Enforces 10 directory READMEs, `AGENTS.md`, `docs/agent-development-guide.md`, 74/74 module listings, docstrings & zero broken relative links |
| [`test_unified_doc_paths.py`](test_unified_doc_paths.py) | Verifies doc/path hygiene (no deprecated tutorial paths or license/Claude leaks), 50/50 template catalog & MCP superset |

### 3. Tier 1 Core Kernel, Runner, Ledger & Core UI (10 Suites)

| File | Responsibility |
|---|---|
| [`test_simple.py`](test_simple.py) | Core examples end-to-end, CLI == MCP equivalence, and architectural boundaries S-1..S-6 |
| [`test_counterexamples.py`](test_counterexamples.py) | 30 regression tests rebuilding 20 historical defects from [`../docs/design.md`](../docs/design.md) |
| [`test_launch.py`](test_launch.py) | Agent launch: module pins, non-fallback `{node, gpu}` targets, `--detach` & approval digests |
| [`test_bridges.py`](test_bridges.py) | Operator-approved local Unix domain socket bridges across `spec`, `pool`, `runner`, and `node` |
| [`test_intervention_axis.py`](test_intervention_axis.py) | Optional domain-neutral intervention axis in `judge` and core `ui` |
| [`test_core_onboarding.py`](test_core_onboarding.py) | First-time onboarding: `pool.yaml` hot reload, fail-fast `--pool`, and `pool init` |
| [`test_autonomous_loop.py`](test_autonomous_loop.py) | Parallel `ExpLock` execution, lock-aware orphan recovery, and MCP concurrency |
| [`test_mr1_operations.py`](test_mr1_operations.py) | `setsid` MCP `exp_run` survival, read-only `run_log`/`run_artifact`, and operational commands |
| [`test_mr2_compose_single.py`](test_mr2_compose_single.py) | `spec.compose` option overrides and `single` measurement mode |
| [`test_mr3_capture.py`](test_mr3_capture.py) | `capture runtime`/`cache`, `provision --from-python` adoption & tamper detection |
| [`test_ui.py`](test_ui.py) | Core `autolab ui` read-only guarantees (GET/HEAD only, HTML escaping, 0 ledger byte changes) |

### 4. Physical AI, Simulators, Tutorials & Onboarding (8 Suites)

| File | Responsibility |
|---|---|
| [`test_env_and_safety.py`](test_env_and_safety.py) | Unit & adversarial tests for `autolab_p.env` and `autolab_p.safety` (clearances, envelopes) |
| [`test_rollout_and_room.py`](test_rollout_and_room.py) | `autolab_p.rollout` (episodes, metrics, `trajectory.svg`) and `autolab_p.room` coordination |
| [`test_sim_bridges.py`](test_sim_bridges.py) | Simulator bridges (`MuJoCo`, `Isaac Sim`, `Isaac Lab`), runtime probing, onboarding & scaffolding |
| [`test_physical_pipeline_cli_mcp.py`](test_physical_pipeline_cli_mcp.py) | End-to-end integration & adversarial tests for `autolab_p.pipeline`, `cli`, and `mcp` |
| [`test_physical_onboarding.py`](test_physical_onboarding.py) | One-line `install.sh` archive onboarding, auto `pool init` & selective 50/50 template installation |
| [`test_core_tutorials.py`](test_core_tutorials.py) | End-to-end verification of AI/ML Easy Starters (`tutorials/starters/01..02`) |
| [`test_physical_tutorials.py`](test_physical_tutorials.py) | End-to-end verification of Physical AI Easy Starters (`tutorials/starters/03..05`) |
| [`test_benchmark_harnesses_and_setup.py`](test_benchmark_harnesses_and_setup.py) | All 5 benchmark micro-suites E2E, one-shot `setup_problem` CLI/MCP & certification hooks |

### 5. Autonomous Research Loop, Studio UI & Agent DX (11 Suites)

| File | Responsibility |
|---|---|
| [`test_agent_workflow.py`](test_agent_workflow.py) | Template `--name` pin namespacing, `env sync-assets`, and pure MCP agent workflows |
| [`test_agent_modules.py`](test_agent_modules.py) | Standalone unit tests for `agent_backends`, `agent_sandbox`, `agent_ops`, `agent_loop`, and `agent` |
| [`test_real_llm_autonomous_loop.py`](test_real_llm_autonomous_loop.py) | Open-ended LLM autonomous loop, 0-write sandbox guards, honest PhysX UDS & refresh behavior |
| [`test_studio_ui.py`](test_studio_ui.py) | Studio UI rendering, decomposition re-exports, version alignment & PEP 8 readability gate (`<=120` chars, 0 semicolons) |
| [`test_ui_modules.py`](test_ui_modules.py) | Standalone pure unit tests for the 4-stage Studio UI pipeline (`ui_common` -> `ui_views`) |
| [`test_studio_agent_chat.py`](test_studio_agent_chat.py) | Studio UI bilingual EN/KO i18n, honest AI status, AI-backed Auto Mode & MITNC-1.0 refusal |
| [`test_v071_audit_fixes.py`](test_v071_audit_fixes.py) | Empty-home UI hot-switch, truthful disconnected controls & P0/P1 UI audit fixes |
| [`test_v0101_agent_dx.py`](test_v0101_agent_dx.py) | Wave DX1 & DX2 Agent-DX regressions (dual MCP registration, `include_sources`, review/brief ergonomics) |
| [`test_v0110_structural_overhaul.py`](test_v0110_structural_overhaul.py) | Wave S1 structural regressions (`P7` bounds, 3-way pointers, `stage_manifest.json`, `--profile core` 18 tools, `source_files`) |
| [`test_v0120_ui_ux.py`](test_v0120_ui_ux.py) | Wave D2 Studio UI v4.2 regressions (3-way pointer strips, secondary `Δ`, `#failures` diff strip, unrunnable callout, Chimera pipe-flow/untried/SVG ablation, `/guide` 0-SQLite & EN/KO CSP parity) |
| [`test_v0130_ux_redesign.py`](test_v0130_ux_redesign.py) | Wave UX1 Studio UI v5.0 user-centered UX regressions (`UX-1`–`UX-8`: 3-sec Home cards, auto y-axis trend SVG, hypothesis-first titles, decision-order Exp Detail, `>=6` failure fold, identical compare collapse, top composer + reverse chat/rounds, `--manage` `POST /templates/setup` CSRF/Origin/RO-405, single-line Chimera flow, topbar mode & auto-refresh clarity) |

### 6. AutoLab Chimera (4 Suites)

| File | Responsibility |
|---|---|
| [`test_chimera_phase1.py`](test_chimera_phase1.py) | End-to-end Collect/Decompose/Recombine/Compete, CLI, marginal ablation, lineage & fail-closed security |
| [`test_chimera_phase2_c1.py`](test_chimera_phase2_c1.py) | Wave C1: `autolab-chimera-mcp` (12 tools), `verify`, `export-winner`, `export-report`, offline `demo` & migration |
| [`test_chimera_phase2_c2.py`](test_chimera_phase2_c2.py) | Wave C2: LLM-First 5 upgrades (`brief`, `default_harness`, matrix, pin inheritance) & Studio `/chimera` views |
| [`test_chimera_phase2_c3.py`](test_chimera_phase2_c3.py) | Wave C3/C4: 27 adversarial red-team regressions (private-path firewall, symlinks, hardware gates, report sanitization) |

### 7. v0.8+ Reliability, Wave Regressions & Red-Team Audits (14 Suites)

| File | Responsibility |
|---|---|
| [`test_adversarial_reliability.py`](test_adversarial_reliability.py) | Permanent 30-check adversarial reliability suite (Axes A–F) |
| [`test_quick_wins.py`](test_quick_wins.py) | Quick Wins QW-1..QW-5 (CI checks, subprocess isolation, search-replace 0-write guards, typing) |
| [`test_v08_wave1.py`](test_v08_wave1.py) | Wave 1 (`A01`–`A05`): single comparison kernel, 5-role separation, human decision ledger & `research_resume` |
| [`test_v08_wave2.py`](test_v08_wave2.py) | Wave 2 (`A06`–`A08`): streaming `metrics_index`, `autolab.project.v1`, `import-results` & Studio v0.8 reports |
| [`test_v08_wave3_demo.py`](test_v08_wave3_demo.py) | Wave 3 (`A09`–`A10`): RoboDojo adapter, copy-restore migration & 9-item first-public-demo E2E suite |
| [`test_v082_wave_r1.py`](test_v082_wave_r1.py) | Wave R1: core trust kernel, `review` fail-closed gates, concurrency & `CI-01` regressions |
| [`test_v082_wave_r2.py`](test_v082_wave_r2.py) | Wave R2: `dev` vs. `final_certification` isolation (`EV-01`/`EV-02`) & benchmark anti-cheating |
| [`test_v082_wave_r3.py`](test_v082_wave_r3.py) | Wave R3: `envelope.py` causal tracing, `DC-01`/`DC-02` atomic decisions, `resume`, migration & `RV-01` |
| [`test_v082_wave_r4.py`](test_v082_wave_r4.py) | Wave R4: CLI/MCP/Studio single-source parity, local CSRF security & 9-axis `verifier.py` gate |
| [`test_v082_wave_r5.py`](test_v082_wave_r5.py) | Wave R5: 19 second-red-team security, index, verifier & decision hardening regressions |
| [`test_v082_wave_r6.py`](test_v082_wave_r6.py) | Wave R6: final 5 third-red-team edge-case regressions |
| [`test_v083_wave_p1.py`](test_v083_wave_p1.py) | Wave P1: 38 PART A deep-audit regressions (core, physical, benchmarks & security) |
| [`test_v083_wave_p2.py`](test_v083_wave_p2.py) | Wave P2: 19 PART B regressions (Studio UI v4.0/v4.1 security, certification UI, envelopes & installer) |
| [`test_v083_wave_p3.py`](test_v083_wave_p3.py) | Wave P3/P4: main security & Chimera red-team hardening regressions |
