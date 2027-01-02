# `autolab_p/` — Unified Research, Physical AI, Agent & Studio Layer (Tier 3)

## Purpose

`autolab_p/` is the user-facing and agent-facing orchestration layer built on top of `autolab` (Tier 1) and read-only `autolab_chimera` adapters (Tier 2). It provides first-class research `Problem` lifecycles, append-only human decision ledgers, isolated external certification (`dev` vs. `final_certification`), general command-adapter & post-hoc import pipelines, frontier-LLM autonomous experimentation with a 9-axis pre-execution verifier, Physical AI safety envelopes and simulator bridges, a 43-tool MCP server (`--profile core` exposes 18 tools), and the Zero-JS bilingual Studio UI v5.0 (including `/guide` and `/chimera`).

---

## Tier & Import Boundaries

- **Tier**: **Tier 3 (Orchestration, Physical AI, Agent & Studio UI)**
- **Allowed imports**: `autolab_p.*` (strictly respecting `LAYERS` DAG below), `autolab.*` (ONLY in non-surface core modules, never in `SURFACES` — `P3`), read-only `autolab_chimera` adapters (`ui_view`, `ops` backup/restore), stdlib, `PyYAML>=6.0`.
- **Strictly forbidden (AST-enforced by `P1`–`P12`)**:
  - **ZERO `sqlite3` / `autolab.ledger` access** anywhere in `autolab_p/` (`P1_no_direct_sqlite`).
  - **ZERO hardware/platform/host names** from [`../tools/invariants/banned-physical.txt`](../tools/invariants/banned-physical.txt) in any file under `autolab_p/` (`P2_no_hardcoded_names`).
  - **Surface isolation (`P3_import_direction`)**: Surface modules (`cli`, `mcp`, `resume`, `projects`, `project_import`, `robodojo_*`, `migration`, `certification`, `verifier`, `agent*`, `ui*`) must never import `autolab.*` directly — they route through `autolab_p.pipeline` (or lower `autolab_p` modules in `LAYERS`).
  - **No scripted tutorial hacks or NL intent routers (`P8`)** in `agent*.py`.
  - **No silent exception swallowing (`P11`)** anywhere in `autolab_p/`.

### Internal Layer DAG (`tools/check_physical_invariants.py::LAYERS`)

```text
Domain Leaves:     env, safety, room, templates, robodojo_spec, agent_backends, ui_common, ui_report
Mid-Level Core:    rollout(safety), problems(templates), decisions(problems),
                   decision_evidence(problems, decisions), scaffold(env, templates),
                   adapters(scaffold), sim(env, safety, rollout, scaffold, adapters),
                   bootstrap(env, safety, templates, problems, adapters, sim)
Hub Orchestrator:  pipeline(env, safety, rollout, room, templates, problems, decisions,
                            decision_evidence, scaffold, adapters, sim, bootstrap)
Research & Verify: verifier(pipeline, agent_backends),
                   agent_sandbox(agent_backends, verifier),
                   agent_ops(pipeline, agent_backends, agent_sandbox),
                   agent_loop(pipeline, agent_backends, agent_sandbox, agent_ops),
                   agent(pipeline, agent_backends, agent_sandbox, agent_loop),
                   resume(pipeline, decisions, agent_backends, agent_sandbox, agent_loop),
                   certification(pipeline, agent_backends, agent_sandbox, agent_loop),
                   project_import(pipeline, problems), projects(pipeline, problems, project_import),
                   robodojo_adapter(pipeline, problems, robodojo_spec),
                   migration(pipeline, problems, bootstrap)
Studio UI (4-stg): ui_charts(ui_common), ui_v08(ui_common), ui_agent_view(ui_common),
                   ui_compare(ui_common, ui_v08), ui_detail(ui_common, ui_charts),
                   ui_views(ui_common, ui_charts, ui_compare, ui_detail, ui_agent_view, ui_v08),
                   ui_loader(pipeline, agent, ui_common, resume, projects, robodojo_adapter, certification),
                   ui_http(pipeline, ui_common, ui_loader, ui_report),
                   ui(pipeline, agent, ui_common, ui_loader, ui_views, ui_http)
Entry Surfaces:    cli(pipeline, agent_sandbox, agent_loop, resume, projects, robodojo_adapter,
                       migration, certification, verifier, ui_loader, ui_report),
                   mcp(pipeline, agent_sandbox, agent_loop, resume, projects, robodojo_adapter, verifier)
```

