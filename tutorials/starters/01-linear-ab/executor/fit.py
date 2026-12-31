"""Thin AutoLab adapter for linear-fit@1: delegates learning to model.fit_model()."""
import json
import os
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from model import fit_model

if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    result = fit_model(config["params"], int(os.environ["AUTOLAB_SEED"]))
    Path(os.environ["AUTOLAB_OUTPUT"], "model.json").write_text(json.dumps(result), encoding="utf-8")
