"""Score a linear model on the benchmark points; the evaluator's name sets the tolerance."""
import json, math, os
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
tolerance = {"strict": 0.25, "lenient": 1.0}[config["evaluator"]]
model = {"a": 0.0, "b": 0.0}                       # the base model: no executor input
if config["inputs"]:
    model = json.loads((job / config["inputs"] / "model.json").read_text())
points = json.loads((job / "data" / "points.json").read_text())
errors = [abs(model["a"] * p["x"] + model["b"] - p["y"]) for p in points]
n, hits = len(points), sum(e <= tolerance for e in errors)
p = hits / n
z, centre = 1.96, (hits + 1.96 ** 2 / 2) / (n + 1.96 ** 2)
half = z * math.sqrt(p * (1 - p) / n + z ** 2 / (4 * n * n)) / (1 + z ** 2 / n)
Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
    "schema": "autolab.metrics.v1", "primary": {"name": "accuracy", "value": p},
    "secondary": {"mae": sum(errors) / n}, "n": n, "not_judged": 0,
    "interval": {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)}}))
