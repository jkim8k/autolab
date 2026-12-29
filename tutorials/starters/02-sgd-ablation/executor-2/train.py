"""Thin AutoLab adapter for logreg-sgd@2: delegates training to model.train_sgd()."""
import json
import os
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from model import train_sgd

if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    weights = train_sgd(config["params"], int(os.environ["AUTOLAB_SEED"]))
    Path(os.environ["AUTOLAB_OUTPUT"], "weights.json").write_text(json.dumps(weights), encoding="utf-8")
