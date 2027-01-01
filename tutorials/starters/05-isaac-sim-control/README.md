# Physical Template 05: Isaac Sim PhysX World, USD Articulation & Isaac Lab

## Overview

- **Template ID**: `starters/05-isaac-sim-control`
- **Category**: `physical` (Physical AI / Isaac Sim & Isaac Lab)
- **Evidence Tier**: `smoke` (reusable `runtime/runtime.yaml` remains `real`)
- **Hardware & Time**: NVIDIA GPU with Isaac Sim (4.0–6.0+) or Isaac Lab; fail-closed placement & mock Articulation checks run on any CPU host.
- **Purpose**: Starter template covering all three Isaac Sim workflows — standalone PhysX `World` (`run_world.py`), offline procedural 2-DOF revolute USD `Articulation` (`run_articulation.py`), and vectorized GPU-parallel Isaac Lab (`run_isaaclab.py`) — sharing one clean user policy module (`executor/policy.py`) inside a `--network none` sandboxed container or adopted venv.

> **Evidence Scope (`evidence_tier: smoke`)**: Verifies real PhysX rigid-body / USD `Articulation` dynamics, safety-envelope interlocks, and `--network none` container execution — not a real-robot or external benchmark claim.

## Module Layout

```text
05-isaac-sim-control/
├── template.yaml                        # Machine-readable template manifest
├── docker/
│   ├── Dockerfile.isaac-sim             # Sandboxed container builder (# SWAP POINT: BASE_IMAGE)
│   └── python3-shim.sh                  # Non-root /isaac-sim python3 wrapper for --network none
├── environment/
│   ├── env.yaml                         # Spec: isaac-reach@1 (World / Isaac Lab)
│   └── env-articulation.yaml            # Spec: isaac-arm-2dof@1 (2-DOF revolute USD Articulation)
├── runtime/                             # Spec: isaac-sim@1 + requirements.lock
├── executor/
│   ├── executor.yaml                    # Spec: isaac-policy@1 (stages run_world.py, run_isaaclab.py, policy.py)
│   ├── executor-articulation.yaml       # Spec: isaac-articulation-policy@1 (stages run_articulation.py, policy.py)
│   ├── policy.py                        # User Code (# SWAP POINT: compute_action, compute_articulation_action, compute_isaaclab_action)
│   ├── run_world.py                     # AutoLab-P Adapter (standalone PhysX World)
│   ├── run_articulation.py              # AutoLab-P Adapter (offline 2-DOF USD Articulation)
│   └── run_isaaclab.py                  # AutoLab-P Adapter (vectorized Isaac Lab gym rollout)
├── benchmark/                           # Spec: isaac-eval@1 + 2-line score_stage()
├── exp-isaac-ab.yaml                    # Entry A/B: safe vs unsafe PhysX World control
├── exp-isaac-single.yaml                # Single baseline measurement in PhysX World
└── exp-isaac-articulation-ab.yaml       # Real USD Articulation A/B (safe vs unsafe joint stepping)
```

## Quick Run

One-shot AI/CLI setup (auto-initializes pool, registers specs, and runs baseline):

```sh
autolab-p setup starters/05-isaac-sim-control --run-baseline
```

Or run manually:

### 1. Copy Template & Onboard Isaac Sim (Venv or Pinned `@sha256:` Container)

```sh
autolab-p template copy starters/05-isaac-sim-control ./my-isaac-project
cd ./my-isaac-project

# Option A: Adopt an existing Isaac Sim pip venv
autolab-p sim onboard --engine isaacsim --name isaac-sim \
  --python /path/to/isaac-venv/bin/python --accelerator nvidia \
  --out ./my-isaac-rt --register --provision-node local

# Option B: Build a pinned @sha256: container image (place autolab + PyYAML wheels in ./docker/wheels/)
DOCKER_BUILDKIT=0 docker build -f docker/Dockerfile.isaac-sim \
  --build-arg BASE_IMAGE=<your-local-isaac-sim-base-image> \
  -t localhost:5000/autolab-isaac-sim:local ./docker
docker push localhost:5000/autolab-isaac-sim:local
autolab-p sim onboard --engine isaacsim --name isaac-sim \
  --image localhost:5000/autolab-isaac-sim@sha256:<64-hex-digest> \
  --accelerator nvidia --gpu-access gpus --out ./my-isaac-rt --register
```

### 2. Register, Plan & Launch (World A/B or USD Articulation A/B)

```sh
autolab-p env register environment/env.yaml environment/env-articulation.yaml
autolab-p register executor/executor.yaml executor/executor-articulation.yaml benchmark/benchmark.yaml

# Standalone PhysX World safety A/B (or swap exp-isaac-articulation-ab.yaml / exp-isaac-single.yaml)
DIGEST=$(autolab-p plan exp-isaac-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-isaac-ab.yaml --granted-by owner --plan-digest "$DIGEST" --detach
```

### With Codex CLI / Gemini CLI

> *"Run AutoLab `setup_problem` for `starters/05-isaac-sim-control`, probe my Isaac Sim environment via `sim_probe`, register the articulation specs, and launch `exp-isaac-articulation-ab.yaml` detached on an idle GPU."*

Or in one terminal command: `autolab-p setup starters/05-isaac-sim-control --run-baseline` (MITNC-1.0: Claude Code is prohibited).

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Policy / controller | `executor/policy.py` | `compute_action(...)`, `compute_articulation_action(...)`, `compute_isaaclab_action(...)` | Replace analytical/sample controllers with your PyTorch/ONNX/RL policy while keeping `run_*.py` adapters intact |
| USD robot & scene | `executor/run_articulation.py` | `build_planar_arm_2dof(world)` | Load your own USD asset via `sim.resolve_asset("scene")` or build your custom articulation prims |
| Vectorized Isaac Lab task | `executor/executor.yaml`, `executor/run_isaaclab.py` | `entry: run_isaaclab.py`, `params.task` | Switch `entry` to `run_isaaclab.py`, set `params.task` / `num_envs`, and wire your policy in `compute_isaaclab_action()` |
| Container base image | `docker/Dockerfile.isaac-sim` | `BASE_IMAGE` | Point `BASE_IMAGE` to your licensed local Isaac Sim base image and push to get an immutable `@sha256:` digest |
| Safety envelope & params | `environment/env.yaml`, `environment/env-articulation.yaml` | `safety`, `params` | Adjust `max_joint_vel`, `workspace_bounds`, `episodes_per_seed`, and `goal_tolerance` |
