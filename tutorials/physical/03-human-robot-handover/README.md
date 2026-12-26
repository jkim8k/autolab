# Tutorial 3 — Multi-Participant Human-Robot Handover (`03-human-robot-handover`)

- **Hardware**: CPU (~10 s, pure Python standard library)
- **What you learn**:
  1. Declare dynamic cell participants (`[human, arm_a, arm_b]`) inside a machine-free environment (`handover-cell@1`) with zero hardcoded hardware names.
  2. Seal an ordered, hash-chained coordination transcript (`room.jsonl`) alongside `episodes.jsonl`, `safety.json`, and `trajectory.json`.
  3. Score both post-retraction object retention (`retention_rate`) and verified human authorization (`authorized_rate`) inside a sealed evaluator (`handover-eval@1`), then inspect transcript counts with `autolab-p inspect`.

## Quick Run (CLI)

```sh
autolab-p env register tutorials/physical/03-human-robot-handover/environment/env.yaml
autolab-p register \
  tutorials/physical/03-human-robot-handover/runtime/runtime.yaml \
  tutorials/physical/03-human-robot-handover/policy-1/executor.yaml \
  tutorials/physical/03-human-robot-handover/policy-2/executor.yaml \
  tutorials/physical/03-human-robot-handover/benchmark/benchmark.yaml

autolab-p plan tutorials/physical/03-human-robot-handover/exp-handover-ab.yaml
autolab-p run tutorials/physical/03-human-robot-handover/exp-handover-ab.yaml --granted-by owner --plan-digest <PLAN_DIGEST>
autolab-p inspect <EXP_ID>
```
