# Physical Template 03: Multi-Participant Room & Human-Robot Handover

## Overview

- **Template ID**: `physical/03-human-robot-handover`
- **Category**: `physical` (Physical AI / Multi-Agent Robotics)
- **Evidence Tier**: `smoke`
- **Hardware & Time**: CPU only (~10 seconds)
- **Purpose**: Starter template for multi-participant coordination (`[human, arm_a, arm_b]`) using `autolab_p.room.Room` with hash-chained, tamper-evident `room.jsonl` transcripts, human authorization gating, and sealed post-run audit in `benchmark/score.py`.

## Module Layout

```text
03-human-robot-handover/
├── template.yaml               # Machine-readable template manifest
├── environment/
│   └── env.yaml                # Spec: handover-cell@1 (participants + force envelope)
├── runtime/                    # Specs: runtime.yaml + requirements.lock
├── policy-1/                   # Naive Handover (@1: blind release)
│   ├── executor.yaml           #   Spec (outputs include room.jsonl; stages run.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: plan_handover)
│   └── run.py                  #   AutoLab-P Adapter (SimSession + Room)
├── policy-2/                   # Coordinated Handover (@2: grip confirmation + human auth)
│   ├── executor.yaml           #   Spec (outputs include room.jsonl; stages run.py + policy.py)
│   ├── policy.py               #   User Code (# SWAP POINT: plan_handover)
│   └── run.py                  #   AutoLab-P Adapter (SimSession + Room)
├── benchmark/
│   ├── benchmark.yaml          #   Spec: handover-eval@1 (retention_rate, authorized_rate)
│   ├── data/spec.json          #   Pinned evaluation contract
│   └── score.py                #   User + Adapter (# SWAP POINT: evaluate + Room hash audit)
└── exp-handover-ab.yaml        # Entry A/B: coordinated (@2) vs naive (@1)
```

## Quick Run

### Copy Into Your Own Project Directory

```sh
autolab-p pool init   # once per machine
autolab-p template copy physical/03-human-robot-handover ./my-room-handover
cd ./my-room-handover

autolab-p env register environment/env.yaml
autolab-p register runtime/runtime.yaml policy-1/executor.yaml policy-2/executor.yaml benchmark/benchmark.yaml

DIGEST=$(autolab-p plan exp-handover-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
EXP_ID=$(autolab-p run exp-handover-ab.yaml --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"
```

### With Claude Code

> *"Copy `physical/03-human-robot-handover` into `./my-room-handover`, run `exp-handover-ab.yaml`, and inspect `room_messages`, `authorized_rate`, and `retention_rate` across both arms."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Baseline handover policy | `policy-1/policy.py` | `plan_handover(cfg, rng)` | Replace with your uncoordinated baseline strategy |
| Coordinated handover policy | `policy-2/policy.py` | `plan_handover(cfg, rng)` | Implement your grasp-force controller and authorization logic |
| Participants & force limits | `environment/env.yaml` | `params.participants`, `safety.max_force_n` | Change participant IDs (arbitrary strings) and force/workspace safety bounds |
| Room protocol & messaging | `policy-2/run.py` | `Room(...).post(...)` | Add custom message kinds, audience filters, or multi-turn coordination steps |
| Transcript audit & grading | `benchmark/score.py` | `evaluate(in_dir, out_dir)` | Add custom sequence/authorization assertions over sealed `room.jsonl` and `episodes.jsonl` |
