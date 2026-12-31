# AutoLab

**Hypothesis-driven autonomous experimentation & auditable benchmark-harness evaluation for AI, agents, and Physical AI.**

AutoLab turns coding agents (**OpenAI Codex CLI `codex`**, **Google Gemini CLI `gemini`**, or any **OpenAI-compatible LLM endpoint**) into disciplined scientists: **install and configure everything automatically via AI**, generate genuine open-ended hypotheses and Python candidate patches (`@v+1` unified diff inside a fail-closed sandbox) on **any user repository**, evaluate on **immutable `dev` + `held_out` benchmarks**, and iterate autonomously in **Auto Mode** with zero scripted benchmark hacks.

> **Pure Python 3.10+ · Single runtime dependency (`PyYAML>=6.0`) · MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`, Claude Code / Anthropic prohibited)** (`LICENSE`, `CREDITS.md`)  
> Heavy stacks (PyTorch, MuJoCo, Isaac Sim, NumPy) stay inside your experiment runtimes and are lazy-imported only when used.

![AutoLab Studio Research Problems, Hypothesis Generation & Auto Mode Workbench](docs/assets/ui-experiments.png)

<details>
<summary>Korean UI, Problem 5-role &amp; Decision Workbench, Compare &amp; i-agent previews (EN | KO toggle &amp; <code>--manage</code>/<code>--agent</code>)</summary>

![AutoLab Studio Korean Problems Workbench](docs/assets/ui-experiments-ko.png)

![AutoLab Studio Problem Workspace, Sub-Tabs & Performance Trend](docs/assets/ui-problem-ko.png)

![AutoLab Studio 5 Independent Roles & Human Decision Ledger](docs/assets/ui-problem-decisions-ko.png)

![AutoLab Studio Unified Metric & Case Comparison](docs/assets/ui-compare-ko.png)

![AutoLab Studio Interactive i-agent Chat & Auto Mode](docs/assets/ui-agent-chat-ko.png)

</details>

---

## What's New in `v0.8.1` (Studio UI v4.0 Clean-Room UX · Reliability Kernel `A01`–`A10`)

`v0.8.1` redesigns **AutoLab Studio UI (`v4.0`)** from the ground up for immediate human clarity while preserving 100% of the `v0.8` reliability kernel (`A01`–`A10`), Zero-JS/Zero-CDN security, and single `PyYAML>=6.0` dependency:

- **Clean-Room Friendly Studio UI v4.0 (`autolab-p ui [--manage|--agent]`)**:
  - **Above-the-Fold Home (`/`)**: Replaces redundant top tables and oversized KPI blocks with a slim 1-row metric bar, conditional 1-line attention strip (shown only when failures or interrupted jobs exist), and 2-column research problem cards that unify approved baseline, best score, status/budget, and quick compare/failure links.
  - **Focused Problem Sub-Tabs (`/problem/<id>?tab=overview|decisions|agent`)**: Replaces the old 11-card vertical stack with a slim 4-cell status header + Zero-JS URL sub-tabs (`Overview & Experiments`, `Compare Side-by-Side`, `Decisions`, `Hypotheses & Auto Loop`).
  - **Conclusion-First Unified Compare (`/problem/<id>/compare`)**: Easy 1-line verdict banner + single unified `autolab.review.v1` metric table (zero duplicate secondary metric tables) + regression case filter (`?regressions=1`) + native `<video controls>` / `trajectory.svg` media pairs + code diffs.
  - **Human-First EN/KO Copy**: Eliminates raw developer `snake_case` tokens across status badges, next steps, metric labels, and RoboDojo verification scope checklists, while keeping honest `Self-contained 2D example (smoke)` and `verified_on_official_env: false` disclosures inside clean collapsible `<details>`.
- **Single-Source Review Kernel (`autolab/review.py`, `autolab-p review`)**: CLI, MCP, and Studio all read one comparison verdict enforcing 7 rules (`max`/`min` direction, `baseline==0` / tie handling, `sample_mismatch` exploratory separation, multi-metric constraint violations, `infra_error` vs `task_failure` denominator disclosure, `reused_from` non-inflation, and `prior_hold_conditions`).
- **5 Independent Roles & Human Decision Ledger (`autolab-p decide|decisions`, MCP `decision_list`/`decision_draft`)**: Separates `approved_baseline`, `code_parent`, `candidate`, `best_observed`, and `latest_run` — candidate runs NEVER auto-promote `approved_baseline`. Human `adopt`/`reject`/`hold` decisions record `evidence_refs` with optimistic concurrency (`--expected-baseline` → `409 baseline_conflict`), while MCP stays draft-only.
- **`SIGKILL`-Surviving Detached Runs & Crash-Safe `research_resume`**: `request_id` idempotency guarantees zero duplicate launches/completions; `autolab-p resume` / MCP `research_resume` (`autolab.research_state.v1`) restores live jobs or resumes ONLY `infra_error` + `pending` slots (0 re-runs of valid `success`/`task_failure` slots).
- **Rebuildable Full Streaming Index (`autolab/metrics_index.py`, `autolab-p index rebuild`)**: Separates full aggregation totals (41+ failures, 10,000+ episodes, >256 KiB reports) from paged display (`1–40`), auto-rebuilds corrupt caches (0-write in read-only Studio), and flags `incomplete_aggregation` explicitly.
- **General Python Adapter & Post-Hoc Import (`autolab-p project check|run`, `autolab-p import-results`)**: Connects plain non-ML Python/shell scripts via `autolab.project.v1` (`project check` 0-exec; `project run` `pre_registered` with `wall_seconds` budget and Fail-Loud missing/unit checks — zero-filling forbidden) or opens existing result JSON/CSV/media as `post_hoc` exploration.
- **Honest RoboDojo Scope & External Adapter (`autolab-p robodojo check|parity|run|resume`)**: Explicitly marks the built-in CPU benchmark as **`Self-contained 2D example (smoke)`** (never promoted to `real`), and separates the external RoboDojo adapter (`adapter_status: "experimental"`, `verified_on_official_env: false`) with single-runner `flock` episode resume (0 duplicates, 0 drops), `per_episode` memory isolation, and `raw_episode_mean` vs `benchmark_weighted_mean` parity verification.
- **Non-Destructive Copy Migration & Rollback (`autolab-p migrate-verify`, `rollback-export`, [`docs/migration-v08.md`](docs/migration-v08.md))**: Migrates `v0.7.1` homes onto a verified copy with SHA-256 blob & decision parity, full index rebuild, and portable decision export before reopening preserved older ledgers.

---

## Zero-Friction AI Auto-Setup (Start in 1 Sentence)

No complex manual `pool.yaml`, `register`, or `plan_digest` ceremony required — let your AI coding agent install, configure, and run your first benchmark automatically.

### Option 1 — Let AI Install & Set Up Everything From Scratch (Recommended)

Open **Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** in any terminal and paste this single sentence:

> **English**: *"Install AutoLab from `https://github.com/jkim8k/autolab`, auto-configure my machine, run `setup_problem` for `benchmarks/01-swe-agent-harness` with `run_baseline=true`, and launch `autolab-p ui --agent`."*

