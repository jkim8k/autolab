"""Follow-up executor (@2): adds feature standardization before SGD, mapping weights back to raw coordinates."""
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

n = float(len(rows))
if params["standardize"]:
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
lr = float(params["lr"])
l2 = float(params["l2"])
mu = float(params["momentum"])

for _ in range(int(params["steps"])):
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

raw_w1 = w1 / s1
raw_w2 = w2 / s2
raw_b = b - (w1 * m1 / s1) - (w2 * m2 / s2)
Path(os.environ["AUTOLAB_OUTPUT"], "weights.json").write_text(
    json.dumps({"w1": raw_w1, "w2": raw_w2, "b": raw_b}), encoding="utf-8"
)
