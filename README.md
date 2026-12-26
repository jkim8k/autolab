# AutoLab

**An auditable, reproducible experiment control plane for AI, systems, and Physical AI research.**

AutoLab unifies domain-agnostic experiment orchestration (`autolab`) and Physical AI / robotics simulation (`autolab_p`) in one lean Python repository — giving both human researchers and coding agents (such as Claude Code via MCP) an immutable SQLite ledger, content-addressed sealed artifacts, isolated CPU/GPU/container execution, a zero-JS read-only web UI, and drop-in **MuJoCo**, **Isaac Sim**, **Isaac Lab**, **Handover**, and **Astra / XPolicyLab** bridges.

> **Pure Python 3.10+ · Single runtime dependency (`PyYAML>=6.0`) · AGPL-3.0-only** (`LICENSE`, `CREDITS.md`)  
> Heavy stacks (PyTorch, MuJoCo, Isaac Sim, NumPy) stay inside your experiment runtimes and are lazy-imported only when used.

![AutoLab Read-Only Experiment Dashboard](docs/assets/ui-experiments.png)

---

## Why AutoLab?

When an AI coding agent or research team runs dozens of experiments across GPUs and simulators, ad-hoc scripts fail in predictable ways: evaluators drift silently, crashes turn into `0.0`, busy GPUs collide, and simulator scenes stop matching what a report claims.

| Tooling | What it does well | Where autonomous & Physical AI research breaks |
|---|---|---|
| **W&B / MLflow** | Post-hoc experiment tracking & charts | Records *after* the run, but cannot stop an agent from editing eval code, launching onto a busy GPU, or bypassing safety checks |
| **Bare coding agent** | Fast ad-hoc shell scripts | Venvs drift, crashes look like `0.0`, scene files diverge from specs, and week-four numbers aren't comparable to day one |
| **AutoLab (`autolab` + `autolab_p`)** | **Pre-registered experiment control plane** | Pins immutable `runtime` / `environment` / `executor` / `benchmark` specs, locks `plan_digest` before launch, enforces GPU quiet + fail-closed safety interlocks, seals every artifact by SHA-256, and grades with 5 independent axes |

```mermaid
flowchart LR
  U["Researcher / Coding Agent\n(CLI · Claude Code MCP)"] --> P["autolab_p (Physical AI Layer)\nEnv@v · SafetyEnvelope · SimSession\nMuJoCo · Isaac Sim · Isaac Lab · Room"]
  U --> C
  P --> C["autolab (Domain-Agnostic Core)\nSpec · Pool · Plan Digest · ExpLock\nSQLite Ledger · Content Store · 5-Axis Judge · Zero-JS UI"]
  C --> E1["Local / SSH Venv\n(offline, freeze-verified)"]
  C --> E2["Sandboxed Container\n(--network none + audited UDS bridge)"]
```

![AutoLab Experiment Detail View](docs/assets/ui-exp-detail.png)

---

## Quick Start (60 Seconds)

### Install (One Command)

```sh
curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash
```

Or install directly via `pip` / `uv`:

```sh
pip install "git+https://github.com/jkim8k/autolab.git@main"
```

The installer sets up:
- **4 CLI / MCP commands**: `autolab-p`, `autolab-p-mcp` (unified 20-tool superset), plus `autolab` and `autolab-mcp` (12 core tools).
- **Both Claude Code skills**: `~/.claude/skills/autolab-p/SKILL.md` and `~/.claude/skills/autolab/SKILL.md`.
- **All 11 runnable tutorials** under `~/.local/share/autolab/tutorials/{core,physical}/`.
- Automatic `autolab-p` MCP registration if Claude Code (`claude`) is installed.

---

### Path A — Try It in Pure Terminal (CPU-only, ~15 seconds, no Claude required)

Auto-detect your machine, run Physical AI Tutorial 1 (an unsafe vs. safety-aware 2-DOF reaching controller), and see AutoLab's 5th **`intervention`** axis catch the safety interlock:

