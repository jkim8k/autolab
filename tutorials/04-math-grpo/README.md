# tutorials/04-math-grpo: GRPO on synthetic arithmetic

A real LLM post-training tutorial outside the core: Qwen2.5-0.5B-Instruct trained with GRPO (trl) on synthetic
arithmetic, then scored greedily on fixed test rows. Adding it needed no change in `autolab/` (I8).

| spec | file | tier |
|---|---|---|
| runtime `math-grpo-torch@2` | runtime/runtime.yaml (x86_64 venvs) | real |
| runtime `math-grpo-torch@3` (@2 + aarch64 container) | runtime/runtime-3.yaml | real |
| runtime `math-grpo-torch@4` (@3 with the image fixed for trl on nv torch 2.10) | runtime/runtime-4.yaml | real |
| executor `grpo@1` | executor/executor.yaml | real |
| benchmark `arith-32-smoke@1` | bench-smoke/benchmark.yaml (fixed 32 rows) | smoke |
| benchmark `arith-300@1` | bench-300/benchmark.yaml (fixed 300 rows) | real |
| exp `math-grpo-smoke@1` | exp-smoke.yaml (compute kind omitted: CPU or GPU) | smoke |
| exp `math-grpo-t12@1` | exp-t12.yaml (500 steps x 3 seeds; gpu, min_vram_gb 20) | real |

- **Runtime**
  - x86_64 nvidia venv: `locks/gpu-x86_64.lock`, 70 packages with hashes.
  - x86_64 cpu venv: `locks/cpu-x86_64.lock`, 51 packages. The package index is the pool's `pip_index` folder.
  - Cache `qwen2.5-0.5b-instruct`: Qwen/Qwen2.5-0.5B-Instruct at revision 7ae55760. Its digest covers {path: sha256} of the 9 model files listed in `runtime/caches/qwen2.5-0.5b-instruct.json` (no `.gitattributes`: a dot-file is never a cache name).
  - aarch64 nvidia container (@3, @4), for a GB10 (unified memory) node. The image is built on the node from `runtime/images/aarch64/` or `runtime/images/aarch64-4/` (`FROM nvcr.io/nvidia/pytorch:25.11-py3@sha256:417cbf33…` plus `aarch64-image.lock`, 18 hash-pinned wheels installed `--no-deps`; the image's own torch is kept). The image is pushed to and pulled from a registry on the node's loopback (127.0.0.1:5005, stopped after the push) to get a RepoDigest; runs use `--pull=never`.
  - @4 adds one asserted patch: trl 1.20 uses `torch.addmm(out_dtype=float32)` on torch >= 2.8, but nv torch 2.10.0a0 rejects bf16 inputs with an fp32 out. `_MM_OUT_DTYPE = False` selects trl's own fp32 fallback (checked on GB10: @3 fails, @4 has max error 0.0 against an fp32 product).
- **Executor**: grpo@1 trains and writes `checkpoint/` and `train-record.json`. It does not score.
- **Benchmark**: evaluator greedy@1 uses `inputs/checkpoint` when there is an input, otherwise the base model cache.
- **Offline runs**: the scripts set HF_HUB_OFFLINE, TRANSFORMERS_OFFLINE and USE_HUB_KERNELS=NO. Only provisioning reads packages (from `pip_index`) and the operator's model download.
- **Numbers seen** (bf16 on GPU, fp32 on CPU): smoke base accuracy 0.53125 (CPU), 0.40625 (x86_64 GPU), 0.3125 (GB10); t12 base 0.32 vs grpo 0.986 over 3 seeds (supported, mostly format learning).

## Operator steps

Copy `pool.example.yaml`, set its paths (and `allow_gpus` for a GPU), then:

```
autolab --home H --pool my-pool.yaml register \
    tutorials/04-math-grpo/runtime/runtime.yaml tutorials/04-math-grpo/executor/executor.yaml \
    tutorials/04-math-grpo/bench-smoke/benchmark.yaml tutorials/04-math-grpo/bench-300/benchmark.yaml
autolab ... provision runtime math-grpo-torch@2 --node local --variant 1   # wheels in the pool's pip_index folder
autolab ... provision cache math-grpo-torch@2 qwen2.5-0.5b-instruct --node local --from <model dir, 9 files>
autolab ... plan tutorials/04-math-grpo/exp-smoke.yaml
autolab ... run tutorials/04-math-grpo/exp-smoke.yaml --granted-by owner --plan-digest <reviewed digest>
```

Put the home, `--artifacts` and the pool's root and cache_root on a disk with room: the model is about 1 GB, and
every checkpoint is about 1 GB.
