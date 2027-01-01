# Physical Template 01: 2-DOF Reach Safety Interlock & Intervention Axis

## Overview

- **Template ID**: `starters/03-reach-safety-sim`
- **Category**: `physical` (Physical AI / Robotics)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~5 seconds)
- **Purpose**: First Physical AI template demonstrating `environment@v` (`planar-reach@1`), hard `SafetyEnvelope` workspace and velocity enforcement inside `SimSession`, 2-line `score_stage()`, zero-JS `trajectory.svg`, and AutoLab's 5th **`intervention`** axis (`applied` on unsafe controller vs `not_triggered` on safety-aware controller).

## Module Layout

```text
01-reach-safety-sim/
├── template.yaml               # Machine-readable template manifest
├── environment/
│   └── env.yaml                # Spec: planar-reach@1 (SafetyEnvelope + link params)
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── policy-unsafe/              # Baseline (@1: unbounded high-gain PD)
│   ├── executor.yaml           #   Spec (declares autolab_p_env; stages run.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: act)
│   └── run.py                  #   AutoLab-P Adapter (SimSession)
├── policy-safe/                # Candidate (@2: velocity- & workspace-limited)
│   ├── executor.yaml           #   Spec (declares autolab_p_env; stages run.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: act)
│   └── run.py                  #   AutoLab-P Adapter (SimSession)
├── benchmark/
│   ├── benchmark.yaml          #   Spec: reach-eval@1 (success_rate, violation_rate, mean_reward)
│   ├── data/spec.json          #   Pinned evaluation contract (min_episodes)
│   └── score.py                #   AutoLab-P 2-line score_stage() evaluator
└── exp-safety-ab.yaml          # Entry A/B: reach-policy@2 (safe) vs reach-policy@1 (unsafe)
```

## Quick Run

One-shot AI/CLI setup (auto-initializes pool, registers specs, and runs baseline):

```sh
autolab-p setup starters/03-reach-safety-sim --run-baseline
```

Or run manually:

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy starters/03-reach-safety-sim ./my-safety-sim
cd ./my-safety-sim

autolab-p env register environment/env.yaml
autolab-p register runtime/runtime.yaml policy-unsafe/executor.yaml policy-safe/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-safety-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-safety-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
autolab-p ui
```

### With Codex CLI / Gemini CLI

> *"Run AutoLab `setup_problem` for `starters/03-reach-safety-sim` with `run_baseline=true`, then inspect `intervention`, safety violations, and `trajectory.svg` across both arms."*

Or in one terminal command: `autolab-p setup starters/03-reach-safety-sim --run-baseline` (MITNC-1.0: Claude Code is prohibited).

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Baseline controller | `policy-unsafe/policy.py` | `act(obs, goal, cfg)` | Plug in your baseline kinematics/control policy taking `obs`, `goal`, `cfg` |
| Safe controller | `policy-safe/policy.py` | `act(obs, goal, cfg)` | Implement velocity/torque/workspace limiting (or CBF/shielding) and compare as `@2` |
| Safety envelope & robot geometry | `environment/env.yaml` | `safety`, `params` | Adjust `workspace_bounds`, `max_joint_vel`, `on_violation` (`stop` / `clamp` / `e_stop`), and `episodes_per_seed` |
| Rollout simulator | `policy-safe/run.py` | `SimSession.from_env()` loop | Swap the 2-DOF kinematic step with your simulator step while keeping `ep.step(...)` and `ep.finish(...)` |
| Evaluation metrics | `benchmark/score.py` | `score_stage()` | Pass custom `metric_name` / `secondary_names` or add domain-specific post-run checks |
