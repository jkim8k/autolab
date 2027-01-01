# Examples (outside the core)

Two example plug-in sets with different shapes. Neither needs a change in `autolab/` (Rule of Two, I8).

| set | executor | benchmark(s) | designs |
|---|---|---|---|
| `linear/` | `fit-linear@1`: gradient descent on its own synthetic points, writes `model.json` | `linear-check@1` (evaluators strict, lenient), `linear-holdout@1` (other data) | ab: base (no executor) vs fit; the same executor with a second benchmark reuses the sealed exec runs |
| `threshold/` | `fit-threshold@1`: several files (`lib/prior.json`), writes the folder `model/` | `separation@1` (one evaluator) | before_after, grid |

Both use `runtime/cpu-python.yaml` (a venv variant whose lock names no package: the node's own Python runs it).

```sh
autolab --home /tmp/autolab-demo --pool examples/pool-local-cpu.yaml register \
  examples/runtime/cpu-python.yaml examples/linear/executor/executor.yaml \
  examples/linear/benchmark/benchmark.yaml examples/linear/holdout/benchmark.yaml
autolab --home /tmp/autolab-demo --pool examples/pool-local-cpu.yaml plan examples/linear/exp-ab.yaml
autolab --home /tmp/autolab-demo --pool examples/pool-local-cpu.yaml run examples/linear/exp-ab.yaml --granted-by owner
```
