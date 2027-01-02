# AutoLab

**An auditable experimentation workbench for comparing coding-agent candidates under identical conditions and tracing human adopt, hold, and reject decisions back to code diffs and run evidence.**

AutoLab connects coding agents (**OpenAI Codex CLI `codex`**, **Google Gemini CLI `gemini`**, or any **OpenAI-compatible LLM endpoint**) to an immutable experiment ledger, a fail-closed 0-write staging sandbox with a **9-axis verification gate** (`autolab_p/verifier.py`), **inter-module causal message tracing** (`autolab/envelope.py`), and a Zero-JS local Studio UI. During iterative exploration, candidates are evaluated on the `dev` split only; **frozen candidates** are evaluated on unseen `final_certification` splits via a separate `autolab-p certify` command.

> **Pure Python 3.10+ · Single runtime dependency (`PyYAML>=6.0`) · License: `LicenseRef-MITNC-1.0` (MIT + NO CLAUDE License — party-exclusion & redistribution terms apply; Anthropic / Claude Code prohibited, NOT plain MIT)** (`LICENSE`, `CREDITS.md`)  
> Heavy stacks (PyTorch, MuJoCo, Isaac Sim, NumPy) stay inside your experiment runtimes and are lazy-imported only when used.

![AutoLab Studio Research Problems, Hypothesis Generation & Auto Mode Workbench](docs/assets/ui-experiments.png)

<details>
<summary>Korean UI, Problem 5-role &amp; Decision Workbench, Compare &amp; i-agent previews (EN | KO toggle &amp; <code>--manage</code>/<code>--agent</code>)</summary>

![AutoLab Studio Korean Problems Workbench](docs/assets/ui-experiments-ko.png)

![AutoLab Studio Problem Workspace, Sub-Tabs & Performance Trend](docs/assets/ui-problem-ko.png)

![AutoLab Studio 5 Independent Roles & Human Decision Ledger](docs/assets/ui-problem-decisions-ko.png)

![AutoLab Studio Unified Metric & Case Comparison](docs/assets/ui-compare-ko.png)

![AutoLab Studio Interactive i-agent Chat & Auto Mode](docs/assets/ui-agent-chat-ko.png)

![AutoLab Studio Chimera Recombination Lab & Ablation (Korean)](docs/assets/ui-chimera-ko.png)

![AutoLab Studio Operations & Agent Guide (Korean)](docs/assets/ui-guide-ko.png)

</details>

---

## What's New in `v0.13.1` (2-Core CI Reliability Hardening · Step 6 Failure Annotations)

`v0.13.1` eliminates 6 low-core-count process-group, atomic-file, and resource-lifecycle race conditions and adds structured CI failure annotations while keeping **Studio UI v5.0**, `LicenseRef-MITNC-1.0`, the sole `PyYAML>=6.0` runtime dependency, and all 23 mechanical invariants unchanged:

- **Complete Process-Group Teardown (`autolab_p/projects.py`, `autolab_p/robodojo_adapter.py`)**: `_kill_process_group` always delivers best-effort `SIGKILL` to the entire process group even when the direct child exits cleanly on `SIGTERM`, preventing orphaned grandchildren from surviving timeout teardown.
- **Deterministic Atomic Sync & Resource Hygiene Across Tests**: Replaces fixed sleeps and non-atomic PID/flag/JSON writes with `tmp -> os.replace` and state-based polling (`wait_for`), closes UDS stream wrappers with `with` blocks under `-W error::ResourceWarning`, and expands tight 2-core CI deadlines.
- **Actionable CI Step 6 Failure Annotations (`.github/workflows/ci.yml`)**: Captures `unittest` output with `PIPESTATUS[0]`, emits `::error title=...::...` annotations for up to 10 `FAIL:`/`ERROR:` blocks on failure, and writes the failure tail to `$GITHUB_STEP_SUMMARY` (permanently guarded by `tests/test_quick_wins.py`).

## What's New in `v0.13.0` (Studio UI v5.0 User-Centered UX Overhaul · CI 2-Core Hardening)

