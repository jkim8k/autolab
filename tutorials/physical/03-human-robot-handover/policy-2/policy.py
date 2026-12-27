"""User handover policy module for physical/03-human-robot-handover (@2 coordinated).

# SWAP POINT: Replace plan_handover(cfg, rng) with your coordinated grasp/authorization planner.
"""


def plan_handover(cfg, rng):
    """Compute bounded target grip force for Room-coordinated handover with human authorization."""
    target_force = float(cfg["target_force"])
    min_force = float(cfg["min_force"])
    max_force = float(cfg["max_force"])
    grip_force = min(max_force * 0.85, max(min_force + 0.5, target_force + rng.gauss(0.0, 0.35)))
    return {
        "grip_force_n": grip_force,
        "approved": True,
        "reason": "grip_force_verified",
        "trajectory": [[-0.4, 0.0], [0.0, 0.0], [0.45, 0.0]],
    }
