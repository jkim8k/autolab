"""Sealed logistic-regression evaluator for non_physical/02-sgd-ablation.

# SWAP POINT: Replace evaluate(stage_dir, data_dir) with your own held-out classification scorer.
"""
import json
import math
import os
from pathlib import Path


def sigmoid(z):
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def evaluate(stage_dir, data_dir):
    """Score zero weights (before/null) or sealed weights.json against held-out data/test.json."""
    weights = {"w1": 0.0, "w2": 0.0, "b": 0.0}
    if stage_dir is not None:
        weights = json.loads((Path(stage_dir) / "weights.json").read_text(encoding="utf-8"))
    rows = json.loads((Path(data_dir) / "test.json").read_text(encoding="utf-8"))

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
    return {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy", "value": acc},
        "secondary": {"log_loss": loss / n},
        "n": n,
        "not_judged": 0,
        "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
    }


if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    stage_dir = (job / config["inputs"]) if config.get("inputs") else None
    metrics = evaluate(stage_dir, job / "data")
    Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
