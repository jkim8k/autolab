"""Naive handover policy@1: skips room authorization and grip-force confirmation before arm_a retracts."""
from autolab_p.room import Room
from autolab_p.sim import SimSession

with SimSession.from_env() as sim:
    participants = sim.env_params.get("participants", ["human", "arm_a", "arm_b"])
    min_force = float(sim.env_params.get("min_retention_force_n", 3.5))
    room = Room(f"seed-{sim.seed}", participants)

    for ep in sim.episodes():
        room.post(participants[1], {"episode": ep.episode_id, "event": "blind_release"})
        grip_force = ep.rng.uniform(1.0, 4.6)
        retained = grip_force >= min_force and ep.rng.random() < 0.75
        ep.step(force_n=grip_force, done=True, success=retained)
        ep.trajectory = [[-0.4, 0.0], [0.0, 0.0], [0.35 if retained else 0.05, 0.0]]
        ep.finish(
            success=retained,
            reward=1.0 if retained else 0.0,
            metrics={"retained": 1.0 if retained else 0.0, "grip_force_n": round(grip_force, 3)},
        )

    room.export_jsonl(sim.out_dir / "room.jsonl")
