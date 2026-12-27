"""Thin AutoLab adapter for policy@1: delegates policy construction to policy.build_policy()."""
import json
import os
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from policy import build_policy

if __name__ == "__main__":
    config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    result = build_policy(config["params"], int(os.environ["AUTOLAB_SEED"]))
    Path(os.environ["AUTOLAB_OUTPUT"], "policy.json").write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
