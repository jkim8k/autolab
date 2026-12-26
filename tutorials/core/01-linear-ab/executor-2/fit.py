"""Follow-up executor (@2): gradient descent with momentum and step decay (never sees benchmark data)."""
import json
import os
import random
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
params = config["params"]
rng = random.Random(int(os.environ["AUTOLAB_SEED"]))
points = [(x, 2.0 * x + 1.0 + rng.gauss(0.0, 0.05)) for x in (rng.uniform(-4.0, 4.0) for _ in range(64))]
a = b = va = vb = 0.0
for step in range(params["steps"]):
    ga = sum(2.0 * (a * x + b - y) * x for x, y in points) / len(points)
    gb = sum(2.0 * (a * x + b - y) for x, y in points) / len(points)
    rate = params["lr"] / (1.0 + params["decay"] * step)
    va = 0.6 * va + rate * ga
    vb = 0.6 * vb + rate * gb
    a -= va
    b -= vb
Path(os.environ["AUTOLAB_OUTPUT"], "model.json").write_text(json.dumps({"a": a, "b": b}), encoding="utf-8")
