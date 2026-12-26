# Tutorial 7 — Astra Sensor-Only Harness for RoboDojo 5-Capability Blueprint (`07-astra-robodojo-harness`)

> **Evidence Scope (`evidence_tier: smoke`)**: This tutorial is a `smoke`-tier sensor-isolation, `AstraSupervisor`, `XPolicyLab` protocol, and `--network none` UDS bridge (`AUTOLAB_BRIDGE_INFERENCE` + `bridge_audit.jsonl`) verification blueprint over a self-contained 5-capability proxy suite (`heuristic_astra` offline planner + drop-in `uds_bridge` / `codex_app_server` / `openai_compat` clients). It is **not** an official 42-task `RoboDojo-Benchmark/RoboDojo` leaderboard score. The reusable `runtime/runtime-isaac.yaml` remains `real` for downstream benchmarks.

- **Hardware**: Runs end-to-end on **CPU (~5 s)** using `KinematicRoboDojoSuite` AND switches directly to **real Isaac Sim (4.0–6.0+)** on NVIDIA GPU using `IsaacRoboDojoSuite` (`autolab_p.sim.IsaacSimAdapter`) with the **exact same Astra harness & XPolicyLab adapter**.
- **Embodiment**: Generic `arm_7dof` manipulator (`wrist_rgb`, `proprio_joints`, `gripper_gap`, `ee_force`) under a hard `SafetyEnvelope` (`max_force_n: 15.0`, `max_joint_vel: 2.0`, `on_violation: stop`).

## Architecture: Astra × RoboDojo × XPolicyLab

1. **Strict Sensor-Only Isolation (`executor/astra_client.py`)**:
   - `_FORBIDDEN_KEYS` (`world_pose`, `ground_truth`, `scene_truth`, `usd_path`, `top_view`, `object_world_position`, `evaluation`, `physics_qa`, `oracle_state`, `privileged_state`) are rejected **fail-closed** before any planner call.
   - **Pluggable brain backends**:
     - `heuristic_astra`: deterministic offline skill selector (runs cleanly on CPU and `--network none` Isaac Sim).
     - `codex_app_server`: drop-in local Codex app-server (`model: gpt-6-astra`, `reasoning_effort: medium`, tool-free strict JSON schema; configure via `ASTRA_CODEX_URL` or `ASTRA_CODEX_CMD`).
     - `openai_compat`: any OpenAI-compatible VLM/LLM endpoint via `ASTRA_API_BASE` / `ASTRA_API_KEY` / `ASTRA_MODEL` (strict JSON schema, `tools: []`, secrets & raw images redacted from trace logs).
2. **One-Skill-at-a-Time Supervisor (`executor/astra_supervisor.py`)**:
   - `(session_id, epoch)` fencing discards stale responses.
   - `reason_class()` numeric masking + `failure_signature()` (`MAX_IDENTICAL_ATTEMPTS = 2`) + pure observation/skill cycle-period (`2..6`) loop breaker.
   - Episode-scoped **Episodic Memory notebook** (`remember_fact` / `recall_fact`).
   - Skill-to-continuous-action-chunk compiler outputting bounded `[dx, dy, dz, dyaw, gripper]` trajectories.
3. **Stateful XPolicyLab Protocol Adapter (`executor/xpolicylab_adapter.py`)**:
   - Implements the full `HELLO -> PREPARE_CASE -> RESET -> INFER* -> TRIAL_END -> CLOSE` worker contract (`AstraXPolicyAdapter`) for direct integration with external RoboDojo / XPolicyLab evaluation servers, while exporting `xpolicylab_trace.jsonl`.