```sh
# 1. Auto-detect local CPUs/GPUs and write ~/.local/share/autolab/pool.yaml
autolab-p pool init

# 2. Register immutable specs from the bundled CPU tutorial (no clone needed)
T="$HOME/.local/share/autolab/tutorials/physical/01-reach-safety-sim"
autolab-p env register "$T/environment/env.yaml"
autolab-p register "$T/runtime/runtime.yaml" "$T/policy-unsafe/executor.yaml" \
  "$T/policy-safe/executor.yaml" "$T/benchmark/benchmark.yaml"

# 3. Preview plan & plan_digest (read-only, zero ledger writes)
DIGEST=$(autolab-p plan "$T/exp-safety-ab.yaml" | python3 -c "import json,sys; print(json.load(sys.stdin)['plan_digest'])")

# 4. Run the pre-registered A/B experiment and inspect sealed safety evidence
EXP_ID=$(autolab-p run "$T/exp-safety-ab.yaml" --granted-by owner --plan-digest "$DIGEST" \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['exp_id'])")
autolab-p inspect "$EXP_ID"

# 5. Open the read-only local web dashboard (127.0.0.1 only, zero JavaScript)
autolab-p ui
```

What `autolab-p inspect "$EXP_ID"` surfaces immediately — **not just a scalar score, but whether a safety interlock had to intervene**:

```json
{
  "verdict": "supported",
  "axes": {
    "base (reach-policy@1)":      { "launch": "ok", "collection": "ok", "task": "ok", "official": "ok", "intervention": "applied" },
    "candidate (reach-policy@2)": { "launch": "ok", "collection": "ok", "task": "ok", "official": "ok", "intervention": "not_triggered" }
  },
  "safety": { "base_violations": ">0 (velocity/workspace interlock stopped arm)", "candidate_violations": 0 }
}
```

### Path B — With Claude Code (Natural Language + 20 MCP Tools)

Open Claude Code in any directory and ask in plain English:

> *"Initialize my local AutoLab pool (`pool.yaml`), register and plan Core Tutorial 1 (`01-linear-ab`), show me the `plan_digest`, run it after I approve, and summarize the sealed verdict."*

> *"Probe my MuJoCo / Isaac Sim runtime, scaffold a safety-monitored A/B experiment, run it in a detached session, and inspect `episodes.jsonl`, `safety.json`, `trajectory.svg`, and the `intervention` axis."*

---

## Bring Your Own Workload

### 1. AI, ML & Systems Research (Adopt an Existing Venv + Local Weights)

Zero wheel rebuilds — pin your existing PyTorch/GPU venv and local model directory in 4 commands (every launch still runs offline and re-verifies the `pip freeze` digest):

```sh
autolab-p capture runtime --name my-torch --python /path/to/venv/bin/python --out ./my-runtime --accelerator nvidia
autolab-p capture cache   --name my-model --ref org/model@rev --from /path/to/model-dir
autolab-p register ./my-runtime/runtime.yaml
autolab-p provision runtime my-torch@1 --node local --from-python /path/to/venv/bin/python
```

### 2. Physical AI & Robotics (MuJoCo · Isaac Sim · Isaac Lab in 3 Steps)

```sh
# 1. Scaffold a runnable project (pins your MJCF .xml or Isaac .usd by SHA-256 in environment/ only)
autolab-p init mujoco ./my-reach --scene ./robot.xml
# also supported: autolab-p init isaacsim ./my-isaac  |  autolab-p init isaaclab ./my-lab

# 2. Onboard your simulator runtime (venv adoption or pinned @sha256: container image)
autolab-p sim onboard --engine mujoco --name mujoco-py \
  --python /path/to/mujoco-venv/bin/python --out ./runtime --register --provision-node local

# 3. Register, plan (read-only), and launch detached
autolab-p env register ./my-reach/environment/env.yaml
autolab-p register ./my-reach/executor/executor.yaml ./my-reach/benchmark/benchmark.yaml
autolab-p plan ./my-reach/exp.yaml
autolab-p run  ./my-reach/exp.yaml --granted-by owner --plan-digest <PLAN_DIGEST> --detach
```

Inside your executor, `SimSession` + `MuJoCoAdapter` / `IsaacSimAdapter` handle `autolab_p_env` digest verification, inline SHA-256 scene asset resolution (`resolve_asset`), deterministic domain randomization, hard `SafetyEnvelope` checks, and sealed outputs (`episodes.jsonl`, `safety.json`, `trajectory.json`):

```python
from autolab_p.sim import MuJoCoAdapter, SimSession

with SimSession.from_env() as sim:
    mj = MuJoCoAdapter.from_xml(sim.resolve_asset("scene"), sim=sim)
    mj.run_rollout(sim, policy, reset_fn=reset, reward_fn=reward, success_fn=success, ee_site="ee")
```

And your benchmark evaluator is 2 lines:

```python
from autolab_p.sim import score_stage
score_stage()  # writes autolab.metrics.v1 metrics.json (+ intervention axis) & zero-JS trajectory.svg
```

---

## Commands & Packages at a Glance