---

## Complete Module Table (40 / 40 Modules in 5 Responsibility Groups)

### Group 1 — Research Lifecycle (10 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`pipeline.py`](pipeline.py) | `2.12` | Central Tier 3 hub over `autolab.pipeline`: 4-axis binding, clearance, problems, decisions & reviews | Specs/exp/problem inputs -> ledger-backed plans, runs, reviews & status | `PhysLab`, `has_ledger`, `create_problem`, `attach_experiment_to_problem`, `update_problem_roles`, `list_decisions`, `prior_hold_decisions`, `propose_decision_draft` | `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_v08_wave1.py`, `tests/test_v0110_structural_overhaul.py` |
| [`problems.py`](problems.py) | `1.5` | First-class Problem store (`<home>/problems/<id>.json`), file locking & 3-way pointer management | Problem spec & role updates -> locked `autolab_p.problem.v1` record | `ProblemError`, `problems_dir`, `workspaces_dir`, `slugify_problem_id`, `validate_problem_id`, `problem_lock`, `load_problem_record`, `list_problem_records` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_v0110_structural_overhaul.py` |
| [`decisions.py`](decisions.py) | `1.1` | Append-only human decision ledger (`<home>/decisions/<problem_id>.jsonl`) & optimistic concurrency | Decision draft / action (`adopt`/`hold`/`reject`) -> `autolab_p.decision.v1` entry | `DecisionError`, `decisions_dir`, `list_decisions`, `list_drafts`, `prior_hold_decisions`, `propose_decision_draft`, `record_decision` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py` |
| [`decision_evidence.py`](decision_evidence.py) | `1.0` | Server-side decision evidence verification & atomic causal envelope binding (`DC-01` / `DC-02`) | Home + problem + decision payload -> verified evidence & atomic ledger+role commit | `verify_and_record_decision` | `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p1.py` |
| [`bootstrap.py`](bootstrap.py) | `1.3` | Experiment overviews (`<home>/overviews/`), one-shot `setup_problem`, sim onboarding & enrichment | Template/workspace + options -> initialized problem, specs & optional baseline run | `PhysError`, `overviews_dir`, `set_experiment_overview`, `get_experiment_overview`, `enrich_exp_for_problem`, `compose_detailed_overview`, `compose_setup_overview`, `setup_problem` | `tests/test_benchmark_harnesses_and_setup.py`, `tests/test_v082_wave_r5.py`, `tests/test_v0101_agent_dx.py` |
| [`resume.py`](resume.py) | `1.2` | Crash-safe research state restoration & slot-level recovery (`autolab.research_state.v1`) | Home + problem ID -> reconciled state, resumable slots & next actions | `research_resume` | `tests/test_v08_wave1.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r5.py` |
| [`certification.py`](certification.py) | `1.2` | Frozen-candidate external certification on isolated `final_certification` split (`EV-01`) | Home + problem + frozen exp/arm -> isolated certification record & unseen metrics | `certifications_dir`, `get_certification`, `list_certifications`, `certification_exp_ids`, `certify_candidate`, `register_cli`, `dispatch_cli` | `tests/test_v082_wave_r2.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v083_wave_p2.py` |
| [`migration.py`](migration.py) | `1.1` | Copy-restore migration (`migrate-verify`, including `<home>/chimera/`), SHA-256 audit & rollback export | Source home + target dir -> verified migrated copy or rollback export | `MigrationError`, `migrate_and_verify`, `export_rollback_decisions`, `verify_preserved_original`, `register_cli`, `dispatch_cli` | `tests/test_v08_wave3_demo.py`, `tests/test_chimera_phase2_c1.py`, `tests/test_chimera_phase2_c3.py` |
| [`projects.py`](projects.py) | `1.1` | General project command adapter (`autolab.project.v1`), 0-exec `project check` & run execution | `project.yaml` -> validated spec or sealed project run record | `project_runs_dir`, `project_check`, `project_run`, `list_project_runs`, `register_cli`, `dispatch_cli` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |
| [`project_import.py`](project_import.py) | `1.0` | Post-hoc existing results importer (`import-results`) & shared JSON/CSV/media/metric helpers | Existing metrics/CSV/media dir -> exploratory imported result record (`RV-01`) | `ProjectError`, `imports_dir`, `atomic_json`, `finite_num`, `sha256_file`, `assert_not_private_home_path`, `load_json_file`, `parse_bool_flag` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r3.py`, `tests/test_v083_wave_p3.py` |

### Group 2 — Agent & 9-Axis Verifier (6 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`agent_backends.py`](agent_backends.py) | `1.4` | External AI backend resolution (`openai` / `codex` / `gemini`), MITNC-1.0 Claude block & structured client | Config/env + `PromptPayload` -> `BackendSpec` / `BackendProposal` | `AutoModeError`, `BackendSpec`, `PromptPayload`, `BackendProposal`, `assert_no_claude_cmd`, `resolve_backend`, `invoke_payload`, `invoke_openai_tools` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_v082_wave_r2.py` |
| [`agent_sandbox.py`](agent_sandbox.py) | `1.6` | Pure candidate staging sandbox, 0-write patch guards, `stage_manifest.json` & workspace scanner | Workspace + hypothesis/edits -> `WorkspaceSpecs` / `StagedCandidate` (`stage_id`) | `WorkspaceSpecs`, `StagedCandidate`, `sanitize_project_name`, `truncate_text`, `sanitize_dev_record`, `benchmark_tree_digest`, `assert_sim_only_workspace`, `scan_workspace_specs` | `tests/test_agent_modules.py`, `tests/test_quick_wins.py`, `tests/test_v0110_structural_overhaul.py` |
| [`agent_ops.py`](agent_ops.py) | `1.3` | Shared autonomous-loop helpers: chat history, workspace prep, dev record loading & writable lab | Home + problem -> chat history, auto/jobs paths & sanitized dev summaries | `chat_path`, `auto_dir`, `jobs_dir`, `atomic_json`, `load_history`, `append_history`, `clear_history`, `writable_lab` | `tests/test_agent_modules.py`, `tests/test_real_llm_autonomous_loop.py`, `tests/test_v0110_structural_overhaul.py` |
| [`agent_loop.py`](agent_loop.py) | `1.8` | Linear autonomous experimentation loop & 3 atomic ops (`observe_problem`, `stage`, `run_candidate`) | Home + problem + staged candidate/budget -> `Observation` / `RunOutcome` / auto session | `Observation`, `RunOutcome`, `record_stage_message`, `observe_problem`, `run_candidate`, `load_auto_session`, `start_auto`, `stop_auto` | `tests/test_agent_modules.py`, `tests/test_v08_wave1.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py` |
| [`agent.py`](agent.py) | `2.0` | Agent-native Studio bridge: explicit UI actions + 100% frontier LLM tool/CLI delegation (zero NL routers, `P8`) | Home + problem + user message -> structured chat reply & optional executed tool actions | `chat` | `tests/test_agent_modules.py`, `tests/test_studio_agent_chat.py`, `tests/test_v0101_agent_dx.py` |
| [`verifier.py`](verifier.py) | `1.1` | 9-axis agentic verification gate & `replay-check` (`autolab_p.verification_gate.v1`, anti-gaming, immutability) | Workspace + candidate files/diff -> 9-axis pass/fail gate & replay verification report | `check_parser`, `check_signatures`, `check_properties`, `snapshot_workspace_dirs`, `check_isolation`, `check_immutable_evaluator`, `check_anti_gaming`, `check_contract` | `tests/test_v082_wave_r4.py`, `tests/test_v082_wave_r5.py`, `tests/test_v082_wave_r6.py` |

