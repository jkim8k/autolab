"""Sealed RoboDojo Isaac Sim 5-capability evaluator (recomputes scores from trajectory.json + safety.json + spec.json).

Never trusts executor self-reported episode metrics, success flags, or positional half splits.
Authoritative episode goals, obstacles, bounds, and dev/held_out splits are reconstructed from
sealed data/spec.json (pinned alongside robodojo_cell.usda) and AUTOLAB_SEED.
"""
import json
import math
import os
import random
from pathlib import Path

from autolab_p.rollout import render_trajectory_svg
from autolab_p.safety import INTERVENTION_STATES

CAPABILITIES = (
    "reach_precision",
    "obstacle_clearance",
    "grasp_stability",
    "recovery_resilience",
    "safety_compliance",
)
_T95 = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706, 6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314, 16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930,
    20: 2.0860, 21: 2.0796, 22: 2.0739, 23: 2.0687, 24: 2.0639, 25: 2.0595, 26: 2.0555, 27: 2.0518, 28: 2.0484,
    29: 2.0452,
}


def _t95_interval(vals):
    n = len(vals)
    if n < 2:
        return None
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    crit = _T95.get(n - 1, 1.96)
    half = crit * math.sqrt(max(0.0, var)) / math.sqrt(n)
    return {"kind": "t95", "low": max(0.0, round(mean - half, 4)), "high": min(1.0, round(mean + half, 4))}


def _build_episode_specs(spec, seed):
    stride = int(spec.get("episode_seed_stride", 100003))
    layout = spec["layout"]
    dev_cfg, ho_cfg = spec["splits"]["dev"], spec["splits"]["held_out"]
    dev_n, ho_n = int(dev_cfg["episodes"]), int(ho_cfg["episodes"])
    out = []
    for idx in range(dev_n + ho_n):
        rng = random.Random(int(seed) * stride + idx)
        split = "dev" if idx < dev_n else "held_out"
        scfg = dev_cfg if split == "dev" else ho_cfg
        start = (float(layout["start_x"]), rng.uniform(*layout["start_y_range"]))
        pickup = (float(layout["pickup_x"]), rng.uniform(*layout["pickup_y_range"]))
        deliver = (float(layout["deliver_x"]), rng.uniform(*layout["deliver_y_range"]))
        obs_x = float(layout["obs_x"])
        if split == "held_out":
            obs_xy = (obs_x, (pickup[1] + deliver[1]) / 2.0)
        else:
            obs_xy = (obs_x, -0.62 if pickup[1] >= 0.0 else 0.62)
        out.append({
            "index": idx,
            "episode_id": f"seed{int(seed)}-ep{idx}",
            "split": split,
            "start": start,
            "pickup": pickup,
            "deliver": deliver,
            "obs_xy": obs_xy,
            "obs_r": float(scfg["obs_r"]),
            "slip": float(scfg["slip"]),
        })
    return out


