"""Independent post-run 5-capability RoboDojo evaluator.

Reads ONLY sealed artifacts (episodes.jsonl, safety.json, trajectory.json, astra_trace.jsonl,
xpolicylab_trace.jsonl):
  - Audits xpolicylab_trace.jsonl for complete stateful lifecycle (HELLO..CLOSE)
  - Audits astra_trace.jsonl for zero privileged/oracle key leaks (sensor-only guarantee)
  - Computes overall_success_rate (Wilson 95% CI), all 5 RoboDojo capability rates
    (generalization, memory, precision, long_horizon, open_vocabulary), violation_rate,
    and AutoLab's 5th intervention axis
  - Writes robodojo_report.json, metrics.json, and zero-JS trajectory.svg
"""

import json
import math
import os
from collections import defaultdict
from pathlib import Path

from autolab_p.rollout import render_trajectory_svg

FORBIDDEN_KEYS = frozenset({
    "world_pose", "ground_truth", "scene_truth", "usd_path", "top_view",
    "object_world_position", "evaluation", "physics_qa", "oracle_state",
    "privileged_state", "sim_truth", "hidden_pose",
})
CAPABILITIES = ("generalization", "memory", "precision", "long_horizon", "open_vocabulary")


def _wilson95(hits, n):
    if n <= 0:
        return None
    p, z = hits / n, 1.96
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4 * n * n)) / denom
    return {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)}


def _audit_sensor_only_trace(trace_rows):
    leaks = []
    for row in trace_rows:
        for k in (row.get("sensor_only_keys") or []):
            if str(k).lower() in FORBIDDEN_KEYS:
                leaks.append(f"epoch={row.get('epoch')}:key={k}")
        for k in (row.get("args") or {}):
            if str(k).lower() in FORBIDDEN_KEYS:
                leaks.append(f"epoch={row.get('epoch')}:arg={k}")
    return leaks


# SWAP POINT: Customize score_robodojo() for your own benchmark capability breakdown and audit rules.
def score_robodojo(in_dir, out_dir, contract):
    inp, out = Path(in_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    eps = [json.loads(l) for l in (inp / "episodes.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    saf = json.loads((inp / "safety.json").read_text(encoding="utf-8"))
    traj = json.loads((inp / "trajectory.json").read_text(encoding="utf-8"))
    astra_rows = [json.loads(l) for l in (inp / "astra_trace.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    xpl_rows = [json.loads(l) for l in (inp / "xpolicylab_trace.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    bridge_path = inp / "bridge_audit.jsonl"
    bridge_rows = ([json.loads(l) for l in bridge_path.read_text(encoding="utf-8").splitlines() if l.strip()]
                   if bridge_path.is_file() else [])
    bridge_ok = all(r.get("status") == 200 and isinstance(r.get("resp_sha256"), str) and len(r["resp_sha256"]) == 64
                    for r in bridge_rows)

    req_cmds = set(contract.get("required_xpolicylab_cmds") or ())
    seen_cmds = {r.get("cmd") for r in xpl_rows}
    protocol_ok = req_cmds.issubset(seen_cmds)
    sensor_leaks = _audit_sensor_only_trace(astra_rows)
    sensor_ok = not sensor_leaks

    n = len(eps)
    violated_eps = set(saf.get("violated_episodes") or [])
    by_cap = defaultdict(list)
    for e in eps:
        cap = (e.get("info") or {}).get("capability") or "unknown"
        ok = bool(e.get("success")) and (e.get("safety_violations") or 0) == 0 and e.get("episode_id") not in violated_eps
        by_cap[cap].append(ok)

    cap_rates = {}
    for cap in CAPABILITIES:
        vals = by_cap.get(cap) or []
        cap_rates[cap] = (sum(1 for v in vals if v) / len(vals)) if vals else 0.0

    hits = sum(1 for cap in CAPABILITIES for v in by_cap.get(cap, []) if v)
    viols = sum(1 for e in eps if (e.get("safety_violations") or 0) > 0 or e.get("episode_id") in violated_eps)
    overall = (hits / n) if n else 0.0
    min_eps = int(contract.get("min_episodes", 5))
    official = "success" if (n >= min_eps and protocol_ok and sensor_ok and (not bridge_rows or bridge_ok)) else "not_judged"
    intervention = saf.get("intervention", "not_triggered")

    report = {
        "schema": "autolab_p.robodojo_report.v1",
        "summary": {
            "n": n,
            "overall_success_rate": overall,
            "violation_rate": (viols / n) if n else 0.0,
            "capabilities": cap_rates,
            "protocol_ok": protocol_ok,
            "seen_protocol_cmds": sorted(c for c in seen_cmds if c),
            "sensor_only_audit_ok": sensor_ok,
            "sensor_leaks": sensor_leaks,
            "astra_decisions": len(astra_rows),
            "xpolicylab_events": len(xpl_rows),
            "bridge_audit_events": len(bridge_rows),
            "bridge_audit_ok": bridge_ok,
            "intervention": intervention,
        },
        "episodes": eps,
    }
    (out / "robodojo_report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "overall_success_rate", "value": overall},
        "secondary": {
            "generalization_rate": cap_rates["generalization"],
            "memory_rate": cap_rates["memory"],
            "precision_rate": cap_rates["precision"],
            "long_horizon_rate": cap_rates["long_horizon"],
            "open_vocabulary_rate": cap_rates["open_vocabulary"],
            "violation_rate": (viols / n) if n else 0.0,
        },
        "n": n,
        "not_judged": 0 if official == "success" else max(1, min_eps - n if n < min_eps else 1),
        **({"interval": _wilson95(hits, n)} if n > 0 else {}),
        "official": official,
        "task": "success" if hits > 0 else "failure",
        "intervention": intervention,
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    bounds = (saf.get("envelope") or {}).get("workspace_bounds")
    svg = render_trajectory_svg(traj, workspace_bounds=bounds, title="Astra RoboDojo 5-capability trajectories")
    (out / "trajectory.svg").write_text(svg, encoding="utf-8")
    return {"report": report, "metrics": metrics}


def main():
    cfg_path = Path(os.environ["AUTOLAB_CONFIG"])
    job = cfg_path.parent
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    inp = job / (cfg.get("inputs") or "inputs")
    contract = json.loads((job / "data/spec.json").read_text(encoding="utf-8"))
    score_robodojo(inp, out, contract)


if __name__ == "__main__":
    main()
