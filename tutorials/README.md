# AutoLab Modular Tutorials & Project Templates (11 Total)

All 11 tutorials are structured as **self-contained, copy-and-swap project templates** with zero cross-tutorial dependencies and cleanly separated into two top-level categories:

- **[`non_physical/`](non_physical/README.md) (4 templates)** — AI, ML, LLM post-training, prompt evaluation, and systems research (pins `runtime` + `executor` + `benchmark` + `exp`; no `environment@v`).
- **[`physical/`](physical/README.md) (7 templates)** — Physical AI, robotics control, safety interlocks, MuJoCo, Isaac Sim / Isaac Lab, dual-loop handover, and sensor-only VLM/UDS harnesses (adds machine-free `environment@v` + `SafetyEnvelope` + 5th `intervention` axis).

---

## Quick Template CLI (`autolab-p template`)

By default, `install.sh` installs **1 starter template** (`physical/01-reach-safety-sim`) plus the 3 lightweight index READMEs under `~/.local/share/autolab/tutorials/`. Select more at install time (`--tutorials all|non_physical|physical|none|<id,...>`) or install any template on demand anytime:

```sh
# Browse all 11 templates (shows installed vs available on demand)
autolab-p template list
autolab-p template list --category non_physical
autolab-p template list --category physical
autolab-p template list --installed-only

# Install additional templates on demand
autolab-p template install non_physical/01-linear-ab
autolab-p template install physical/04-mujoco-control   # or: non_physical | physical | all

# Copy any installed template into your own standalone project directory
autolab-p template copy non_physical/01-linear-ab ./my-ml-project
autolab-p template copy physical/04-mujoco-control ./my-mujoco-robot
```

`autolab-p template copy` excludes host-local `pools/`, refuses to overwrite existing non-empty directories unless `--force` is passed, never touches `autolab.sqlite`, and prints JSON containing `dest`, `entry_exp`, `register`, `swap_points`, and `next_commands`.

---

## Selection Matrix: Non-Physical vs Physical

| Need | Category | Recommended Starting Template |
|---|---|---|
| First A/B comparison, `plan_digest`, `@1 -> @2` iteration | `non_physical` | [`non_physical/01-linear-ab`](non_physical/01-linear-ab/) |
| Multi-seed training ablation + `exec_reused` stage caching | `non_physical` | [`non_physical/02-sgd-ablation`](non_physical/02-sgd-ablation/) |
| Prompt / LLM policy grading across multiple evaluators + parallel runs | `non_physical` | [`non_physical/03-prompt-policy-eval`](non_physical/03-prompt-policy-eval/) |
| Real GPU LLM post-training (TRL GRPO, offline HuggingFace cache) | `non_physical` | [`non_physical/04-math-grpo`](non_physical/04-math-grpo/) |
| First Physical AI safety envelope & 5th `intervention` axis (CPU) | `physical` | [`physical/01-reach-safety-sim`](physical/01-reach-safety-sim/) |
| Sim-to-sim dynamics shift (same policy across `env@1` vs `env@2`) | `physical` | [`physical/02-sim-to-sim-transfer`](physical/02-sim-to-sim-transfer/) |
| Multi-agent / human-in-the-loop hash-chained `Room` coordination | `physical` | [`physical/03-human-robot-handover`](physical/03-human-robot-handover/) |
| Real MuJoCo MJCF rigid-body rollout + `real_robot` clearance gate | `physical` | [`physical/04-mujoco-control`](physical/04-mujoco-control/) |
| Real Isaac Sim PhysX container, USD `Articulation`, or Isaac Lab | `physical` | [`physical/05-isaac-sim-control`](physical/05-isaac-sim-control/) |
| Heterogeneous dual-arm handover harness + 4-axis A/B/C/D judge | `physical` | [`physical/06-heterogeneous-handover-harness`](physical/06-heterogeneous-handover-harness/) |
| Sensor-only VLM skill harness + XPolicyLab adapter + UDS bridge | `physical` | [`physical/07-astra-robodojo-harness`](physical/07-astra-robodojo-harness/) |

---

## Non-Physical Templates (`tutorials/non_physical/`)

