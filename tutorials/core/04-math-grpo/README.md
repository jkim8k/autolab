# Tutorial 04: Real GPU LLM Post-Training (Qwen2.5-0.5B GRPO)

**Hardware**: NVIDIA GPU with >= 20 GB VRAM for the full 3-seed run (~45 minutes on an RTX 4090), or CPU-only for the 32-row smoke check (~4 minutes).

This tutorial shows how AutoLab runs a real LLM reinforcement-learning experiment — fine-tuning **Qwen2.5-0.5B-Instruct** with GRPO (`trl`) on synthetic arithmetic and evaluating each sealed checkpoint greedily on a fixed benchmark — with zero changes to AutoLab core.

## Specs Included

| Spec | File | Tier | Role |
|---|---|---|---|
| `math-grpo-torch@2` | `runtime/runtime.yaml` | `real` | Hash-pinned x86_64 CPU and NVIDIA GPU venv variants + pinned model cache |
| `math-grpo-torch@4` | `runtime/runtime-4.yaml` | `real` | Adds an aarch64 NVIDIA container variant for ARM GPU nodes |
| `grpo@1` | `executor/executor.yaml` | `real` | Trains with GRPO and writes `checkpoint/` + `train-record.json` (never scores) |
| `arith-32-smoke@1` | `bench-smoke/benchmark.yaml` | `smoke` | Fixed 32-row greedy arithmetic benchmark |
| `arith-300@1` | `bench-300/benchmark.yaml` | `real` | Fixed 300-row greedy arithmetic benchmark |
| `math-grpo-smoke@1` | `exp-smoke.yaml` | `smoke` | Quick end-to-end pipeline verification (runs on CPU or GPU) |
| `math-grpo-t12@1` | `exp-t12.yaml` | `real` | Full 3-seed comparison (500 GRPO steps/seed, `supported` if accuracy improves by >= +0.02) |

## Expected Results

- **3-seed RTX 4090 run (`exp-t12.yaml`, bf16)**: base accuracy `0.320` -> GRPO accuracy `0.986` (`delta = +0.666`, 95% CI `[0.663, 0.668]`, verdict `supported`).
- **Smoke run (`exp-smoke.yaml`, 4 steps)**: verifies the full offline execution, checkpoint sealing, and evaluation pipeline without making a training performance claim.

## With Claude Code

> *"Inspect `tutorials/core/04-math-grpo/`, check which GPU is idle in my pool, register the specs, and show me the `plan_digest` and time budget for `exp-smoke.yaml` before launching."*

## Fast Onboarding with an Existing PyTorch Venv (`autolab capture`)

If you already have a working PyTorch/TRL venv and a local model directory (for example from `huggingface-cli download`), you can pin both in minutes without building an offline wheelhouse:

```sh
# 1. Capture your existing venv into a machine-free runtime.yaml + requirements.lock
autolab capture runtime \
  --name my-grpo-torch --version 1 --python /path/to/your-venv/bin/python \
  --accelerator nvidia --provide torch --provide trl --out ./my-runtime

# 2. Hash your local model folder (automatically skipping .gitattributes / .cache/)
autolab capture cache \
  --name qwen2.5-0.5b-instruct --ref Qwen/Qwen2.5-0.5B-Instruct \
  --from /path/to/qwen2.5-0.5b-instruct --out ./my-runtime/cache-manifest.json
# Paste the printed `cache_entry` under `caches:` in ./my-runtime/runtime.yaml, then register:
autolab register ./my-runtime/runtime.yaml \
  tutorials/core/04-math-grpo/executor/executor.yaml \
  tutorials/core/04-math-grpo/bench-smoke/benchmark.yaml

# 3. Adopt the verified venv (re-checked via freeze_digest before every launch) and provision the cache
autolab provision runtime my-grpo-torch@1 --node local --from-python /path/to/your-venv/bin/python
autolab provision cache my-grpo-torch@1 qwen2.5-0.5b-instruct --node local \
  --from /path/to/qwen2.5-0.5b-instruct --skip-hidden
```

## Operator Preparation (Offline Wheelhouse Provisioning)

AutoLab keeps every experiment run strictly offline (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`). Network downloads happen only once during provisioning:

1. **Configure your pool**: Start from `pool.example.yaml` (or ask Claude to update `~/.local/share/autolab/pool.yaml`), setting `root`, `cache_root`, `pip_index`, `allow_gpus`, and `require_quiet: {gpu_processes: none}` on a disk with enough space (~1 GB for the base model cache and ~1 GB per saved checkpoint).
2. **Download hash-checked wheels** for your platform lock (`runtime/locks/gpu-x86_64.lock` or `cpu-x86_64.lock`) into your pool's `pip_index` folder, and download the 9 model files of `Qwen/Qwen2.5-0.5B-Instruct` (revision `7ae55760`, excluding dot-files) into a local directory.
3. **Register, provision, plan, and run**:

```sh
autolab register \
  tutorials/core/04-math-grpo/runtime/runtime.yaml \
  tutorials/core/04-math-grpo/executor/executor.yaml \
  tutorials/core/04-math-grpo/bench-smoke/benchmark.yaml \
  tutorials/core/04-math-grpo/bench-300/benchmark.yaml

# Provision runtime venv and model cache once on the target node
autolab provision runtime math-grpo-torch@2 --node local --variant 1
autolab provision cache math-grpo-torch@2 qwen2.5-0.5b-instruct --node local --from /path/to/qwen2.5-0.5b-instruct

# Preview plan (writes nothing) and launch with the reviewed plan_digest
DIGEST=$(autolab plan tutorials/core/04-math-grpo/exp-smoke.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/04-math-grpo/exp-smoke.yaml --granted-by owner --plan-digest "$DIGEST"
```

Keep local `pool.yaml` files private (never commit machine paths or GPU UUIDs to a published repository).
