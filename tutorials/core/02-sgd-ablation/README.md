# Tutorial 02: Multi-Seed ML Optimization Ablation (`before_after`, `--params`, Exec Reuse)

**Hardware**: CPU only (Python standard library, ~10 seconds).

This tutorial trains a pure-Python binary logistic regression model on an ill-conditioned 2D classification task across **5 seeds** and demonstrates:

1. **`before_after` evaluation (`exp-before-after.yaml`)**: compares untrained zero weights (`before`) against trained weights (`after`) over a sealed 80-row test set (`logreg-bench@1`).
2. **Multi-seed ablation (`exp-ablation.yaml`)**: compares plain SGD (`momentum=0.0`) against momentum SGD (`momentum=0.85`) under a fixed 25-step budget.
3. **Parameter sweeps without editing YAML (`--params`)**: launch follow-up learning-rate or regularization sweeps directly from pinned specs.
4. **Automatic `exec_reused` stage reuse & `@1 -> @2` iteration**: unchanged `(runtime, executor, params, seed)` exec stages are automatically reused from the content store, while `logreg-sgd@2` adds feature standardization without modifying `logreg-sgd@1`.

## With Claude Code

> *"Register `tutorials/core/02-sgd-ablation/`, run the baseline SGD vs momentum ablation (`exp-ablation.yaml`) across 5 seeds, inspect the verdict, and propose a follow-up learning-rate sweep or `logreg-sgd@2` comparison."*

## With the CLI

```sh
# 1. Register specs
autolab register \
  tutorials/core/02-sgd-ablation/runtime/runtime.yaml \
  tutorials/core/02-sgd-ablation/executor/executor.yaml \
  tutorials/core/02-sgd-ablation/executor-2/executor.yaml \
  tutorials/core/02-sgd-ablation/benchmark/benchmark.yaml

# 2. Run the 5-seed before/after check
DIGEST=$(autolab plan tutorials/core/02-sgd-ablation/exp-before-after.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/02-sgd-ablation/exp-before-after.yaml --granted-by owner --plan-digest "$DIGEST"

# 3. Run the 5-seed SGD vs momentum ablation
DIGEST2=$(autolab plan tutorials/core/02-sgd-ablation/exp-ablation.yaml | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run tutorials/core/02-sgd-ablation/exp-ablation.yaml --granted-by owner --plan-digest "$DIGEST2"

# 4. Follow-up parameter sweep using pin-based launch (no new exp.yaml required)
PLAN3=$(autolab plan \
  --runtime sgd-cpu@1 --executor logreg-sgd@2 --benchmark logreg-bench@1 \
  --name sgd-std-sweep --design before_after --params steps=25,lr=0.3,l2=0.001,momentum=0.85 \
  --seeds 1,2,3,4,5 --tier smoke --supported-if '>= 0.30' --not-supported-if '<= 0.0')
DIGEST3=$(printf '%s' "$PLAN3" | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")
autolab run \
  --runtime sgd-cpu@1 --executor logreg-sgd@2 --benchmark logreg-bench@1 \
  --name sgd-std-sweep --design before_after --params steps=25,lr=0.3,l2=0.001,momentum=0.85 \
  --seeds 1,2,3,4,5 --tier smoke --supported-if '>= 0.30' --not-supported-if '<= 0.0' \
  --granted-by owner --plan-digest "$DIGEST3"
```
