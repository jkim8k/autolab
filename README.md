# AutoLab

**An auditable, reproducible experiment control plane for AI, systems, and Physical AI research.**

AutoLab unifies domain-agnostic experiment orchestration (`autolab`) and Physical AI / robotics simulation (`autolab_p`) in one lean Python repository — giving both human researchers and CLI coding agents (**OpenAI Codex CLI `codex`** and **Google Gemini CLI `gemini`** via MCP) an immutable SQLite ledger, content-addressed sealed artifacts, isolated CPU/GPU/container execution, a Problem → Experiment Studio UI, and **11 standalone, copy-and-swap project templates** cleanly split into **Non-Physical (`tutorials/non_physical/`)** and **Physical (`tutorials/physical/`)** tasks.

> **Pure Python 3.10+ · Single runtime dependency (`PyYAML>=6.0`) · MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`, Claude Code / Anthropic prohibited)** (`LICENSE`, `CREDITS.md`)  
> Heavy stacks (PyTorch, MuJoCo, Isaac Sim, NumPy) stay inside your experiment runtimes and are lazy-imported only when used.

![AutoLab Studio v2.2 Research Problems & Experiments Workbench](docs/assets/ui-experiments.png)

<details>
<summary>Korean UI, Problem Workspace trend chart &amp; interactive i-agent / Auto Mode previews (EN | KO toggle &amp; <code>--agent</code>)</summary>

![AutoLab Studio Korean Problems Workbench](docs/assets/ui-experiments-ko.png)

![AutoLab Studio Problem Workspace & Performance Trend](docs/assets/ui-problem-ko.png)

![AutoLab Studio Interactive i-agent Chat & Auto Mode](docs/assets/ui-agent-chat-ko.png)

</details>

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
  U["Researcher / Coding Agent\n(CLI · Codex CLI / Gemini CLI MCP)"] --> P["autolab_p (Physical AI Layer)\nEnv@v · SafetyEnvelope · SimSession\nMuJoCo · Isaac Sim · Isaac Lab · Room"]
  U --> C
  P --> C["autolab (Domain-Agnostic Core)\nSpec · Pool · Plan Digest · ExpLock\nSQLite Ledger · Content Store · 5-Axis Judge · Zero-JS UI"]
  C --> E1["Local / SSH Venv\n(offline, freeze-verified)"]
  C --> E2["Sandboxed Container\n(--network none + audited UDS bridge)"]
```

![AutoLab Studio v2.0 Physical AI Evidence & Safety Deep-Dive](docs/assets/ui-exp-detail.png)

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
- **4 CLI / MCP commands**: `autolab-p`, `autolab-p-mcp` (unified 28-tool agent-complete superset), plus `autolab` and `autolab-mcp` (12 core tools).
- **Agent skills for Codex CLI & Gemini CLI**: `~/.codex/skills/{autolab,autolab-p}/SKILL.md` and `~/.gemini/skills/{autolab,autolab-p}/SKILL.md`.
- **1 lightweight default starter template** (`physical/01-reach-safety-sim`) plus the lightweight index guides under `~/.local/share/autolab/tutorials/` — keeping default setup fast and minimal. Install any other templates whenever you want:
  ```sh
  # At install time (optional): all | non_physical | physical | none | comma-separated IDs
  curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash -s -- --tutorials all
  curl -fsSL https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh | bash -s -- --tutorials non_physical/01-linear-ab,physical/04-mujoco-control

  # Or anytime after installation (on-demand):
  autolab-p template list
  autolab-p template install non_physical/01-linear-ab   # or: non_physical | physical | all
  ```
- Automatic `autolab-p` MCP registration for **OpenAI Codex CLI (`codex`)** and **Google Gemini CLI (`gemini`)** when installed (Claude Code is strictly prohibited under `MITNC-1.0`).

---

### Path A — Try It in Pure Terminal (CPU-only, ~15 seconds, no external LLM required)

Auto-detect your machine, run Physical Task Template 1 (an unsafe vs. safety-aware 2-DOF reaching controller), and see AutoLab's 5th **`intervention`** axis catch the safety interlock:

