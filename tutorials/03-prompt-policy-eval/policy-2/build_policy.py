"""Structured prompt/parsing policy (@2): enforces JSON output schema and unit normalization."""
import json
import os
import random
from pathlib import Path

config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
params = config["params"]
rng = random.Random(int(os.environ["AUTOLAB_SEED"]) * 31 + 7)
policy = {
    "policy_version": 2,
    "enforce_json": bool(params["enforce_json"]),
    "normalize_units": bool(params["normalize_units"]),
    "margin": float(params["margin"]),
    "bias": round(rng.uniform(-0.005, 0.005), 5),
}
Path(os.environ["AUTOLAB_OUTPUT"], "policy.json").write_text(json.dumps(policy, sort_keys=True), encoding="utf-8")
