# Tutorial 2 — Sim-to-Sim Dynamics Transfer (`02-sim-to-sim-transfer`)

- **Hardware**: CPU (~10 s, pure Python standard library)
- **What you learn**:
  1. Keep `runtime`, `executor` (`adaptive-ctrl@1`), and `benchmark` (`transfer-eval@1`) **100% unchanged** while swapping only the 4th axis: `cart-dynamics@1` (nominal) vs `cart-dynamics@2` (+35% mass, high friction, 3-step delay).
  2. Compare both environments directly in a single A/B experiment via per-arm `environment: {nominal: cart-dynamics@1, perturbed: cart-dynamics@2}` (`exp-sim2sim-ab.yaml`).
  3. Launch two independent `single` measurements (`exp-nominal-single.yaml` & `exp-perturbed-single.yaml`, `verdict: "measured"`) concurrently on separate pool nodes/devices.

## Quick Run (CLI)

```sh
autolab-p env register \
  tutorials/physical/02-sim-to-sim-transfer/env-nominal/env.yaml \
  tutorials/physical/02-sim-to-sim-transfer/env-perturbed/env.yaml
autolab-p register \
  tutorials/physical/02-sim-to-sim-transfer/runtime/runtime.yaml \
  tutorials/physical/02-sim-to-sim-transfer/policy/executor.yaml \
  tutorials/physical/02-sim-to-sim-transfer/benchmark/benchmark.yaml

# Option A: Direct per-arm Sim-to-Sim A/B comparison
autolab-p plan tutorials/physical/02-sim-to-sim-transfer/exp-sim2sim-ab.yaml
autolab-p run tutorials/physical/02-sim-to-sim-transfer/exp-sim2sim-ab.yaml --granted-by owner --plan-digest <PLAN_DIGEST>

# Option B: Two parallel single-environment measurements on separate devices
autolab-p run tutorials/physical/02-sim-to-sim-transfer/exp-nominal-single.yaml --granted-by owner --detach --node node-a
autolab-p run tutorials/physical/02-sim-to-sim-transfer/exp-perturbed-single.yaml --granted-by owner --detach --node node-b
```