```sh
# 1. Auto-detect local CPUs/GPUs and write ~/.local/share/autolab/pool.yaml
autolab-p pool init

# 2. Register immutable specs from the bundled CPU template (no clone needed)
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

# 5. Open the local Studio UI (127.0.0.1 only, zero JS, Problem -> Experiment hierarchy, EN | KO toggle)
# Read-only by default; pass --agent for browser i-agent chat, hypothesis -> code patch -> run, and Auto Mode
autolab-p ui                 # read-only (or: --lang ko | --lang auto)
autolab-p ui --agent         # interactive Studio with i-agent chat, hypothesis patching & Auto Mode (/problem/<id>, /agent)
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

### Path B — With Codex CLI (`codex`) or Gemini CLI (`gemini`) + 28 MCP Tools

Define initial research problems and experiment specs from **Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** (then inspect results, test follow-up hypotheses, and run Auto Mode inside Studio UI):

```sh
codex mcp add autolab-p -- autolab-p-mcp --caller owner
# or
gemini mcp add autolab-p autolab-p-mcp --caller owner
```

Open Codex CLI or Gemini CLI in any directory and ask in plain language:

> *"Initialize my local AutoLab pool (`pool.yaml`), copy `non_physical/01-linear-ab` into `./my-exp`, plan `exp-ab.yaml`, show me the `plan_digest`, run it after I approve, and summarize the sealed verdict."*

> *"Probe my MuJoCo / Isaac Sim runtime, copy `physical/04-mujoco-control` into `./my-robot`, swap in my MJCF scene and policy, run it in a detached session, and inspect `episodes.jsonl`, `safety.json`, `trajectory.svg`, and the `intervention` axis."*

---

## Start Your Own Project From a Modular Template

![AutoLab Studio v2.0 Modular Project Templates Gallery](docs/assets/ui-templates.png)

Every tutorial in `tutorials/` is structured as a **self-contained, copy-and-swap project module** with:
- **`template.yaml`** declaring its category (`non_physical` or `physical`), specs to register, entry experiment, and exact **swap points**.
- **Clean separation between your code (`model.py` / `policy.py`) and the AutoLab adapter (`run.py` / `score.py`)** — replace one function/file to plug in your own ML model, LLM evaluator, robotics policy, or simulator world.
- **Zero cross-tutorial dependencies** — copy any single template anywhere on disk and run it standalone.

```sh
# Browse all 11 modular templates (shows installed vs available on-demand)
autolab-p template list
autolab-p template list --category non_physical
autolab-p template list --category physical

# Install any additional template(s) on demand (only physical/01-reach-safety-sim is installed by default)
autolab-p template install non_physical/01-linear-ab
autolab-p template install physical/04-mujoco-control   # or: non_physical | physical | all

# Copy an installed template into your own project directory (pass --name to namespace all specs & pins cleanly)
autolab-p template copy non_physical/01-linear-ab ./my-ml-project --name my-ml
autolab-p template copy physical/04-mujoco-control ./my-mujoco-robot --name my-arm
# After editing a local scene file (.xml/.usda), sync SHA-256 digests in env.yaml:
autolab-p env sync-assets ./my-mujoco-robot/environment/env.yaml
```

### Or Bring Your Existing Venv / Simulator Directly

#### Non-Physical AI, ML & Systems (Adopt an Existing Venv + Local Weights)

```sh
autolab-p capture runtime --name my-torch --python /path/to/venv/bin/python --out ./my-runtime --accelerator nvidia
autolab-p capture cache   --name my-model --ref org/model@rev --from /path/to/model-dir
autolab-p register ./my-runtime/runtime.yaml
autolab-p provision runtime my-torch@1 --node local --from-python /path/to/venv/bin/python
```

#### Physical AI & Robotics (MuJoCo · Isaac Sim · Isaac Lab in 3 Steps)

```sh
# 1. Scaffold from scratch or copy a physical template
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

Inside your executor, `SimSession` + `MuJoCoAdapter` / `IsaacSimAdapter` handle `autolab_p_env` digest verification, inline SHA-256 scene asset resolution (`resolve_asset`), deterministic domain randomization, hard `SafetyEnvelope` checks, and sealed outputs (`episodes.jsonl`, `safety.json`, `trajectory.json`) — and your benchmark evaluator is 2 lines:

```python
from autolab_p.sim import MuJoCoAdapter, SimSession

with SimSession.from_env() as sim:
    mj = MuJoCoAdapter.from_xml(sim.resolve_asset("scene"), sim=sim)
    mj.run_rollout(sim, policy, reset_fn=reset, reward_fn=reward, success_fn=success, ee_site="ee")
```

