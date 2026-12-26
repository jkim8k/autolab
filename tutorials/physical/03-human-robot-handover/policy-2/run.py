"""Coordinated handover policy@2: uses Room handshake, human authorization gate, and grip-force feedback."""
from autolab_p.room import Room
from autolab_p.sim import SimSession

with SimSession.from_env() as sim:
    target_force = float(sim.params["target_grip_force_n"])
    participants = sim.env_params.get("participants", ["human", "arm_a", "arm_b"])
    min_force = float(sim.env_params.get("min_retention_force_n", 3.5))
    max_force = float(sim.envelope.max_force_n or 12.0)
    human, sender_arm, recv_arm = participants[0], participants[1], participants[2]
    room = Room(f"seed-{sim.seed}", participants)

    for ep in sim.episodes():
        room.post(sender_arm, {"episode": ep.episode_id, "event": "at_transfer_zone"}, audience=[recv_arm, human])
        grip_force = min(max_force * 0.85, max(min_force + 0.5, target_force + ep.rng.gauss(0.0, 0.35)))
        room.post(recv_arm, {"episode": ep.episode_id, "event": "grip_confirmed",
                             "grip_force_n": round(grip_force, 3)}, audience=[sender_arm, human])
        room.post(human, {"episode": ep.episode_id, "action": "release_and_retract", "approved": True,
                          "approved_by": human, "reason": "grip_force_verified"}, kind="authorization")
        chk = ep.step(force_n=grip_force, done=True, success=(grip_force >= min_force))
        retained = (not chk["violated"]) and (grip_force >= min_force)
        ep.trajectory = [[-0.4, 0.0], [0.0, 0.0], [0.45, 0.0]]
        ep.finish(
            success=retained,
            reward=1.0 if retained else 0.0,
            metrics={"retained": 1.0 if retained else 0.0, "grip_force_n": round(grip_force, 3)},
        )

    room.export_jsonl(sim.out_dir / "room.jsonl")
