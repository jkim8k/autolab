# AutoLab

**Consistent, autonomous research across long horizons and multiple GPUs.**

AutoLab is an auditable experiment control plane for AI and systems research — built so Claude (or any MCP agent) can design, launch, analyze, and iterate on experiments across CPU and GPU pools without losing scientific rigor.

> Domain-agnostic core. Physical AI extensions live outside the core in **AutoLab-P**. Licensed under AGPL-3.0-only (`LICENSE`, `CREDITS.md`).

![AutoLab Read-Only Experiment Dashboard](docs/assets/ui-experiments.png)

## Why AutoLab?

Real research is rarely a single run. Over days or weeks, you test dozens of hypotheses — changing training recipes, tuning hyperparameters, swapping models, or updating data pipelines across whichever GPUs happen to be free.

| Approach | What it gives you | Where it breaks in autonomous research |
|---|---|---|
| **W&B / MLflow** | Rich post-hoc logging | Records *what happened*, but cannot stop an agent from mutating evaluation code or colliding on a busy GPU |
| **Bare coding agent** | Fast ad-hoc bash scripts | Environments drift across sessions, crashes silently turn into `0.0`, and week-four runs aren't comparable to day one |
| **AutoLab** | **Experiment control plane** | Separates runtime, method, and benchmark; locks every plan before launch; isolates GPUs; seals evaluation; records 5-axis verdicts |

AutoLab enables a repeatable **autonomous research loop**:

1. **Separate what changes from what stays fixed**: `runtime` (environment), `executor` (method/model), and `benchmark` (data + evaluators) are pinned as immutable, machine-free building blocks (`name@version`).
2. **Assemble per run and launch onto any idle GPU**: On every iteration, the agent combines those blocks with new parameters or a new executor version and launches onto idle GPUs or SSH nodes — running multiple hypotheses **in parallel on different GPUs** without collisions, in detached sessions that survive closing Claude Code.
3. **Analyze real evidence and form the next hypothesis**: Every run seals its outputs in a content-addressed store, scores them through an untouched grader, and records a 5-axis verdict in one SQLite ledger. The agent inspects past verdicts, live/recorded logs, and verified artifacts to propose and register the next hypothesis — keeping long-horizon research apples-to-apples comparable.

![AutoLab Experiment Detail View](docs/assets/ui-exp-detail.png)

## Quick Start

### 1. Install & connect to Claude Code (one line)

```sh
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash
```

Installs `autolab` and `autolab-mcp`, installs the Claude Code skill (`~/.claude/skills/autolab/SKILL.md`), bundles all 4 tutorials under `~/.local/share/autolab/tutorials/`, and registers the `autolab` MCP server in Claude Code.

### 2. Talk to Claude in natural language

Open **Claude Code** — everything below works right after the one-line install with no manual YAML editing:

> **You:** *"Set up AutoLab on this machine."*  
> **Claude:** Detects your CPUs/GPUs (`nvidia-smi`), confirms which GPUs or SSH nodes to allow, and automatically writes `~/.local/share/autolab/pool.yaml` (hot-loaded immediately with no restart).
>
> **You:** *"Run tutorial 1 (`01-linear-ab`) and explain the verdict."*  
> **Claude:** Registers the bundled specs, shows the `plan_digest` for approval, runs the A/B comparison, and summarizes the sealed result in seconds.
>
> **You:** *"Now plan two follow-up hypotheses in parallel across my idle GPUs, run both after I approve, inspect their logs/artifacts, and propose the next iteration."*  
> **Claude:** Launches both hypotheses concurrently on separate GPUs, monitors live logs, compares arms with 95% CIs, and recommends the next experiment grounded in verified evidence.

Inspect your experiments, GPU pool, live logs, and sealed artifacts in your browser (read-only, `127.0.0.1` only):

```sh
autolab ui
```

## Bring Your Own PyTorch / GPU Project in 5 Minutes

Already have a working Python/PyTorch venv and a local model folder? Capture them into machine-free pins without building an offline wheelhouse:

```sh
autolab capture runtime --name my-torch --python /path/to/venv/bin/python --out ./my-runtime --accelerator nvidia
autolab capture cache --name my-model --ref org/model@rev --from /path/to/model-dir
autolab register ./my-runtime/runtime.yaml && autolab provision runtime my-torch@1 --node local --from-python /path/to/venv/bin/python
```

Every run still executes offline and re-verifies the environment's package `freeze_digest` before launch.

## Tutorials

All 4 tutorials are bundled into `~/.local/share/autolab/tutorials/` by `install.sh` (no git clone needed) and documented in [`tutorials/README.md`](tutorials/README.md):

| Tutorial | Hardware | What you learn |
|---|---|---|
| [`tutorials/01-linear-ab/`](tutorials/01-linear-ab/) | CPU (~5 s) | First A/B comparison, `plan_digest` approval, follow-up iteration (`@1 -> @2`), and `autolab ui` |
| [`tutorials/02-sgd-ablation/`](tutorials/02-sgd-ablation/) | CPU (~10 s) | Multi-seed ML optimization ablation (`before_after` + parameter sweeps), stage reuse, and autonomous iteration |
| [`tutorials/03-prompt-policy-eval/`](tutorials/03-prompt-policy-eval/) | CPU (~10 s) | Multi-evaluator sealed benchmark (`strict` + `lenient`) and concurrent multi-experiment execution |
| [`tutorials/04-math-grpo/`](tutorials/04-math-grpo/) | NVIDIA GPU (or CPU smoke) | Real LLM post-training: Qwen2.5-0.5B GRPO on synthetic arithmetic (3 seeds: `0.320 -> 0.986`, sealed checkpoint eval) |

## Core Guarantees

- **Machine-free specs**: `runtime`, `executor`, `benchmark`, and `exp` never contain hostnames, local paths, or GPU UUIDs — identical `plan_digest` across CPU, local GPU, and SSH nodes.
- **Parallel without collisions**: Independent experiments run concurrently across GPUs/nodes, while each device enforces exclusive locking and `require_quiet` checks.
- **Training code never grades itself**: Executors produce SHA-256 sealed outputs; evaluators read only immutable copies from the content store.
- **Crashes never masquerade as `0.0`**: Launch, collection, task outcome, official judgement, and intervention are recorded across 5 independent axes; supports `ab`, `before_after`, `grid`, and `single` baseline measurements.

## Documentation

- **[`tutorials/README.md`](tutorials/README.md)** — Walkthroughs and ready-to-paste Claude prompts for all 4 tutorials.
- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Agent skill guide (auto `pool.yaml` setup, autonomous loop, 12 MCP tools, CLI reference, and guardrails).
- **[`docs/concepts.md`](docs/concepts.md)** — Visual concept diagrams, 5-axis verdict table, and evidence tiers.
- **[`docs/design.md`](docs/design.md)** — Technical specification, SQLite ledger schema, and architecture invariants.