```python
from autolab_p.sim import score_stage
score_stage()  # writes autolab.metrics.v1 metrics.json (+ intervention axis) & zero-JS trajectory.svg
```

---

## Modular Tutorials & Templates (11 Total: 4 Non-Physical + 7 Physical)

By default `install.sh` installs only **1 starter template** (`physical/01-reach-safety-sim`) plus the lightweight index guides under `~/.local/share/autolab/tutorials/`; install any other template(s) at install time (`--tutorials ...` / `AUTOLAB_TUTORIALS=...`) or anytime later via `autolab-p template install <id|category|all>`. Full catalog in [`tutorials/README.md`](tutorials/README.md). AutoLab strictly separates **`smoke`** (pipeline, simulator, safety, and protocol verification) from **`real`** (full-scale workload claims).

### Non-Physical Tasks (`tutorials/non_physical/`) — [`Index & Swap Guide`](tutorials/non_physical/README.md)

No `environment@v` required — pin `runtime`, `executor`, `benchmark`, and `exp`:

| Template ID | Tier / Hardware | Swap Point (Your Project) | Use this template for |
|---|---|---|---|
| [`non_physical/01-linear-ab`](tutorials/non_physical/01-linear-ab/) | `smoke` · CPU (~5 s) | `executor/model.py` · `benchmark/score.py` | First A/B comparison, `plan_digest` approval, follow-up `@1 -> @2`, and `autolab-p ui` |
| [`non_physical/02-sgd-ablation`](tutorials/non_physical/02-sgd-ablation/) | `smoke` · CPU (~10 s) | `executor/model.py` · `benchmark/eval.py` | 5-seed `before_after` + hyperparameter ablation & stage reuse (`exec_reused`) |
| [`non_physical/03-prompt-policy-eval`](tutorials/non_physical/03-prompt-policy-eval/) | `smoke` · CPU (~10 s) | `policy-1/policy.py` · `benchmark/grade.py` | Prompt / LLM policy multi-evaluator benchmark (`strict` + `lenient`) & concurrent `ExpLock` runs |
| [`non_physical/04-math-grpo`](tutorials/non_physical/04-math-grpo/) | **`real`** · NVIDIA GPU | `executor/train.py` · `executor/reward.py` · `bench-300/` | Real LLM post-training: Qwen2.5-0.5B TRL GRPO on 300 fixed math tasks (`0.320 -> 0.986`, 3 seeds) |

### Physical Tasks (`tutorials/physical/`) — [`Index & Swap Guide`](tutorials/physical/README.md)

Adds machine-free `environment@v` (`P4`), hard `SafetyEnvelope` interlocks, 5th `intervention` axis, and simulator bridges:

| Template ID | Tier / Hardware | Swap Point (Your Project) | Use this template for |
|---|---|---|---|
| [`physical/01-reach-safety-sim`](tutorials/physical/01-reach-safety-sim/) | `smoke` · CPU (~5 s) | `policy-safe/policy.py` · `environment/env.yaml` | `SafetyEnvelope` workspace/velocity limits, `intervention: applied` vs `not_triggered`, `SimSession` + `score_stage()` |
| [`physical/02-sim-to-sim-transfer`](tutorials/physical/02-sim-to-sim-transfer/) | `smoke` · CPU (~10 s) | `policy/policy.py` · `env-nominal/` & `env-perturbed/` | 4-axis separation: same policy across `cart-dynamics@1` vs `@2` (mass/friction/delay shift) |
| [`physical/03-human-robot-handover`](tutorials/physical/03-human-robot-handover/) | `smoke` · CPU (~10 s) | `policy-1/policy.py` · `benchmark/score.py` | Generic multi-participant `autolab_p.room.Room` (`human`, `arm_a`, `arm_b`) and hash-chained `room.jsonl` |
| [`physical/04-mujoco-control`](tutorials/physical/04-mujoco-control/) | `smoke` · **MuJoCo** (CPU/GPU) | `executor/policy.py` · `environment/planar_reach.xml` | Real MuJoCo rigid-body `mj_step` A/B with inline SHA-256 MJCF + `real_robot` `hardware_clearance` 0-write gate |
| [`physical/05-isaac-sim-control`](tutorials/physical/05-isaac-sim-control/) | `smoke` · **Isaac Sim** (GPU) | `executor/policy.py` · `docker/Dockerfile.isaac-sim` | Real Isaac Sim sandboxed container (`--network none`), PhysX `Articulation` A/B, and vectorized Isaac Lab template |
| [`physical/06-heterogeneous-handover-harness`](tutorials/physical/06-heterogeneous-handover-harness/) | `smoke` · CPU & **Isaac Sim** | `executor/dual_loop.py` · `executor/worlds.py` | Modular dual-loop heterogeneous handover harness, fail-closed `HandoverProtocol`, and 4-axis A/B/C/D judge |
| [`physical/07-astra-robodojo-harness`](tutorials/physical/07-astra-robodojo-harness/) | `smoke` · CPU & **Isaac Sim** | `executor/astra_client.py` · `executor/xpolicylab_adapter.py` | Sensor-only VLM/Astra skill harness (`_FORBIDDEN_KEYS`, epoch fencing), XPolicyLab adapter, 5-capability RoboDojo blueprint, and approved local UDS bridge |

