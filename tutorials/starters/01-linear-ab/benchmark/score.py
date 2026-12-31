"""Sealed benchmark evaluator for non_physical/01-linear-ab.

# SWAP POINT: Replace evaluate(stage_dir, data_dir, evaluator_name) with your own held-out scorer.
"""
import json
import math
import os
from pathlib import Path


def evaluate(stage_dir, data_dir, evaluator_name="strict"):
    """Score a sealed model.json against held-out data/points.json."""
    tolerance = {"strict": 0.25, "lenient": 1.0}[evaluator_name]
    model = {"a": 0.0, "b": 0.0}
    if stage_dir is not None:
        model = json.loads((Path(stage_dir) / "model.json").read_text(encoding="utf-8"))
    points = json.loads((Path(data_dir) / "points.json").read_text(encoding="utf-8"))
    errors = [abs(model["a"] * p["x"] + model["b"] - p["y"]) for p in points]
    n = len(points)
    hits = sum(e <= tolerance for e in errors)
    rate = hits / n
    z = 1.96
    centre = (hits + z * z / 2.0) / (n + z * z)
    half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
    return {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy", "value": rate},
        "secondary": {"mae": sum(errors) / n},
        "n": n,
        "not_judged": 0,
        "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
    }


if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    job = Path(os.environ["AUTOLAB_CONFIG"]).parent
    stage_dir = (job / config["inputs"]) if config.get("inputs") else None
    metrics = evaluate(stage_dir, job / "data", config["evaluator"])
    Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