### Group 3 — Physical AI & Simulator (9 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`env.py`](env.py) | `1.2` | Machine-free Physical AI environment specs (`autolab_p.environment.v1`), asset sync & immutable pins | `env.yaml` -> validated spec, synced assets & `autolab_p.environment_record.v1` | `EnvError`, `env_dir`, `validate_env`, `load_env`, `sync_env_assets`, `register_env`, `resolve_env`, `list_envs` | `tests/test_env_and_safety.py`, `tests/test_agent_workflow.py`, `tests/test_module_contracts.py` |
| [`safety.py`](safety.py) | `1.2` | Hard safety envelopes, runtime step monitoring & fail-closed hardware clearance enforcement | Safety config + telemetry / clearance -> pass, clipped action, or `SafetyError` | `SafetyError`, `SafetyEnvelope`, `SafetyMonitor`, `clearance_required`, `require_clearance` | `tests/test_env_and_safety.py`, `tests/test_rollout_and_room.py`, `tests/test_adversarial_reliability.py` |
| [`rollout.py`](rollout.py) | `1.1` | Rollout artifact recording, statistical evaluation to `autolab.metrics.v1` & Zero-JS `trajectory.svg` | Episode trajectories -> sealed metrics JSON, episode logs & SVG chart | `RolloutRecorder`, `render_trajectory_svg`, `evaluate_rollout`, `write_evaluation` | `tests/test_rollout_and_room.py`, `tests/test_physical_tutorials.py` |
| [`room.py`](room.py) | `1.0` | Run-scoped multi-participant coordination room with idempotency, visibility & append-only events | Run dir + room messages -> ordered coordination events | `RoomError`, `Room` | `tests/test_rollout_and_room.py`, `tests/test_physical_invariants.py` |
| [`scaffold.py`](scaffold.py) | `2.0` | Project scaffolding for MuJoCo, Isaac Sim & Isaac Lab; re-exports modular template helpers | Engine + dest + scene -> runnable project skeleton with specs | `scaffold_project` | `tests/test_sim_bridges.py`, `tests/test_studio_ui.py` |
| [`adapters.py`](adapters.py) | `1.1` | Duck-typed simulator adapters (MuJoCo, Isaac Sim, Isaac Lab) & runtime environment probing | Simulator engine / Python env -> standardized step/reset adapter & probe report | `MuJoCoAdapter`, `IsaacSimAdapter`, `IsaacLabAdapter`, `probe_runtime_env` | `tests/test_sim_bridges.py`, `tests/test_studio_ui.py` |
| [`sim.py`](sim.py) | `2.0` | Safety-monitored rollout sessions, sealed stage scoring & unified simulator facade | Adapter + safety monitor + policy -> scored rollout episodes & stage metrics | `EpisodeContext`, `SimSession`, `score_stage` | `tests/test_sim_bridges.py`, `tests/test_physical_tutorials.py`, `tests/test_studio_ui.py` |
| [`robodojo_spec.py`](robodojo_spec.py) | `1.1` | External RoboDojo adapter spec validation (0-exec), verification scope metadata & parity math | `robodojo_adapter.yaml` + episode logs -> validated spec, aggregates & parity report | `RobodojoError`, `verification_scope`, `load_spec`, `spec_digest`, `check_robodojo_adapter`, `compute_episode_aggregates`, `compare_robodojo_parity` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |
| [`robodojo_adapter.py`](robodojo_adapter.py) | `1.1` | External RoboDojo episode execution, single-runner `flock` crash-safe queue & CLI dispatch | Validated RoboDojo spec + policy server -> resumed/completed episode evaluation records | `evals_dir`, `RobodojoResumeQueue`, `run_robodojo_episodes`, `list_robodojo_evals`, `register_cli`, `dispatch_cli` | `tests/test_v08_wave3_demo.py`, `tests/test_v082_wave_r3.py`, `tests/test_v082_wave_r6.py` |

