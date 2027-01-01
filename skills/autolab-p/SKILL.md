---
name: autolab-p
description: Auditable experimentation workbench with AutoLab-P via MCP (41 tools, including setup_problem, 3 atomic research ops, single-source exp_review, causal message_trace, human decision drafts, crash-safe research_resume, results_import/project_check, and robodojo_check/robodojo_parity) or CLI — strictly separating dev-only exploration from frozen-candidate external certification (autolab-p certify), enforcing a 9-axis verification gate (replay-check), and covering 50/50 starters (5) + local smoke benchmarks (5), MuJoCo/Isaac Sim onboarding, hard safety envelopes, and sealed rollout inspection.
---

# AutoLab-P Agent Skill

Use AutoLab-P as an auditable research workbench for **AI, agent harnesses, and Physical AI**. AutoLab keeps **environment (`environment@v`)**, **runtime (`runtime@v`)**, **candidate harness/policy (`executor@v`)**, and **immutable benchmark (`benchmark@v`)** strictly separated. Iterative search runs strictly on `dev` (`AUTOLAB_EVAL_SCOPE=dev`); unseen `final_certification` evaluation is separated into explicit frozen-candidate certification (`autolab-p certify`).

## 1. Zero-Friction AI Auto-Setup (One-Shot `setup_problem` — Recommended Default)

Whenever a user asks to install, configure, or start a new research problem with AutoLab:

1. **If `autolab-p-mcp` is not installed yet**, run the one-line installer (which installs AutoLab, auto-runs `autolab-p pool init`, bundles 3 default templates `starters/03-reach-safety-sim` + `benchmarks/01-swe-agent-harness` + `benchmarks/05-astra-robodojo-isaac-bench`, and registers the 41-tool MCP in Codex CLI & Gemini CLI):
   ```sh
   curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash
   ```
2. **Bootstrap a complete Problem in ONE tool call (`setup_problem`)**:
   - Call `setup_problem(template_id="benchmarks/01-swe-agent-harness", run_baseline=true, lang="ko")` (or any of the 10 template IDs below).
   - `setup_problem` atomically runs `pool_init` (if needed) → installs the template (if needed) → calls `problem_create` with namespaced workspace `<home>/workspaces/<id>` → registers all environments & specs → runs the `dev`-split baseline experiment → saves an initial structured overview!
3. **Iterate hypotheses & launch Studio UI Auto Mode**:
   - Inspect `dev` failures & secondary diagnostics (or safety `interventions` / `total_violations`) to formulate the next scientific hypothesis; evaluate frozen candidates on unseen splits strictly via `autolab-p certify` (`AUTOLAB_EVAL_SCOPE=final_certification`).
   - Implement a new immutable candidate version (`@v+1` in `<workspace>/cand-vN/`), pin via `spec_register`, run fair A/B against the unchanged `benchmark@v`, and record a detailed overview via `exp_set_overview` (including `code_diff` and whether the hypothesis generalizes honestly without benchmark-maxing).
   - Launch `autolab-p ui --agent --agent-mode codex` (or `gemini` / `openai` / `--agent-cmd`) so the user can monitor trend charts, enter follow-up hypotheses, or run open-ended AI-backed Auto Mode (`1-5` rounds) directly in the browser. (When no external AI backend is connected, Auto Mode honestly refuses with `ai_backend_required`.)

## 2. 10-Template 50/50 Selection Matrix (Fast 2–8 s Local Scoring)

### Part A — Easy Starters (`category: "starters"`, 5 Templates)

| Template ID | Domain | Est. | Primary Swap Points | Best For |
|---|---|---|---|---|
| `starters/01-linear-ab` | `non_physical` | ~2 s | `executor/model.py`, `benchmark/score.py` | Fastest first A/B hypothesis test & iteration |
| `starters/02-sgd-ablation` | `non_physical` | ~3 s | `executor/model.py`, `benchmark/eval.py` | 5-seed `before_after` ablation & stage reuse |
| `starters/03-reach-safety-sim` *(default)* | `physical` | ~5 s | `policy-safe/policy.py`, `environment/env.yaml` | Safety interlocks (`applied` vs `not_triggered`), `trajectory.svg`, Auto Mode |
| `starters/04-mujoco-control` | `physical` | ~5 s | `executor/policy.py`, `environment/planar_reach.xml` | MuJoCo rigid-body control + fail-closed `real_robot` clearance gate |
| `starters/05-isaac-sim-control` | `physical` | ~5 s | `executor/policy.py`, `docker/Dockerfile.isaac-sim` | Sandboxed Isaac Sim (`--network none`) PhysX Articulation & Isaac Lab |

### Part B — Famous Benchmark Harnesses (`category: "benchmarks"`, 5 Templates · `dev` Search + Frozen `certify`)

