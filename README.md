# AutoLab

**Consistent, autonomous research across long horizons and multiple GPUs.**

AutoLab is an auditable experiment platform for AI and systems research — built so Claude (or any MCP agent) can run an end-to-end autonomous research loop across CPU and GPU pools without losing scientific rigor.

> Domain-agnostic core. Physical AI extensions live outside the core in **AutoLab-P**. Licensed under AGPL-3.0-only (`LICENSE`, `CREDITS.md`).

## Philosophy: Why AutoLab?

Real research is rarely a single run. Over days or weeks, you test dozens of hypotheses — changing training algorithms, tuning hyperparameters, swapping models, or trying new data recipes across whatever GPUs are free. When an AI coding agent runs ad-hoc scripts, every turn drifts slightly from the last: environments shift, evaluation code changes silently, two runs collide on the same GPU, or a crash gets logged as `0.0`.

AutoLab solves this by **separating the parts of an experiment and assembling them on demand**:

1. **Separate what changes from what must stay fixed**: `runtime` (environment), `executor` (the method/model under test), and `benchmark` (data + evaluators) are registered as immutable, machine-free building blocks (`name@version`).
2. **Assemble per run and launch onto any idle GPU**: On every iteration, the agent combines those blocks with new parameters or a new executor version and launches onto any available GPU or SSH node — running multiple hypotheses **in parallel on different GPUs** without editing benchmark code or colliding on busy hardware.
3. **Close the autonomous research loop with honest evidence**: Every run executes in an independent detached session (`setsid`, surviving Claude Code / MCP disconnects), seals its outputs in a content-addressed store, evaluates them through an untouched grader, and records a 5-axis verdict in one SQLite ledger. The agent inspects past verdicts, live/recorded logs, and verified artifacts (`exp_list`, `exp_compare`, `exp_trace`, `run_log`, `run_artifact`), forms the next hypothesis, registers a new variant (`spec_register`), plans (`exp_plan`), launches (`exp_run`), and repeats — keeping week-four experiments strictly comparable to day-one baselines.

## Quick Start

### 1. Install & connect to Claude Code (one line)

```sh
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash
```

This single command installs `autolab` and `autolab-mcp`, installs the Claude Code skill (`~/.claude/skills/autolab/SKILL.md`), bundles all 4 runnable tutorials under `~/.local/share/autolab/tutorials/`, and registers the `autolab` MCP server in Claude Code.

### 2. Talk to Claude in natural language

Open **Claude Code** and start talking — no manual `pool.yaml` editing or extra setup needed:

> **You:** *"Set up AutoLab on this machine."*  
> **Claude:** Inspects your CPUs and GPUs (`nvidia-smi`), confirms which GPUs or SSH nodes you want to allow, and automatically writes `~/.local/share/autolab/pool.yaml` (hot-loaded immediately with no restart).
>
> **You:** *"Check which GPUs are idle and summarize our past experiments."*  
> **Claude:** *(calls `pool_status`, `exp_list`, `spec_list`)* Reports free GPUs, registered pins, and previous verdicts.
>
> **You:** *"Plan two follow-up hypotheses — `lr=1e-5` on GPU 0 and `lr=5e-6` on GPU 1 (`supported` if accuracy improves by at least +0.02). Show both plans before running."*  
> **Claude:** *(calls `exp_plan`, writes nothing)* Previews slots, timeout budgets, GPU targets, and `plan_digest`s.
>
> **You:** *"Approved — launch both in parallel and summarize the results when they finish."*  
> **Claude:** *(calls `exp_run` for each GPU, tracks `exp_status`, analyzes `exp_compare` & `exp_trace`)* Runs both hypotheses concurrently on separate GPUs, reports deltas and 95% CIs, and proposes the next experiment based on verified evidence.

To inspect verdicts, arm comparison charts, and run provenance in your browser (read-only, `127.0.0.1` only):

```sh
autolab ui
```

## Tutorials

AutoLab ships with 4 runnable tutorials — bundled directly into `~/.local/share/autolab/tutorials/` by the one-line installer (no git clone required) and also available in [`tutorials/`](tutorials/README.md):

| Tutorial | Hardware | What you learn |
|---|---|---|
| [`tutorials/01-linear-ab/`](tutorials/01-linear-ab/) | CPU (~5 s) | First A/B comparison, `plan_digest` approval, follow-up hypothesis (`@1 -> @2`), and `autolab ui` |
| [`tutorials/02-sgd-ablation/`](tutorials/02-sgd-ablation/) | CPU (~10 s) | Multi-seed ML optimization ablation (`before_after` + parameter sweeps), stage reuse, and autonomous iteration |
| [`tutorials/03-prompt-policy-eval/`](tutorials/03-prompt-policy-eval/) | CPU (~10 s) | Multi-evaluator sealed benchmark (`strict` + `lenient`) and concurrent multi-experiment execution |
| [`tutorials/04-math-grpo/`](tutorials/04-math-grpo/) | NVIDIA GPU (or CPU smoke) | Real LLM post-training: Qwen2.5-0.5B GRPO on synthetic arithmetic (3 seeds, sealed checkpoint evaluation) |

## How AutoLab Keeps Long-Running Research Honest

- **Specs stay portable**: `runtime`, `executor`, `benchmark`, and `exp` declare requirements only — never hostnames, local paths, or GPU UUIDs. The same experiment produces the exact same `plan_digest` across CPU, local GPU, and remote nodes.
- **Parallel without collisions**: Independent experiments run concurrently across different GPUs/nodes, while each device enforces exclusive locking and `require_quiet` checks so runs never spill onto an occupied GPU.
- **Training code never grades itself**: Executors produce SHA-256 sealed outputs; evaluators read only immutable copies from the content store.
- **Fast onboarding without sacrificing pinning**: Capture existing Python/PyTorch venvs and model folders in one command (`autolab capture runtime` / `capture cache`), adopt verified venvs with launch-time `freeze_digest` checks (`provision runtime --from-python`), and run either `single` baseline measurements or A/B/`before_after`/grid comparisons.
- **Crashes never masquerade as `0.0`**: Launch, collection, task outcome, official judgement, and intervention are recorded across 5 independent axes.

## Documentation

- **[`tutorials/README.md`](tutorials/README.md)** — Walkthroughs and ready-to-paste Claude prompts for all 4 tutorials.
- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Agent skill guide (auto `pool.yaml` setup, autonomous loop, 12 MCP tools, CLI reference, and guardrails).
- **[`docs/concepts.md`](docs/concepts.md)** — Visual concept diagrams, 5-axis verdict table, and evidence tiers.
- **[`docs/design.md`](docs/design.md)** — Technical specification, SQLite ledger schema, and architecture invariants.
