# Non-Physical Template 03: Prompt & Policy Multi-Evaluator Benchmark

## Overview

- **Template ID**: `non_physical/03-prompt-policy-eval`
- **Category**: `non_physical` (AI / ML / LLM / Systems)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~10 seconds)
- **Purpose**: Starter template for prompt or LLM-policy evaluation across multiple independent evaluators (`strict` + `lenient`) over one sealed artifact, plus concurrent parallel launches (`ExpLock` per-experiment locking).

## Module Layout

```text
03-prompt-policy-eval/
├── template.yaml               # Machine-readable template manifest
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── policy-1/                   # Baseline Policy (@1)
│   ├── executor.yaml           #   Spec (stages build_policy.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: build_policy)
│   └── build_policy.py         #   AutoLab Adapter
├── policy-2/                   # Structured Policy (@2)
│   ├── executor.yaml           #   Spec (stages build_policy.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: build_policy)
│   └── build_policy.py         #   AutoLab Adapter
├── benchmark/                  # Multi-Evaluator Sealed Benchmark
│   ├── benchmark.yaml          #   Spec (evaluators: strict, lenient)
│   ├── data/cases.json         #   Pinned held-out test cases
│   └── grade.py                #   User + Adapter (# SWAP POINT: grade_case, evaluate)
├── exp-policy-ab.yaml          # Entry A/B: policy@2 vs policy@1 on strict pass_rate
├── exp-parallel-a.yaml         # Concurrent experiment A (tight margin)
└── exp-parallel-b.yaml         # Concurrent experiment B (medium margin)
```

## Quick Run

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy non_physical/03-prompt-policy-eval ./my-prompt-eval
cd ./my-prompt-eval

autolab-p register runtime/runtime.yaml policy-1/executor.yaml policy-2/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-policy-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-policy-ab.yaml --granted-by owner --plan-digest "$DIGEST"
```

### With Claude Code

> *"Copy `non_physical/03-prompt-policy-eval` into `./my-prompt-eval`, run `exp-policy-ab.yaml`, inspect the gap between `strict` and `lenient` evaluators, and launch `exp-parallel-a.yaml` and `exp-parallel-b.yaml` concurrently."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Baseline prompt / decoding policy | `policy-1/policy.py` | `build_policy(cfg, seed)` | Emit your baseline system prompt, tool schema, or inference config JSON |
| Candidate prompt / decoding policy | `policy-2/policy.py` | `build_policy(cfg, seed)` | Emit your structured prompt, JSON schema rules, or post-processor config |
| Multi-evaluator grading logic | `benchmark/grade.py` | `grade_case(case, policy, mode)` | Replace synthetic rules with real LLM completions, schema validators, or unit tests |
| Held-out evaluation cases | `benchmark/data/cases.json` | JSON array | Swap in your eval prompts/expected outputs and update `data.digest` in `benchmark.yaml` |
| Parallel experiment sweep | `exp-parallel-a.yaml`, `exp-parallel-b.yaml` | `design.arms.*.params` | Launch distinct experiments concurrently across separate GPUs or nodes with `--detach` |
