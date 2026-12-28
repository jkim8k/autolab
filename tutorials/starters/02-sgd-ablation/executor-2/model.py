"""User training module for non_physical/02-sgd-ablation (@2).

# SWAP POINT: Replace train_sgd(cfg, seed) with your candidate preprocessing or training loop.
"""
import math
import random


def sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def train_sgd(cfg, seed):
    """Standardize features before momentum SGD and map weights back to raw coordinates."""
    rng = random.Random(int(seed) * 1009 + 17)
    rows = []
    while len(rows) < 120:
        x1 = rng.gauss(0.0, 1.5)
        x2 = rng.gauss(0.0, 0.32)
        margin = 0.8 * x1 + 4.0 * x2 - 0.25
        if abs(margin) < 0.18:
            continue
        label = 1.0 if (margin + rng.gauss(0.0, 0.15)) > 0.0 else 0.0
        rows.append((x1, x2, label))

    n = float(len(rows))
    if cfg["standardize"]:
        m1 = sum(r[0] for r in rows) / n
        m2 = sum(r[1] for r in rows) / n
        s1 = math.sqrt(sum((r[0] - m1) ** 2 for r in rows) / n) or 1.0
        s2 = math.sqrt(sum((r[1] - m2) ** 2 for r in rows) / n) or 1.0
        scaled = [((r[0] - m1) / s1, (r[1] - m2) / s2, r[2]) for r in rows]
    else:
        m1 = m2 = 0.0
        s1 = s2 = 1.0
        scaled = rows

    w1 = w2 = b = 0.0
    vel1 = vel2 = velb = 0.0
    lr = float(cfg["lr"])
    l2 = float(cfg["l2"])
    mu = float(cfg["momentum"])
    for _ in range(int(cfg["steps"])):
        g1 = g2 = gb = 0.0
        for x1, x2, y in scaled:
            diff = sigmoid(w1 * x1 + w2 * x2 + b) - y
            g1 += diff * x1
            g2 += diff * x2
            gb += diff
        g1 = g1 / n + l2 * w1
        g2 = g2 / n + l2 * w2
        gb = gb / n
        vel1 = mu * vel1 + g1
        vel2 = mu * vel2 + g2
        velb = mu * velb + gb
        w1 -= lr * vel1
        w2 -= lr * vel2
        b -= lr * velb

    return {
        "w1": w1 / s1,
        "w2": w2 / s2,
        "b": b - (w1 * m1 / s1) - (w2 * m2 / s2),
    }
