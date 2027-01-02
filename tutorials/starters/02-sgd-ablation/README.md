# Non-Physical Template 02: Multi-Seed SGD Ablation & Stage Reuse

## Overview

- **Template ID**: `starters/02-sgd-ablation`
- **Category**: `non_physical` (AI / ML / Systems)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~10 seconds)
- **Purpose**: Starter template for 5-seed `before_after` training evaluation, hyperparameter ablations (plain SGD vs momentum), deterministic `stage_key` execution reuse (`exec_reused`), and upgraded preprocessing (`logreg-sgd@2`).

## Module Layout

```text
02-sgd-ablation/
├── template.yaml               # Machine-readable template manifest
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── executor/                   # Baseline (@1: plain / momentum SGD)
│   ├── executor.yaml           #   Spec (stages train.py + model.py)
│   ├── model.py                #   User Code (# SWAP POINT: train_sgd)
│   └── train.py                #   AutoLab Adapter
├── executor-2/                 # Candidate (@2: feature standardization + SGD)
│   ├── executor.yaml           #   Spec (stages train.py + model.py)
│   ├── model.py                #   User Code (# SWAP POINT: train_sgd)
│   └── train.py                #   AutoLab Adapter
├── benchmark/                  # Sealed Evaluator
│   ├── benchmark.yaml          #   Spec (accuracy + log_loss, wilson95)
│   ├── data/test.json          #   Pinned held-out classification set
│   └── eval.py                 #   User + Adapter (# SWAP POINT: evaluate)
├── exp-before-after.yaml       # Entry: 5-seed before_after check
└── exp-ablation.yaml           # Ablation: momentum=0.85 vs momentum=0.0
```

## Quick Run

One-shot AI/CLI setup (auto-initializes pool, registers specs, and runs baseline):

```sh
autolab-p setup starters/02-sgd-ablation --run-baseline
```

Or run manually:

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy starters/02-sgd-ablation ./my-ablation
cd ./my-ablation

autolab-p register runtime/runtime.yaml executor/executor.yaml executor-2/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-before-after.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-before-after.yaml --granted-by owner --plan-digest "$DIGEST"

DIGEST2=$(autolab-p plan exp-ablation.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-ablation.yaml --granted-by owner --plan-digest "$DIGEST2"
```

### With Codex CLI / Gemini CLI

> *"Run AutoLab `setup_problem` for `starters/02-sgd-ablation` with `run_baseline=true`, run `exp-ablation.yaml` across 5 seeds, then propose a follow-up candidate using `problem_observe` and `candidate_stage`."*

Or in one terminal command: `autolab-p setup starters/02-sgd-ablation --run-baseline` (MITNC-1.0: Claude Code is prohibited).

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Baseline trainer | `executor/model.py` | `train_sgd(cfg, seed)` | Replace logistic SGD with your own model training loop and hyperparameter `cfg` |
| Ablated variant | `executor-2/model.py` | `train_sgd(cfg, seed)` | Add feature transforms, loss changes, or architecture edits as `@2` while keeping `@1` immutable |
| Held-out scorer | `benchmark/eval.py` | `evaluate(stage_dir, data_dir)` | Swap `benchmark/data/test.json`, update `data.digest` in `benchmark.yaml`, and update `evaluate()` |
| Hyperparameter sweep | `exp-ablation.yaml` | `design.arms.*.params` | Change per-arm params to compare optimizers, learning rates, or regularization across fixed seeds |
| Runtime environment | `runtime/runtime.yaml` | `variants` / `provides` | Use `autolab-p capture runtime` to pin PyTorch/JAX/scikit-learn from your existing venv |
