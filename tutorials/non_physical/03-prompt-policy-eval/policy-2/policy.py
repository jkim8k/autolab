"""User prompt/parsing policy module for non_physical/03-prompt-policy-eval (@2).

# SWAP POINT: Replace build_policy(cfg, seed) with your structured candidate prompt or inference policy.
"""
import random


def build_policy(cfg, seed=0):
    """Build structured prompt/parsing policy enforcing JSON schema and unit normalization."""
    rng = random.Random(int(seed) * 31 + 7)
    return {
        "policy_version": 2,
        "enforce_json": bool(cfg["enforce_json"]),
        "normalize_units": bool(cfg["normalize_units"]),
        "margin": float(cfg["margin"]),
        "bias": round(rng.uniform(-0.005, 0.005), 5),
    }