### Group 4 — Studio UI v5.0 (11 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`ui_common.py`](ui_common.py) | `2.2` | Shared UI primitives: strict CSP, bilingual EN/KO `i18n.json` loader, badges, `short_pin`, topbar mode & app shell | Lang + keys/elements -> escaped HTML fragments & shell chrome | `Refused`, `e`, `tr`, `human_metric`, `short_pin`, `detect_lang`, `resolve_lang`, `is_finite_num`, `can_compare` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_charts.py`](ui_charts.py) | `1.0` | Zero-JS inline SVG charts (Arm CI whisker comparison & auto-scaled Problem progress trend) | Numeric arm/round series -> inline `<svg>` chart markup | `arm_chart`, `problem_trend_chart` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_report.py`](ui_report.py) | `1.0` | Pure sanitized local report exporter (Markdown, formula-safe CSV, canonical JSON) | Loaded experiment ViewData -> sanitized MD/CSV/JSON report bytes | `sanitize_text`, `sanitize_value`, `build_exp_report`, `render_report_md`, `render_report_csv`, `render_report_json` | `tests/test_v08_wave2.py`, `tests/test_v082_wave_r5.py`, `tests/test_v083_wave_p2.py` |
| [`ui_v08.py`](ui_v08.py) | `2.0` | Studio v5.0 UX fragment renderers (home attention strip, 3-way pointer strip, slim problem header, sub-tabs, collapsible identical cases) | ViewData + lang -> modular pure HTML page fragments | `fmt_budget`, `human_next_action`, `render_home_attention_strip`, `render_robodojo_scope_inner`, `render_robodojo_scope_fold`, `is_robodojo_problem`, `render_problem_header`, `render_problem_subtabs` | `tests/test_ui_modules.py`, `tests/test_v0120_ui_ux.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_compare.py`](ui_compare.py) | `2.0` | Pure side-by-side Experiment Comparison view renderer (`/problem/<id>/compare`) | Loaded comparison ViewData + lang -> escaped HTML comparison page | `render_compare_conclusion_banner`, `render_compare` | `tests/test_ui_modules.py`, `tests/test_v08_wave2.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_detail.py`](ui_detail.py) | `2.0` | Pure detail view renderers (decision-order Experiment Detail, split Safety/Trajectory panels, Run Detail) | Loaded exp/run ViewData + lang -> escaped detail HTML pages | `render_exp`, `render_run` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_agent_view.py`](ui_agent_view.py) | `2.1` | Pure Studio Agent Chat & Auto Mode control panel renderers (top composer & reverse-chronological timeline) | Agent state + history + lang -> HTML chat/auto controls (with CSRF hidden fields) | `ho_chip`, `auto_rounds_html`, `auto_control_html`, `render_agent`, `render_problem_agent_tab` | `tests/test_ui_modules.py`, `tests/test_studio_agent_chat.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_views.py`](ui_views.py) | `2.1` | Pure top-level page renderers (3-sec Home cards, hypothesis-first Problem list, one-click Templates, `/guide`) | ViewData + lang -> full Zero-JS HTML pages | `render_problems`, `render_problem`, `render_experiments`, `render_pool`, `render_specs`, `render_templates`, `render_guide` | `tests/test_ui_modules.py`, `tests/test_studio_ui.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui_loader.py`](ui_loader.py) | `2.0` | Read-only Studio ViewData loader aggregating pipeline, metrics_index, resume, certifications, 3-way pointers & `/guide` | Home + query params -> pure ViewData dicts (0 SQLite created on empty home) | `safe_auto_session`, `assert_not_cert_target`, `enrich_exp`, `load_problems`, `load_problem`, `load_compare`, `load_experiments`, `load_exp`, `load_guide` | `tests/test_v071_audit_fixes.py`, `tests/test_v08_wave2.py`, `tests/test_v0120_ui_ux.py` |
| [`ui_http.py`](ui_http.py) | `1.1` | HTTP POST security guards (Origin/Sec-Fetch-Site/CSRF/Content-Type), template setup validation & verified media/report responders | HTTP request headers/body/path -> validated payload or fail-closed HTTP error | `int_param`, `check_id`, `check_post_origin`, `validate_decide_payload`, `validate_agent_auto_payload`, `validate_agent_chat_payload`, `validate_template_setup_payload`, `serve_verified_media`, `serve_import_media` | `tests/test_v082_wave_r4.py`, `tests/test_v083_wave_p2.py`, `tests/test_v0130_ux_redesign.py` |
| [`ui.py`](ui.py) | `5.0` | AutoLab Studio v5.0 HTTP server & linear router (loopback-only, RO default, `--manage` `POST /templates/setup`, `--agent`, `/chimera`, `/guide`) | HTTP GET/HEAD/POST -> rendered HTML/CSS/SVG/JSON responses | `view_problems`, `view_problem`, `view_compare`, `view_experiments`, `view_exp`, `view_run`, `view_pool`, `view_specs`, `view_guide` | `tests/test_studio_ui.py`, `tests/test_studio_agent_chat.py`, `tests/test_v0130_ux_redesign.py` |

### Group 5 — Surfaces & Glue (4 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`__init__.py`](__init__.py) | pkg (`0.13.1`) | Package entry point & unified distribution version constant | Import -> `__version__` | `__version__` | `tests/test_studio_ui.py`, `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_doc_coverage.py` |
| [`templates.py`](templates.py) | `1.3` | Modular 50/50 template catalog (5 starters + 5 benchmark harnesses), on-demand install & `--name` copy | Template ID / filter -> catalog list, installed files, or namespaced workspace copy | `SimError`, `catalog_entry`, `list_templates`, `install_templates`, `copy_template` | `tests/test_agent_workflow.py`, `tests/test_physical_onboarding.py`, `tests/test_unified_doc_paths.py` |
| [`cli.py`](cli.py) | `2.10` | Unified CLI (`autolab-p`): setup, observe, stage, run-candidate, review, certify, decide, resume, ui, sim, etc. | Argv -> JSON stdout / HTTP UI server & exit status | `build`, `dispatch`, `main` | `tests/test_physical_pipeline_cli_mcp.py`, `tests/test_v08_wave1.py`, `tests/test_v08_wave2.py` |
| [`mcp.py`](mcp.py) | `2.13` | Unified MCP server (`autolab-p-mcp`): **43 tools** full / **18 tools** under `--profile core` (`CORE_PROFILE_TOOLS`) | Stdio JSON-RPC -> validated tool dispatch via `autolab.rpc.JsonRpcServer` | `Server`, `main` | `tests/test_agent_workflow.py`, `tests/test_v0101_agent_dx.py`, `tests/test_v0110_structural_overhaul.py`, `tests/test_physical_invariants.py` |

---

## Extension Invariants (`P1`–`P12`) & Pitfalls

- **`P1`–`P6`**: No direct SQLite (`P1`), no banned hardware/platform/host names (`P2`), strict `LAYERS` DAG & surface isolation (`P3`), machine-free schemas under [`schemas/`](schemas/README.md) (`P4`), `MODULE_VERSION` in every versioned module + docstring + `pipeline.MODULE_VERSIONS` (`P5`), no secrets (`P6`).
- **`P7_module_size_cap`**: Every `autolab_p/*.py` `<= 1,500` lines (non-UI total `<= 35,000`, total `<= 50,000`).
- **`P8_no_scripted_agent_hacks`**: Zero hardcoded tutorial markers or NL intent-router `if` trees in `agent*.py`.
- **`P9_honest_evidence_tier`**: Local default benchmark tutorials stay `evidence_tier: smoke`; external backends fail closed with `real_backend_required`.
- **`P10_installer_cli_contract`**: `install.sh` keeps `--` separators & non-fatal guards for Codex/Gemini MCP registration; zero Claude Code recommendations.
- **`P11_no_silent_error_swallowing`**: Zero bare `except:` or silent `except Exception: pass / return None`.
- **`P12_docs_tool_count_sync`**: Keep `43` (`autolab-p-mcp`), `12` (`autolab-mcp`), `12` (`autolab-chimera-mcp`) synchronized across docs, skills, `install.sh`, `agent.py`, `i18n.json`, and `.github/workflows/ci.yml`.
- **Subdirectories**: See [`schemas/README.md`](schemas/README.md) and [`ui_assets/README.md`](ui_assets/README.md).
