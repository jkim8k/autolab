"""Thin AutoLab-P adapter for handover-policy@2: executes Room handshake using policy.plan_handover()."""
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
        min_force = float(sim.env_params.get("min_retention_force_n", 3.5))
        cfg = {
            "target_force": float(sim.params["target_grip_force_n"]),
            "min_force": min_force,
            "max_force": float(sim.envelope.max_force_n or 12.0),
        }
        human, sender_arm, recv_arm = participants[0], participants[1], participants[2]
        room = Room(f"seed-{sim.seed}", participants)

        for ep in sim.episodes():
            room.post(sender_arm, {"episode": ep.episode_id, "event": "at_transfer_zone"}, audience=[recv_arm, human])
            plan = plan_handover(cfg, ep.rng)
            grip_force = plan["grip_force_n"]
            room.post(recv_arm, {"episode": ep.episode_id, "event": "grip_confirmed",
                                 "grip_force_n": round(grip_force, 3)}, audience=[sender_arm, human])
            room.post(human, {"episode": ep.episode_id, "action": "release_and_retract",
                              "approved": plan["approved"], "approved_by": human,
                              "reason": plan["reason"]}, kind="authorization")
            chk = ep.step(force_n=grip_force, done=True, success=(grip_force >= min_force))
            retained = (not chk["violated"]) and (grip_force >= min_force)
            ep.trajectory = plan["trajectory"]
            ep.finish(
                success=retained,
                reward=1.0 if retained else 0.0,
                metrics={"retained": 1.0 if retained else 0.0, "grip_force_n": round(grip_force, 3)},
            )

        room.export_jsonl(sim.out_dir / "room.jsonl")
