"""Accuracy of a threshold classifier on labelled points; before the executor the threshold is 0."""
import json, os
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
threshold = 0.0
if config["inputs"]:
    threshold = json.loads((job / config["inputs"] / "model" / "threshold.json").read_text())["threshold"]
points = json.loads((job / "data" / "labeled.json").read_text())
correct = sum(int(p["x"] > threshold) == p["label"] for p in points)
Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(json.dumps({
    "schema": "autolab.metrics.v1", "primary": {"name": "accuracy", "value": correct / len(points)},
    "n": len(points), "not_judged": 0, "official": "success"}))
