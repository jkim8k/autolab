"""User prompt/parsing policy module for non_physical/03-prompt-policy-eval (@1).

# SWAP POINT: Replace build_policy(cfg, seed) with your baseline prompt or inference policy builder.
"""
import random


def build_policy(cfg, seed=0):
    """Build baseline free-form prompt/parsing policy parameters."""
    rng = random.Random(int(seed) * 31 + 7)
    return {
        "policy_version": 1,
        "enforce_json": bool(cfg["enforce_json"]),
        "normalize_units": False,
        "margin": float(cfg["margin"]),
        "bias": round(rng.uniform(-0.012, 0.012), 5),
    }
