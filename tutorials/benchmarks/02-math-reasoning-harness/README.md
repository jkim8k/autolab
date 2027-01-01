# Benchmark 02: GSM8K / MATH Style Reasoning & Verifier Harness (`benchmarks/02-math-reasoning-harness`)

## Overview
Evaluates a **math reasoning & verification harness** (`MathReasonerHarness`) across a fast **`evidence_tier: smoke` micro-suite of 16 paired problems (8 original `dev` + 8 `perturbed` numeric variants)** in ~5 seconds. Measuring `dev_accuracy`, `perturbed_accuracy`, `generalization_gap`, and `verified_ratio` immediately exposes surface memorization vs genuine reasoning. Swap in your live LLM + SymPy verifier and GSM8K/MATH dataset before promoting to `evidence_tier: real`.

## Module Layout
- `harness-baseline/reasoner.py` (`math-reasoner@1`): Single-pass heuristic reasoning.
- `harness-verified/reasoner.py` (`math-reasoner@2`): Step decomposition + AST-safe Python verifier + self-critique (`SWAP POINT`).
- `benchmark/score.py` & `benchmark/data/problems.json`: Immutable paired problem grader.

## Quick Run
```sh
autolab-p setup benchmarks/02-math-reasoning-harness --run-baseline
```

## Adapt to Your Own Project (Swap Table)
| File | Symbol | What to replace |
|---|---|---|
| `harness-verified/reasoner.py` | `MathReasonerHarness.solve` | Call your LLM + Python/SymPy verifier |
| `benchmark/data/problems.json` | `problems[]` | Plug in GSM8K / MATH / GSM-Symbolic pairs |
| `benchmark/score.py` | `evaluate` | Customize symbolic equivalence & robustness checks |

## Opt-In Real External LLM Hook
Set `AUTOLAB_HARNESS_API_URL` (plus `AUTOLAB_HARNESS_API_KEY` and `AUTOLAB_HARNESS_MODEL`) to solve problems via a real OpenAI-compatible model endpoint + AST verifier; failures raise `harness_llm_error` immediately (zero silent fallback).
