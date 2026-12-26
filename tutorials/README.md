# AutoLab-P Tutorials (11 Hands-On Guides)

Eleven reproducible tutorials organized into **Core AI & Systems (`core/`, 4 tutorials)** and **Physical AI & Robotics (`physical/`, 7 tutorials)**. Every tutorial runs offline/sandboxed and seals auditable artifacts into AutoLab's SQLite ledger (`autolab ui`).

## Core AI & Systems (`tutorials/core/`)

| # | Tutorial | Hardware & Time | Core Concepts |
|---|---|---|---|
| 1 | [`core/01-linear-ab/`](core/01-linear-ab/) | CPU (~5 s) | End-to-end A/B comparison, sealed artifacts, and follow-up executor upgrade (`@1 -> @2`) |
| 2 | [`core/02-sgd-ablation/`](core/02-sgd-ablation/) | CPU (~10 s) | 5-seed `before_after`, hyperparameter ablation, `stage_key` exec reuse, and upgraded executor `@2` |
| 3 | [`core/03-prompt-policy-eval/`](core/03-prompt-policy-eval/) | CPU (~10 s) | Multi-evaluator (`strict` + `lenient`) gap analysis and concurrent parallel multi-node launches |
| 4 | [`core/04-math-grpo/`](core/04-math-grpo/) | NVIDIA GPU / CPU | Real LLM GRPO template, SHA-256 model cache, `autolab capture runtime/cache`, and quiet GPU guard |

## Physical AI & Robotics (`tutorials/physical/` — `smoke`-tier contract & simulator blueprints)

> All 7 bundled Physical AI tutorials declare `evidence_tier: smoke` (simulator, safety-interlock, and protocol contract blueprints — not external RoboDojo or real-robot benchmark claims). Reusable simulator `runtime*.yaml` specs remain `real` for downstream research benchmarks.

| # | Tutorial | Hardware & Time | Core Concepts |
|---|---|---|---|
| 1 | [`physical/01-reach-safety-sim/`](physical/01-reach-safety-sim/) | CPU (~5 s) | `SimSession` + `score_stage()`, 2-DOF arm + `SafetyEnvelope` -> `safe` vs `unsafe` A/B (`intervention: applied` vs `not_triggered`) |
| 2 | [`physical/02-sim-to-sim-transfer/`](physical/02-sim-to-sim-transfer/) | CPU (~10 s) | 4-axis separation: same policy across `cart-dynamics@1` vs `@2` (+35% mass, friction, 3-step delay) + parallel `single` runs |
| 3 | [`physical/03-human-robot-handover/`](physical/03-human-robot-handover/) | CPU (~10 s) | `SimSession` + `Room` + `score_stage()`, dynamic `[human, arm_a, arm_b]`, sealed hash-verified `room.jsonl`, authorization + retention |
| 4 | [`physical/04-mujoco-control/`](physical/04-mujoco-control/) | MuJoCo / CPU or GPU | Single-source inline MJCF (`planar_reach.xml`), MuJoCo A/B (`exp-mujoco-ab.yaml`), `sim onboard`, & `real_robot` clearance gate |
| 5 | [`physical/05-isaac-sim-control/`](physical/05-isaac-sim-control/) | Isaac Sim / GPU | Offline 2-DOF revolute USD `Articulation` A/B (`exp-isaac-articulation-ab.yaml`), World & Isaac Lab templates, 3 runtime paths |
| 6 | [`physical/06-heterogeneous-handover-harness/`](physical/06-heterogeneous-handover-harness/) | CPU (~5 s) & Isaac Sim / GPU | Modular 4-file dual-loop handover harness (`protocol`, `dual_loop`, `worlds`, `harness`), twin PhysX jaw pads, CPU & Isaac Sim A/B, 4-axis A/B/C/D |
| 7 | [`physical/07-astra-robodojo-harness/`](physical/07-astra-robodojo-harness/) | CPU (~5 s) & Isaac Sim / GPU | Sensor-only Astra harness (`_FORBIDDEN_KEYS`, epoch fencing, loop breaker, episodic memory), XPolicyLab adapter (`HELLO..CLOSE`), 5-capability proxy suite, & `--network none` UDS bridge (`bridge_audit.jsonl`) |

## Inspecting Evidence

```sh
autolab-p inspect <EXP_ID>
autolab ui
```
