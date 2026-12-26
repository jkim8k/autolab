"""Sealed logistic-regression evaluator: scores zero weights on before/null and sealed weights.json on after."""
import json
import math
import os
from pathlib import Path


def sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
weights = {"w1": 0.0, "w2": 0.0, "b": 0.0}
if config["inputs"]:
    weights = json.loads((job / config["inputs"] / "weights.json").read_text(encoding="utf-8"))
rows = json.loads((job / "data" / "test.json").read_text(encoding="utf-8"))

hits = 0
loss = 0.0
for row in rows:
    prob = sigmoid(weights["w1"] * row["x1"] + weights["w2"] * row["x2"] + weights["b"])
    pred = 1 if prob >= 0.5 else 0
    if pred == row["y"]:
        hits += 1
    clipped = min(max(prob, 1e-12), 1.0 - 1e-12)
    loss -= row["y"] * math.log(clipped) + (1 - row["y"]) * math.log(1.0 - clipped)

n = len(rows)
acc = hits / n
z = 1.96
centre = (hits + z * z / 2.0) / (n + z * z)
half = z * math.sqrt(acc * (1.0 - acc) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)

Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
    "schema": "autolab.metrics.v1",
    "primary": {"name": "accuracy", "value": acc},
    "secondary": {"log_loss": loss / n},
    "n": n,
    "not_judged": 0,
    "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
}), encoding="utf-8")
