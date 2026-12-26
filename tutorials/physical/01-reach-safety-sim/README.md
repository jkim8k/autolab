# Tutorial 1 — 2D Planar Reach & Safety Interlock (`01-reach-safety-sim`)

- **Hardware**: CPU (~5 s, pure Python standard library)
- **What you learn**:
  1. Pin a machine-free Physical AI environment (`planar-reach@1`) with workspace bounds and joint-velocity limits (`on_violation: stop`).
  2. Compare an aggressive controller (`reach-policy@1`) against a safety-aware controller (`reach-policy@2`) in the exact same pinned environment.
  3. Observe AutoLab's `intervention` axis record `applied` for the unsafe arm and `not_triggered` for the safe arm — visible in both `autolab-p inspect` and `autolab ui`.

## Quick Run (CLI)

```sh
autolab-p env register tutorials/physical/01-reach-safety-sim/environment/env.yaml
autolab-p register \
  tutorials/physical/01-reach-safety-sim/runtime/runtime.yaml \
  tutorials/physical/01-reach-safety-sim/policy-unsafe/executor.yaml \
  tutorials/physical/01-reach-safety-sim/policy-safe/executor.yaml \
  tutorials/physical/01-reach-safety-sim/benchmark/benchmark.yaml

autolab-p plan tutorials/physical/01-reach-safety-sim/exp-safety-ab.yaml
autolab-p run tutorials/physical/01-reach-safety-sim/exp-safety-ab.yaml --granted-by owner --plan-digest <PLAN_DIGEST>
autolab-p inspect <EXP_ID>
autolab-p ui
```
