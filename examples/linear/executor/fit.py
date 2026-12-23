"""Fit y = a*x + b by gradient descent on the executor's own synthetic points; never sees benchmark data."""
import json, os, random
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
params, rng = config["params"], random.Random(int(os.environ["AUTOLAB_SEED"]))
points = [(x, 2 * x + 1 + rng.gauss(0, 0.05)) for x in (rng.uniform(-4, 4) for _ in range(64))]
a = b = 0.0
for _ in range(params["steps"]):
    ga = sum(2 * (a * x + b - y) * x for x, y in points) / len(points)
    gb = sum(2 * (a * x + b - y) for x, y in points) / len(points)
    a, b = a - params["lr"] * ga, b - params["lr"] * gb
Path(os.environ["AUTOLAB_OUTPUT"], "model.json").write_text(json.dumps({"a": a, "b": b}))
