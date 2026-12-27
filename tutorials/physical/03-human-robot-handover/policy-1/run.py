"""Thin AutoLab-P adapter for handover-policy@1: logs Room events & runs policy.plan_handover()."""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from autolab_p.room import Room
from autolab_p.sim import SimSession
from policy import plan_handover

if __name__ == "__main__":
    with SimSession.from_env() as sim:
        participants = sim.env_params.get("participants", ["human", "arm_a", "arm_b"])
        cfg = {"min_force": float(sim.env_params.get("min_retention_force_n", 3.5))}
        room = Room(f"seed-{sim.seed}", participants)

        for ep in sim.episodes():
            room.post(participants[1], {"episode": ep.episode_id, "event": "blind_release"})
            plan = plan_handover(cfg, ep.rng)
            grip_force, retained = plan["grip_force_n"], plan["retained"]
            ep.step(force_n=grip_force, done=True, success=retained)
            ep.trajectory = plan["trajectory"]
            ep.finish(
                success=retained,
                reward=1.0 if retained else 0.0,
                metrics={"retained": 1.0 if retained else 0.0, "grip_force_n": round(grip_force, 3)},
            )

        room.export_jsonl(sim.out_dir / "room.jsonl")