4. **RoboDojo 5-Capability Suite (`executor/robodojo_env.py`) & Independent Scorer (`benchmark/score.py`)**:
   - **Generalization** (`gen_unseen_layout`): unseen distractors & shifted poses.
   - **Memory** (`mem_hidden_recall`): target revealed at `t=0`, occluded at `t>=1` -> episodic recall required.
   - **Precision** (`prec_tight_insertion`): `<= 4 mm` alignment + force-bounded insertion (`< 15 N`; coarse reactive plunge triggers `SafetyEnvelope` -> `intervention: applied`).
   - **Long-Horizon** (`lh_multi_stage_sort`): 4-stage lid-open + dual sort + deterministic slip triggering `failure_signature` recovery.
   - **Open-Vocabulary** (`openvocab_novel_instruction`): unseen relational/attribute grounding while avoiding fragile obstacles.
   - Independent post-run `benchmark/score.py` audits `xpolicylab_trace.jsonl` lifecycle & zero sensor leaks in `astra_trace.jsonl`, emitting `robodojo_report.json`, `metrics.json` (`overall_success_rate` + Wilson 95% CI + 5 per-capability rates + `violation_rate` + `intervention`), and zero-JS `trajectory.svg`.

## 1. Run the 5-Second CPU A/B Experiment

```sh
T7=tutorials/physical/07-astra-robodojo-harness

autolab-p env register "$T7/environment/env-cpu.yaml"
autolab-p register \
  "$T7/runtime/runtime-cpu.yaml" \
  "$T7/executor/executor-reactive.yaml" \
  "$T7/executor/executor-astra.yaml" \
  "$T7/benchmark/benchmark.yaml"

autolab-p plan "$T7/exp-robodojo-ab.yaml"
autolab-p run "$T7/exp-robodojo-ab.yaml" --granted-by owner --plan-digest <PLAN_DIGEST>
autolab-p inspect <EXP_ID>
autolab ui
```

## 2. Switch to Real Isaac Sim PhysX (GPU)

The pinned USD scene (`environment/robodojo_cell.usda`) lives strictly in `environment/` (auto-bundled via `env 1.1` `inline_assets` — zero copy in `executor/`):

```sh
# 1. Onboard your Isaac Sim venv or pinned @sha256: container image
autolab-p sim onboard --engine isaacsim --name isaac-robodojo-sim \
  --image <registry>/<isaac-sim-image>@sha256:<64-hex> \
  --accelerator nvidia --gpu-access gpus --out ./isaac-robodojo-rt --register

# 2. Register Isaac environment & GPU executors
autolab-p env register "$T7/environment/env-isaac.yaml"
autolab-p register \
  "$T7/executor/executor-reactive-isaac.yaml" \
  "$T7/executor/executor-astra-isaac.yaml" \
  "$T7/benchmark/benchmark.yaml"

# 3. Plan & run the real PhysX A/B (reactive vs astra)
autolab-p plan "$T7/exp-robodojo-isaac-ab.yaml"
autolab-p run "$T7/exp-robodojo-isaac-ab.yaml" --granted-by owner --plan-digest <PLAN_DIGEST> --detach
```

## 3. Connect Live `gpt-6-astra` / VLM Inside `--network none` Containers via Approved Local UDS Bridge

AutoLab keeps `--network none --cap-drop ALL --security-opt no-new-privileges` on every container run. To call a local Codex app-server, vLLM/VLM proxy, or XPolicyLab worker safely without opening internet access:

1. Declare the host Unix domain socket in your local `pool.yaml` (operator policy only — never in specs):
   ```yaml
   allow_bridges:
     inference:
       socket: /tmp/bridges/inference.sock
   ```
2. Register `executor/executor-astra-bridge-isaac.yaml` (declares `requires.bridges: [inference]` and seals `bridge_audit.jsonl`) and run `exp-robodojo-bridge-isaac-single.yaml`. AutoLab validates `S_ISSOCK`, mounts `/autolab/bridges/inference.sock`, injects `AUTOLAB_BRIDGE_INFERENCE`, and records `runs.environment.bridges: ["inference"]` in the ledger.

For host-runtime HTTP endpoints (`codex_app_server` or `openai_compat`), set `ASTRA_CODEX_URL` or `ASTRA_API_BASE` / `ASTRA_API_KEY` / `ASTRA_MODEL` (or `unix:///path/to.sock`) and override `planner_backend` via `--options`.
