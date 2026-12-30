# AutoLab Modular Tutorials & Benchmark Harnesses (10 Total: 50 / 50)

AutoLab splits its 10 copy-and-swap project templates into two clean tracks:
- **Part A — Starters (`tutorials/starters/`, 5 templates, 2–5 s)**: Easy, gentle introductions covering A/B testing, ablation, safety interlocks, MuJoCo, and Isaac Sim.
- **Part B — Famous Benchmark Harnesses (`tutorials/benchmarks/`, 5 templates, 5–8 s)**: Research-grade agent & harness benchmarks modeled on **SWE-bench, GSM8K/MATH, BFCL/Tau-bench, HotpotQA, and RoboDojo / Isaac Sim (Astra)** — engineered for **fast local scoring** and **anti-benchmark-maxing** (`dev` vs `held_out` / `perturbed` / `trap` splits + `generalization_gap`).

By default `install.sh` installs **3 templates** (`starters/03-reach-safety-sim`, `benchmarks/01-swe-agent-harness`, `benchmarks/05-astra-robodojo-isaac-bench`) and automatically runs `autolab-p pool init`. Launch any template in **one command**:

```sh
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline
# Or install additional templates anytime:
autolab-p template list
autolab-p template install benchmarks   # or: starters | all | <template_id>
```

## Part A — Easy Starters (`tutorials/starters/`) — [`Index`](starters/README.md)
| Template ID | Area | Time | Swap Point | Best For |
|---|---|---|---|---|
| [`starters/01-linear-ab`](starters/01-linear-ab/) | AI / ML | ~2 s | `executor/model.py` | Fastest first A/B hypothesis test & iteration |
| [`starters/02-sgd-ablation`](starters/02-sgd-ablation/) | AI / ML | ~3 s | `executor/model.py` | 5-seed `before_after` ablation & stage reuse |
| [`starters/03-reach-safety-sim`](starters/03-reach-safety-sim/) | Physical AI | ~5 s | `policy-safe/policy.py` | SafetyEnvelope interlocks, `trajectory.svg`, Auto Mode (default) |
| [`starters/04-mujoco-control`](starters/04-mujoco-control/) | Physical AI | ~5 s | `executor/policy.py` | MuJoCo rigid-body control & `real_robot` clearance gate |
| [`starters/05-isaac-sim-control`](starters/05-isaac-sim-control/) | Physical AI | ~5 s | `executor/policy.py` | Isaac Sim `--network none` container & USD Articulation |

## Part B — Famous Benchmark Harnesses (`tutorials/benchmarks/`) — [`Index`](benchmarks/README.md)
| Template ID | Benchmark Family | Time | Primary + Anti-Maxing Metrics | Swap Point |
|---|---|---|---|---|
| [`benchmarks/01-swe-agent-harness`](benchmarks/01-swe-agent-harness/) | **SWE-bench** | ~6 s | `resolve_rate` · `held_out_resolve_rate` · `generalization_gap` · `avg_tool_calls` | `harness-verified/agent.py` (default) |
| [`benchmarks/02-math-reasoning-harness`](benchmarks/02-math-reasoning-harness/) | **GSM8K / MATH** | ~5 s | `accuracy` · `perturbed_accuracy` · `generalization_gap` · `verified_ratio` | `harness-verified/reasoner.py` |
| [`benchmarks/03-tool-use-agent-bench`](benchmarks/03-tool-use-agent-bench/) | **BFCL / Tau-bench** | ~6 s | `task_success` · `held_out_success` · `policy_compliance` · `avg_turns` | `harness-verified/tool_agent.py` |
| [`benchmarks/04-rag-qa-harness`](benchmarks/04-rag-qa-harness/) | **HotpotQA** | ~5 s | `exact_f1` · `held_out_f1` · `groundedness` · `ungrounded_rate` | `harness-verified/rag_pipeline.py` |
| [`benchmarks/05-astra-robodojo-isaac-bench`](benchmarks/05-astra-robodojo-isaac-bench/) | **RoboDojo · Isaac Sim (Astra)** | ~8 s | `robodojo_score` · 5 capabilities · `held_out_score` · `generalization_gap` · `intervention` | `harness-verified/astra_harness.py` (default) |