| Template ID | Tier / Hardware | Primary Swap Points | Focus |
|---|---|---|---|
| [`non_physical/01-linear-ab`](non_physical/01-linear-ab/) | `smoke` · CPU (~5 s) | `executor/model.py`, `benchmark/score.py` | Basic A/B, sealed artifacts, `@1 -> @2` follow-up |
| [`non_physical/02-sgd-ablation`](non_physical/02-sgd-ablation/) | `smoke` · CPU (~10 s) | `executor/model.py`, `benchmark/eval.py` | 5-seed `before_after`, ablation, `stage_key` reuse |
| [`non_physical/03-prompt-policy-eval`](non_physical/03-prompt-policy-eval/) | `smoke` · CPU (~10 s) | `policy-1/policy.py`, `benchmark/grade.py` | Multi-evaluator (`strict` + `lenient`) & parallel `ExpLock` |
| [`non_physical/04-math-grpo`](non_physical/04-math-grpo/) | **`real`** · NVIDIA GPU | `executor/train.py`, `executor/reward.py`, `bench-300/greedy.py` | Real Qwen2.5-0.5B TRL GRPO with SHA-256 model cache |

## Physical Templates (`tutorials/physical/`)

> **Evidence-tier honesty**: All 7 bundled Physical AI templates declare `evidence_tier: smoke` (pipeline, real simulator physics, safety-interlock, and protocol blueprints — not official external RoboDojo or real-robot benchmark claims). Reusable simulator `runtime*.yaml` specs remain `real` for your downstream benchmarks.

| Template ID | Tier / Hardware | Primary Swap Points | Focus |
|---|---|---|---|
| [`physical/01-reach-safety-sim`](physical/01-reach-safety-sim/) | `smoke` · CPU (~5 s) | `policy-safe/policy.py`, `environment/env.yaml` | `SafetyEnvelope`, `intervention: applied` vs `not_triggered` |
| [`physical/02-sim-to-sim-transfer`](physical/02-sim-to-sim-transfer/) | `smoke` · CPU (~10 s) | `policy/policy.py`, `env-nominal/env.yaml`, `env-perturbed/env.yaml` | Per-arm `env@1` vs `env@2` dynamics transfer |
| [`physical/03-human-robot-handover`](physical/03-human-robot-handover/) | `smoke` · CPU (~10 s) | `policy-2/policy.py`, `benchmark/score.py` | Generic `Room` (`[human, arm_a, arm_b]`), hash-verified `room.jsonl` |
| [`physical/04-mujoco-control`](physical/04-mujoco-control/) | `smoke` · MuJoCo (CPU/GPU) | `executor/policy.py`, `environment/planar_reach.xml` | Real MuJoCo `mj_step` A/B, inline SHA-256 MJCF, `real_robot` gate |
| [`physical/05-isaac-sim-control`](physical/05-isaac-sim-control/) | `smoke` · Isaac Sim (GPU) | `executor/policy.py`, `executor/run_world.py`, `docker/Dockerfile.isaac-sim` | Sandboxed PhysX World, USD `Articulation`, Isaac Lab |
| [`physical/06-heterogeneous-handover-harness`](physical/06-heterogeneous-handover-harness/) | `smoke` · CPU & Isaac Sim | `executor/dual_loop.py`, `executor/worlds.py`, `benchmark/score.py` | Dual-loop heterogeneous handover + 4-axis A/B/C/D judge |
| [`physical/07-astra-robodojo-harness`](physical/07-astra-robodojo-harness/) | `smoke` · CPU & Isaac Sim | `executor/astra_client.py`, `executor/xpolicylab_adapter.py`, `executor/robodojo_env.py` | Sensor-only VLM harness, XPolicyLab lifecycle, local UDS bridge |

---

## Inspecting Sealed Evidence

```sh
autolab-p inspect <EXP_ID>    # Physical rollouts, safety violations, 5th intervention axis
autolab-p trace   <EXP_ID>    # Full provenance (specs, digests, 5 axes, runs)
autolab-p ui                  # Read-only local dashboard (127.0.0.1, zero JS)
```
