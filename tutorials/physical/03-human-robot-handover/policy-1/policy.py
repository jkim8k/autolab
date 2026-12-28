"""User handover policy module for physical/03-human-robot-handover (@1 naive baseline).

# SWAP POINT: Replace plan_handover(cfg, rng) with your baseline multi-agent handover strategy.
"""


def plan_handover(cfg, rng):
    """Naive blind release without room authorization or grip-force confirmation."""
    min_force = float(cfg["min_force"])
    grip_force = rng.uniform(1.0, 4.6)
    retained = grip_force >= min_force and rng.random() < 0.75
    return {
        "grip_force_n": grip_force,
        "retained": retained,
        "trajectory": [[-0.4, 0.0], [0.0, 0.0], [0.35 if retained else 0.05, 0.0]],
    }
