"""Shared RoboDojo + XPolicyLab + Astra harness runner (supports CPU kinematic and real Isaac Sim PhysX)."""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.sim import IsaacSimAdapter, SimSession
from robodojo_env import CAPABILITIES, IsaacRoboDojoSuite, KinematicRoboDojoSuite
from xpolicylab_adapter import AstraXPolicyAdapter


def run_robodojo_suite(*, mode="astra"):
    """Run all 5 RoboDojo capability dimensions via AstraXPolicyAdapter and seal evidence via SimSession."""
    def _execute(sim):
        backend = str(sim.params.get("backend", sim.engine or "kinematic_sim"))
        planner_backend = str(sim.params.get("planner_backend", "heuristic_astra"))
        model = str(sim.params.get("model", "gpt-6-astra"))
        reasoning_effort = str(sim.params.get("reasoning_effort", "medium"))
        max_turns = int(sim.params.get("max_turns_per_task", 16))
        caps = tuple(sim.env_params.get("capabilities") or CAPABILITIES)
        reps = int(sim.env_params.get("episodes_per_capability", 1))

        if backend == "isaac_sim":
            suite = IsaacRoboDojoSuite(sim)
        else:
            suite = KinematicRoboDojoSuite(
                timestep_s=sim.timestep_s,
                precision_tolerance_m=float(sim.env_params.get("precision_tolerance_m", 0.004)),
                insertion_force_limit_n=float(sim.env_params.get("insertion_force_limit_n", 15.0)),
            )

        adapter = AstraXPolicyAdapter(
            mode=mode, backend=planner_backend, model=model, reasoning_effort=reasoning_effort,
        )
        hello = adapter.handle({"cmd": "HELLO"})
        assert hello["ok"] and hello["sensor_only"]

        total = len(caps) * reps
        plan = [(cap, r) for cap in caps for r in range(reps)]
        for ep, (cap, rep_idx) in zip(sim.episodes(total), plan):
            case_id = f"{cap}-s{sim.seed}-r{rep_idx}"
            obs = suite.reset_task(cap, seed=sim.seed * 31 + rep_idx)
            adapter.handle({"cmd": "PREPARE_CASE", "case_id": case_id, "capability": cap,
                            "instruction": suite.instruction, "session_id": f"sess-{case_id}"})
            adapter.handle({"cmd": "RESET", "episode_id": ep.episode_id})

            for _ in range(max_turns):
                infer = adapter.handle({"cmd": "INFER", "obs": obs})
                res = suite.execute_skill(infer["skill"], infer["args"], infer["action_chunk"])
                adapter.record_skill_outcome(infer["skill"], infer["args"], ok=res["ok"], reason=res["reason"])
                ep.step(
                    position=suite.ee_pos,
                    joint_vel=suite.ee_vel,
                    force_n=suite.ee_force_n,
                    dt_s=suite.dt,
                    reward=0.1 if res["ok"] else -0.2,
                    done=bool(res["done"]),
                )
                obs = suite.get_egocentric_obs()
                if ep.done:
                    break

            trial = adapter.handle({"cmd": "TRIAL_END"})
            truth = suite.evaluate_task_truth()
            passed = bool(truth["success"]) and not ep.stopped
            ep.finish(
                success=passed,
                reward=1.0 if passed else -0.5 * ep.violations,
                metrics={"skills_executed": float(trial["skills_executed"])},
                info={
                    "capability": cap,
                    "task_id": suite.task_id,
                    "mode": mode,
                    "detail": truth["detail"],
                    "memory_writes": trial["memory_writes"],
                    "memory_reads": trial["memory_reads"],
                    "loop_breaks": trial["loop_breaks"],
                    "physx_active": suite.physx_active,
                    "scene_usd_verified": suite.scene_usd_verified,
                    "isaac_steps": suite.isaac_steps,
                    "physx_settled_zs": list(suite.physx_settled_zs[-2:]),
                },
            )

        adapter.handle({"cmd": "CLOSE"})
        adapter.export_traces(sim.out_dir)

    # Peek backend from AUTOLAB_CONFIG to launch IsaacSimAdapter BEFORE entering SimSession (fastShutdown safe!)
    import json, os
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    env_doc = json.loads((cfg.get("params") or {})["autolab_p_env"])
    backend = str((cfg.get("params") or {}).get("backend")
                  or (env_doc["spec"].get("simulator") or {}).get("engine", "kinematic_sim"))
    if backend == "isaac_sim":
        with IsaacSimAdapter.launch(headless=True), SimSession.from_env() as sim:
            _execute(sim)
    else:
        with SimSession.from_env() as sim:
            _execute(sim)


if __name__ == "__main__":
    run_robodojo_suite(mode="astra")