One Python distribution (`autolab`) installs both import packages (`autolab` and `autolab_p`) and all 4 executables cleanly:

| Command | Package | Scope | When to use |
|---|---|---|---|
| **`autolab-p`** | `autolab_p.cli` | **Unified CLI** (Core + Physical AI) | Recommended default for all terminal workflows (`pool init`, `plan`, `run`, `env`, `init`, `sim`, `inspect`, `backup`, `ui`) |
| **`autolab-p-mcp`** | `autolab_p.mcp` | **Unified MCP Server (20 tools)** | Recommended default for Claude Code / MCP clients (complete superset of all 12 core + 8 Physical AI/Sim tools) |
| `autolab` | `autolab.cli` | Core CLI (domain-agnostic) | Minimal AI/systems workflows without Physical AI commands |
| `autolab-mcp` | `autolab.mcp` | Core MCP Server (12 tools) | Backward-compatible core-only MCP server |

---

## Bundled Tutorials (11 Total: 4 Core + 7 Physical AI)

All 11 tutorials are installed locally to `~/.local/share/autolab/tutorials/` and documented in [`tutorials/README.md`](tutorials/README.md). AutoLab strictly separates **`smoke`** (pipeline, simulator, safety, and protocol verification) from **`real`** (full-scale workload claims).

### Core AI & Systems (`tutorials/core/`)

| Tutorial | Tier / Hardware | What you learn |
|---|---|---|
| [`tutorials/core/01-linear-ab/`](tutorials/core/01-linear-ab/) | `smoke` · CPU (~5 s) | First A/B comparison, `plan_digest` approval, follow-up `@1 -> @2`, and `autolab-p ui` |
| [`tutorials/core/02-sgd-ablation/`](tutorials/core/02-sgd-ablation/) | `smoke` · CPU (~10 s) | 5-seed `before_after` + ablation, stage reuse (`exec_reused`), and autonomous iteration |
| [`tutorials/core/03-prompt-policy-eval/`](tutorials/core/03-prompt-policy-eval/) | `smoke` · CPU (~10 s) | Multi-evaluator sealed benchmark (`strict` + `lenient`) and concurrent `ExpLock` runs |
| [`tutorials/core/04-math-grpo/`](tutorials/core/04-math-grpo/) | **`real`** · NVIDIA GPU | Real LLM post-training: Qwen2.5-0.5B TRL GRPO on 300 fixed math tasks (`0.320 -> 0.986`, 3 seeds) |

### Physical AI & Robotics (`tutorials/physical/`)

| Tutorial | Tier / Hardware | What you learn |
|---|---|---|
| [`tutorials/physical/01-reach-safety-sim/`](tutorials/physical/01-reach-safety-sim/) | `smoke` · CPU (~5 s) | `SafetyEnvelope` workspace/velocity limits, `intervention: applied` vs `not_triggered`, `SimSession` + `score_stage()` |
| [`tutorials/physical/02-sim-to-sim-transfer/`](tutorials/physical/02-sim-to-sim-transfer/) | `smoke` · CPU (~10 s) | 4-axis separation: same policy across `cart-dynamics@1` vs `@2` (mass/friction/delay shift) |
| [`tutorials/physical/03-human-robot-handover/`](tutorials/physical/03-human-robot-handover/) | `smoke` · CPU (~10 s) | Generic multi-participant `autolab_p.room.Room` (`human`, `arm_a`, `arm_b`) and hash-chained `room.jsonl` |
| [`tutorials/physical/04-mujoco-control/`](tutorials/physical/04-mujoco-control/) | `smoke` · **MuJoCo** (CPU/GPU) | Real MuJoCo rigid-body `mj_step` A/B with inline SHA-256 MJCF (zero duplicate files) + `real_robot` `hardware_clearance` 0-write gate |
| [`tutorials/physical/05-isaac-sim-control/`](tutorials/physical/05-isaac-sim-control/) | `smoke` · **Isaac Sim** (GPU) | Real Isaac Sim sandboxed container shim (`--network none`), PhysX articulated arm A/B, and vectorized Isaac Lab template |
| [`tutorials/physical/06-heterogeneous-handover-harness/`](tutorials/physical/06-heterogeneous-handover-harness/) | `smoke` · CPU & **Isaac Sim** | Modular dual-loop heterogeneous handover harness (`protocol`, `dual_loop`, `worlds`, `harness`), fail-closed `HandoverProtocol`, fault interventions, and independent 4-axis A/B/C/D judge |
| [`tutorials/physical/07-astra-robodojo-harness/`](tutorials/physical/07-astra-robodojo-harness/) | `smoke` · CPU & **Isaac Sim** | Astra sensor-only skill harness (`_FORBIDDEN_KEYS`, epoch fencing, failure-signature loop breaker, episodic memory), XPolicyLab protocol adapter, 5-capability RoboDojo blueprint, and approved local UDS bridge |

