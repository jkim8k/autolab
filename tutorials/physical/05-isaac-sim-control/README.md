# Tutorial 5 — Isaac Sim Real Articulation & Vectorized Isaac Lab Control (`05-isaac-sim-control`)

> **Evidence Scope (`evidence_tier: smoke`)**: This tutorial is a `smoke`-tier Isaac Sim PhysX integration and safety-envelope contract blueprint (procedural offline 2-DOF revolute USD `Articulation` controlled via `SingleArticulation.apply_action()` / `get_joint_positions()` / `get_joint_velocities()`, plus standalone World and Isaac Lab templates). It verifies real PhysX articulation dynamics and safety interlocks inside a `--network none` container, and is **not** a real-robot or external benchmark performance claim. The reusable `runtime/runtime.yaml` remains `real` for your own real benchmarks.

- **Hardware**: NVIDIA GPU with Isaac Sim (4.0–6.0+) or Isaac Lab; fail-closed placement verification runs on any CPU host without a GPU.
- **What you learn**:
  1. Probe and onboard Isaac Sim through **any of 3 runtime paths**: pip venv (`pip install isaacsim`), workstation `python.sh`, or pinned container image (`@sha256:`).
  2. Write a ~25-line standalone Isaac Sim World rollout (`executor/run_world.py`) or vectorized GPU-parallel Isaac Lab rollout (`executor/run_isaaclab.py`, `num_envs > 1`) with `IsaacSimAdapter.launch(headless=True)` guaranteeing `app.close()` cleanup and automatic 4.5+/5.0+ (`isaacsim.SimulationApp`) vs 4.0–4.2 (`omni.isaac.kit.SimulationApp`) compatibility.
  3. Score sealed rollouts with a 2-line `score_stage()` evaluator (`metrics.json` + `trajectory.svg` + `intervention` axis).

## 3 Runtime Onboarding Paths

First probe your environment (checks `isaacsim`/`isaaclab`/`autolab_p` and warns early if Isaac Lab has `-e` editable installs):

```sh
autolab-p sim probe --engine isaacsim --python /path/to/isaac-venv/bin/python
```

### Path A — `pip install isaacsim` venv (recommended for workstation Python 3.10/3.11)

```sh
autolab-p sim onboard --engine isaacsim --name isaac-sim \
  --python /path/to/isaac-venv/bin/python --accelerator nvidia \
  --out ./my-isaac-runtime --register --provision-node local
```

### Path B — Omniverse / standalone Isaac Sim `python.sh`

```sh
autolab-p sim probe --engine isaaclab --python /path/to/isaac-sim/python.sh
# If probe reports editable (-e) Isaac Lab packages, reinstall them non-editable
# (pip install --no-deps --no-build-isolation ./source/isaaclab) or use Path C below.
```

### Path C — Pinned container image (`@sha256:`, zero venv friction for Isaac Sim 4.5 / 5.0 / 6.0)

Build an AutoLab-sandboxed Isaac Sim container using the included [`docker/Dockerfile.isaac-sim`](docker/Dockerfile.isaac-sim) and [`docker/python3-shim.sh`](docker/python3-shim.sh) (adds `autolab`, `autolab-p`, non-root `/isaac-sim` readability, and `/usr/local/bin/python3` forwarding under `--network none --cap-drop ALL --user uid:gid`):

```sh
# 1. Build the sandboxed image from your local Isaac Sim base image (place autolab/autolab-p/PyYAML wheels in ./wheels/)
docker build -f tutorials/physical/05-isaac-sim-control/docker/Dockerfile.isaac-sim \
  --build-arg BASE_IMAGE=nvcr.io/nvidia/isaac-sim:4.5.0 \
  -t localhost:5000/autolab-isaac-sim:local ./tutorials/physical/05-isaac-sim-control/docker

# 2. Push to a local/private registry to obtain an immutable @sha256 digest
docker push localhost:5000/autolab-isaac-sim:local
docker image inspect --format '{{json .RepoDigests}}' localhost:5000/autolab-isaac-sim:local

# 3. Create and register the machine-free container runtime pin
autolab-p sim onboard --engine isaacsim --name isaac-sim \
  --image localhost:5000/autolab-isaac-sim@sha256:<64-hex-digest> \
  --accelerator nvidia --gpu-access gpus \
  --out ./my-isaac-runtime --register
```

## Register, Plan & Run

### Option 1 — Real 2-DOF Revolute USD Articulation A/B (`exp-isaac-articulation-ab.yaml`, recommended)

Builds an offline procedural 2-DOF revolute USD `Articulation` (`SingleArticulation.apply_action()` / `get_joint_positions()` / `get_joint_velocities()`) with zero external asset downloads, comparing rate-limited `safe` vs aggressive `unsafe` joint stepping under `SafetyEnvelope(max_joint_vel=2.0)`:

```sh
autolab-p env register tutorials/physical/05-isaac-sim-control/environment/env-articulation.yaml
autolab-p register \
  tutorials/physical/05-isaac-sim-control/executor/executor-articulation.yaml \
  tutorials/physical/05-isaac-sim-control/benchmark/benchmark.yaml

autolab-p plan tutorials/physical/05-isaac-sim-control/exp-isaac-articulation-ab.yaml
autolab-p run tutorials/physical/05-isaac-sim-control/exp-isaac-articulation-ab.yaml \
  --granted-by owner --plan-digest <PLAN_DIGEST> --detach
```

### Option 2 — Standalone World or Vectorized Isaac Lab Template

```sh
# Register environment, policy (standalone World or swap entry to run_isaaclab.py), and benchmark
autolab-p env register tutorials/physical/05-isaac-sim-control/environment/env.yaml
autolab-p register \
  tutorials/physical/05-isaac-sim-control/executor/executor.yaml \
  tutorials/physical/05-isaac-sim-control/benchmark/benchmark.yaml

# Plan and run — PhysX safety A/B (safe vs unsafe) or baseline single run
autolab-p plan tutorials/physical/05-isaac-sim-control/exp-isaac-ab.yaml
autolab-p run tutorials/physical/05-isaac-sim-control/exp-isaac-ab.yaml \
  --granted-by owner --plan-digest <PLAN_DIGEST> --detach
# (Or baseline single run: tutorials/physical/05-isaac-sim-control/exp-isaac-single.yaml)
```