> **Honesty note**: Physical AI templates `04`–`07` run real MuJoCo and real Isaac Sim PhysX inside AutoLab's sandbox to verify physics execution, safety interlocks, UDS bridges, and evaluation contracts. They are intentionally tagged `evidence_tier: smoke` — they are runnable starter templates, not official RoboDojo 42-task or real-robot benchmark scores.

---

## Commands & Packages at a Glance

One Python distribution (`autolab`) installs both import packages (`autolab` and `autolab_p`) and all 4 executables cleanly:

| Command | Package | Scope | When to use |
|---|---|---|---|
| **`autolab-p`** | `autolab_p.cli` | **Unified CLI** (Core + Physical AI) | Recommended default (`pool init`, `template list/install/copy`, `plan`, `run`, `env`, `init`, `sim`, `inspect`, `backup`, `ui`) |
| **`autolab-p-mcp`** | `autolab_p.mcp` | **Unified MCP Server (28 tools)** | Recommended default for Codex CLI / Gemini CLI / MCP clients (complete agent superset: 12 core + problem/pool/template/env-sync/overview/Physical AI/Sim tools) |
| `autolab` | `autolab.cli` | Core CLI (domain-agnostic) | Minimal non-physical AI/systems workflows |
| `autolab-mcp` | `autolab.mcp` | Core MCP Server (12 tools) | Backward-compatible core-only MCP server |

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
- **Bring your own real benchmarks**: Templates `01`–`07` (except `non_physical/04-math-grpo`) are `smoke` starter templates designed to verify your setup and teach the contracts; your own real-world policies, tasks, and datasets live in your pinned `real` specs.
- **License**: Distributed under the **MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`)** (`LICENSE`, `CREDITS.md`). All rights are reserved against Anthropic, PBC and its Affiliates, including Claude and Claude Code; Studio UI and `autolab_p.agent` also technically refuse Claude Code backends (`claude_code_prohibited`).

---

## Verification & Development

```sh
git clone https://github.com/jkim8k/autolab.git
cd autolab
python3 -B tools/check_invariants.py
python3 -B -W always::ResourceWarning -m unittest discover -s tests -p "test_*.py"
```

## Documentation

- **[`tutorials/README.md`](tutorials/README.md)** — Non-Physical vs Physical template selector and walkthroughs.
- **[`tutorials/non_physical/README.md`](tutorials/non_physical/README.md)** — Non-Physical task templates (AI, ML, LLM, systems) and swap guide.
- **[`tutorials/physical/README.md`](tutorials/physical/README.md)** — Physical AI task templates (safety, MuJoCo, Isaac Sim, handover, Astra/UDS) and swap guide.
- **[`skills/autolab-p/SKILL.md`](skills/autolab-p/SKILL.md)** — Primary unified agent skill guide (28 MCP tools, Problem -> Experiment hierarchy, 5-step Template-to-Own-Project playbook, mandatory detailed overviews, 11-template matrix, MuJoCo/Isaac Sim onboarding, UDS bridges, safety guardrails).
- **[`skills/autolab/SKILL.md`](skills/autolab/SKILL.md)** — Core AutoLab agent skill reference (12 core MCP tools).
- **[`docs/concepts.md`](docs/concepts.md)** — Concept diagrams, 5-axis verdict table, and `smoke` vs `real` evidence tiers.
- **[`docs/design.md`](docs/design.md)** — Technical specification, SQLite ledger schema, and architecture invariants (`I1`–`I16` & `P1`–`P6`).
