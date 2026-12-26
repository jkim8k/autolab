# Tutorial 03: Multi-Evaluator Sealed Benchmark & Parallel Experiment Launch

**Hardware**: CPU only (Python standard library, ~10 seconds).

This tutorial shows how AutoLab evaluates one sealed policy artifact across multiple evaluators (`strict` and `lenient`) and runs independent parameter experiments concurrently:

1. **Multi-evaluator grading (`policy-bench@1`)**: every slot seals `policy.json` once and grades it with both `strict` (JSON schema + unit normalization + tight numeric tolerance) and `lenient` (tolerant value check). `policy@1` looks acceptable on `lenient` while failing `strict`; `policy@2` fixes both.
2. **Policy iteration (`policy@1 -> policy@2`)**: `exp-policy-ab.yaml` compares the two pinned policies over the exact same sealed benchmark cases.
3. **Parallel experiment execution (`exp-parallel-a.yaml` + `exp-parallel-b.yaml`)**: because AutoLab locks per experiment (`exp_lock`), distinct experiments launch concurrently onto different devices/nodes (`--node node-a` and `--node node-b`, or `--gpu 0` and `--gpu 1`) without colliding.

## With Claude Code

> *"Register `tutorials/core/03-prompt-policy-eval/`, compare `policy@1` and `policy@2` across `strict` and `lenient` (`exp-policy-ab.yaml`), and launch `exp-parallel-a.yaml` and `exp-parallel-b.yaml` concurrently on two idle devices."*

## With the CLI

```sh
# 1. Register specs
autolab register \
  tutorials/core/03-prompt-policy-eval/runtime/runtime.yaml \
  tutorials/core/03-prompt-policy-eval/policy-1/executor.yaml \
  tutorials/core/03-prompt-policy-eval/policy-2/executor.yaml \
  tutorials/core/03-prompt-policy-eval/benchmark/benchmark.yaml

# 2. Compare policy@1 vs policy@2 across both strict and lenient evaluators
DIGEST=$(autolab plan tutorials/core/03-prompt-policy-eval/exp-policy-ab.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/03-prompt-policy-eval/exp-policy-ab.yaml --granted-by owner --plan-digest "$DIGEST"

# 3. Launch two distinct parameter experiments concurrently on separate nodes/devices
DIGEST_A=$(autolab plan tutorials/core/03-prompt-policy-eval/exp-parallel-a.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
DIGEST_B=$(autolab plan tutorials/core/03-prompt-policy-eval/exp-parallel-b.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/03-prompt-policy-eval/exp-parallel-a.yaml --granted-by owner --plan-digest "$DIGEST_A" --node node-a --detach
autolab run tutorials/core/03-prompt-policy-eval/exp-parallel-b.yaml --granted-by owner --plan-digest "$DIGEST_B" --node node-b --detach
autolab list
```