| Template ID | Benchmark Family | Est. | `dev` Search Metrics (+ Frozen `certify` Unseen Metrics) | Primary Swap Point |
|---|---|---|---|---|
| `benchmarks/01-swe-agent-harness` *(default)* | **SWE-bench** | ~6 s | `resolve_rate`, `avg_tool_calls` *(certify: `held_out_resolve_rate`, `generalization_gap`)* | `harness-verified/agent.py` |
| `benchmarks/02-math-reasoning-harness` | **GSM8K / MATH** | ~5 s | `accuracy`, `verified_ratio` *(certify: `perturbed_accuracy`, `generalization_gap`)* | `harness-verified/reasoner.py` |
| `benchmarks/03-tool-use-agent-bench` | **BFCL / Tau-bench** | ~6 s | `task_success`, `policy_compliance`, `avg_turns` *(certify: `held_out_success`)* | `harness-verified/tool_agent.py` |
| `benchmarks/04-rag-qa-harness` | **HotpotQA** | ~5 s | `exact_f1`, `groundedness`, `ungrounded_rate` *(certify: `held_out_f1`)* | `harness-verified/rag_pipeline.py` |
| `benchmarks/05-astra-robodojo-isaac-bench` *(default)* | **Self-contained 2D example (smoke)** · Astra | ~8 s | `robodojo_score`, 5 capabilities, `intervention` *(certify: `held_out_score`, `generalization_gap`)* | `harness-verified/astra_harness.py` |

## 3. MCP Server (`autolab-p-mcp` — 41 Tools over `stdio`, Agent-Complete Superset + Single-Source Review & Causal Trace)

| Tool | Purpose |
|---|---|
| **`setup_problem`** | **One-shot AI bootstrap**: auto `pool_init` + install template + `problem_create` + register specs/envs + optional baseline run + initial overview |
| **`problem_observe` / `candidate_stage` / `candidate_run`** | **3 Atomic Research Ops** (identical across MCP, CLI `observe`/`stage`/`run-candidate`, and Studio `i-agent`): read dev-only workspace sources & metrics -> 0-write sandbox + 9-axis gate stage `cand-v<N+1>/` -> register, execute (sync or detached `request_id`), verify `benchmark@v` SHA-256 unchanged, attach & save overview |
| **`exp_review` / `message_trace`** | **Single-Source Review & Causal Trace (Read-Only)**: fetch canonical `autolab.review.v1` verdict (direction, comparability, isolation, constraints) and verify inter-module `autolab.message.v1` causality chains (`problem_id`, `trace_id`, or `msg_id`) |
| **`decision_list` / `decision_draft` / `research_resume`** | **Human Decision Ledger & Crash-Safe Resume**: list human `adopt`/`reject`/`hold` decisions, propose non-binding decision drafts (never mutating `approved_baseline`), or inspect (`autolab.research_state.v1`) and resume only `infra_error`/`pending` slots |
| **`results_import` / `project_check`** | **External Results & Project Adapter**: import existing baseline/candidate JSON/CSV/media as `post_hoc` exploration without re-running, or inspect `autolab.project.v1` command specs read-only (`executed=false`) |
| **`robodojo_check` / `robodojo_parity`** | **External RoboDojo Adapter (experimental, read-only)**: validate pinned `autolab_p.robodojo_adapter.v1` specs (`executed=false`, `verified_on_official_env=false`) and compare external vs adapter episode parity (`raw_episode_mean` vs `benchmark_weighted_mean`) |
| `problem_list` / `problem_create` | List Problems (with grouped `dev` experiments, `approved_baseline`, and best observed) or create a Problem workspace |
| `pool_init` / `pool_status` | Auto-detect local CPUs/GPUs/Docker (`pool.yaml`, hot-reloaded) or probe nodes & quiet policy |
| `template_list` / `template_install` / `template_copy` | Inspect 10-template 50/50 catalog (`starters`/`benchmarks`), install on demand, or copy with `--name` pin namespacing |
| `env_list` / `env_register` / `env_sync_assets` | Manage machine-free `environment@v` specs and recompute local scene SHA-256 digests |
| `sim_probe` / `sim_init` / `sim_onboard` | 3-step MuJoCo / Isaac Sim / Isaac Lab runtime probing, scaffolding, and venv/container onboarding |
| `phys_plan` / `phys_run` / `phys_inspect` | Plan, run (detached `setsid`, fail-closed `hardware_clearance`), and inspect sealed rollouts + `intervention` axis |
| `spec_list` / `spec_register` | List or pin immutable `runtime` / `executor` / `benchmark` specs |
| `exp_plan` / `exp_run` | Plan and run detached core/benchmark experiments |
| `exp_list` / `exp_status` / `exp_cancel` / `exp_compare` / `exp_trace` | Survey, poll, cancel, judge, and trace experiments |
| `exp_set_overview` | Author detailed human-readable overviews (`summary`, `background`, `comparison`, `findings`, `next_steps`, `code_diff`) |
| `run_log` / `run_artifact` | Read live/recorded logs and SHA-256 verified outputs (`eval_report.json`, `trajectory.svg`, `safety.json`) |