> **Honesty note**: Physical AI tutorials `04`–`07` run real MuJoCo and real Isaac Sim PhysX inside AutoLab's sandbox to verify physics execution, safety interlocks, UDS bridges, and evaluation contracts. They are intentionally tagged `evidence_tier: smoke` — they are runnable blueprints, not official RoboDojo 42-task or real-robot benchmark scores.

---

## Architecture & Mechanical Invariants (`I1`–`I16` & `P1`–`P6`)

Every commit is mechanically checked by `python3 -B tools/check_invariants.py` (standard library only):

- **Two-layer boundary**: `autolab/` is 100% domain-agnostic (`I1`–`I16`, zero robotics/sim names, `ui.py` capped at `<= 15%` of core lines); `autolab_p/` sits strictly above `autolab.pipeline` (`P1`–`P6`, zero direct SQLite access, zero hardcoded robot/host/registry names).
- **Machine-free specs & single-source assets**: `runtime`, `environment`, `executor`, `benchmark`, and `exp` forbid hostnames, local paths, GPU UUIDs, and serial numbers; text scene assets (`<= 256 KiB`, e.g., MJCF `.xml` or `.usda`) are embedded and SHA-256 verified inside `autolab_p_env` so scenes are never duplicated into `executor/`.
- **Sandboxed execution + audited local bridges**: Containers launch with `--network none --cap-drop ALL --security-opt no-new-privileges --user uid:gid`. When an experiment needs a local inference/policy server (such as an Astra VLM or XPolicyLab server), operators declare an explicit `allow_bridges` Unix domain socket in `pool.yaml` — keeping outbound internet blocked while recording `bridges` in `runs.environment`.
- **Fail-closed hardware gate & complete backups**: `hardware_in_loop` and `real_robot` refuse execution with zero ledger writes unless explicit, unexpired `hardware_clearance` is supplied. `autolab-p backup` / `verify` snapshot and integrity-check SQLite, sealed artifacts, and `<home>/environments/` together.
- **5-axis honest verdicts**: `launch`, `collection`, `task`, `official`, and `intervention` (`armed` / `not_triggered` / `applied` / `observed` / `released`) are recorded independently so crashes and safety interlocks never silently collapse into `0.0`.

---

## Honest Scope & Non-Goals

AutoLab is built to be small, inspectable, and trustworthy — not everything to everyone:

- **Linux-primary orchestration**: Detached `setsid` sessions, `flock` per-experiment locks, NVIDIA GPU quiet checks, and Docker sandbox isolation target Linux workstations and SSH GPU pools (macOS works for CPU/local experiments; Windows is not supported).
- **Not a cluster scheduler**: AutoLab targets single workstations and small SSH machine pools (`pool.yaml`), not Slurm or Kubernetes multi-tenant clusters.
- **Bring your own real benchmarks**: Tutorials `01`–`07` (except `core/04-math-grpo`) are `smoke` blueprints designed to verify your setup and teach the contracts; your own real-world policies, tasks, and datasets live in your pinned `real` specs.
- **License**: Distributed under **AGPL-3.0-only** (`LICENSE`, `CREDITS.md`).

---

## Verification & Development

```sh
git clone https://github.com/jkim8k/autolab.git
cd autolab
python3 -B tools/check_invariants.py
python3 -B -W always::ResourceWarning -m unittest discover -s tests -p "test_*.py"
```

## Documentation

- **[`tutorials/README.md`](tutorials/README.md)** — Walkthroughs and Claude prompts for all 11 tutorials.
- **[`skills/autolab-p/SKILL.md`](skills/autolab-p/SKILL.md)** — Primary unified agent skill guide (20 MCP tools, `pool.yaml` hot-reload, MuJoCo/Isaac Sim onboarding, UDS bridges, safety guardrails).
- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Core AutoLab agent skill reference (12 core MCP tools).
- **[`docs/concepts.md`](docs/concepts.md)** — Concept diagrams, 5-axis verdict table, and `smoke` vs `real` evidence tiers.
- **[`docs/design.md`](docs/design.md)** — Technical specification, SQLite ledger schema, and architecture invariants (`I1`–`I16` & `P1`–`P6`).
