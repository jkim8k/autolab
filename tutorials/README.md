# AutoLab Tutorials

Four hands-on tutorials showing how AutoLab separates `runtime`, `executor`, and `benchmark` so Claude (or any MCP agent) can assemble hypotheses on demand, run them across CPU or GPU nodes, inspect sealed evidence, and iterate autonomously.

| # | Tutorial | Hardware & Time | Core Concepts |
|---|---|---|---|
| 1 | [`01-linear-ab/`](01-linear-ab/) | CPU (~5 s, stdlib only) | Register specs, preview `plan_digest`, run A/B comparison, iterate to an `@2` hypothesis, inspect in `autolab ui` |
| 2 | [`02-sgd-ablation/`](02-sgd-ablation/) | CPU (~10 s, stdlib only) | Multi-seed ML optimization ablation (`before_after` + `--params`), automatic exec reuse, autonomous hypothesis loop |
| 3 | [`03-prompt-policy-eval/`](03-prompt-policy-eval/) | CPU (~10 s, stdlib only) | Multi-evaluator sealed benchmark (`strict` + `lenient`), agent policy iteration (`policy@1 -> policy@2`), parallel experiment execution |
| 4 | [`04-math-grpo/`](04-math-grpo/) | NVIDIA GPU (~45 m real; CPU smoke ~4 m) | Real LLM post-training: Qwen2.5-0.5B GRPO on synthetic arithmetic across 3 seeds with sealed checkpoint evaluation |

## Driving Any Tutorial with Claude Code

After running the one-line installer (`curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash`) and telling Claude *"Set up AutoLab on this machine"*, you can run any tutorial directly in natural language:

- **Tutorial 1**: *"Register the specs in `tutorials/01-linear-ab/`, plan the A/B experiment, show me the plan digest, and run it after I approve."*
- **Tutorial 2**: *"Register `tutorials/02-sgd-ablation/`, run the baseline SGD vs momentum ablation across 5 seeds, then analyze the verdict and propose a follow-up learning-rate experiment."*
- **Tutorial 3**: *"Register `tutorials/03-prompt-policy-eval/`, compare `policy@1` and `policy@2` on both the `strict` and `lenient` evaluators, and launch two parameter variants concurrently."*
- **Tutorial 4**: *"Inspect `tutorials/04-math-grpo/`, check which GPU is idle, plan the 3-seed GRPO experiment on that GPU, and report the plan digest and time budget before launching."*
