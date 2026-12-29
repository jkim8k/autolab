"""Sealed RoboDojo Isaac Sim 5-capability evaluator (dev/held_out split & intervention axis)."""
import json
import os
from pathlib import Path

from autolab_p.sim import score_stage

CAPABILITIES = (
    "reach_precision",
    "obstacle_clearance",
    "grasp_stability",
    "recovery_resilience",
    "safety_compliance",
)


def _mean_metric(episodes, key):
    vals = [
        float((ep.get("metrics") or {})[key])
        for ep in episodes
        if isinstance(ep.get("metrics"), dict) and key in ep["metrics"]
    ]
    return (sum(vals) / len(vals)) if vals else 0.0


if __name__ == "__main__":
    cfg_path = Path(os.environ["AUTOLAB_CONFIG"])
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    in_dir = cfg_path.parent / (cfg.get("inputs") or "inputs")
    out_dir = Path(os.environ["AUTOLAB_OUTPUT"])
    res = score_stage(
        in_dir=in_dir,
        out_dir=out_dir,
        metric_name="robodojo_score",
        secondary_names=("violation_rate", "mean_reward", *CAPABILITIES),
    )
    eps = [
        json.loads(line)
        for line in (in_dir / "episodes.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    half = len(eps) // 2
    dev, ho = eps[:half], eps[half:]
    dev_s = round(_mean_metric(dev, "robodojo_score"), 4)
    ho_s = round(_mean_metric(ho, "robodojo_score"), 4)
    m = res["metrics"]
    m["primary"]["value"] = round(float(m["primary"]["value"]), 4)
    if isinstance(m.get("interval"), dict):
        m["interval"]["low"] = max(0.0, round(float(m["interval"]["low"]), 4))
        m["interval"]["high"] = min(1.0, round(float(m["interval"]["high"]), 4))
    sec = {k: round(float(v), 4) for k, v in (m.get("secondary") or {}).items()}
    sec["dev_score"] = dev_s
    sec["held_out_score"] = ho_s
    sec["generalization_gap"] = round(dev_s - ho_s, 4)
    m["secondary"] = sec
    (out_dir / "metrics.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n", encoding="utf-8")
