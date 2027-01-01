# Famous Benchmark Harnesses (`tutorials/benchmarks/`, 5 Templates)

Fast (5–8 s), zero-leakage agent & harness benchmarks inspired by **SWE-bench, GSM8K/MATH, BFCL/Tau-bench, HotpotQA, and RoboDojo / Isaac Sim (Astra)**.

Every benchmark enforces **anti-benchmark-maxing** by design:
- **Zero leakage**: Executors seal `harness.py` + `harness_config.json` without ever seeing `benchmark/data/`.
- **Split grading**: The immutable evaluator grades both `dev` and unseen `held_out` / `perturbed` / `trap` cases and records `generalization_gap` (`dev - held_out`).
- **Hypothesis persuasion**: `i-agent` and Auto Mode evaluate whether your hypothesis generalizes honestly rather than overfitting one headline number.

1. [`benchmarks/01-swe-agent-harness`](01-swe-agent-harness/) — SWE-bench coding agent harness (`harness-verified/agent.py`, installed by default).
2. [`benchmarks/02-math-reasoning-harness`](02-math-reasoning-harness/) — GSM8K / MATH paired reasoning & verifier harness (`harness-verified/reasoner.py`).
3. [`benchmarks/03-tool-use-agent-bench`](03-tool-use-agent-bench/) — BFCL / Tau-bench multi-turn tool-use & policy guardrail harness (`harness-verified/tool_agent.py`).
4. [`benchmarks/04-rag-qa-harness`](04-rag-qa-harness/) — HotpotQA multi-hop RAG & citation groundedness harness (`harness-verified/rag_pipeline.py`).
5. [`benchmarks/05-astra-robodojo-isaac-bench`](05-astra-robodojo-isaac-bench/) — RoboDojo Isaac Sim 5-capability benchmark · Astra sensor-isolated harness (`harness-verified/astra_harness.py`, installed by default).

Run any benchmark in one command:
```sh
autolab-p setup benchmarks/01-swe-agent-harness --run-baseline
```