`v0.13.0` introduces **Studio UI v5.0**, a user-centered UX redesign across all 24 EN/KO views alongside 2-core CI concurrency hardening, while preserving `LicenseRef-MITNC-1.0` (MIT + NO CLAUDE License), the sole `PyYAML>=6.0` runtime dependency, Zero-JS strict CSP, and all 23 mechanical invariants:

- **3-Second Scannable Home Cards (`/`)**: Removes `environment` & `Next Parent` clutter from Home cards (kept on Problem detail) in favor of a compact 2-item strip (**Approved Baseline** · **Best Score**) with single-line `short_pin` truncation (`title` full pin), latest **3** experiments only, and calm neutral gray budget styling on completed problems.
- **Deduplicated Problem Workspace & Auto Y-Axis Trend Chart (`/problem/<id>`)**: Removes the duplicate `5 Independent Research Roles` card from the Decisions tab (top `.pointer-strip` is single source of truth), promotes human hypotheses to bold primary titles with compact `#N · short_id` badges, auto-scales the progression chart Y-axis tightly around data `[min, max]` so subtle gains (`0.887` vs. `0.891`) stand out clearly, and merges Compare + Sort into one clean toolbar.
- **Decision-Ordered Experiment Detail & Noise-Free Compare (`/exp/<id>`, `/compare`)**: Reorders Experiment Detail to Conclusion/Overview → Arms & Secondary `Δ` → Failures & Safety Audit → Trajectory Gallery → Run History, defaults `#failures` `<details>` open for `1..5` failures and collapsed for `>=6`, uses hypothesis-first H1 titles, and collapses identical 0-regression case tables on `/compare` so `Code Diff` appears immediately beneath metric deltas.
- **Zero-Scroll AI Chat, One-Click Templates & Single-Line Chimera (`/agent`, `/templates`, `/chimera`)**: Moves the `/agent` composer, quick prompts, and Auto Mode launch panel above the fold with reverse-chronological chat & round timelines; adds CSRF/Origin-verified one-click `Start Now` (`POST /templates/setup`, RO `405`) in `--manage` mode plus starter recommendation labels; forces single-line Chimera pipeline flows (`.pipe-flow`) with short pins; and adds calm mode (`Read-only`/`Manage`) & explicit `↻ Auto-refresh: Off` clarity in the 52 px top bar.
- **2-Core CI Concurrency Hardening**: Replaces tight fixed sleeps and short polling deadlines in detached-process and autonomous-loop tests with generous state-driven polling to eliminate intermittent 2-core CI flakes.

<details>
<summary>Previous Release Highlights — <code>v0.12.0</code> (Agent-First Docs · Studio v4.2), <code>v0.11.0</code>, <code>v0.10.1</code>, <code>v0.10.0</code>, <code>v0.9.0</code>, <code>v0.8.2</code> &amp; <code>v0.8.1</code></summary>

**`v0.12.0`** paired an agent-development-ready documentation map across every package with Calm Enterprise UX craftsmanship in **Studio UI v4.2**:

- **Agent-First Folder & Module Documentation System (`AGENTS.md` + `docs/agent-development-guide.md` + 10 Folder `README.md`s)**: Root [`AGENTS.md`](AGENTS.md) automatic coding-agent entry point, [`docs/agent-development-guide.md`](docs/agent-development-guide.md) 4-area checklists + **74/74 `module -> test_files`** map, structured module/schema/test tables in all 10 core directories (`autolab/` 100% `I2` domain-neutral), mechanically enforced by [`tests/test_doc_coverage.py`](tests/test_doc_coverage.py).
- **Studio UI v4.2 Foundations**: 3-way canonical pointer role strips, signed secondary metric `Δ` & `#failures` 3-counter case-diff strip, unrunnable `inconclusive` diagnostic callout, Chimera `/chimera` pipeline chips / `Untried Combinations` / pure SVG ablation bars, and built-in `/guide` (`GET /guide` & `/api/guide`, 0-SQLite on empty homes, live `43 / 18 / 12` MCP strip, 5-step SVG loop).