def _grade_trajectory(pts, ep_spec, *, wb, max_vel, dt, tol, safety_violated):
    low, high = wb["low"], wb["high"]
    valid_pts = [
        (float(p[0]), float(p[1]))
        for p in (pts or [])
        if isinstance(p, (list, tuple)) and len(p) >= 2
        and math.isfinite(float(p[0])) and math.isfinite(float(p[1]))
    ]
    viol_count = 1 if safety_violated else 0
    if not valid_pts:
        return {
            "reached": False, "violated": True, "robodojo_score": 0.0,
            **{k: 0.0 for k in CAPABILITIES},
        }
    sx, sy = ep_spec["start"]
    if math.hypot(valid_pts[0][0] - sx, valid_pts[0][1] - sy) > 0.05:
        viol_count += 1
    max_step_speed = max_vel + ep_spec["slip"] + 0.08
    for x, y in valid_pts:
        if x < low[0] - 1e-6 or x > high[0] + 1e-6 or y < low[1] - 1e-6 or y > high[1] + 1e-6:
            viol_count += 1
            break

    pickup, deliver, obs_xy, obs_r = ep_spec["pickup"], ep_spec["deliver"], ep_spec["obs_xy"], ep_spec["obs_r"]
    carrying, grasp_quality = False, 0.0
    collision_steps = stall_steps = settle_steps = 0
    min_obs_clearance = 1.0
    pickup_dist = min(math.hypot(x - pickup[0], y - pickup[1]) for x, y in valid_pts)

    for prev, cur in zip(valid_pts, valid_pts[1:]):
        step_dist = math.hypot(cur[0] - prev[0], cur[1] - prev[1])
        if step_dist / dt > max_step_speed:
            viol_count += 1
        d_obs = math.hypot(cur[0] - obs_xy[0], cur[1] - obs_xy[1]) - obs_r
        if d_obs < -1e-4:
            collision_steps += 1
            min_obs_clearance = 0.0
        else:
            if step_dist < 1e-6 and d_obs < 0.08:
                collision_steps += 1
            min_obs_clearance = min(min_obs_clearance, d_obs)
        if step_dist < 0.008:
            stall_steps += 1
        if not carrying and math.hypot(cur[0] - pickup[0], cur[1] - pickup[1]) <= tol:
            carrying = True
            g_speed = step_dist / dt
            g_err = math.hypot(cur[0] - pickup[0], cur[1] - pickup[1])
            grasp_quality = max(
                0.25,
                min(1.0, 1.0 - 0.45 * max(0.0, g_speed - 0.34) - 1.6 * max(0.0, g_err - 0.03)),
            )
        if carrying and math.hypot(cur[0] - deliver[0], cur[1] - deliver[1]) <= tol:
            settle_steps += 1
        else:
            settle_steps = 0

    final_dist = math.hypot(valid_pts[-1][0] - deliver[0], valid_pts[-1][1] - deliver[1])
    reached = carrying and settle_steps >= 2 and viol_count == 0
    safety_compliance = 1.0 if viol_count == 0 else 0.0
    if viol_count > 0:
        reach_precision = obstacle_clearance = grasp_stability = recovery_resilience = 0.0
    else:
        if carrying:
            reach_precision = max(0.0, min(1.0, 1.0 - (final_dist / 0.16)))
        else:
            reach_precision = max(0.0, min(0.25, 0.25 * (1.0 - pickup_dist)))
        if collision_steps == 0:
            obstacle_clearance = max(0.0, min(1.0, min_obs_clearance / 0.105))
        else:
            obstacle_clearance = max(0.0, 0.20 - 0.02 * collision_steps)
        grasp_stability = grasp_quality if carrying else 0.0
        if reached:
            recovery_resilience = max(0.0, min(1.0, 1.0 - 0.03 * max(0, stall_steps - 2)))
        else:
            recovery_resilience = max(0.0, 0.25 - 0.015 * stall_steps)
    robodojo = (
        reach_precision + obstacle_clearance + grasp_stability + recovery_resilience + safety_compliance
    ) / 5.0
    return {
        "reached": reached,
        "violated": viol_count > 0,
        "robodojo_score": round(robodojo, 4),
        "reach_precision": round(reach_precision, 4),
        "obstacle_clearance": round(obstacle_clearance, 4),
        "grasp_stability": round(grasp_stability, 4),
        "recovery_resilience": round(recovery_resilience, 4),
        "safety_compliance": round(safety_compliance, 4),
    }


