# Physical Template 04: MuJoCo Rigid-Body Control & Real-Robot Clearance Gate

## Overview

- **Template ID**: `starters/04-mujoco-control`
- **Category**: `physical` (Physical AI / MuJoCo)
- **Evidence Tier**: `smoke` (reusable `runtime/runtime.yaml` and `environment/env-real.yaml` remain `real`)
- **Hardware & Time**: MuJoCo 3.x (CPU or GPU); fail-closed placement & `real_robot` clearance gate run on any CPU host.
- **Purpose**: Starter template for real MuJoCo `mj_step` rigid-body control using `SimSession` + `MuJoCoAdapter`, single-source inline SHA-256 MJCF (`environment/planar_reach.xml`, never duplicated into `executor/`), safety A/B comparison, and fail-closed `real_robot` `hardware_clearance` gating (`exp-real-cell.yaml`).

> **Evidence Scope (`evidence_tier: smoke`)**: Verifies real MuJoCo physics stepping, inline SHA-256 scene resolution, safety interlocks, and `real_robot` clearance gating — it is a runnable starter blueprint, not an external benchmark claim.

## Module Layout

```text
04-mujoco-control/
├── template.yaml               # Machine-readable template manifest
├── environment/
│   ├── env.yaml                # Spec: mujoco-reach@1 (SafetyEnvelope + SHA-256 scene asset)
│   ├── planar_reach.xml        # Single-source MJCF scene (auto-bundled into autolab_p_env)
│   └── env-real.yaml           # Spec: robot-cell@1 (mode: real_robot, require_clearance: true)
├── runtime/                    # Specs: runtime.yaml + requirements.lock (mujoco-py@1)
├── executor/
│   ├── executor.yaml           # Spec: mujoco-ppo@1 (stages run.py + policy.py)
│   ├── policy.py               # User Code (# SWAP POINT: make_policy, reset_fn, reward_fn, success_fn)
│   └── run.py                  # AutoLab-P Adapter (SimSession + MuJoCoAdapter)
├── benchmark/
│   ├── benchmark.yaml          # Spec: mujoco-eval@1
│   ├── data/spec.json          # Pinned evaluation contract
│   └── score.py                # AutoLab-P 2-line score_stage() evaluator
├── exp-mujoco-ab.yaml          # Entry A/B: safe vs unsafe IK+PD in real MuJoCo
├── exp-mujoco-single.yaml      # Single baseline measurement
└── exp-real-cell.yaml          # Fail-closed real_robot hardware_clearance gate demo
```

## Quick Run

One-shot AI/CLI setup (auto-initializes pool, registers specs, and runs baseline):

```sh
autolab-p setup starters/04-mujoco-control --run-baseline
```

Or run manually:

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy starters/04-mujoco-control ./my-mujoco-robot
cd ./my-mujoco-robot

# 1. Onboard your local MuJoCo venv (captures runtime + adopts verified venv)
autolab-p sim onboard --engine mujoco --name mujoco-py \
  --python /path/to/mujoco-venv/bin/python --accelerator cpu \
  --out ./my-mujoco-rt --register --provision-node local

# 2. Register environment (with SHA-256 MJCF), executor, and benchmark
autolab-p env register environment/env.yaml environment/env-real.yaml
autolab-p register executor/executor.yaml benchmark/benchmark.yaml

# 3. Preview plan & launch MuJoCo safety A/B
DIGEST=$(autolab-p plan exp-mujoco-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-mujoco-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
```

### With Codex CLI / Gemini CLI

> *"Run AutoLab `setup_problem` for `starters/04-mujoco-control`, probe and onboard my MuJoCo venv via `sim_probe`/`sim_onboard`, run `exp-mujoco-ab.yaml`, and inspect the sealed `trajectory.svg` and `intervention` axis."*

Or in one terminal command: `autolab-p setup starters/04-mujoco-control --run-baseline` (MITNC-1.0: Claude Code is prohibited).

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Controller & task hooks | `executor/policy.py` | `make_policy(cfg)`, `reset_fn`, `reward_fn`, `success_fn` | Replace 2-DOF IK+PD with your PyTorch/JAX/MPC controller and task reset/reward/success logic |
| MJCF robot & world | `environment/planar_reach.xml` | `<mujoco>` | Drop in your MJCF `.xml` under `environment/` and update `assets[0].file` + `sha256:` digest in `env.yaml` |
| Safety limits & DOF | `environment/env.yaml` | `embodiment`, `safety`, `params` | Set your robot DOF, `workspace_bounds`, `max_joint_vel`, `max_force_n`, and `episodes_per_seed` |
| Real-robot clearance gate | `environment/env-real.yaml` | `mode: real_robot`, `require_clearance: true` | Keep fail-closed clearance on hardware envs and pass `--hardware-clearance '{...}'` only with operator sign-off |
| Rollout substeps / site | `executor/run.py` | `mj.run_rollout(..., ee_site="ee", substeps=10)` | Match `ee_site` to your MJCF end-effector site name and tune physics substeps |
