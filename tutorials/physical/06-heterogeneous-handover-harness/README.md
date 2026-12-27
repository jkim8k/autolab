# Physical Template 06: Dual-Loop Heterogeneous Handover Harness (4-Axis A/B/C/D)

## Overview

- **Template ID**: `physical/06-heterogeneous-handover-harness`
- **Category**: `physical` (Physical AI / Multi-Robot Handover Harness)
- **Evidence Tier**: `smoke` (reusable `runtime/runtime-isaac.yaml` remains `real`)
- **Hardware & Time**: CPU (~5 seconds via `KinematicHandoverWorld`) AND real Isaac Sim GPU (`IsaacHandoverWorld` via `IsaacSimAdapter`) using the exact same harness code.
- **Purpose**: Modular dual-loop multi-robot handover harness (`mobile_arm` giver + `table_arm` fixed receiver) featuring fail-closed `HandoverProtocol` (`release_guard`, `readiness_ttl_s`, `preserve_local_hold`), `PlanProgress` + `StateWordHook` + `CardSelector` + `HostGate`, simulator-only `FaultInjector` (`intervention: observed`), and an independent post-run 4-axis evaluator (`A_goal`, `B_collaboration`, `C_physical_validity`, `D_evidence`, primary metric `joint_abc_rate`).

> **Evidence Scope (`evidence_tier: smoke`)**: Verifies dual-loop handover protocol, fault injection, PhysX twin-jaw-pad contact, and independent 4-axis A/B/C/D grading — not a full articulated real-robot benchmark claim.

## Module Layout

```text
06-heterogeneous-handover-harness/
├── template.yaml                        # Machine-readable template manifest
├── environment/
│   ├── env-kinematic.yaml               # Spec: hetero-handover-cell@1 (CPU kinematic)
│   ├── env-isaac.yaml                   # Spec: hetero-handover-isaac@1 (Isaac Sim + SHA-256 USD)
│   └── handover_cell.usda               # Single-source USD scene (auto-bundled; never copied to executor/)
├── runtime/
│   ├── runtime-cpu.yaml                 # Spec: handover-cpu@1
│   └── runtime-isaac.yaml               # Spec: isaac-handover-sim@1
├── executor/
│   ├── protocol.py                      # Fail-closed HandoverProtocol state machine
│   ├── dual_loop.py                     # User Code (# SWAP POINT: CardSelector, HostGate, FaultInjector)
│   ├── worlds.py                        # User Code (# SWAP POINT: KinematicHandoverWorld, IsaacHandoverWorld)
│   ├── harness.py                       # Episode runner & sealed artifact writer
│   ├── run_harness.py, run_naive.py     # AutoLab-P Adapters (CPU + Isaac Sim)
│   └── executor-{harness,naive,isaac,naive-isaac}.yaml
├── benchmark/
│   ├── benchmark.yaml, data/spec.json   # Spec: handover-abcd-eval@1
│   └── score.py                         # User + Adapter (# SWAP POINT: evaluate_episode_abcd)
├── exp-handover-ab.yaml                 # Entry A/B (CPU, ~5 s): harness vs naive under readiness_drop
├── exp-handover-isaac-ab.yaml           # Real Isaac Sim PhysX A/B
└── exp-handover-isaac.yaml              # Single Isaac Sim harness check
```

## Quick Run

### 1. Copy & Run the 5-Second CPU A/B Experiment

```sh
autolab-p pool init   # once per machine
autolab-p template copy physical/06-heterogeneous-handover-harness ./my-handover-harness
cd ./my-handover-harness

autolab-p env register environment/env-kinematic.yaml
autolab-p register runtime/runtime-cpu.yaml executor/executor-naive.yaml executor/executor-harness.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-handover-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-handover-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
```

### 2. Switch the Exact Same Harness to Real Isaac Sim (GPU)

```sh
autolab-p sim onboard --engine isaacsim --name isaac-handover-sim \
  --image <registry>/<isaac-sim-image>@sha256:<64-hex> --accelerator nvidia --gpu-access gpus \
  --out ./isaac-handover-rt --register
autolab-p env register environment/env-isaac.yaml
autolab-p register executor/executor-naive-isaac.yaml executor/executor-isaac.yaml benchmark/benchmark.yaml
DIGEST=$(autolab-p plan exp-handover-isaac-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-handover-isaac-ab.yaml --granted-by owner --plan-digest "$DIGEST" --detach
```

### With Claude Code

> *"Copy `physical/06-heterogeneous-handover-harness` into `./my-handover-harness`, run `exp-handover-ab.yaml`, and compare `goal_rate` vs `joint_abc_rate` and `intervention` across both arms."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| High-level skill selector & capability gate | `executor/dual_loop.py` | `CardSelector`, `HostGate`, `FaultInjector` | Plug in your own planner/VLM skill selector, per-robot skill catalog, and disturbance schedule |
| Simulator & robot embodiments | `executor/worlds.py` | `KinematicHandoverWorld`, `IsaacHandoverWorld` | Subclass to wrap your multi-robot PhysX/MuJoCo controllers while keeping observation/contact telemetry |
| Handover handshake contract | `executor/protocol.py` | `HandoverProtocol` | Adjust phases, `readiness_ttl_s`, bilateral overlap checks, or retention windows |
| USD scene & safety envelope | `environment/handover_cell.usda`, `environment/env-isaac.yaml` | `assets[0].digest`, `safety` | Replace `.usda` under `environment/` and update its `sha256:` digest in `env-isaac.yaml` |
| Independent 4-axis A/B/C/D judge | `benchmark/score.py` | `evaluate_episode_abcd(...)` | Tighten or extend post-run collaboration, physical validity, and evidence completeness thresholds |
