# Tutorial 4 — MuJoCo Control & Real-Robot Clearance Gate (`04-mujoco-control`)

> **Evidence Scope (`evidence_tier: smoke`)**: This tutorial is a `smoke`-tier MuJoCo integration and safety-envelope contract blueprint (2-DOF planar MJCF PD reaching + fail-closed `real_robot` clearance gate). Its reusable `runtime/runtime.yaml` stays `real` so you can reuse the onboarded MuJoCo runtime for real research benchmarks, while the tutorial benchmark/experiment specs honestly declare `smoke`.

- **Hardware**: MuJoCo Python venv (CPU or NVIDIA GPU); fail-closed placement and real-robot clearance tests run on any CPU host without a GPU.
- **What you learn**:
  1. Connect an existing MuJoCo venv in **one command** with `autolab-p sim onboard` (captures `requirements.lock`, registers `mujoco-py@1`, and adopts the venv with launch-time `freeze_digest` verification).
  2. Pin a real MJCF scene (`environment/planar_reach.xml`) by SHA-256 inside `environment/env.yaml` and run a ~20-line executor via `SimSession` + `MuJoCoAdapter` (`sim.resolve_asset("scene")` verifies the XML digest before MuJoCo loads it).
  3. Score sealed rollouts into `metrics.json` + `trajectory.svg` + `intervention` axis with a 2-line `score_stage()` evaluator.
  4. Reuse the exact same policy & benchmark against `robot-cell@1` (`mode: real_robot`, `on_violation: e_stop`), proving fail-closed `hardware_clearance_required` protection (zero ledger writes without explicit operator clearance).

## 3-Step MuJoCo Workflow

```sh
# 1. Inspect and onboard your existing MuJoCo venv (CPU or GPU; must include mujoco + autolab-p)
autolab-p sim probe --python /path/to/mujoco-venv/bin/python
autolab-p sim onboard --engine mujoco --name mujoco-py \
  --python /path/to/mujoco-venv/bin/python --accelerator cpu \
  --out ./my-mujoco-runtime --register --provision-node local

# 2. Register environments (hashes planar_reach.xml), policy, and benchmark
autolab-p env register \
  tutorials/physical/04-mujoco-control/environment/env.yaml \
  tutorials/physical/04-mujoco-control/environment/env-real.yaml
autolab-p register \
  tutorials/physical/04-mujoco-control/executor/executor.yaml \
  tutorials/physical/04-mujoco-control/benchmark/benchmark.yaml

# 3. Plan & run in simulation — baseline single measurement OR real MuJoCo safety A/B (safe vs unsafe)
autolab-p plan tutorials/physical/04-mujoco-control/exp-mujoco-ab.yaml
autolab-p run tutorials/physical/04-mujoco-control/exp-mujoco-ab.yaml \
  --granted-by owner --plan-digest <PLAN_DIGEST> --detach
# (Or baseline single run: tutorials/physical/04-mujoco-control/exp-mujoco-single.yaml)

# Real-robot run requires explicit hardware clearance (refused with 0 writes otherwise)
autolab-p run tutorials/physical/04-mujoco-control/exp-real-cell.yaml \
  --granted-by owner --plan-digest <PLAN_DIGEST> \
  --hardware-clearance '{"approved_by":"owner","reason":"cell safety checklist passed","ticket":"CELL-01"}'
```