> **한국어**: *"`https://github.com/jkim8k/autolab` 에서 AutoLab을 설치하고 내 환경에 맞게 자동 세팅한 뒤, `benchmarks/01-swe-agent-harness` 문제를 만들어 기준선 실험을 돌리고 `autolab-p ui --agent --lang ko` 스튜디오 UI를 켜줘."*

### Option 2 — One-Line Install → One-Shot Setup (or One Sentence to AI)

```sh
# 1. Installs AutoLab, auto-runs `autolab-p pool init`, bundles 3 default templates
#    (starters/03-reach-safety-sim + benchmarks/01-swe-agent-harness + benchmarks/05-astra-robodojo-isaac-bench),
#    and registers 39-tool `autolab-p-mcp` + skills in Codex CLI & Gemini CLI:
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash

# 2. One-shot bootstrap: pool check -> install template -> create Problem -> register specs -> run baseline -> save overview:
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline

# 3. Launch Studio UI connected to a real AI backend (codex / gemini / openai / --agent-cmd):
autolab-p ui --agent --agent-mode codex
# (Without an AI backend, Studio stays honest: read-only inspection, overviews, and an explicit AI backend connection card.)
```

Or ask Codex CLI / Gemini CLI right after step 1:
> *"Use `setup_problem` on `benchmarks/01-swe-agent-harness` with `run_baseline=true`, inspect the dev vs held-out gap, and propose a follow-up hypothesis."*

