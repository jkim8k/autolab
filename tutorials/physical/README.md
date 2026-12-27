# Physical Task Templates (`tutorials/physical/`)

Seven standalone, copy-and-swap project templates for **Physical AI, robotics control, safety interlocks, MuJoCo, Isaac Sim / Isaac Lab, heterogeneous multi-robot handover, and sensor-only VLM/UDS harnesses**.

Physical tasks add a 4th immutable pin — **`environment@v`** (`autolab_p.environment.v1`) — alongside `runtime@v`, `executor@v`, and `benchmark@v`, enforcing hard **`SafetyEnvelope`** checks, **inline SHA-256 scene verification** (`<= 256 KiB` MJCF/USD), fail-closed **`hardware_clearance`** for `hardware_in_loop` / `real_robot`, and AutoLab's 5th **`intervention`** axis.

## Templates in This Category

| Template ID | Tier / Hardware | User Logic Module | AutoLab-P Adapter | Entry Experiment |
|---|---|---|---|---|
| [`physical/01-reach-safety-sim`](01-reach-safety-sim/) | `smoke` · CPU (~5 s) | `policy-unsafe/policy.py`, `policy-safe/policy.py` | `run.py` (`SimSession`) + `score_stage()` | `exp-safety-ab.yaml` |
| [`physical/02-sim-to-sim-transfer`](02-sim-to-sim-transfer/) | `smoke` · CPU (~10 s) | `policy/policy.py` | `run.py` (`SimSession`) + `score_stage()` | `exp-sim2sim-ab.yaml` |
| [`physical/03-human-robot-handover`](03-human-robot-handover/) | `smoke` · CPU (~10 s) | `policy-1/policy.py`, `policy-2/policy.py` | `run.py` (`SimSession` + `Room`) + `score.py` | `exp-handover-ab.yaml` |
| [`physical/04-mujoco-control`](04-mujoco-control/) | `smoke` · MuJoCo | `executor/policy.py` + `environment/planar_reach.xml` | `executor/run.py` (`MuJoCoAdapter`) + `score_stage()` | `exp-mujoco-ab.yaml` |
| [`physical/05-isaac-sim-control`](05-isaac-sim-control/) | `smoke` · Isaac Sim | `executor/policy.py` | `run_world.py` / `run_articulation.py` / `run_isaaclab.py` | `exp-isaac-ab.yaml` |
| [`physical/06-heterogeneous-handover-harness`](06-heterogeneous-handover-harness/) | `smoke` · CPU & Isaac Sim | `executor/dual_loop.py`, `executor/worlds.py`, `executor/protocol.py` | `run_harness.py` / `run_naive.py` + 4-axis `score.py` | `exp-handover-ab.yaml` |
| [`physical/07-astra-robodojo-harness`](07-astra-robodojo-harness/) | `smoke` · CPU & Isaac Sim | `executor/astra_client.py`, `executor/xpolicylab_adapter.py`, `executor/robodojo_env.py` | `run_astra.py` / `run_reactive.py` + 5-cap `score.py` | `exp-robodojo-ab.yaml` |

## Common Module Contract

```text
<template>/
├── template.yaml           # Machine-readable manifest (schema: autolab.template.v1)
├── environment/            # env*.yaml (P4 machine-free, SafetyEnvelope) + single-source .xml/.usda scene
├── runtime/                # runtime*.yaml + requirements*.lock (or pinned @sha256: container)
├── executor/ (or policy-*) # executor*.yaml (declares params.autolab_p_env) + policy.py (# SWAP POINT) + thin run*.py
├── benchmark/              # benchmark.yaml + data/spec.json + score.py (score_stage or custom sealed judge)
└── exp-*.yaml              # Single or A/B plan binding environment@v (or per-arm {arm: env@v})
```

1. **Single-source scene assets**: Put MJCF `.xml` or USD `.usda` scene files **only** under `environment/` with their `sha256:` digest in `env.yaml`. AutoLab-P embeds text assets `<= 256 KiB` into `autolab_p_env`, verifies SHA-256 fail-closed on decode, and serves them via `sim.resolve_asset("scene")` — never duplicate scenes inside `executor/`.
2. **Executor parameter contract**: Every physical executor declares `params.autolab_p_env: {type: string, default: ""}` and wraps rollouts in `SimSession.from_env()` so `episodes.jsonl`, `safety.json`, and `trajectory.json` are sealed automatically.
3. **5-axis honesty**: `score_stage()` (and custom physical evaluators) compute `intervention` (`not_triggered` vs `applied` / `observed`) alongside `success_rate` and `violation_rate`, so safety stops never silently hide behind a scalar score.
4. **Fail-closed hardware gate**: Environments with `mode: hardware_in_loop` or `mode: real_robot` refuse execution with zero SQLite writes unless explicit, unexpired `--hardware-clearance` JSON is supplied.

## Turning a Template Into Your Own Robotics Project

```sh
# 1. Copy a physical template outside the repository
autolab-p template copy physical/04-mujoco-control ./my-robot-project
cd ./my-robot-project

# 2. Swap in your own scene, safety envelope, and policy at marked # SWAP POINT files
#    - Policy / controller : executor/policy.py
#    - World / scene & limits: environment/env.yaml (+ your .xml / .usda scene + updated sha256 digest)
#    - Simulator runtime   : autolab-p sim onboard --engine mujoco|isaacsim|isaaclab ...

# 3. Register environment + specs, preview plan_digest, run, and inspect physical evidence
autolab-p env register environment/env.yaml
autolab-p register runtime/runtime.yaml executor/executor.yaml benchmark/benchmark.yaml
DIGEST=$(autolab-p plan exp-mujoco-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-mujoco-ab.yaml --granted-by owner --plan-digest "$DIGEST"
autolab-p inspect <EXP_ID>
```
