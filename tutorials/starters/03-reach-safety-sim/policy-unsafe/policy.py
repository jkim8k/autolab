"""User policy module for physical/01-reach-safety-sim (unsafe baseline @1).

# SWAP POINT: Replace act(obs, goal, cfg) with your baseline robot controller.
"""


def act(obs, goal, cfg):
    """Unbounded high-gain joint PD controller (ignores velocity and workspace limits)."""
    q1, q2 = obs["q"]
    gq1, gq2 = goal["q_des"]
    kp = float(cfg["kp"])
    return kp * (gq1 - q1), kp * (gq2 - q2)
