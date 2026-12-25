# AutoLab Concepts & Architecture Diagrams

This document illustrates the core ideas behind AutoLab with visual diagrams verified directly against `autolab/ledger.py`, `autolab/pipeline.py`, and `tools/check_invariants.py`. For exact schema rules and invariant definitions, see [`docs/design.md`](design.md). For agent CLI/MCP workflows, see [`skills/autolab/SKILL.md`](../skills/autolab/SKILL.md).

---

## 1. Three-Spec Separation & Machine Independence (`I5`)

AutoLab separates **what to test** (specs) from **where to run** (pool and launch target). Specs state capability requirements only — never hostnames, file paths, or GPU UUIDs — so the exact same experiment produces an identical `plan_digest` across CPU, local GPU, and remote container nodes.

```mermaid
flowchart TB
  subgraph What["Declarative Specs (Versioned Pins, Machine-Free I5)"]
    R["runtime@v\nvenv lock or container digest\n+ pinned model caches"]
    E["executor@v\ntraining / inference code\n+ compute requirements"]
    B["benchmark@v\npinned test data\n+ evaluator scripts"]
    X["exp (YAML or CLI pins)\ndesign (ab / before_after / grid / single)\nseeds · metric · criteria · tier"]
  end

  PLAN["spec.compose + spec.plan\nDeterministic slots + plan_digest"]

  subgraph Where["Execution Pool & Optional Target (Outside plan_digest)"]
    P["pool.yaml\nnodes (local / ssh)\nallow_gpus · quiet rules · approval"]
    T["Optional Launch Target\n--node NAME --gpu UUID|IDX|cpu0\n(narrows only, never falls back)"]
  end

  PLACE["pool.place (Fail-Closed Matching)"]

  subgraph Nodes["Interchangeable Compute Nodes"]
    N1["Local CPU\n(host venv)"]
    N2["Local NVIDIA GPU\n(host venv, allow_gpus)"]
    N3["Remote SSH GPU Node\n(container image by digest)"]
  end

  R & E & B & X --> PLAN
  PLAN --> PLACE
  P & T --> PLACE
  PLACE --> N1 & N2 & N3
```

---

## 2. Single Linear Pipeline (`autolab/pipeline.py`, Steps `[0]`–`[10]`)

All execution flows top-to-bottom through one script (`autolab/pipeline.py`), which is also the only module permitted to write to `autolab.sqlite` (`I4`).

```mermaid
flowchart TD
  S0["[0] spec.compose\nMerge exp file / CLI pins / options"] --> S1["[1] spec.plan\nBuild slots, composition_digest, plan_digest"]
  S1 --> AUTH["Approval & --require-module check\n(fail before any ledger write)"]
  AUTH --> S2["[2] ledger.exp_lock + recover_lost\nPer-experiment lock (parallel across devices); clean dead orphans"]
  S2 --> LOOP{"For each slot\n(arm x seed)"}
  LOOP --> REUSE{"Matching sealed\nexec stage_key?"}
  REUSE -- "yes (same tier)" --> EVAL["Skip exec; reuse sealed output"]
  REUSE -- "no" --> S3["[3] pool.place\nCapability + allow_gpus + quiet check"]
  S3 --> S4["[4] spec.job\nBind files + sha256 + job_digest"]
  S4 --> S5["[5] runner -> node.py\nStage inputs, run process, collect outputs"]
  S5 --> S6["[6] store.seal\nWrite content-addressed artifacts + evidence_digest"]
  S6 --> S7["[7] judge.axes + [8] ledger.end_run\nRecord 5 axes and single immutable run row"]
  S7 --> EVAL
  EVAL --> EVRUN["Run each benchmark evaluator stage\n(steps [3]-[8] over sealed exec outputs)"]
  EVRUN --> LOOP
  LOOP -- "all slots done" --> S9["[9] judge.compare\nAggregate arms, delta, CI, verdict"]
  S9 --> S10["[10] ledger.record_conclusion\nPersist conclusion + aggregate_digest"]
```

---

## 3. Sealed Exec-to-Eval Separation (`I6`) & Stage Reuse

Executors never score their own outputs, and evaluators never touch an executor's working directory. Every stage output is sealed into the content-addressed store (`artifacts/sha256/<sha256>`) and re-verified by hash before an evaluator reads it. Because an `exec` stage's `stage_key` depends only on `(runtime, executor, params, seed)` — not on the benchmark — swapping benchmarks reuses verified `exec` outputs safely.

```mermaid
sequenceDiagram
  participant Pipe as pipeline.py
  participant Exec as Executor Stage (node.py)
  participant Store as Content Store (sha256)
  participant Eval as Evaluator Stage (node.py)
  participant Judge as judge.py & autolab.sqlite

  Pipe->>Exec: job_digest (runtime + executor + params + seed)
  Exec-->>Pipe: raw outputs (checkpoint / predictions)
  Pipe->>Store: seal outputs -> manifest + evidence_digest
  Pipe->>Judge: record exec run (input_run = null, stage_key)

  Note over Pipe,Store: Benchmark swap reuses sealed exec run if stage_key matches

  Pipe->>Store: fetch verified input artifact by sha256
  Pipe->>Eval: job_digest (benchmark data + evaluator + sealed input sha256)
  Note over Eval: Agent verifies sha256 & mounts read-only copy in job/inputs/
  Eval-->>Pipe: metrics.json
  Pipe->>Store: seal eval metrics -> evidence_digest
  Pipe->>Judge: record eval run (input_run = exec.run_id) + 5 axes
  Pipe->>Judge: compare arms & seal conclusion (aggregate_digest)
```

---