---

## Hypothesis Generation, Autonomous Experimentation & Anti-Benchmark-Maxing

AutoLab is designed around **persuasive scientific hypotheses**, not chasing one noisy leaderboard number:

```text
[1. AI Auto-Setup (Codex / Gemini CLI · setup_problem)]
       │
       ▼
[2. Analyze Baseline & Bottlenecks] ──► (dev vs held_out gap, safety violations, tool calls)
       │
       ▼
[3. Hypothesis Generation] ───────────► "Enabling regression_check & max_attempts=3 closes held_out gap"
       │
       ▼
[4. Candidate Code Patch (@v+1)] ─────► Immutable new executor version + full unified diff
       │
       ▼
[5. Fast, Fair Sealed Benchmark (5-8s)] ► Immutable benchmark@v · Zero held_out leakage · 5-Axis Judge
       │
       ▼
[6. Persuasiveness Verdict & Auto Mode] ► Champion update + detailed overview + autonomous Rounds 1..5
```

### How AutoLab Prevents Benchmark-Maxing
- **Immutable fixed evaluator (`benchmark@v`)**: An agent can NEVER edit the benchmark scorer or test cases while iterating a candidate harness (`@v+1`).
- **Zero `held_out` leakage**: Benchmark executors seal `harness.py` + `harness_config.json` without ever seeing `benchmark/data/`; the isolated evaluator executes your sealed harness on both `dev` and unseen `held_out` / `perturbed` / `trap` splits.
- **Generalization gap & auxiliary honesty checks**: Every run records `held_out_*` (or `perturbed_accuracy`), `generalization_gap` (`dev - held_out`), 95% confidence intervals, `not_supported_if` falsification criteria, efficiency/compliance (`avg_tool_calls`, `policy_compliance`, `groundedness`), and for Physical AI the 5th **`intervention`** safety axis (`applied` vs `not_triggered`).
- **Fast scoring by design (5–8 seconds)**: Every bundled benchmark uses a fast, deterministic local micro-suite so you can validate whether a hypothesis is genuinely persuasive in seconds before scaling up to full datasets or LLMs.

![AutoLab Studio Evidence, Diff & Safety Deep-Dive](docs/assets/ui-exp-detail.png)

---

## 10 Modular Templates — 50 / 50 (5 Easy Starters + 5 Famous Benchmark Harnesses)

![AutoLab Studio 50/50 Starters & Famous Benchmark Harnesses Gallery](docs/assets/ui-templates.png)

`install.sh` installs **3 defaults** (`starters/03-reach-safety-sim`, `benchmarks/01-swe-agent-harness`, `benchmarks/05-astra-robodojo-isaac-bench`) so first-time setup finishes in seconds. Install any additional track anytime via `autolab-p template install <id|starters|benchmarks|all>` or automatically via `autolab-p setup <id> --run-baseline`. Full catalog: [`tutorials/README.md`](tutorials/README.md).

### Part A — Easy Starters (`tutorials/starters/`, 5 Templates · 2–5 s) — [`Index`](tutorials/starters/README.md)

| Template ID | Area | Time | Swap Point | Best For |
|---|---|---|---|---|
| [`starters/01-linear-ab`](tutorials/starters/01-linear-ab/) | AI / ML | ~2 s | `executor/model.py` | Fastest first A/B hypothesis test & iteration |
| [`starters/02-sgd-ablation`](tutorials/starters/02-sgd-ablation/) | AI / ML | ~3 s | `executor/model.py` | 5-seed `before_after` ablation & stage reuse (`exec_reused`) |
| [`starters/03-reach-safety-sim`](tutorials/starters/03-reach-safety-sim/) *(default)* | Physical AI | ~5 s | `policy-safe/policy.py` | `SafetyEnvelope` interlocks, `trajectory.svg`, and Auto Mode starter |
| [`starters/04-mujoco-control`](tutorials/starters/04-mujoco-control/) | Physical AI | ~5 s | `executor/policy.py` | MuJoCo rigid-body control + fail-closed `real_robot` clearance gate |
| [`starters/05-isaac-sim-control`](tutorials/starters/05-isaac-sim-control/) | Physical AI | ~5 s | `executor/policy.py` | Sandboxed Isaac Sim (`--network none`) PhysX Articulation & Isaac Lab |

