"""Thin AutoLab executor adapter: validates & seals SWECodingHarness for isolated benchmark scoring."""
import json
import os
import shutil
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import agent  # noqa: E402


if __name__ == "__main__":
    cfg = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    params = dict(cfg.get("params") or {})
    params["seed"] = int(cfg.get("seed", 1))
    # Sanity-check harness instantiation before sealing
    agent.SWECodingHarness(params)
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    shutil.copyfile(_HERE / "agent.py", out / "harness.py")
    (out / "harness_config.json").write_text(json.dumps(params, indent=1, sort_keys=True), encoding="utf-8")