## 4. Six-Table SQLite Ledger (`I1`, `I12`, `I13`)

Every AutoLab home contains **exactly one SQLite database** (`autolab.sqlite`, `PRAGMA user_version = 1`, `WAL`, `foreign_keys = ON`). Large binary artifacts live only in `artifacts/sha256/<hash>`, never as SQLite blobs. All columns below match `autolab/ledger.py` DDL.

```mermaid
erDiagram
  SPECS {
    text pin PK "name@version"
    text kind "runtime|executor|benchmark"
    text digest UK
    text body
    text files
    real registered_at
  }
  EXPERIMENTS {
    text exp_id PK
    text plan_digest UK
    text plan
    text granted_by
    text state "running|stopped|done"
    real created_at
  }
  RUNS {
    text run_id PK
    text exp_id FK
    text slot
    text stage "exec|eval"
    text evaluator
    text phase "empty|before|after"
    int attempt
    text stage_key
    text composition_digest
    text input_run FK
    text state "running|ended|refused|lost|residual|cancelled"
    text mode "real|test-double"
    text tier "real|smoke|dryrun|test_double"
    text job_digest
    text evidence_digest
    text launch
    text collection
    text task
    text official
    text intervention
    real started_at
    real ended_at
  }
  ARTIFACTS {
    text sha256 PK
    int size
    text run_id FK
    real created_at
  }
  CONCLUSIONS {
    text exp_id PK
    text body
    text aggregate_digest
    real recorded_at
  }
  EVENTS {
    int seq PK
    real at
    text actor
    text kind
    text exp_id FK
    text run_id FK
    text detail
  }

  EXPERIMENTS ||--o{ RUNS : "contains"
  RUNS |o--o{ RUNS : "input_run (eval -> exec)"
  RUNS |o--o{ ARTIFACTS : "produces"
  EXPERIMENTS ||--o| CONCLUSIONS : "records"
  EXPERIMENTS |o--o{ EVENTS : "logs"
  RUNS |o--o{ EVENTS : "logs"
```

---

## 5. Module Dependency Layers (`I3`) & Read-Only UI Security Boundary (`I4`, `I16`)

Imports flow strictly downward, enforced mechanically by `tools/check_invariants.py`. Surfaces (`cli`, `mcp`, `ui`) may import only `autolab.pipeline`. Only `autolab.ledger` opens SQLite connections.

```mermaid
flowchart BT
  subgraph L0["Layer 0 (Leaf / Stdlib)"]
    DIGEST["digest (1.0)\ncanonical JSON"]
    NODE["node (1.3)\nstdlib only (I14) · op_log · adopted venv"]
    POOL["pool (1.2)\nfail-closed placement"]
  end

  subgraph L1["Layer 1"]
    STORE["store (1.0)\nsha256 artifacts"]
    SPEC["spec (1.2)\nschemas, compose, plan"]
    RUNNER["runner (1.3)\nlocal / SSH transport + read_log"]
  end

  subgraph L2["Layer 2"]
    LEDGER["ledger (1.1)\nonly SQLite opener (I1)\nper-experiment lock"]
    JUDGE["judge (1.1)\npure metrics, 5 axes & single"]
  end

  subgraph L3["Layer 3 (Orchestrator)"]
    PIPE["pipeline (1.7)\nonly ledger writer (I4)\ndetached · hot reload · capture"]
  end

  subgraph Surfaces["Layer 4 (Surfaces -> pipeline only)"]
    CLI["cli (1.5)\n+ list · log · artifact · capture"]
    MCP["mcp (1.3)\n12 stdio tools"]
    UI["ui (1.3, <=15% core I16)\nSQLite mode=ro · GET/HEAD\nloopback Host · strict CSP\n3 tabs · logs · sealed artifacts"]
  end

  STORE --> DIGEST
  SPEC --> DIGEST
  RUNNER --> STORE
  LEDGER --> DIGEST & STORE
  JUDGE --> DIGEST & LEDGER & SPEC
  PIPE --> DIGEST & STORE & LEDGER & SPEC & POOL & NODE & RUNNER & JUDGE
  CLI & MCP & UI --> PIPE
```

---

## 6. Five Independent Axes & Evidence Tiers

### Five Axes (`I7`, exact `autolab/ledger.py` CHECK values)

| Axis | Allowed Values | Meaning |
|---|---|---|
| `launch` | `refused`, `started`, `timeout`, `crashed` | Whether the target node accepted, started, timed out, or crashed on launch |
| `collection` | `pending`, `partial`, `collected` | Whether declared stage outputs were retrieved and sealed into the store |
| `task` | `success`, `failure`, `unknown` | Stage process outcome independent of official evaluation status |
| `official` | `success`, `failure`, `uncertain`, `not_judged` | Eligibility and judgement outcome for arm comparison (missing never becomes `0`) |
| `intervention` | `armed`, `not_triggered`, `applied`, `observed`, `released` | Whether an operational guard or intervention was armed or triggered |

### Evidence Tiers (`I8`)

A run's effective tier is the **weakest** of its `runtime`, `executor`, and `benchmark` tiers (`test_double` nodes force `test_double`). AutoLab never mixes tiers in one comparison, and a `real` experiment cannot reach `supported` from `smoke`, `dryrun`, or `test_double` runs (it records `inconclusive` instead).

| Tier | Typical Use | Can Support a `real` Experiment? |
|---|---|---|
| `real` | Full dataset and full training/evaluation runs on real hardware | Yes |
| `smoke` | Short pipeline checks (e.g., few steps or small slice) | No (only supports `smoke` experiments) |
| `dryrun` | No-op / synthetic dry execution | No |
| `test_double` | Simulated test node in unit tests | No |
