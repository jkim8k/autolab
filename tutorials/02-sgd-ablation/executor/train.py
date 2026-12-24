"""Pure-Python SGD (+ optional momentum & L2) for ill-conditioned 2D logistic regression (never sees test data)."""
import json
import math
import os
import random
from pathlib import Path


def sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
params = config["params"]
rng = random.Random(int(os.environ["AUTOLAB_SEED"]) * 1009 + 17)

rows = []
while len(rows) < 120:
    x1 = rng.gauss(0.0, 1.5)
    x2 = rng.gauss(0.0, 0.32)
    margin = 0.8 * x1 + 4.0 * x2 - 0.25
    if abs(margin) < 0.18:
        continue
    label = 1.0 if (margin + rng.gauss(0.0, 0.15)) > 0.0 else 0.0
    rows.append((x1, x2, label))

w1 = w2 = b = 0.0
vel1 = vel2 = velb = 0.0
lr = float(params["lr"])
l2 = float(params["l2"])
mu = float(params["momentum"])
n = float(len(rows))

for _ in range(int(params["steps"])):
    g1 = g2 = gb = 0.0
    for x1, x2, y in rows:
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

Path(os.environ["AUTOLAB_OUTPUT"], "weights.json").write_text(
    json.dumps({"w1": w1, "w2": w2, "b": b}), encoding="utf-8"
)
