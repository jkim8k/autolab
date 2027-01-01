# Non-Physical Template 01: Linear A/B Comparison & Iteration

## Overview

- **Template ID**: `starters/01-linear-ab`
- **Category**: `non_physical` (AI / ML / Systems)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~5 seconds)
- **Purpose**: End-to-end starter template for a reproducible A/B comparison, `plan_digest` approval, sealed exec-to-eval separation (`I6`), follow-up method iteration (`linear-fit@1 -> linear-fit@2`), and inspection in `autolab-p ui`.

## Module Layout

```text
01-linear-ab/
├── template.yaml               # Machine-readable template manifest
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── executor/                   # Baseline (@1)
│   ├── executor.yaml           #   Spec (stages fit.py + model.py)
│   ├── model.py                #   User Code (# SWAP POINT: fit_model)
│   └── fit.py                  #   AutoLab Adapter (AUTOLAB_CONFIG -> AUTOLAB_OUTPUT)
├── executor-2/                 # Candidate (@2: momentum + step decay)
│   ├── executor.yaml           #   Spec (stages fit.py + model.py)
│   ├── model.py                #   User Code (# SWAP POINT: fit_model)
│   └── fit.py                  #   AutoLab Adapter
├── benchmark/                  # Sealed Evaluator (never touched by executor)
│   ├── benchmark.yaml          #   Spec (strict + lenient evaluators)
│   ├── data/points.json        #   Pinned held-out test data
│   └── score.py                #   User + Adapter (# SWAP POINT: evaluate)
├── exp-ab.yaml                 # Entry A/B: linear-fit@1 vs zero baseline
└── exp-followup.yaml           # Follow-up A/B: linear-fit@2 vs linear-fit@1
```

## Quick Run

One-shot AI/CLI setup (auto-initializes pool, registers specs, and runs baseline):

```sh
autolab-p setup starters/01-linear-ab --run-baseline
```

Or run manually:

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy starters/01-linear-ab ./my-linear-project
cd ./my-linear-project

autolab-p register runtime/runtime.yaml executor/executor.yaml executor-2/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-ab.yaml --granted-by owner --plan-digest "$DIGEST"

DIGEST2=$(autolab-p plan exp-followup.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-followup.yaml --granted-by owner --plan-digest "$DIGEST2"

autolab-p ui
```

### With Codex CLI / Gemini CLI

> *"Run AutoLab `setup_problem` for `starters/01-linear-ab` with `run_baseline=true`, inspect `exp-ab.yaml`, then plan and run `exp-followup.yaml` and compare both verdicts."*

Or in one terminal command: `autolab-p setup starters/01-linear-ab --run-baseline` (MITNC-1.0: Claude Code is prohibited).

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Baseline algorithm | `executor/model.py` | `fit_model(cfg, seed)` | Replace synthetic GD with your own training/inference logic returning JSON-serializable weights or predictions |
| Candidate algorithm | `executor-2/model.py` | `fit_model(cfg, seed)` | Implement your `@2` variant and bump `version: "2"` in `executor-2/executor.yaml` |
| Held-out dataset & metric | `benchmark/score.py` | `evaluate(stage_dir, data_dir, evaluator_name)` | Swap `benchmark/data/points.json`, recompute `data.digest` in `benchmark.yaml`, and update `evaluate()` |
| Dependencies | `runtime/runtime.yaml` | `variants` / `provides` | Run `autolab-p capture runtime --name my-rt --python /path/to/venv/bin/python --out ./runtime` |
| Hypothesis & thresholds | `exp-ab.yaml` | `design`, `seeds`, `criteria` | Edit seeds, arm params, and `supported_if` / `not_supported_if` (use `evidence_tier: real` for real workloads) |