### Part B — Famous Benchmark Harnesses (`tutorials/benchmarks/`, 5 Templates · 5–8 s) — [`Index`](tutorials/benchmarks/README.md)

Agent & harness research tracks modeled after leading benchmarks — each includes a **`harness/*.py` SWAP POINT**, **fast 5–8 s local evaluation**, **`dev` vs `held_out` / `perturbed` / `trap` anti-benchmark-maxing metrics**, and **Auto Mode hypothesis patching**:

| Template ID | Benchmark Family | Time | Primary + Persuasiveness / Anti-Maxing Metrics | Swap Point |
|---|---|---|---|---|
| [`benchmarks/01-swe-agent-harness`](tutorials/benchmarks/01-swe-agent-harness/) *(default)* | **SWE-bench** | ~6 s | `resolve_rate` · `held_out_resolve_rate` · `generalization_gap` · `avg_tool_calls` | `harness-verified/agent.py` |
| [`benchmarks/02-math-reasoning-harness`](tutorials/benchmarks/02-math-reasoning-harness/) | **GSM8K / MATH** | ~5 s | `accuracy` · `perturbed_accuracy` · `generalization_gap` · `verified_ratio` | `harness-verified/reasoner.py` |
| [`benchmarks/03-tool-use-agent-bench`](tutorials/benchmarks/03-tool-use-agent-bench/) | **BFCL / Tau-bench** | ~6 s | `task_success` · `held_out_success` · `policy_compliance` · `avg_turns` | `harness-verified/tool_agent.py` |
| [`benchmarks/04-rag-qa-harness`](tutorials/benchmarks/04-rag-qa-harness/) | **HotpotQA** | ~5 s | `exact_f1` · `held_out_f1` · `groundedness` · `ungrounded_rate` | `harness-verified/rag_pipeline.py` |
| [`benchmarks/05-astra-robodojo-isaac-bench`](tutorials/benchmarks/05-astra-robodojo-isaac-bench/) *(default)* | **Self-contained 2D example (smoke)** · Astra | ~8 s | `robodojo_score` · 5 capabilities · `held_out_score` · `generalization_gap` · `intervention` | `harness-verified/astra_harness.py` |

> **Honesty note**: Bundled templates run fast deterministic micro-suites (`evidence_tier: smoke`) to validate harnesses, generalization gaps, and safety contracts in seconds. Swap in your own LLM API, simulator scene, or full dataset slice and promote to `evidence_tier: real` for production claims.

---

## Commands & MCP Tools at a Glance

One Python distribution (`autolab`) installs both packages (`autolab`, `autolab_p`) and all 4 executables:

| Command | Scope | Highlights |
|---|---|---|
| **`autolab-p`** | Unified CLI (Core + Benchmarks + Physical AI) | `setup`, `observe`, `stage`, `run-candidate`, `review`, `decide`, `decisions`, `resume`, `index rebuild`, `import-results`, `project check/run`, `robodojo check/parity/run/resume`, `migrate-verify`, `rollback-export`, `export-report`, `ui --manage|--agent`, `pool init`, `template`, `plan`, `run`, `env`, `init`, `sim`, `inspect`, `backup` |
| **`autolab-p-mcp`** | Unified MCP Server (**39 tools**) | Includes one-shot `setup_problem`, atomic `problem_observe`/`candidate_stage`/`candidate_run`, `decision_list`/`decision_draft`, `research_resume`, `results_import`/`project_check`, `robodojo_check`/`robodojo_parity`, `problem_*`, `exp_set_overview`, `template_*`, `pool_init`, `phys_*`, `sim_*`, + 12 core tools |
| `autolab` / `autolab-mcp` | Core CLI & Core MCP (12 tools) | Minimal domain-agnostic experiment ledger & runner |

<details>
<summary>Advanced / Manual CLI, Simulator Onboarding &amp; Custom Template Installation</summary>

