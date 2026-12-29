# Benchmark 05: RoboDojo Isaac Sim Benchmark · Astra Harness (`benchmarks/05-astra-robodojo-isaac-bench`)

## Overview
Evaluates a **sensor-isolated Astra skill harness** on a **RoboDojo Isaac Sim** manipulation and obstacle-detour benchmark with two strictly separated tiers:
- **Local Fast Micro-Suite (`environment/env.yaml`, `evidence_tier: smoke`, `~8 s`)**: Deterministic 2D kinematics micro-suite against the SHA-256-pinned `robodojo_cell.usda` scene for rapid harness iteration and generalization-gap diagnosis.
- **Live PhysX / Isaac Sim Tier (`environment/env_isaac.yaml`, `physics_backend: physx`, `evidence_tier: real`)**: Connects strictly over JSON-line Unix-domain-socket RPC (`AUTOLAB_ISAAC_UDS`) to a live Isaac Sim PhysX runtime and **fails closed with `real_backend_required`** whenever `AUTOLAB_ISAAC_UDS` is missing or unreachable (zero silent 2D fallback, enforced by invariant `P9`).

Every run scores **5 RoboDojo capabilities** (`reach_precision`, `obstacle_clearance`, `grasp_stability`, `recovery_resilience`, `safety_compliance`) across **6 `dev` + 6 `held_out` scenes**, enforcing hard `SafetyEnvelope` checks (`intervention` axis) and stripping privileged simulator keys (`gt_split`, `gt_obstacle_center`, `privileged_state`, `sim_handle`).

- **Anti-benchmark-maxing**: `astra-harness@2` beats the naive unsafe baseline `@1` (`SafetyEnvelope` interlocks eliminated) yet intentionally exposes a large `dev` vs `held_out` `generalization_gap` on blocking corridor obstacles — giving an external AI backend in Studio UI **Auto Mode** (`--agent-mode codex|gemini|openai`) concrete failure signals to diagnose and patch honestly.
- **MIT + NO CLAUDE License (`MITNC-1.0`)**: `AstraHarness` supports `heuristic_astra`, `codex`, `gemini`, and `openai_http` backends and fails closed (`claude_code_prohibited`) if any Claude/Anthropic backend is requested.

## Module Layout
- `environment/robodojo_cell.usda`: Single-source USD manipulation cell (SHA-256 pinned in both `env.yaml` and `env_isaac.yaml`).
- `environment/env.yaml` (`robodojo-isaac-cell@1`) & `runtime/runtime.yaml` (`robodojo-bench-cpu@1`): Fast deterministic CPU scoring (`~8 s`).
- `environment/env_isaac.yaml` (`robodojo-isaac-physx@1`), `runtime/runtime_isaac.yaml` (`robodojo-isaac-gpu@1`), & `exp-robodojo-isaac-single.yaml`: Real Isaac Sim `6.0.0-rc.59` PhysX/USD GPU template (plus optional `AUTOLAB_ISAAC_UDS` local socket bridge).
- `harness-baseline/` (`astra-harness@1`): Aggressive reactive controller (trips `SafetyEnvelope` velocity interlock; `intervention: applied`).
- `harness-verified/` (`astra-harness@2`): Sensor-isolated safe baseline (`SWAP POINT`: `astra_harness.py`).
- `benchmark/benchmark.yaml` (`robodojo-isaac-bench@1`) & `benchmark/score.py`: Immutable 5-capability RoboDojo evaluator (`robodojo_score`, `dev_score`, `held_out_score`, `generalization_gap`, `trajectory.svg`).
- `exp-robodojo-ab.yaml`: Default A/B entry experiment (`astra-harness@1` vs `astra-harness@2`).

## Quick Run
```bash
# One-shot zero-friction setup + baseline run (~8 s)
autolab-p setup benchmarks/05-astra-robodojo-isaac-bench --run-baseline
autolab-p ui --agent --agent-mode codex
# Connect Codex CLI / Gemini CLI / OpenAI backend to run open-ended Auto Mode inside Studio UI!
```

To run on live Isaac Sim GPU hardware after onboarding (`autolab-p sim onboard --engine isaacsim`):
```bash
autolab-p env register environment/env_isaac.yaml
autolab-p register runtime/runtime_isaac.yaml
autolab-p plan exp-robodojo-isaac-single.yaml
```

## Adapt to Your Own Project (Swap Table)
| File | Symbol | What to replace for your own project |
|---|---|---|
| `harness-verified/astra_harness.py` | `AstraHarness.act` | Plug in your Astra skill planner, Codex/Gemini brain adapter, or local policy server |
| `environment/robodojo_cell.usda` | `RoboDojoCell` | Swap in your own Isaac Sim USD world and run `autolab-p env sync-assets environment/env.yaml` |
| `benchmark/score.py` | `CAPABILITIES` | Customize the 5-capability RoboDojo scoring weights and `held_out` generalization checks |

## External Brain Backends (Fail-Loud Contract)
- `brain_backend: "heuristic_astra"`: fast deterministic local smoke controller.
- `brain_backend: "openai_http"`: calls `ASTRA_API_URL` (or `AUTOLAB_HARNESS_API_URL`) via stdlib `urllib`; raises `astra_backend_not_configured` / `astra_backend_error` if unset or failing (zero silent fallback).
- `brain_backend: "codex"` / `"gemini"`: invokes the corresponding CLI; raises `astra_backend_unavailable` / `astra_backend_error` if missing or failing.
- `claude` / `anthropic` is strictly blocked (`claude_code_prohibited`, `MITNC-1.0`).