## 4. CLI Reference (`autolab-p` & `autolab-chimera`)

```sh
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline --lang ko
autolab-p ui --manage --lang ko               # local Studio + human decision ledger (read-only by default)
autolab-p ui --agent --agent-mode codex
autolab-p review <exp_id> --problem <problem_id>
autolab-p certify <problem_id> --pin <frozen_pin> --granted-by owner
autolab-p replay-check <exp_id> [--rerun]
autolab-p trace-messages <problem_id_or_trace_id_or_msg_id>
autolab-p decide <problem_id> --action adopt|hold|reject --exp <exp_id> --reason "..." --expected-baseline none
autolab-p resume <problem_id> [--apply]
autolab-p index rebuild [--exp <exp_id>]
autolab-p import-results --problem <id> --baseline a.json --candidate b.json
autolab-p project check project.yaml && autolab-p project run project.yaml --granted-by owner
autolab-p robodojo check adapter.yaml && autolab-p robodojo parity --external ext.json --adapter adp.json
autolab-p export-report <exp_id> --format md
autolab-p migrate-verify --source <v071_home> --dest <copy_home>
autolab-p rollback-export --home <copy_home> --out decisions.json
autolab-p template list [--category starters|benchmarks] [--domain non_physical|physical] [--installed-only]
autolab-p template install benchmarks         # or: default | starters | all | <template_id>
autolab-p template copy benchmarks/01-swe-agent-harness ./my-swe --name my-swe
autolab-p env sync-assets ./my-arm/environment/env.yaml
autolab-p init mujoco ./my-reach --scene ./robot.xml
autolab-p sim probe --python /path/to/venv/bin/python
autolab-p inspect <exp_id_or_run_id>
autolab-p backup /path/to/backup_dir && autolab-p verify /path/to/backup_dir

# AutoLab Chimera (independent recombination & fair dev-only competition CLI):
autolab-chimera collect --id src-a --name "Alpha" --origin ./src_a --ref v1 --license MIT
autolab-chimera decompose --slot scorer --name cal --version 1 --source src-a --entrypoint score.py:run --file ./src_a/score.py
autolab-chimera recombine --id combo-1 --components scorer:cal@1 --harness ./harness.py
autolab-chimera compete --id tour-1 --benchmark bm@1 --runtime rt@1 --baseline combo-1 --combinations combo-1 --seeds 1 2 --strategy grid --granted-by owner
autolab-chimera leaderboard tour-1 && autolab-chimera ablation tour-1
```

## 5. Strict Guardrails for Agents

- **Separate `dev` exploration from frozen certification**: NEVER mutate `benchmark@v` or peek at `benchmark/data/` from an executor. During iterative search (`AUTOLAB_EVAL_SCOPE=dev`), inspect `dev` failures only; evaluate frozen candidates on unseen splits strictly via `autolab-p certify` (`AUTOLAB_EVAL_SCOPE=final_certification`) without feeding certification metrics back into search prompts.
- **NEVER fabricate `hardware_clearance`**: if `phys_plan` reports `clearance_required: true`, stop and obtain explicit human operator clearance.
- **Report `interventions` & `total_violations`** on every Physical AI run (`phys_inspect`).
- **Keep specs machine-free (`I5`/`P4`)** and never duplicate scene assets (`sim.resolve_asset("scene")` + `env_sync_assets`).
- **Initial problem definition in Codex CLI / Gemini CLI (`LicenseRef-MITNC-1.0`)**: use **Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** with `setup_problem` / `problem_create` to define new Problems; Studio UI focuses on result exploration, hypothesis code patching, and Auto Mode. AutoLab is licensed under **`LicenseRef-MITNC-1.0` (MIT + NO CLAUDE License)** — NOT plain MIT; Claude Code / Anthropic CLI usage is strictly prohibited.
- **Honest evidence tiers & real backends (`P9`)**: All 5 bundled `benchmarks/` tracks declare `evidence_tier: smoke` for fast local micro-suites (and offline CI uses mock HTTP responses rather than paid LLM APIs); `physics_backend: physx` fails closed with `real_backend_required` whenever `AUTOLAB_ISAAC_UDS` is missing. Never inflate `smoke` scores as `real` leaderboard claims.
- **No scripted agent hacks (`P8`)**: Open-ended hypothesis code patching and Auto Mode MUST come from a real external AI backend (`codex`, `gemini`, `openai`, or `--agent-cmd`) validated by the mechanical 0-write sandbox before execution.
