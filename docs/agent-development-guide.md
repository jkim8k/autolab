# AutoLab Agent Development Guide

Practical playbook for coding agents extending or modifying AutoLab without breaking architectural boundaries, security gates, or CI contracts. Read [`AGENTS.md`](../AGENTS.md) and [`docs/interfaces.md`](interfaces.md) first.

---

## 1. Checklist: Adding or Updating an MCP Tool

AutoLab exposes three stdio JSON-RPC 2.0 MCP servers sharing [`autolab/rpc.py`](../autolab/rpc.py):
- `autolab/mcp.py` (`autolab-mcp`) — **12 tools** (Tier 1 core only)
- `autolab_p/mcp.py` (`autolab-p-mcp`) — **43 tools** full / **18 tools** under `--profile core` (`CORE_PROFILE_TOOLS`)
- `autolab_chimera/mcp.py` (`autolab-chimera-mcp`) — **12 tools** (Tier 2, zero SQLite)

Before committing any MCP tool change:

1. **Implement behind the layer boundary**:
   - Core tools call `autolab.pipeline` only (`I4`).
   - `autolab_p` tools call allowed `LAYERS["autolab_p.mcp"]` modules only (`P3` — never import `autolab.*` directly).
   - `autolab_chimera` tools call `autolab_chimera.*` modules only (never `sqlite3`, `autolab.ledger`, or `autolab_p`).
2. **Define strict JSON Schema in `_SPEC`**:
   - Set `"additionalProperties": False` on object inputs; fail closed via `ToolError` on unknown fields or unsafe IDs.
   - Keep `MODULE_VERSION` updated in both the module constant and module docstring (`I15`/`P5`).
3. **Update `CORE_PROFILE_TOOLS` (if adding a core-loop tool in `autolab_p/mcp.py`)**:
   - Keep `--profile core` focused on the primary autonomous experiment loop (currently 18 tools) and update any profile-size assertions in `tests/test_v0110_structural_overhaul.py`.
4. **Synchronize `P12_docs_tool_count_sync` everywhere**:
   - [`README.md`](../README.md)
   - [`skills/autolab/SKILL.md`](../skills/autolab/SKILL.md) and [`skills/autolab-p/SKILL.md`](../skills/autolab-p/SKILL.md)
   - [`install.sh`](../install.sh)
   - [`autolab_p/agent.py`](../autolab_p/agent.py)
   - [`autolab_p/ui_assets/i18n.json`](../autolab_p/ui_assets/i18n.json)
   - [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) Step 7 (`len(core_mcp.TOOLS)`, `len(phys_mcp.TOOLS)`, `len(chimera_mcp.TOOLS)`, `len(phys_mcp.CORE_PROFILE_TOOLS)`)
5. **Verify**:
   ```sh
   python3 -B tools/check_invariants.py
   PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
     test_physical_invariants test_v0101_agent_dx \
     test_v0110_structural_overhaul test_module_contracts
   ```

---

## 2. Checklist: Adding or Updating a Studio UI View

Studio UI (`autolab_p/ui*.py`) follows a strict 4-stage linear pipeline (`ui_common -> ui_charts/ui_v08/ui_compare/ui_detail/ui_agent_view -> ui_views -> ui_loader/ui_http -> ui`):

1. **Zero-JS & Strict CSP**:
   - Never emit `<script>`, inline `on*=` event handlers, external CDN URLs, or third-party fonts.
   - All HTML responses keep `Content-Security-Policy: default-src 'none'; style-src 'self'; img-src 'self' data:; media-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`.
   - Escape all untrusted text via `ui_common.e(...)` and validate IDs via `ui_http.check_id(...)`.
