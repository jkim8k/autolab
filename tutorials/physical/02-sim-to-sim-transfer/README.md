# Physical Template 02: Sim-to-Sim Dynamics Transfer (Per-Arm Environments)

## Overview

- **Template ID**: `physical/02-sim-to-sim-transfer`
- **Category**: `physical` (Physical AI / Robotics)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~10 seconds)
- **Purpose**: Demonstrates 4-axis separation (`runtime` × `environment` × `executor` × `benchmark`) by evaluating the **exact same policy** (`adaptive-ctrl@1`) across two pinned environments — `cart-dynamics@1` (nominal) vs `cart-dynamics@2` (+35% mass, high friction, 3-step actuation delay) — using per-arm `environment: {nominal: ..., perturbed: ...}` bindings and parallel detached `single` runs.

## Module Layout

```text
02-sim-to-sim-transfer/
├── template.yaml               # Machine-readable template manifest
├── env-nominal/
│   └── env.yaml                # Spec: cart-dynamics@1 (nominal physics)
├── env-perturbed/
│   └── env.yaml                # Spec: cart-dynamics@2 (+35% mass, friction, 3-step delay)
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── policy/                     # Shared Policy (@1)
│   ├── executor.yaml           #   Spec (declares autolab_p_env; stages run.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: act)
│   └── run.py                  #   AutoLab-P Adapter (SimSession + dynamics loop)
├── benchmark/
│   ├── benchmark.yaml          #   Spec: transfer-eval@1
│   ├── data/spec.json          #   Pinned evaluation contract
│   └── score.py                #   AutoLab-P 2-line score_stage() evaluator
├── exp-sim2sim-ab.yaml         # Entry A/B: per-arm nominal vs perturbed environments
├── exp-nominal-single.yaml     # Standalone single measurement on cart-dynamics@1
└── exp-perturbed-single.yaml   # Standalone single measurement on cart-dynamics@2
```

## Quick Run

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy physical/02-sim-to-sim-transfer ./my-sim2sim
cd ./my-sim2sim

autolab-p env register env-nominal/env.yaml env-perturbed/env.yaml
autolab-p register runtime/runtime.yaml policy/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-sim2sim-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-sim2sim-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
```

### With Claude Code

> *"Copy `physical/02-sim-to-sim-transfer` into `./my-sim2sim`, register both `cart-dynamics@1` and `cart-dynamics@2`, run `exp-sim2sim-ab.yaml`, and quantify the sim-to-sim transfer gap."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Control / adaptation policy | `policy/policy.py` | `act(obs, goal, cfg)` | Swap PD law for MPC, system-ID, or a domain-randomized neural policy |
| Nominal dynamics | `env-nominal/env.yaml` | `params`, `safety` | Configure baseline mass, friction, latency, and safety bounds (`version: "1"`) |
| Perturbed / target dynamics | `env-perturbed/env.yaml` | `params`, `simulator.domain_randomization` | Encode sim-to-sim or sim-to-real perturbations as `version: "2"` (same `name`) |
| Dynamics step model | `policy/run.py` | `SimSession.from_env()` loop | Connect your own simulator backend reading `sim.env_params` |
| Per-arm experiment binding | `exp-sim2sim-ab.yaml` | `environment: {nominal: ..., perturbed: ...}` | Map any arm to any pinned `environment@v` without changing `executor` |
