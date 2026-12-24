"""Fit y = a*x + b with plain batch gradient descent on synthetic training data (never sees benchmark data)."""
import json
import os
import random
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
params = config["params"]
rng = random.Random(int(os.environ["AUTOLAB_SEED"]))
points = [(x, 2.0 * x + 1.0 + rng.gauss(0.0, 0.05)) for x in (rng.uniform(-4.0, 4.0) for _ in range(64))]
a = b = 0.0
for _ in range(params["steps"]):
    ga = sum(2.0 * (a * x + b - y) * x for x, y in points) / len(points)
    gb = sum(2.0 * (a * x + b - y) for x, y in points) / len(points)
    a -= params["lr"] * ga
    b -= params["lr"] * gb
Path(os.environ["AUTOLAB_OUTPUT"], "model.json").write_text(json.dumps({"a": a, "b": b}), encoding="utf-8")
