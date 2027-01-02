# Benchmark 01: SWE-bench Style Coding Agent Harness (`benchmarks/01-swe-agent-harness`)

## Overview
Evaluates a **coding agent harness** (`SWECodingHarness`) on a fast deterministic **`evidence_tier: smoke` micro-suite of 12 real Python bug-fixing tasks** split evenly into **6 `dev`** and **6 `held_out`** tasks (~6 s CPU-only). The executor never sees `benchmark/data/tasks.json`; it seals `harness.py` + `harness_config.json`, and the immutable evaluator runs your harness (whether selecting candidates or synthesizing arbitrary Python patches via `res["patch"]`) against both `dev` and unseen `held_out` tests, reporting `resolve_rate`, `dev_resolve_rate`, `held_out_resolve_rate`, `generalization_gap`, and `avg_tool_calls`.

> **Evidence Tier Honesty**: This bundled track runs as a deterministic local `smoke` micro-suite for rapid harness iteration (including open-ended AI Auto Mode). For real leaderboard claims, swap in your live LLM coding loop in `harness-verified/agent.py` and a full repository suite in `benchmark/data/tasks.json`, then promote to `evidence_tier: real`.

## Module Layout
- `harness-baseline/agent.py` (`swe-harness@1`): Single-shot heuristic patcher (no test-driven retry).
- `harness-verified/agent.py` (`swe-harness@2`): Localization + test-driven retry + patch verifier (`SWAP POINT`).
- `benchmark/score.py` & `benchmark/data/tasks.json`: Immutable sealed evaluator and 12-task `dev`/`held_out` suite.
- `exp-swe-ab.yaml`: Pre-registered A/B experiment (`verified - baseline`).

## Quick Run
```sh
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline
```

Or run manually:
```sh
autolab-p register runtime/runtime.yaml harness-baseline/executor.yaml harness-verified/executor.yaml benchmark/benchmark.yaml
autolab-p plan exp-swe-ab.yaml
autolab-p run exp-swe-ab.yaml --granted-by owner --plan-digest <PLAN_DIGEST>
```

## Adapt to Your Own Project (Swap Table)
| File | Symbol | What to replace |
|---|---|---|
| `harness-verified/agent.py` | `SWECodingHarness.solve_task` | Connect your real LLM / agent patch loop (e.g., OpenAI / Gemini / local vLLM) |
| `benchmark/data/tasks.json` | `tasks[]` | Replace with your private repo bug-fix suite or a fast SWE-bench Lite slice |
| `benchmark/score.py` | `evaluate` | Swap container/pytest execution while keeping `dev`/`held_out` split intact |

## Opt-In Real External LLM Hook
Set `AUTOLAB_HARNESS_API_URL` (plus `AUTOLAB_HARNESS_API_KEY` and `AUTOLAB_HARNESS_MODEL`) to synthesize patches from a real OpenAI-compatible model endpoint; failures raise `harness_llm_error` immediately (zero silent fallback).