**`v0.11.0`** removed artificial compression pressure (`P7` relaxed from 650/18.5k to 1,500/50k lines with restored readability across core agent & Chimera modules) and upgraded agent orchestration ergonomics:

- **3-Way Canonical State Pointers & Lossless `stage_manifest.json` Inheritance**: `problem_observe`, `setup_problem`, `candidate_stage`, `candidate_run`, and `chimera_brief` expose `approved_baseline`, `best_dev_candidate`, and `next_parent`; `candidate_stage` writes `<cand_dir>/stage_manifest.json` and `candidate_run` accepts `stage_id` losslessly; explicit `baseline_pin` names the comparison arm `"baseline"`; `setup_problem` separates `baseline_score` and `candidate_score`.
- **MCP `--profile core` (18 High-Level Verbs) + `problem_observe(pin=...)` + `exp_review` Secondary Deltas + Chimera `source_files`**: `autolab-p-mcp --profile core` exposes 18 focused tools (default `--profile full` keeps all 43); `exp_review` includes secondary metric deltas; `chimera_decompose(source_files=[...])` extracts directly from immutable source snapshots; `.github/workflows/ci.yml` locked by `P12_docs_tool_count_sync`.

**`v0.10.1`** hardened first-contact coding-agent ergonomics (validated end-to-end across cold-start single-track and Chimera agent trials):