2. **Strict Read-Only Loader vs. Pure Renderer Split (`P3`)**:
   - Assemble read-only ViewData dicts in [`autolab_p/ui_loader.py`](../autolab_p/ui_loader.py) (zero SQLite creation on empty homes!).
   - Keep pure HTML string builders in `ui_views.py`, `ui_v08.py`, `ui_detail.py`, `ui_compare.py`, `ui_agent_view.py`, or `ui_charts.py`. Pure renderers must **not** import `pipeline`, `agent`, or `autolab.*`.
   - Route HTTP GET/POST handlers in [`autolab_p/ui.py`](../autolab_p/ui.py) with CSRF/Origin/Content-Type guards in [`autolab_p/ui_http.py`](../autolab_p/ui_http.py). Remember: default `autolab-p ui` stays 100% read-only (`POST` returns `405` unless `--manage` / `--agent` is enabled), and `POST /problems` is permanently refused (`405`).
3. **Bilingual EN/KO Symmetry & Canonical Verdicts**:
   - Add every new UI string to **both** `"en"` and `"ko"` in [`autolab_p/ui_assets/i18n.json`](../autolab_p/ui_assets/i18n.json) (natural Korean — avoid awkward passive translations; preserve `?lang=en|ko` across links and hidden form inputs).
   - Map all 5 `autolab.review.v1` verdicts (`improved`, `regressed`, `tied`, `constraint_violated`, `inconclusive`) to semantic tones (`ok`/`bad`/`info`/`warn`, never fallback `"na"`).
4. **Calm Enterprise Styling (`autolab_p/ui_assets/style.css`)**:
   - Use existing Zinc/Neutral CSS variables (`--bg`, `--surface`, `--border`, `--ink`, `--ok-dot`, etc.) for automatic light/dark mode support. Avoid rainbow gradients, heavy card top-bars, or emoji status badges.
5. **Line Caps & Readability**:
   - Keep every `autolab_p/ui*.py` file `<= 1,500` lines (`P7`), `<= 120` chars/line, zero semicolons, and add unit coverage in `tests/test_ui_modules.py` and `tests/test_studio_ui.py`.
6. **Verify**:
   ```sh
   python3 -B tools/check_invariants.py
   PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
     test_ui_modules test_studio_ui test_v083_wave_p2 test_module_contracts
   ```

---

## 3. Checklist: Adding an AutoLab Chimera Operation

`autolab_chimera/` is a standalone Tier 2 package:

1. **Tier 2 Boundary**:
   - Allowed imports: `autolab_chimera.*`, public `autolab.*` (`pipeline`, `envelope`, `digest`, `store`, `spec`, `rpc`, `pool`), stdlib, `PyYAML>=6.0`.
   - Strictly forbidden: `sqlite3`, `autolab.ledger`, `autolab_p.*`. Read-only paths must never create `autolab.sqlite`.
2. **Fail-Closed Guards (`autolab_chimera/guards.py` & `store.py`)**:
   - Validate IDs/slots via `store.validate_id` / `store.validate_slot`.
   - Enforce `guards.assert_no_symlink_ancestors`, `guards.assert_not_private_home_path` (private-split & ledger firewall), `guards.assert_no_hardware_gate` (dev/simulation-only), and `guards.check_disk_files_not_claude` (`MITNC-1.0`).
   - Persist state atomically via `store.atomic_json` under file lock (`store.chimera_lock`) with explicit schema constants (`autolab_chimera.<kind>.v1`).
3. **Causal Tracing (`autolab.envelope`)**:
   - Emit append-only causal envelopes via `autolab.envelope.emit_message` so `autolab-chimera verify` and `autolab-p trace-messages` can audit lineage end-to-end.
4. **Surface & Contract Wiring**:
   - Wire into `autolab_chimera/cli.py`, `autolab_chimera/mcp.py` (update `P12` + `ci.yml` if tool count changes), `autolab_chimera/__init__.py`, and read-only `autolab_chimera/ui_view.py` if visible in Studio `/chimera`.
   - Document any new public signature or schema in [`docs/interfaces.md`](interfaces.md) and lock it in `tests/test_module_contracts.py`.
5. **Verify**:
   ```sh
   python3 -B tools/check_invariants.py
   PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
     test_chimera_phase1 test_chimera_phase2_c1 \
     test_chimera_phase2_c2 test_chimera_phase2_c3 test_module_contracts
   ```

