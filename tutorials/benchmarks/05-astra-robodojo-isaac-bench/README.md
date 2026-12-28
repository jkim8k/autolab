# Benchmark 05: RoboDojo Isaac Sim Benchmark · Astra Harness (`benchmarks/05-astra-robodojo-isaac-bench`)

## Overview
Evaluates a **sensor-isolated Astra skill harness** on a **RoboDojo Isaac Sim** manipulation and obstacle-detour benchmark (`~8 s` fast local CPU fallback + real Isaac Sim `6.0.0-rc.59` PhysX/USD template). Every run scores **5 RoboDojo capabilities** (`reach_precision`, `obstacle_clearance`, `grasp_stability`, `recovery_resilience`, `safety_compliance`) across **6 `dev` + 6 `held_out` scenes**, enforcing hard `SafetyEnvelope` checks (`intervention` axis) and stripping privileged simulator keys (`gt_split`, `gt_obstacle_center`, `privileged_state`, `sim_handle`).

- **Anti-benchmark-maxing**: `astra-harness@2` beats the naive unsafe baseline `@1` (`SafetyEnvelope` interlocks eliminated) yet intentionally exposes a large `dev` vs `held_out` `generalization_gap` on blocking corridor obstacles — giving Studio UI **Auto Mode** (3 rounds) concrete bottlenecks to diagnose and solve progressively (`replan_on_stall` detour -> `subgoal_verify` grasp/reach precision -> `contact_guard_margin` predictive standoff).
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
autolab-p ui --agent
# Then launch Auto Mode (3 rounds) inside Studio UI to watch robodojo_score & held_out_score climb progressively!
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