- **Dual MCP Auto-Registration (`install.sh`)**: Automatically registers both **`autolab-p` (43 tools)** and **`autolab-chimera` (12 tools)** in Codex CLI & Gemini CLI using safe `--` argument separation with non-fatal fallback reporting.
- **Self-Recovering MCP Errors (`autolab/rpc.py`) & Agent-DX Tools**: Structured `unknown_tool` (`closest_tools` + `hint`), `bad_arguments` (`missing`/`unknown`/`wrong_type`/`expected_schema`/`hint`), `exp_failures` (#42 multi-arm A/B + oracle-guarded 600-char `crash_excerpts`), `replay_check` (#43), `problem_observe(include_sources=False)`, `default_harness` `output_file` + `slot_order` preservation, `suggested_baseline` 1-turn hints, and Studio 16 LLM tools + `--agent-mode auto`.

**`v0.10.0`** graduated **`AutoLab Chimera` Phase 2** to production readiness (27 red-team findings closed across Wave C1–C4, zero remaining P0/P1) and locked down **CI-enforced inter-module interface contracts**:

- **Dedicated 12-Tool MCP Server (`autolab-chimera-mcp`) & 6 CLI Symlinks**: Installs and links all 6 executables (`autolab`, `autolab-mcp`, `autolab-p`, `autolab-p-mcp`, `autolab-chimera`, `autolab-chimera-mcp`) with strictly zero-SQLite Chimera read tools separated cleanly from `autolab-p-mcp`.
- **LLM-First 5 Upgrades**: 1-call `chimera_brief` (slot components, winner, `ablation_ranking`, pure set-difference `untried_combinations`), zero-boilerplate `default_harness`, direct `inline_files`, `compete --problem-id` pin inheritance with fail-closed hardware isolation, and the canonical 5-step LLM research loop in `skills/autolab-p/SKILL.md`.
- **Studio UI v4.1 `/chimera` & Operations**: Zero-JS EN/KO Chimera Recombination Lab (`docs/assets/ui-chimera-ko.png`), `autolab-chimera demo` / `verify` / `export-winner` / `export-report` (HTML/CSV/JSON), `<home>/chimera/` migration & restore, and permanent interface contracts (`docs/interfaces.md` & `tests/test_module_contracts.py`).

**`v0.9.0`** introduced **`AutoLab Chimera`** Phase 1 (`collect` / `decompose` / `recombine` / `compete` / `leaderboard` / `ablation`) alongside a 4-wave deep security, reliability, UX, and installer hardening pass (79 source-verified fixes across Wave P1–P4 and Chimera red-team audits):

- **4-Stage Recombination Lineage**: Immutable source snapshots with SPDX licenses, AST-verified slot components (`<slot>:<name>@<ver>`), multi-parent combinations with `_chimera_slot_<slot>` isolation under `python -I -B`, and fair `AUTOLAB_EVAL_SCOPE=dev` competition with ceteris-paribus `marginal_ablation_delta` judged solely by `autolab.review.v1`.
- **SWE-bench Sandbox & Unified Private-Path Firewall**: Pure-Python AST allowlist + closure isolation + `sys.addaudithook` + `os.pipe()` FD verdict transport in `01-swe-agent-harness/benchmark/score.py`; shared `assert_not_private_home_path` across `results_import`, `robodojo_*`, `project_check`, and Chimera; Studio Slowloris/CSRF/CSV-formula defenses and atomic `install.sh` recovery.

**`v0.8.2`** completed a six-wave reliability & security hardening pass (9 external audit items + 98 findings across 3 independent multi-agent red-team rounds):

- **Editable-Install & Packaging Isolation (`CI-01`)**: Isolates `autolab.egg-info/` from spec/freeze checks, pins PEP 517 `setuptools>=77.0.3`, verifies out-of-repo wheel installs + editable CI suites under `-W error::ResourceWarning` across Python 3.12 and 3.10, and propagates `--home` cleanly in `install.sh`.
- **Zero-Leak `dev` Search vs. External Certification (`EV-01`) & Benchmark Anti-Cheat**: Pins `AUTOLAB_EVAL_SCOPE=dev` per execution job across exploration, `project run`, and RoboDojo runners; isolates frozen unseen evaluation strictly behind `autolab-p certify` (`AUTOLAB_EVAL_SCOPE=final_certification`) with a one-way certification firewall across Studio/agent/MCP; strips host `HOME` and validates immutable `autolab_p_env` in bundled benchmarks `01`–`05`.
- **Evidra Fail-Closed Review, Atomic Decisions, Causal Envelopes & 9-Axis Gate (`EV-02`/`EV-03`/`DC-01`/`DC-02`)**: Preserves baseline `supported_if` verbatim, reclassifies missing/`not_judged` metrics as `infra_error`, validates verifiable `evidence_refs` identically across CLI/API/Studio, traces cross-module transitions via `autolab/envelope.py`, and runs the 9-axis verification gate (`autolab_p/verifier.py`) + safe `autolab-p replay-check`.
- **Studio UI v4.0 (`v0.8.1`) & Reliability Kernel (`A01`–`A10`)**: 232px fixed sidebar + 52px top bar, slim 1-row metric strip, 2-column problem cards above the fold, Zero-JS URL sub-tabs, unified `autolab.review.v1` compare view, 5 independent roles, `SIGKILL`-surviving detached runs (`request_id`), streaming `metrics_index.py`, `autolab.project.v1` + `import-results`, experimental external RoboDojo `flock` queue, and copy-restore `migrate-verify`/`rollback-export`.

</details>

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
#    and registers 43-tool `autolab-p-mcp` + 12-tool `autolab-chimera-mcp` + skills in Codex CLI & Gemini CLI:
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash

# 2. One-shot bootstrap: pool check -> install template -> create Problem -> register specs -> run baseline -> save overview:
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline

# 3. Launch Studio UI connected to a real AI backend (codex / gemini / openai / --agent-cmd):
autolab-p ui --agent --agent-mode codex
# (Without an AI backend, Studio stays honest: read-only inspection, overviews, and an explicit AI backend connection card.)
```

Or ask Codex CLI / Gemini CLI right after step 1:
> *"Use `setup_problem` on `benchmarks/01-swe-agent-harness` with `run_baseline=true`, inspect the `dev` failures and secondary diagnostics, and propose a follow-up hypothesis."*

---

## Hypothesis Generation, Autonomous Experimentation & Anti-Benchmark-Maxing

AutoLab is designed around **persuasive scientific hypotheses**, not chasing one noisy leaderboard number:

```text
[1. AI Auto-Setup (Codex / Gemini CLI · setup_problem)]
       │
       ▼
[2. Analyze Baseline & Bottlenecks] ──► (dev failures, safety violations, tool calls)
       │
       ▼
[3. Hypothesis Generation] ───────────► "Enabling regression_check & max_attempts=3 fixes dev failure modes"
       │
       ▼
[4. Candidate Code Patch (@v+1)] ─────► Immutable new executor version + full unified diff
       │
       ▼
[5. Fast, Fair Sealed Benchmark (5-8s)] ► Immutable benchmark@v · Dev-only search split · 5-Axis Judge
       │
       ▼
[6. Frozen Certification & Decisions]   ► Separate `autolab-p certify` (final_certification) · Human adopt/hold/reject
```

### Exploration vs. Frozen-Candidate Certification & Anti-Gaming
- **Immutable fixed evaluator (`benchmark@v`)**: Candidate staging (`@v+1`) preserves baseline `supported_if` criteria verbatim (overrides require an explicit `override_reason`) and enforces a **9-axis verification gate** (syntax parser, AST entry-signature/type preservation, optional isolated property probes, directory isolation SHA-256, immutable evaluator digest, static anti-gaming scan, `autolab-p replay-check`, case/capability regression check, and `contract.yaml`/`program.md` path/param contract enforcement).
- **Strict `dev` exploration vs. frozen `final_certification` separation**: Bundled benchmark scorers default to `AUTOLAB_EVAL_SCOPE=dev`, computing primary scores, failure excerpts, and agent prompts strictly from the `dev` split (never returning `held_out` scores during iterative exploration). Once a candidate pin is frozen, run `autolab-p certify <problem_id> --pin <frozen_pin> --granted-by owner` (`AUTOLAB_EVAL_SCOPE=final_certification`) to record an isolated `autolab_p.certification.v1` evaluation without feeding unseen splits back into search prompts.
- **Honest verification scope**: Offline CI tests exercise local mock-HTTP LLM interfaces and fast deterministic micro-suites (`evidence_tier: smoke`) without external API charges. Production model claims, GPU/Isaac Sim runs, real-robot safety certification, and official RoboDojo environments require independent execution on your target hardware and datasets (`evidence_tier: real`).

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

Agent & harness research tracks modeled after leading benchmarks — each includes a **`harness/*.py` SWAP POINT**, **fast 5–8 s local `dev` exploration**, **isolated unseen `final_certification` (`held_out` / `perturbed` / `trap`) evaluation via `autolab-p certify`**, and **Auto Mode hypothesis patching**:

| Template ID | Benchmark Family | Time | `dev` Search Metrics (+ Frozen `certify` Unseen Metrics) | Swap Point |
|---|---|---|---|---|
| [`benchmarks/01-swe-agent-harness`](tutorials/benchmarks/01-swe-agent-harness/) *(default)* | **SWE-bench** | ~6 s | `resolve_rate` · `avg_tool_calls` *(certify: `held_out_resolve_rate`, `generalization_gap`)* | `harness-verified/agent.py` |
| [`benchmarks/02-math-reasoning-harness`](tutorials/benchmarks/02-math-reasoning-harness/) | **GSM8K / MATH** | ~5 s | `accuracy` · `verified_ratio` *(certify: `perturbed_accuracy`, `generalization_gap`)* | `harness-verified/reasoner.py` |
| [`benchmarks/03-tool-use-agent-bench`](tutorials/benchmarks/03-tool-use-agent-bench/) | **BFCL / Tau-bench** | ~6 s | `task_success` · `policy_compliance` · `avg_turns` *(certify: `held_out_success`)* | `harness-verified/tool_agent.py` |
| [`benchmarks/04-rag-qa-harness`](tutorials/benchmarks/04-rag-qa-harness/) | **HotpotQA** | ~5 s | `exact_f1` · `groundedness` · `ungrounded_rate` *(certify: `held_out_f1`)* | `harness-verified/rag_pipeline.py` |
| [`benchmarks/05-astra-robodojo-isaac-bench`](tutorials/benchmarks/05-astra-robodojo-isaac-bench/) *(default)* | **Self-contained 2D example (smoke)** · Astra | ~8 s | `robodojo_score` · 5 capabilities · `intervention` *(certify: `held_out_score`, `generalization_gap`)* | `harness-verified/astra_harness.py` |

> **Honesty note**: Bundled templates run fast deterministic micro-suites (`evidence_tier: smoke`) to validate harnesses, safety contracts, and `dev` vs. `final_certification` isolation in seconds. Swap in your own LLM API, simulator scene, or full dataset slice and promote to `evidence_tier: real` for production claims.

---

## Commands & MCP Tools at a Glance

One Python distribution (`autolab`) installs all three packages (`autolab`, `autolab_p`, `autolab_chimera`) and all 6 executables:

| Command | Scope | Highlights |
|---|---|---|
| **`autolab-p`** | Unified CLI (Core + Benchmarks + Physical AI) | `setup`, `observe`, `stage`, `run-candidate`, `review`, `certify`, `replay-check`, `trace-messages`, `decide`, `decisions`, `resume`, `index rebuild`, `import-results`, `project check/run`, `robodojo check/parity/run/resume`, `migrate-verify`, `rollback-export`, `export-report`, `ui --manage|--agent` (includes Studio `/chimera` views), `pool init`, `template`, `plan`, `run`, `env`, `init`, `sim`, `inspect`, `backup`, `verify` |
| **`autolab-p-mcp`** | Unified MCP Server (**43 tools**) | Includes one-shot `setup_problem`, atomic `problem_observe` (w/ `include_sources`), `candidate_stage`/`candidate_run`, `exp_review`, `exp_failures`, `replay_check`, `message_trace`, `decision_list`/`decision_draft`, `research_resume`, `results_import`/`project_check`, `robodojo_check`/`robodojo_parity`, `problem_*`, `exp_set_overview`, `template_*`, `pool_init`, `phys_*`, `sim_*`, + 12 core tools |
| **`autolab-chimera`** | Recombination & Competition CLI (14 subcommands) | `demo` (offline 2×2 Hybrid Demo), `brief` (1-call LLM briefing & `untried_combinations`), `collect`, `decompose` (`files` or `inline_files`), `recombine` (optional `default_harness`), `compete` (`problem_id` pin inheritance, `dev`-only), `leaderboard`, `ablation`, `verify`, `export-winner`, `export-report` (HTML/CSV/JSON) |
| **`autolab-chimera-mcp`** | Chimera MCP Server (**12 tools**) | Dedicated fail-closed stdio JSON-RPC server (`chimera_collect`, `chimera_decompose`, `chimera_recombine`, `chimera_compete`, `chimera_leaderboard`, `chimera_ablation`, `chimera_brief`, `chimera_verify`, `chimera_export_winner`, plus 3 list tools; RO zero-SQLite) |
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

- **Unidirectional extension boundaries & mechanical invariants (`I1`–`I16` & `P1`–`P12`)**: `autolab/` is 100% domain-agnostic (`I2`/`I3` — zero imports of `autolab_p` or `autolab_chimera`; `ui.py <= 15%` of core lines); `autolab_chimera/` (each module `<= 1,500` lines; 14 CLI subcommands, 12 MCP tools on `autolab-chimera-mcp`, Studio `/chimera` views) and `autolab_p/` (each `<= 1,500` lines, `P7`) interact with the ledger exclusively through `autolab.pipeline` with zero direct SQLite access (`P1`), strictly forbid scripted tutorial hacks and natural-language intent-router `if` trees in `agent*.py` (`P8`), enforce honest `evidence_tier` / `real_backend_required` fail-closed PhysX execution (`P9`), verify installer CLI `--` contracts (`P10`), forbid silent error swallowing or truncation/score masking via AST inspection (`P11`), and verify docs/MCP tool-count alignment (`P12`: 12 core + 43 phys tools).
- **Fail-closed safety & local security**: Zero-JS Studio UI (`default-src 'none'`, loopback-only, same-origin `Origin`/`Sec-Fetch-Site` CSRF guard, session CSRF tokens on HTML forms, `Content-Type: application/json` required on `/api/*` POSTs, server-side `409` lock while Auto Mode runs), `POST /problems` refused (`405`), 0-write sandbox + 9-axis verification gate before candidate execution, `hardware_in_loop` / `real_robot` blocked from Auto Mode (`auto_mode_hardware_forbidden`) and manual runs without explicit `hardware_clearance`, containers sandboxed with `--network none --cap-drop ALL`.
- **License**: Distributed under **`LicenseRef-MITNC-1.0` (MIT + NO CLAUDE License)** (`LICENSE`, `CREDITS.md`) — NOT plain MIT; party-exclusion and redistribution conditions apply. All rights are reserved against Anthropic, PBC and its Affiliates, including Claude and Claude Code; Studio UI and `autolab_p.agent` technically refuse Claude Code backends (`claude_code_prohibited`).

## Verification & Documentation

```sh
python3 -B tools/check_invariants.py
python3 -B -W error::ResourceWarning -m unittest discover -s tests -t tests
```

- [`tutorials/README.md`](tutorials/README.md) · [`tutorials/starters/README.md`](tutorials/starters/README.md) · [`tutorials/benchmarks/README.md`](tutorials/benchmarks/README.md) — 50/50 template & benchmark harness guides.
- [`skills/autolab-p/SKILL.md`](skills/autolab-p/SKILL.md) — Primary 43-tool AI agent skill (one-shot `setup_problem`, atomic research ops w/ `include_sources`, `exp_review`, `exp_failures`, `replay_check`, `message_trace`, frozen `certify`, human decisions, `research_resume`, `project_check`/`results_import`, `robodojo_check`/`robodojo_parity`, 10-template matrix).
- [`skills/autolab/SKILL.md`](skills/autolab/SKILL.md) — Core 12-tool AutoLab agent skill reference.
- [`docs/interfaces.md`](docs/interfaces.md) — CI-enforced inter-module interface contracts, 3-tier dependency rules, versioned schemas, 5-term verdict mapping, and public Python signatures (`tests/test_module_contracts.py`).
- [`docs/migration-v08.md`](docs/migration-v08.md) — Copy-restore migration (`migrate-verify`, including `<home>/chimera/`), SHA-256 verification, index rebuild, and rollback (`rollback-export`) guide.
- [`docs/concepts.md`](docs/concepts.md) · [`docs/design.md`](docs/design.md) — Architecture, 5-axis verdict table, and SQLite ledger invariants.

### Documentation & Agent Developer Map

For coding agents (Codex CLI, Gemini CLI) and contributors navigating the repository:

- **Agent Onboarding & Playbook**: [`AGENTS.md`](AGENTS.md) · [`docs/agent-development-guide.md`](docs/agent-development-guide.md) (checklists + complete 74-module -> test mapping) · [`docs/README.md`](docs/README.md)
- **Tier 1 Core (`autolab/`, 18 modules)**: [`autolab/README.md`](autolab/README.md) · [`autolab/schemas/README.md`](autolab/schemas/README.md)
- **Tier 2 Chimera (`autolab_chimera/`, 13 modules)**: [`autolab_chimera/README.md`](autolab_chimera/README.md)
- **Tier 3 Unified Layer (`autolab_p/`, 40 modules)**: [`autolab_p/README.md`](autolab_p/README.md) · [`autolab_p/schemas/README.md`](autolab_p/schemas/README.md) · [`autolab_p/ui_assets/README.md`](autolab_p/ui_assets/README.md)
- **Invariants, Tests & Skills**: [`tools/README.md`](tools/README.md) · [`tests/README.md`](tests/README.md) · [`skills/README.md`](skills/README.md)
