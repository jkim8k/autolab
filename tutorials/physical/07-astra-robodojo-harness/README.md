# Physical Template 07: Sensor-Only Astra Harness, XPolicyLab & Local UDS Bridge

## Overview

- **Template ID**: `physical/07-astra-robodojo-harness`
- **Category**: `physical` (Physical AI / VLM Skill Harness & Sandboxed UDS Bridge)
- **Evidence Tier**: `smoke` (reusable `runtime/runtime-isaac.yaml` remains `real`)
- **Hardware & Time**: CPU (~5 seconds via `KinematicRoboDojoSuite`) AND real Isaac Sim GPU (`IsaacRoboDojoSuite` via `IsaacSimAdapter`) using the exact same Astra supervisor and XPolicyLab adapter.
- **Purpose**: End-to-end template combining strict sensor-only isolation (`_FORBIDDEN_KEYS` fail-closed gate), one-skill-at-a-time `AstraSupervisor` (`(session_id, epoch)` fencing, loop breaker, episodic memory), stateful `XPolicyLab` worker protocol (`HELLO..CLOSE`), a 5-capability manipulation blueprint (Generalization, Memory, Precision, Long-Horizon, Open-Vocabulary), and an operator-approved local Unix Domain Socket bridge (`AUTOLAB_BRIDGE_INFERENCE` + `bridge_audit.jsonl`) inside `--network none` containers.

> **Evidence Scope (`evidence_tier: smoke`)**: Verifies sensor isolation, `AstraSupervisor`, `XPolicyLab` lifecycle, real PhysX execution, and `--network none` UDS bridge auditing over a self-contained 5-capability proxy suite — not an official 42-task external RoboDojo leaderboard score.

## Module Layout

```text
07-astra-robodojo-harness/
├── template.yaml                                   # Machine-readable template manifest
├── environment/
│   ├── env-cpu.yaml                                # Spec: robodojo-suite@1 (CPU)
│   ├── env-isaac.yaml                              # Spec: robodojo-isaac@1 (Isaac Sim + SHA-256 USD)
│   └── robodojo_cell.usda                          # Single-source USD scene (auto-bundled)
├── runtime/
│   ├── runtime-cpu.yaml                            # Spec: robodojo-cpu@1
│   └── runtime-isaac.yaml                          # Spec: isaac-robodojo-sim@1
├── executor/
│   ├── astra_client.py                             # User Code (# SWAP POINT: AstraBrain + _FORBIDDEN_KEYS + AuditedUDSProxy)
│   ├── astra_supervisor.py                         # Epoch-fenced supervisor, loop breaker, episodic memory
│   ├── xpolicylab_adapter.py                       # User Code (# SWAP POINT: AstraXPolicyAdapter, call_uds_xpolicylab)
│   ├── robodojo_env.py                             # User Code (# SWAP POINT: KinematicRoboDojoSuite, IsaacRoboDojoSuite)
│   ├── run_astra.py, run_reactive.py               # AutoLab-P Adapters
│   └── executor-{astra,reactive,astra-isaac,reactive-isaac,astra-bridge-isaac}.yaml
├── benchmark/
│   ├── benchmark.yaml, data/spec.json              # Spec: robodojo-eval@1
│   └── score.py                                    # User + Adapter (# SWAP POINT: score_robodojo)
├── exp-robodojo-ab.yaml                            # Entry A/B (CPU, ~5 s): astra vs reactive
├── exp-robodojo-isaac-ab.yaml                      # Real Isaac Sim PhysX A/B
└── exp-robodojo-bridge-isaac-single.yaml           # --network none container + audited UDS bridge check
```

## Quick Run

### 1. Copy & Run the 5-Second CPU A/B Experiment

```sh
autolab-p pool init   # once per machine
autolab-p template copy physical/07-astra-robodojo-harness ./my-astra-harness
cd ./my-astra-harness

autolab-p env register environment/env-cpu.yaml
autolab-p register runtime/runtime-cpu.yaml executor/executor-reactive.yaml executor/executor-astra.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-robodojo-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-robodojo-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
```

### 2. Switch to Real Isaac Sim PhysX & Approved Local UDS Bridge (`--network none`)

```sh
autolab-p sim onboard --engine isaacsim --name isaac-robodojo-sim \
  --image <registry>/<isaac-sim-image>@sha256:<64-hex> --accelerator nvidia --gpu-access gpus \
  --out ./isaac-robodojo-rt --register
autolab-p env register environment/env-isaac.yaml
autolab-p register executor/executor-reactive-isaac.yaml executor/executor-astra-isaac.yaml \
  executor/executor-astra-bridge-isaac.yaml benchmark/benchmark.yaml

# Real PhysX A/B:
DIGEST=$(autolab-p plan exp-robodojo-isaac-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-robodojo-isaac-ab.yaml --granted-by owner --plan-digest "$DIGEST" --detach

# For live VLM/XPolicyLab inference inside --network none containers, declare allow_bridges in local pool.yaml:
#   allow_bridges: { inference: { socket: /tmp/bridges/inference.sock } }
# then plan & run exp-robodojo-bridge-isaac-single.yaml (mounts /autolab/bridges/inference.sock + seals bridge_audit.jsonl).
```

### With Claude Code

> *"Copy `physical/07-astra-robodojo-harness` into `./my-astra-harness`, run `exp-robodojo-ab.yaml`, and inspect the 5 capability scores, `astra_trace.jsonl` sensor-isolation audit, and `xpolicylab_trace.jsonl` lifecycle."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| VLM / planner backend | `executor/astra_client.py` | `AstraBrain` | Switch `planner_backend` to `uds_bridge`, `codex_app_server`, or `openai_compat` (via env vars; never hardcode keys) |
| Low-level policy server | `executor/xpolicylab_adapter.py` | `AstraXPolicyAdapter`, `call_uds_xpolicylab` | Connect your own VLA/policy worker implementing `HELLO -> PREPARE_CASE -> RESET -> INFER* -> TRIAL_END -> CLOSE` |
| Task suite & USD scenes | `executor/robodojo_env.py`, `environment/robodojo_cell.usda` | `KinematicRoboDojoSuite`, `IsaacRoboDojoSuite` | Replace proxy tasks with your own manipulation tasks and update `robodojo_cell.usda` + `sha256:` digest in `env-isaac.yaml` |
| Skill catalog & loop guard | `executor/astra_supervisor.py` | `AstraSupervisor` | Customize allowed skills, `MAX_IDENTICAL_ATTEMPTS`, episodic memory keys, and action chunk bounds |
| Post-run audit & scoring | `benchmark/score.py` | `score_robodojo(...)` | Add custom capability groups, protocol assertions, or sensor-isolation checks over sealed traces |