---

## 4. Checklist: Adding a Tutorial or Benchmark Harness

Templates live under `tutorials/starters/` (easy onboarding) and `tutorials/benchmarks/` (benchmark harnesses):

1. **Honest Evidence Tier (`P9`)**:
   - Local deterministic micro-suites MUST declare `evidence_tier: smoke` in default `environment/env.yaml` and `exp*-ab.yaml`.
   - Any external physics/simulator backend (`physics_backend: physx` or similar) MUST fail closed with `real_backend_required` rather than silently substituting a mock result.
2. **Strict `dev` vs. `final_certification` Isolation**:
   - Benchmark evaluators must expose a fast `dev` split for exploration and a separate unseen `final_certification` (`held_out` / `perturbed` / `trap`) split evaluated only through `autolab-p certify` on frozen candidates.
   - Never leak certification split records into `dev` observations, and declare explicit `pass_env` allowlists in `benchmark.yaml` when external LLM/harness env vars are needed.
3. **Catalog, Portability & Policy**:
   - Register the template in [`autolab_p/templates.py`](../autolab_p/templates.py) so `template list` / `template install` / `template copy --name` namespace all spec pins cleanly.
   - Keep specs 100% machine-free (`I5`/`P4`), avoid deprecated path names (`test_unified_doc_paths.py`), and never recommend Claude Code (`P10`).
4. **Verify**:
   ```sh
   python3 -B tools/check_invariants.py
   PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
     test_unified_doc_paths test_core_tutorials \
     test_physical_tutorials test_benchmark_harnesses_and_setup
   ```

---

## 5. Complete 74-Module -> Test Files Mapping (`module -> test_files`)

Every Python module across `autolab/` (18), `autolab_chimera/` (13), `autolab_p/` (40), and `tools/` (3) mapped to its primary verification suites:

### 5.1 Tier 1 — `autolab/` (18 modules)

