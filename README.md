# AutoLab

Auditable, reproducible experiment platform for AI and systems research across CPU and GPU pools — driven by Claude (or any MCP agent) in natural language, with every run sealed and verified in a single SQLite ledger.

> Domain-agnostic core. Physical AI extensions live outside the core in **AutoLab-P**. Licensed under AGPL-3.0-only (`LICENSE`, `CREDITS.md`).

## Why AutoLab?

When you ask an AI coding agent to train a model or benchmark an optimization, it is easy to end up with ad-hoc scripts, occupied GPU collisions, missing seeds, or crashes silently reported as `0.0`. AutoLab puts a lightweight, auditable guardrail between your agent and your compute pool: you describe experiments in plain language, and AutoLab enforces pinned specs, plan-before-run approval, isolated GPU placement, sealed evaluation, and one tamper-evident verdict ledger.

## Quick Start

### 1. Install (one line)

```sh
uv tool install git+https://github.com/jkim8k/autolab.git
# or: pip install git+https://github.com/jkim8k/autolab.git
```

### 2. Define your compute pool once (`pool.yaml`)

Keep hardware details out of experiments — describe your local machine (or SSH nodes) once in a small `pool.yaml`:

```yaml
schema: autolab.pool.v1
name: my-lab
version: "1"
nodes:
  - name: local
    transport: local
    accelerators: [cpu, nvidia]      # use [cpu] on CPU-only machines
    runtimes: [host]
    # allow_gpus: [GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx]   # optional: restrict to specific GPUs
    # require_quiet: {gpu_processes: none}                     # optional: wait until GPU is idle
    root: /tmp/autolab-node
approval:
  default: owner
```

### 3. Connect to Claude Code (one line)

```sh
claude mcp add autolab -- autolab-mcp --pool ./pool.yaml --caller owner
```

Optionally install the agent skill so Claude follows AutoLab's plan-before-run workflow automatically:

```sh
curl -fsSL --create-dirs https://raw.githubusercontent.com/jkim8k/autolab/main/skills/autolab/SKILL.md \
  -o ~/.claude/skills/autolab/SKILL.md
```

### 4. Run experiments in natural language

Talk to Claude directly — every step runs through AutoLab's audited MCP tools:

> **You:** *"Check which GPUs are idle and list my registered specs."*  
> **Claude:** *(calls `pool_status`, `spec_list`)* Reports idle GPUs and available `runtime@v`, `executor@v`, and `benchmark@v` pins.
>
> **You:** *"Plan a 3-seed GRPO vs base comparison on GPU 1 (`supported` if accuracy improves by at least +0.02). Show me the plan before running."*  
> **Claude:** *(calls `exp_plan`, writes nothing)* Shows slot count, runtime limits, target GPU placement, and `plan_digest`.
>
> **You:** *"Approved — launch it and tell me when it finishes."*  
> **Claude:** *(calls `exp_run` locked to `plan_digest`, polls `exp_status`)* Runs every stage with sealed outputs and notifies on completion.
>
> **You:** *"Compare the arms and check for any anomalies."*  
> **Claude:** *(calls `exp_compare`, `exp_trace`)* Reports mean delta, 95% confidence interval, verdict (`supported` / `not_supported` / `inconclusive`), and artifact hash integrity.

To browse verdicts, per-seed charts, and run provenance in your browser (read-only, `127.0.0.1` only):

```sh
autolab ui
```

## Use Cases

- **A/B Model & Training Comparisons (`ab`)**: Compare a base model against a GRPO, SFT, or LoRA variant across multiple seeds on a sealed benchmark, with automatic 95% CI and pre-registered support criteria (see [`plugins/math-grpo/`](plugins/math-grpo/) for a complete Qwen2.5-0.5B GRPO example).
- **Hyperparameter & Method Ablations (`before_after`)**: Sweep parameters or swap pinned executors from Claude without editing experiment files; unchanged stages are automatically reused across runs.
- **Safe Shared-GPU & Multi-Node Labs**: Combine local GPUs and SSH nodes in one `pool.yaml` with `allow_gpus` and `require_quiet`. Targeting a specific node or GPU narrows placement strictly and never silently falls back onto someone else's busy GPU.
- **Reproducible Paper & Team Audits**: Every run's outputs are SHA-256 sealed in a content-addressed store, failures are recorded across 5 independent axes (never collapsed to `0.0`), and the entire ledger + artifacts can be backed up, verified, or inspected via read-only `autolab ui`.

## How AutoLab Keeps Results Honest

- **Specs stay portable**: `runtime`, `executor`, `benchmark`, and `exp` declare requirements only — never hostnames, local paths, or GPU UUIDs. The same experiment yields the exact same `plan_digest` across CPU, local GPU, and remote nodes.
- **Plan before you run**: `exp_plan` writes nothing and returns a `plan_digest`; `exp_run` refuses to execute if anything changed since review.
- **Training code never grades itself**: Executors produce sealed outputs; evaluators read only immutable copies from the content store.
- **Crashes never masquerade as `0.0`**: Launch, collection, task outcome, official judgement, and intervention are recorded separately.

## Examples & Documentation

- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Agent skill guide (MCP tools, CLI reference, and guardrails).
- **[`examples/README.md`](examples/README.md)** — Synthetic CPU walkthrough (`examples/linear/`) to try AutoLab without a GPU.
- **[`plugins/math-grpo/`](plugins/math-grpo/)** — Real GPU/CPU plug-in (Qwen2.5-0.5B GRPO on synthetic arithmetic; start from `pool.example.yaml` and keep local pools private).
- **[`docs/concepts.md`](docs/concepts.md)** — Concept diagrams, 5-axis verdict table, and evidence tiers.
- **[`docs/design.md`](docs/design.md)** — Technical specification, SQLite ledger schema, and architecture invariants.
