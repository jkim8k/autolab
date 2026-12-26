# Tutorial 01: Linear A/B Comparison & Follow-up Iteration (`@1 -> @2`)

**Hardware**: CPU only (Python standard library, ~5 seconds).

This introductory tutorial walks through AutoLab's core loop:

1. Register immutable `runtime`, `executor` (`@1` and `@2`), and `benchmark` specs.
2. Preview a plan and its `plan_digest` (zero ledger writes).
3. Launch the A/B comparison (`exp-ab.yaml`) and record a pre-registered verdict.
4. Iterate to a follow-up hypothesis (`exp-followup.yaml`) comparing `linear-fit@1` vs `linear-fit@2` against the exact same untouched benchmark (`linear-eval@1`).
5. Inspect verdicts, arm comparison charts, and run provenance in the read-only web UI (`autolab ui`).

## With Claude Code

> *"Register the specs in `tutorials/core/01-linear-ab/`, plan `exp-ab.yaml`, show me the `plan_digest`, and run it after I approve. Then compare `linear-fit@1` vs `linear-fit@2` using `exp-followup.yaml`."*

## With the CLI

```sh
# 1. Register specs (once; pins are immutable)
autolab register \
  tutorials/core/01-linear-ab/runtime/runtime.yaml \
  tutorials/core/01-linear-ab/executor/executor.yaml \
  tutorials/core/01-linear-ab/executor-2/executor.yaml \
  tutorials/core/01-linear-ab/benchmark/benchmark.yaml

# 2. Plan first (writes nothing) and run with the reviewed plan_digest
PLAN=$(autolab plan tutorials/core/01-linear-ab/exp-ab.yaml)
DIGEST=$(printf '%s' "$PLAN" | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/01-linear-ab/exp-ab.yaml --granted-by owner --plan-digest "$DIGEST"

# 3. Follow-up hypothesis (@1 -> @2) on the exact same benchmark
PLAN2=$(autolab plan tutorials/core/01-linear-ab/exp-followup.yaml)
DIGEST2=$(printf '%s' "$PLAN2" | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/01-linear-ab/exp-followup.yaml --granted-by owner --plan-digest "$DIGEST2"

# 4. List past experiments and open the read-only dashboard
autolab list
autolab ui
```
