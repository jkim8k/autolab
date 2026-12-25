"""Sealed benchmark evaluator for tutorial 01-linear-ab."""
import json
import math
import os
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
tolerance = {"strict": 0.25, "lenient": 1.0}[config["evaluator"]]
model = {"a": 0.0, "b": 0.0}
if config["inputs"]:
    model = json.loads((job / config["inputs"] / "model.json").read_text(encoding="utf-8"))
points = json.loads((job / "data" / "points.json").read_text(encoding="utf-8"))
errors = [abs(model["a"] * p["x"] + model["b"] - p["y"]) for p in points]
n = len(points)
hits = sum(e <= tolerance for e in errors)
rate = hits / n
z = 1.96
centre = (hits + z * z / 2.0) / (n + z * z)
half = z * math.sqrt(rate * (1.0 - rate) / n + z * z / (4.0 * n * n)) / (1.0 + z * z / n)
Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
    "schema": "autolab.metrics.v1",
    "primary": {"name": "accuracy", "value": rate},
    "secondary": {"mae": sum(errors) / n},
    "n": n,
    "not_judged": 0,
    "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)},
}), encoding="utf-8")
