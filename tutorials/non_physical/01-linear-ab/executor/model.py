"""User model module for non_physical/01-linear-ab (@1).

# SWAP POINT: Replace fit_model(cfg, seed) with your own training or inference algorithm.
"""
import random


def fit_model(cfg, seed):
    """Fit y = a*x + b with plain batch gradient descent on synthetic data."""
    rng = random.Random(int(seed))
    points = [(x, 2.0 * x + 1.0 + rng.gauss(0.0, 0.05)) for x in (rng.uniform(-4.0, 4.0) for _ in range(64))]
    a = b = 0.0
    steps = int(cfg["steps"])
    lr = float(cfg["lr"])
    for _ in range(steps):
        ga = sum(2.0 * (a * x + b - y) * x for x, y in points) / len(points)
        gb = sum(2.0 * (a * x + b - y) for x, y in points) / len(points)
        a -= lr * ga
        b -= lr * gb
    return {"a": a, "b": b}