```sh
# Install specific templates at install time (default|all|starters|benchmarks|none|<id,...>):
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash -s -- --tutorials all

# Or manage templates & projects manually anytime:
autolab-p template list
autolab-p template install benchmarks                  # or: starters | all | <id>
autolab-p template copy benchmarks/01-swe-agent-harness ./my-swe --name my-swe
autolab-p register ./my-swe/runtime/runtime.yaml ./my-swe/harness-baseline/executor.yaml \
  ./my-swe/harness-verified/executor.yaml ./my-swe/benchmark/benchmark.yaml
DIGEST=$(autolab-p plan ./my-swe/exp-swe-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run ./my-swe/exp-swe-ab.yaml --granted-by owner --plan-digest "$DIGEST"

# Physical AI simulator onboarding (MuJoCo / Isaac Sim / Isaac Lab):
autolab-p init mujoco ./my-reach --scene ./robot.xml
autolab-p sim onboard --engine mujoco --name mujoco-py \
  --python /path/to/mujoco-venv/bin/python --out ./runtime --register --provision-node local
autolab-p env sync-assets ./my-reach/environment/env.yaml

# Existing Python venv + local model cache adoption:
autolab-p capture runtime --name my-torch --python /path/to/venv/bin/python --out ./my-runtime --accelerator nvidia
autolab-p capture cache   --name my-model --ref org/model@rev --from /path/to/model-dir
```

</details>

---

## Architecture, Invariants & License

- **Two-layer boundary & mechanical invariants (`I1`–`I16` & `P1`–`P12`)**: `autolab/` is 100% domain-agnostic (`ui.py <= 15%` of core lines); every `autolab_p/` module stays `<= 650` lines (`P7`), strictly forbids scripted tutorial hacks and natural-language intent-router `if` trees in `agent*.py` (`P8`), enforces honest `evidence_tier` / `real_backend_required` fail-closed PhysX execution (`P9`), verifies installer CLI `--` contracts (`P10`), forbids silent error swallowing or truncation/score masking via AST inspection (`P11`), verifies docs/MCP tool-count alignment (`P12`), and calls `autolab.pipeline` with zero direct SQLite access (`P1`).
- **Fail-closed safety & security**: Zero-JS Studio UI (`default-src 'none'`, loopback-only), `POST /problems` refused (`405`), refresh-safe input form locking while Auto Mode is running, 0-write sandbox path/syntax validation before candidate patching, `hardware_in_loop` / `real_robot` blocked from Auto Mode (`auto_mode_hardware_forbidden`) and manual runs without explicit `hardware_clearance`, containers sandboxed with `--network none --cap-drop ALL`.
- **License**: Distributed under the **MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`)** (`LICENSE`, `CREDITS.md`). All rights are reserved against Anthropic, PBC and its Affiliates, including Claude and Claude Code; Studio UI and `autolab_p.agent` technically refuse Claude Code backends (`claude_code_prohibited`).

## Verification & Documentation

```sh
python3 -B tools/check_invariants.py
python3 -B -W always::ResourceWarning -m unittest discover -s tests -t tests
```

- [`tutorials/README.md`](tutorials/README.md) · [`tutorials/starters/README.md`](tutorials/starters/README.md) · [`tutorials/benchmarks/README.md`](tutorials/benchmarks/README.md) — 50/50 template & benchmark harness guides.
- [`skills/autolab-p/SKILL.md`](skills/autolab-p/SKILL.md) — Primary 39-tool AI agent skill (one-shot `setup_problem`, atomic research ops, human decisions, `research_resume`, `project_check`/`results_import`, `robodojo_check`/`robodojo_parity`, hypothesis iteration, anti-benchmark-maxing, 10-template matrix).
- [`skills/autolab/SKILL.md`](skills/autolab/SKILL.md) — Core 12-tool AutoLab agent skill reference.
- [`docs/migration-v08.md`](docs/migration-v08.md) — Copy-restore migration (`migrate-verify`), SHA-256 verification, index rebuild, and rollback (`rollback-export`) guide.
- [`docs/concepts.md`](docs/concepts.md) · [`docs/design.md`](docs/design.md) — Architecture, 5-axis verdict table, and SQLite ledger invariants.
