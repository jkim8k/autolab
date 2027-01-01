"""User model module for non_physical/01-linear-ab (@2).

# SWAP POINT: Replace fit_model(cfg, seed) with your candidate training or inference algorithm.
"""
import random


def fit_model(cfg, seed):
    """Fit y = a*x + b with momentum and step-decay gradient descent."""
    rng = random.Random(int(seed))
    points = [(x, 2.0 * x + 1.0 + rng.gauss(0.0, 0.05)) for x in (rng.uniform(-4.0, 4.0) for _ in range(64))]
    a = b = va = vb = 0.0
    steps = int(cfg["steps"])
    lr = float(cfg["lr"])
    decay = float(cfg["decay"])
    for step in range(steps):
        ga = sum(2.0 * (a * x + b - y) * x for x, y in points) / len(points)
        gb = sum(2.0 * (a * x + b - y) for x, y in points) / len(points)
        rate = lr / (1.0 + decay * step)
        va = 0.6 * va + rate * ga
        vb = 0.6 * vb + rate * gb
        a -= va
        b -= vb
    return {"a": a, "b": b}