| Module | Primary Test Files |
|---|---|
| `autolab/__init__.py` | `tests/test_studio_ui.py`, `tests/test_module_contracts.py`, `tests/test_doc_coverage.py` |
| `autolab/cli.py` | `tests/test_simple.py`, `tests/test_launch.py`, `tests/test_core_onboarding.py`, `tests/test_mr1_operations.py`, `tests/test_mr3_capture.py` |
| `autolab/digest.py` | `tests/test_counterexamples.py`, `tests/test_simple.py`, `tests/test_check_invariants.py` |
| `autolab/envelope.py` | `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r4.py`, `tests/test_module_contracts.py`, `tests/test_chimera_phase1.py` |
| `autolab/judge.py` | `tests/test_counterexamples.py`, `tests/test_intervention_axis.py`, `tests/test_adversarial_reliability.py`, `tests/test_v082_wave_r1.py` |
| `autolab/ledger.py` | `tests/test_counterexamples.py`, `tests/test_autonomous_loop.py`, `tests/test_v082_wave_r1.py`, `tests/test_v083_wave_p1.py` |
| `autolab/mcp.py` | `tests/test_simple.py`, `tests/test_launch.py`, `tests/test_mr1_operations.py`, `tests/test_mr2_compose_single.py`, `tests/test_v0101_agent_dx.py` |
| `autolab/metrics_index.py` | `tests/test_v08_wave2.py`, `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r5.py`, `tests/test_adversarial_reliability.py` |
| `autolab/node.py` | `tests/test_counterexamples.py`, `tests/test_bridges.py`, `tests/test_adversarial_reliability.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p1.py` |
| `autolab/ops.py` | `tests/test_mr1_operations.py`, `tests/test_mr3_capture.py`, `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r1.py` |
| `autolab/pipeline.py` | `tests/test_simple.py`, `tests/test_counterexamples.py`, `tests/test_launch.py`, `tests/test_autonomous_loop.py`, `tests/test_v08_wave1.py`, `tests/test_v082_wave_r1.py` |
| `autolab/pool.py` | `tests/test_core_onboarding.py`, `tests/test_launch.py`, `tests/test_bridges.py`, `tests/test_v083_wave_p1.py` |
| `autolab/review.py` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r1.py`, `tests/test_v082_wave_r4.py`, `tests/test_v082_wave_r5.py`, `tests/test_v0101_agent_dx.py`, `tests/test_module_contracts.py` |
| `autolab/rpc.py` | `tests/test_v0101_agent_dx.py`, `tests/test_studio_ui.py`, `tests/test_simple.py` |
| `autolab/runner.py` | `tests/test_simple.py`, `tests/test_counterexamples.py`, `tests/test_launch.py`, `tests/test_bridges.py`, `tests/test_v082_wave_r1.py` |
| `autolab/spec.py` | `tests/test_counterexamples.py`, `tests/test_launch.py`, `tests/test_mr2_compose_single.py`, `tests/test_bridges.py`, `tests/test_adversarial_reliability.py` |
| `autolab/store.py` | `tests/test_counterexamples.py`, `tests/test_simple.py`, `tests/test_mr3_capture.py`, `tests/test_v082_wave_r1.py` |
| `autolab/ui.py` | `tests/test_ui.py`, `tests/test_studio_ui.py`, `tests/test_intervention_axis.py`, `tests/test_v071_audit_fixes.py` |

### 5.2 Tier 2 — `autolab_chimera/` (13 modules)

| Module | Primary Test Files |
|---|---|
| `autolab_chimera/__init__.py` | `tests/test_chimera_phase1.py`, `tests/test_studio_ui.py`, `tests/test_doc_coverage.py` |
| `autolab_chimera/brief.py` | `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v0101_agent_dx.py`, `tests/test_module_contracts.py` |
| `autolab_chimera/cli.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_chimera/collect.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v083_wave_p3.py` |
| `autolab_chimera/compete.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py` |
| `autolab_chimera/components.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_chimera/demo.py` | `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py` |
| `autolab_chimera/guards.py` | `tests/test_chimera_phase2_c3.py`, `tests/test_v083_wave_p3.py`, `tests/test_module_contracts.py` |
| `autolab_chimera/mcp.py` | `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_chimera/ops.py` | `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py` |
| `autolab_chimera/recombine.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py` |
| `autolab_chimera/store.py` | `tests/test_chimera_phase1.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_v083_wave_p3.py` |
| `autolab_chimera/ui_view.py` | `tests/test_chimera_phase2_c2.py`, `tests/test_chimera_phase2_c3.py`, `tests/test_module_contracts.py` |

### 5.3 Tier 3 — `autolab_p/` (40 modules)

| Module | Primary Test Files |
|---|---|
| `autolab_p/__init__.py` | `tests/test_studio_ui.py`, `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_doc_coverage.py` |
| `autolab_p/adapters.py` | `tests/test_sim_bridges.py`, `tests/test_studio_ui.py` |
| `autolab_p/agent.py` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_studio_agent_chat.py`, `tests/test_v0101_agent_dx.py` |
| `autolab_p/agent_backends.py` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_v082_wave_r2.py`, `tests/test_v082_wave_r5.py` |
| `autolab_p/agent_loop.py` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_v08_wave1.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_p/agent_ops.py` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_v082_wave_r2.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_p/agent_sandbox.py` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_quick_wins.py`, `tests/test_v082_wave_r2.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_p/bootstrap.py` | `tests/test_benchmark_harnesses_and_setup.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p1.py`, `tests/test_v0101_agent_dx.py` |
| `autolab_p/certification.py` | `tests/test_v082_wave_r2.py`, `tests/test_benchmark_harnesses_and_setup.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/cli.py` | `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_agent_workflow.py`, `tests/test_v08_wave1.py`, `tests/test_v08_wave2.py`, `tests/test_v082_wave_r4.py` |
| `autolab_p/decision_evidence.py` | `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p1.py` |
| `autolab_p/decisions.py` | `tests/test_v08_wave1.py`, `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py` |
| `autolab_p/env.py` | `tests/test_env_and_safety.py`, `tests/test_agent_workflow.py`, `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_module_contracts.py` |
| `autolab_p/mcp.py` | `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_agent_workflow.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py`, `tests/test_physical_invariants.py` |
| `autolab_p/migration.py` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c3.py` |
| `autolab_p/pipeline.py` | `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_agent_workflow.py`, `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_p/problems.py` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_chimera_phase2_c2.py`, `tests/test_v0110_structural_overhaul.py` |
| `autolab_p/project_import.py` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v083_wave_p1.py`, `tests/test_v083_wave_p3.py` |
| `autolab_p/projects.py` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py`, `tests/test_v083_wave_p1.py` |
| `autolab_p/resume.py` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py` |
| `autolab_p/robodojo_adapter.py` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py`, `tests/test_v083_wave_p1.py` |
| `autolab_p/robodojo_spec.py` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |
| `autolab_p/rollout.py` | `tests/test_rollout_and_room.py`, `tests/test_physical_tutorials.py` |
| `autolab_p/room.py` | `tests/test_rollout_and_room.py`, `tests/test_physical_invariants.py` |
| `autolab_p/safety.py` | `tests/test_env_and_safety.py`, `tests/test_rollout_and_room.py`, `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_adversarial_reliability.py` |
| `autolab_p/scaffold.py` | `tests/test_sim_bridges.py`, `tests/test_studio_ui.py` |
| `autolab_p/sim.py` | `tests/test_sim_bridges.py`, `tests/test_physical_tutorials.py`, `tests/test_studio_ui.py` |
| `autolab_p/templates.py` | `tests/test_agent_workflow.py`, `tests/test_physical_onboarding.py`, `tests/test_unified_doc_paths.py`, `tests/test_studio_ui.py` |
| `autolab_p/ui.py` | `tests/test_studio_ui.py`, `tests/test_studio_agent_chat.py`, `tests/test_v08_wave2.py`, `tests/test_v083_wave_p2.py`, `tests/test_chimera_phase2_c2.py` |
| `autolab_p/ui_agent_view.py` | `tests/test_ui_modules.py`, `tests/test_studio_agent_chat.py`, `tests/test_v071_audit_fixes.py` |
| `autolab_p/ui_charts.py` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py` |
| `autolab_p/ui_common.py` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v082_wave_r4.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/ui_compare.py` | `tests/test_ui_modules.py`, `tests/test_v08_wave2.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/ui_detail.py` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/ui_http.py` | `tests/test_v082_wave_r4.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p2.py`, `tests/test_v083_wave_p3.py` |
| `autolab_p/ui_loader.py` | `tests/test_v071_audit_fixes.py`, `tests/test_v08_wave2.py`, `tests/test_v083_wave_p2.py`, `tests/test_v083_wave_p3.py` |
| `autolab_p/ui_report.py` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/ui_v08.py` | `tests/test_ui_modules.py`, `tests/test_v08_wave2.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/ui_views.py` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v083_wave_p2.py` |
| `autolab_p/verifier.py` | `tests/test_v082_wave_r4.py`, `tests/test_v082_wave_r5.py`, `tests/test_v082_wave_r6.py` |

### 5.4 Verification Tooling — `tools/` (3 modules)

| Module | Primary Test Files |
|---|---|
| `tools/check_invariants.py` | `tests/test_check_invariants.py`, `tests/test_physical_invariants.py`, `tests/test_quick_wins.py`, `tests/test_v0110_structural_overhaul.py` |
| `tools/check_core_invariants.py` | `tests/test_check_invariants.py`, `tests/test_doc_coverage.py` |
| `tools/check_physical_invariants.py` | `tests/test_physical_invariants.py`, `tests/test_adversarial_reliability.py`, `tests/test_v0110_structural_overhaul.py`, `tests/test_doc_coverage.py` |
