# Non-Physical Template 04: Real GPU LLM Post-Training (Qwen2.5-0.5B GRPO)

## Overview

- **Template ID**: `non_physical/04-math-grpo`
- **Category**: `non_physical` (LLM Post-Training / RL)
- **Evidence Tier**: **`real`** (plus `smoke` pipeline check `exp-smoke.yaml`)
- **Hardware & Time**: NVIDIA GPU with >= 20 GB VRAM (~45 min for 3-seed `exp-t12.yaml`, base `0.320 -> 0.986`, `delta = +0.666`), or CPU-only for 32-row `exp-smoke.yaml` (~4 min).
- **Purpose**: Production-grade template for offline LLM post-training (TRL GRPO) with SHA-256 pinned model caches, hash-locked venv/container runtimes, quiet-GPU guards, and strict exec-to-eval separation (`I6`).

## Module Layout

```text
04-math-grpo/
├── template.yaml                           # Machine-readable template manifest
├── pool.example.yaml                       # Example local GPU pool (copy privately; never commit)
├── runtime/
│   ├── runtime.yaml                        # Spec: math-grpo-torch@2 (x86_64 CPU/GPU venvs + cache)
│   ├── runtime-3.yaml, runtime-4.yaml      # Optional ARM64 container variants
│   ├── locks/{cpu,gpu}-x86_64.lock         # Hash-pinned Python dependencies
│   └── caches/qwen2.5-0.5b-instruct.json   # SHA-256 manifest for base model weights
├── executor/
│   ├── executor.yaml                       # Spec: grpo@1 (writes checkpoint/ + train-record.json)
│   ├── train.py                            # User Code + Adapter (# SWAP POINT: MODEL, TRAIN_SHA256, GRPOTrainer)
│   ├── reward.py                           # User Code (# SWAP POINT: judge)
│   └── data/train.jsonl                    # Pinned training prompts
├── bench-300/                              # Real 300-row greedy benchmark (arith-300@1)
│   ├── benchmark.yaml, data/test.jsonl
│   └── greedy.py, reward.py                # # SWAP POINT: MODEL, MAX_NEW_TOKENS, judge
├── bench-smoke/                            # 32-row smoke benchmark (arith-32-smoke@1)
├── exp-t12.yaml                            # Entry (real): 3-seed 500-step GRPO vs base model
└── exp-smoke.yaml                          # Quick 4-step pipeline check
```

## Quick Run

### Copy Into Your Own Project Directory

```sh
autolab-p template copy non_physical/04-math-grpo ./my-llm-grpo
cd ./my-llm-grpo
```

### Fast Onboarding With Your Existing PyTorch/TRL Venv

```sh
# 1. Capture your venv into a machine-free runtime.yaml + requirements.lock
autolab-p capture runtime \
  --name my-grpo-torch --version 1 --python /path/to/your-venv/bin/python \
  --accelerator nvidia --provide torch --provide trl --out ./my-runtime

# 2. Hash your local model folder (automatically skips .gitattributes / .cache/)
autolab-p capture cache \
  --name qwen2.5-0.5b-instruct --ref Qwen/Qwen2.5-0.5B-Instruct \
  --from /path/to/qwen2.5-0.5b-instruct --out ./my-runtime/cache-manifest.json
# Paste the printed cache_entry under caches: in ./my-runtime/runtime.yaml

# 3. Register, adopt venv + provision cache, plan, and run
autolab-p register ./my-runtime/runtime.yaml executor/executor.yaml bench-smoke/benchmark.yaml bench-300/benchmark.yaml
autolab-p provision runtime my-grpo-torch@1 --node local --from-python /path/to/your-venv/bin/python
autolab-p provision cache my-grpo-torch@1 qwen2.5-0.5b-instruct --node local --from /path/to/qwen2.5-0.5b-instruct --skip-hidden

DIGEST=$(autolab-p plan exp-smoke.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab-p run exp-smoke.yaml --granted-by owner --plan-digest "$DIGEST" --detach
```

### With Claude Code

> *"Copy `non_physical/04-math-grpo` into `./my-llm-grpo`, check which GPU is idle in my pool, register the specs, and show me the `plan_digest` and time budget for `exp-smoke.yaml` before launching."*

## Adapt to Your Own Project (Swap Table)

| Customize | File | Symbol / Key | How to replace |
|---|---|---|---|
| Base LLM & weights cache | `runtime/runtime.yaml`, `executor/train.py`, `bench-300/greedy.py` | `caches`, `MODEL` | Run `autolab-p capture cache` on your local HF model directory and update `MODEL` + `caches` |
| Verifiable RL reward | `executor/reward.py` (and `bench-*/reward.py`) | `judge(completion, answer)` | Replace `<answer>` integer parser with your own task verifier (code tests, symbolic math, regex, JSON) |
| Training algorithm & dataset | `executor/train.py`, `executor/data/train.jsonl` | `TRAIN_SHA256`, `main()` | Swap `train.jsonl`, update `TRAIN_SHA256`, and adjust `GRPOConfig` / `GRPOTrainer` (or SFT/DPO) |
| Held-out evaluation set | `bench-300/data/test.jsonl`, `bench-300/greedy.py` | `data.digest`, `MAX_NEW_TOKENS` | Replace `test.jsonl`, recompute `data.digest` in `benchmark.yaml`, and tune decoding batch/length |
| Pool & quiet GPU guard | `pool.example.yaml` | `allow_gpus`, `require_quiet` | Copy to `~/.local/share/autolab/pool.yaml` (never commit machine paths or GPU UUIDs) |