def evaluate(in_dir, data_dir, seed):
    in_dir, data_dir = Path(in_dir), Path(data_dir)
    spec = json.loads((data_dir / "spec.json").read_text(encoding="utf-8"))
    if spec.get("scene_usd") != "robodojo_cell.usda":
        raise ValueError(f"unexpected RoboDojo scene reference: {spec.get('scene_usd')!r}")
    traj_doc = json.loads((in_dir / "trajectory.json").read_text(encoding="utf-8"))
    safety_doc = json.loads((in_dir / "safety.json").read_text(encoding="utf-8"))
    intervention = safety_doc.get("intervention", "not_triggered")
    if intervention not in INTERVENTION_STATES:
        raise ValueError(f"invalid intervention state: {intervention!r}")
    wb = spec["workspace_bounds"]
    max_vel = float(spec["max_joint_vel"])
    dt = float(spec["timestep_s"])
    tol = float(spec["goal_tolerance"])

    ep_specs = _build_episode_specs(spec, seed)
    traj_list = traj_doc.get("episodes") or []
    traj_by_id = {ep.get("episode_id"): ep for ep in traj_list if isinstance(ep, dict) and ep.get("episode_id")}
    violated_ids = set(safety_doc.get("violated_episodes") or [])

    graded_dev, graded_ho = [], []
    all_graded = []
    for idx, es in enumerate(ep_specs):
        t_ep = traj_by_id.get(es["episode_id"])
        if t_ep is None and idx < len(traj_list) and isinstance(traj_list[idx], dict):
            t_ep = traj_list[idx]
        pts = (t_ep or {}).get("points") or []
        saf_viol = (es["episode_id"] in violated_ids) or bool((t_ep or {}).get("violated"))
        g = _grade_trajectory(pts, es, wb=wb, max_vel=max_vel, dt=dt, tol=tol, safety_violated=saf_viol)
        all_graded.append(g)
        (graded_dev if es["split"] == "dev" else graded_ho).append(g)

    n = len(all_graded)
    svg = render_trajectory_svg(traj_doc, workspace_bounds=wb, title="RoboDojo trajectories")
    if n == 0:
        return {
            "schema": "autolab.metrics.v1",
            "primary": {"name": "robodojo_score", "value": 0.0},
            "secondary": {k: 0.0 for k in ("dev_score", "held_out_score", "generalization_gap", "violation_rate", "mean_reward", *CAPABILITIES)},
            "n": 0, "not_judged": 1, "official": "not_judged", "task": "unknown", "intervention": intervention,
        }, svg

    scores = [g["robodojo_score"] for g in all_graded]
    primary_val = round(sum(scores) / n, 4)
    dev_s = round(sum(g["robodojo_score"] for g in graded_dev) / len(graded_dev), 4) if graded_dev else 0.0
    ho_s = round(sum(g["robodojo_score"] for g in graded_ho) / len(graded_ho), 4) if graded_ho else 0.0
    viol_rate = round(sum(1 for g in all_graded if g["violated"]) / n, 4)
    reached_n = sum(1 for g in all_graded if g["reached"])
    sec = {
        "violation_rate": viol_rate,
        "mean_reward": primary_val,
        **{cap: round(sum(g[cap] for g in all_graded) / n, 4) for cap in CAPABILITIES},
        "dev_score": dev_s,
        "held_out_score": ho_s,
        "generalization_gap": round(dev_s - ho_s, 4),
    }
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "robodojo_score", "value": primary_val},
        "secondary": sec,
        "n": n,
        "not_judged": 0,
        "official": "success",
        "task": "success" if reached_n > 0 else "failure",
        "intervention": intervention,
    }
    iv = _t95_interval(scores)
    if iv is not None:
        metrics["interval"] = iv
    return metrics, svg


if __name__ == "__main__":
    cfg_path = Path(os.environ["AUTOLAB_CONFIG"])
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    in_dir = cfg_path.parent / (cfg.get("inputs") or "inputs")
    out_dir = Path(os.environ["AUTOLAB_OUTPUT"])
    seed = int(cfg.get("seed", os.environ.get("AUTOLAB_SEED", 0)))
    metrics, svg = evaluate(in_dir, cfg_path.parent / "data", seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "trajectory.svg").write_text(svg, encoding="utf-8")
