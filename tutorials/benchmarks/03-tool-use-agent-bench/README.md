# Benchmark 03: BFCL / Tau-bench Style Tool-Use & Policy Harness (`benchmarks/03-tool-use-agent-bench`)

## Overview
Evaluates a **multi-turn tool-calling agent harness** (`ToolUseHarness`) against a fast **`evidence_tier: smoke` micro-suite of 16 deterministic DB/API scenarios** (`8 dev` + `8 held_out`, including cross-user PII, refund-cap, already-shipped, and missing-confirmation policy traps) in ~6 seconds. Reports `task_success`, `dev_success`, `held_out_success`, `generalization_gap`, `policy_compliance`, and `avg_turns`. Swap in your live tool-calling LLM and full BFCL/Tau-bench scenarios before promoting to `evidence_tier: real`.

## Module Layout
- `harness-baseline/tool_agent.py` (`tool-harness@1`): Greedy tool calling without state/policy guards.
- `harness-verified/tool_agent.py` (`tool-harness@2`): Schema validation + state tracking + policy guardrails (`SWAP POINT`).
- `benchmark/score.py` & `benchmark/data/scenarios.json`: Immutable mock commerce API & compliance grader.

## Quick Run
```sh
autolab-p setup benchmarks/03-tool-use-agent-bench --run-baseline
```

## Adapt to Your Own Project (Swap Table)
| File | Symbol | What to replace |
|---|---|---|
| `harness-verified/tool_agent.py` | `ToolUseHarness.run_scenario` | Connect your tool-calling LLM & policy layer |
| `benchmark/data/scenarios.json` | `scenarios[]` | Replace with BFCL / Tau-bench or enterprise API scenarios |
| `benchmark/score.py` | `evaluate` | Customize stateful DB invariants & policy violation checks |

## Opt-In Real External LLM Hook
Set `AUTOLAB_HARNESS_API_URL` (plus `AUTOLAB_HARNESS_API_KEY` and `AUTOLAB_HARNESS_MODEL`) to route tool calls via a real OpenAI-compatible model endpoint behind policy guardrails; failures raise `harness_llm_error` immediately (zero silent fallback).
