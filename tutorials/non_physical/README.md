# Non-Physical Task Templates (`tutorials/non_physical/`)

Four standalone, copy-and-swap project templates for **AI, ML, LLM post-training, prompt/policy evaluation, and systems research**. Non-physical tasks pin three immutable spec types — **`runtime@v`**, **`executor@v`**, and **`benchmark@v`** — plus an **`exp*.yaml`** hypothesis plan (no `environment@v` required).

## Templates in This Category

| Template ID | Tier / Hardware | User Logic Module | AutoLab Adapter | Entry Experiment |
|---|---|---|---|---|
| [`non_physical/01-linear-ab`](01-linear-ab/) | `smoke` · CPU (~5 s) | `executor/model.py`, `executor-2/model.py` | `executor/fit.py`, `benchmark/score.py` | `exp-ab.yaml` |
| [`non_physical/02-sgd-ablation`](02-sgd-ablation/) | `smoke` · CPU (~10 s) | `executor/model.py`, `executor-2/model.py` | `executor/train.py`, `benchmark/eval.py` | `exp-before-after.yaml` |
| [`non_physical/03-prompt-policy-eval`](03-prompt-policy-eval/) | `smoke` · CPU (~10 s) | `policy-1/policy.py`, `policy-2/policy.py` | `policy-1/build_policy.py`, `benchmark/grade.py` | `exp-policy-ab.yaml` |
| [`non_physical/04-math-grpo`](04-math-grpo/) | **`real`** · NVIDIA GPU | `executor/train.py`, `executor/reward.py` | `bench-300/greedy.py`, `bench-smoke/greedy.py` | `exp-t12.yaml` |

## Common Module Contract

Every non-physical template cleanly separates **your algorithm/dataset** from **AutoLab's sealed execution plumbing**:

```text
<template>/
├── template.yaml           # Machine-readable manifest (schema: autolab.template.v1)
├── runtime/                # runtime.yaml + requirements.lock (machine-free, I5)
├── executor/               # executor.yaml + model.py / policy.py (# SWAP POINT) + thin adapter
├── benchmark/              # benchmark.yaml + data/* (SHA-256 pinned) + evaluator script
└── exp-*.yaml              # Design (ab / before_after / single), seeds, criteria, evidence_tier
```

1. **Executor boundary (`I6`)**: Executors read `AUTOLAB_CONFIG` and `AUTOLAB_SEED`, call your pure user function in `model.py` / `policy.py`, and write declared outputs into `AUTOLAB_OUTPUT`. Executors **never** read benchmark test data or score themselves.
2. **Evaluator boundary (`I6`)**: Benchmark evaluators read the sealed executor output from `inputs/` and pinned test data from `data/`, then emit `AUTOLAB_OUTPUT/metrics.json` (`autolab.metrics.v1`).
3. **Machine independence (`I5`)**: Specs never contain hostnames, absolute paths, or GPU UUIDs — bind your machine once in `~/.local/share/autolab/pool.yaml` (`autolab-p pool init`).

## Turning a Template Into Your Own Project

```sh
# 1. Copy a template outside the repository
autolab-p template copy non_physical/01-linear-ab ./my-project
cd ./my-project

# 2. Swap your own logic at the marked # SWAP POINT files
#    - Algorithm / training loop: executor/model.py (or policy.py)
#    - Held-out dataset & metric: benchmark/data/* and benchmark/score.py (update data.digest)
#    - Dependencies (if beyond stdlib): autolab-p capture runtime --name my-rt --python /path/to/venv/bin/python --out ./runtime

# 3. Register, preview plan_digest (read-only), and launch
autolab-p register runtime/runtime.yaml executor/executor.yaml benchmark/benchmark.yaml
DIGEST=$(autolab-p plan exp-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-ab.yaml --granted-by owner --plan-digest "$DIGEST"
```

When you iterate on your method, create a new versioned executor (`version: "2"`) instead of mutating `version: "1"`, keeping `benchmark@1` unchanged so every comparison in `autolab.sqlite` stays apples-to-apples.
