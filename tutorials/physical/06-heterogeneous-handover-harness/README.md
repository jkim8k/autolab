# Tutorial 6 — Heterogeneous Robot Handover Harness (`06-heterogeneous-handover-harness`)

> **Evidence Scope (`evidence_tier: smoke`)**: This tutorial is a `smoke`-tier dual-loop handover protocol, fault-injection, and 4-axis (`A/B/C/D`) contract verification blueprint (CPU kinematic world + simplified PhysX twin-jaw-pad Isaac Sim scene). It is **not** a full articulated real-robot benchmark claim. The reusable `runtime/runtime-isaac.yaml` remains `real` for downstream benchmarks.

- **Hardware**: Runs end-to-end on **CPU (~5 s)** using `KinematicHandoverWorld` AND plugs directly into **Isaac Sim (4.0–5.0+)** on NVIDIA GPU using `IsaacHandoverWorld` (`autolab_p.sim.IsaacSimAdapter`) with the **exact same harness code**.
- **Robots**: Two generalized heterogeneous embodiments:
  - `mobile_arm` (mobile manipulator, giver — allowed base-drive + arm skills)
  - `table_arm` (fixed 7-DOF table manipulator, receiver — base-drive skills strictly forbidden by `HostGate`)

## Why a Handover Harness?

In multi-robot handover, an unguarded single-loop policy can drop an object without bilateral grasp overlap, let the receiver scoop it into the goal bin, and self-report **100% task success** — even though real collaboration never occurred!

This tutorial provides a modular, reusable blueprint split across 4 focused files under `executor/` (`protocol.py`, `dual_loop.py`, `worlds.py`, `harness.py`) combining four pillars:

1. **Fail-Closed `HandoverProtocol`** bound to `(transfer_id, task_id, session_id, epoch)`:
   - Phases: `idle -> offered -> receiver_ready -> releasing -> awaiting_receiver_retention -> complete | cancelled`.
   - Enforces `readiness_ttl_s` freshness and mandatory **`release_guard`** before every giver jaw-opening step.
   - Cancellation **never opens either gripper** (`preserve_local_hold`).
   - Post-release **receiver-only retention proof**: zero external support contact `>= 0.2 s` and jaw narrowing `<= 3 mm`.
   - Zero cross-robot raw sensor sharing: peers exchange only `semantic_status` and `autolab_p.room.Room` messages.
2. **Dual-Loop Per-Robot Agent Harness**:
   - **Outer loop (`PlanProgress`)**: tracks `plan_epoch`, verifies step completion strictly via host-emitted evidence (`skill:*`, `room:*`, `transfer:*`), and triggers bounded replanning (`P06`/`P07`) on `<blocked>` or protocol cancellation.
   - **Inner loop (`StateWordHook` + `CardSelector` + `HostGate`)**: classifies 10 local state words (`<searching>`..`<uncertain>`), selects at most 2 advisory C-cards per turn (**never grants motor permission**), filters per-robot capability catalogs (blocks `navigate_to_point` for `table_arm`), and rejects unverified premature `done` claims.
3. **Simulator-Only Controlled Fault Interventions (`FaultInjector`)**:
   - `none`, `bridge_delay`, `readiness_drop`, `handover_offset`, `false_done_claim` — never exposed to policies, recorded via `SafetyMonitor.record_observed(...)` so AutoLab's 5th axis honestly reports `intervention: observed`.
4. **Independent Post-Run 4-Axis Evaluator (`benchmark/score.py`)**:
   - Reads only sealed finished artifacts (`observations.jsonl`, `room.jsonl`, `handover.jsonl`, `safety.json`, `trajectory.json`):
     - **`A_goal`**: object settled inside bin on bin floor, free of all jaws `>= 0.15 s`.
     - **`B_collaboration`**: giver hold -> **bilateral fingertip overlap (`>= 3` samples)** -> giver open & depart -> **receiver-only unsupported hold (`>= 0.2 s`, `<= 3 mm` jaw creep)** -> receiver is last robot contact.
     - **`C_physical_validity`**: zero floor drops, zero interpenetration, zero safety envelope violations.
     - **`D_evidence`**: closed trace, strictly monotonic timestamps, no sample gap `> 0.10 s`, zero observer errors.
   - Primary metric: **`joint_abc_rate`** (`A ∧ B ∧ C ∧ D`, Wilson 95% CI), contrasting directly against `goal_rate` in `abcd_report.json`.

## 1. Run the 5-Second CPU A/B Experiment

Compares `handover-naive@1` (fails Axis B under `readiness_drop` despite `A_goal = 1.0`!) against `handover-harness@1` (`joint_abc_rate = 1.0`):

```sh
T6=tutorials/physical/06-heterogeneous-handover-harness

autolab-p env register "$T6/environment/env-kinematic.yaml"
autolab-p register \
  "$T6/runtime/runtime-cpu.yaml" \
  "$T6/executor/executor-naive.yaml" \
  "$T6/executor/executor-harness.yaml" \
  "$T6/benchmark/benchmark.yaml"

autolab-p plan "$T6/exp-handover-ab.yaml"
autolab-p run "$T6/exp-handover-ab.yaml" --granted-by owner --plan-digest <PLAN_DIGEST>
autolab-p inspect <EXP_ID>
autolab ui
```

## 2. Switch the Exact Same Harness to Isaac Sim (1 Command)

```sh
# 1. Onboard your Isaac Sim venv or pinned @sha256: container image
autolab-p sim onboard --engine isaacsim --name isaac-handover-sim \
  --python /path/to/isaac-venv/bin/python --accelerator nvidia \
  --out ./isaac-handover-runtime --register --provision-node local
# (Or container: --image <registry>/<isaac-sim-image>@sha256:<64-hex> --register)

# 2. Register the Isaac Sim environment (single-source SHA-256 pinned handover_cell.usda) & GPU executors
autolab-p env register "$T6/environment/env-isaac.yaml"
autolab-p register \
  "$T6/executor/executor-naive-isaac.yaml" \
  "$T6/executor/executor-isaac.yaml" \
  "$T6/benchmark/benchmark.yaml"

# 3. Plan & launch the real Isaac Sim PhysX A/B (naive vs harness under readiness_drop)
autolab-p plan "$T6/exp-handover-isaac-ab.yaml"
autolab-p run "$T6/exp-handover-isaac-ab.yaml" --granted-by owner --plan-digest <PLAN_DIGEST> --detach
# (Or single harness run: "$T6/exp-handover-isaac.yaml")
```
