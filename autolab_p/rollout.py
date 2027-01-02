"""Rollout artifact recording, statistical evaluation to autolab.metrics.v1, and zero-JS SVG trajectory plots.

MODULE_VERSION 1.1 (1.0: RolloutRecorder/evaluate_rollout/SVG; 1.1: honest task='failure' when 0% episodes succeed)
"""

import html
import json
import math
from pathlib import Path

from .safety import INTERVENTION_STATES, SAFETY_SCHEMA

MODULE_VERSION = "1.1"
TRAJECTORY_SCHEMA = "autolab_p.trajectory.v1"
METRICS_SCHEMA = "autolab.metrics.v1"


class RolloutRecorder:
    def __init__(self, out_dir, *, env_pin=None, env_digest=None, safety_monitor=None):
        self.out_dir, self.env_pin, self.env_digest = Path(out_dir), env_pin, env_digest
        self.safety_monitor = safety_monitor
        self.episodes, self.trajectories = [], []

    def record_episode(
        self,
        episode_id,
        *,
        success,
        reward=0.0,
        steps=0,
        metrics=None,
        trajectory=None,
        safety_violations=0,
        info=None,
    ):
        entry = {
            "episode_id": episode_id,
            "success": bool(success),
            "reward": float(reward),
            "steps": int(steps),
            "safety_violations": int(safety_violations),
        }
        if metrics:
            entry["metrics"] = dict(metrics)
        if info:
            entry["info"] = dict(info)
        self.episodes.append(entry)
        if trajectory is not None:
            pts = [[float(pt[0]), float(pt[1])] for pt in trajectory if len(pt) >= 2]
            self.trajectories.append(
                {
                    "episode_id": episode_id,
                    "success": bool(success),
                    "violated": int(safety_violations) > 0,
                    "points": pts,
                }
            )
        return entry

    def write(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        ep_path, saf_path, traj_path = (
            self.out_dir / "episodes.jsonl",
            self.out_dir / "safety.json",
            self.out_dir / "trajectory.json",
        )
        ep_lines = [json.dumps(ep, sort_keys=True, separators=(",", ":")) for ep in self.episodes]
        ep_path.write_text("\n".join(ep_lines) + ("\n" if ep_lines else ""), encoding="utf-8")
        if self.safety_monitor is not None:
            safety_doc = self.safety_monitor.to_dict()
        else:
            safety_doc = {
                "schema": SAFETY_SCHEMA,
                "armed": False,
                "envelope": {},
                "intervention": "not_triggered",
                "steps_checked": 0,
                "violation_count": 0,
                "violated_episodes": [],
                "violations": [],
                "observations": [],
            }
        saf_path.write_text(json.dumps(safety_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        traj_doc = {
            "schema": TRAJECTORY_SCHEMA,
            "env_pin": self.env_pin,
            "env_digest": self.env_digest,
            "episodes": self.trajectories,
        }
        traj_path.write_text(json.dumps(traj_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return {
            "episodes": str(ep_path),
            "safety": str(saf_path),
            "trajectory": str(traj_path),
            "episode_count": len(self.episodes),
            "intervention": safety_doc["intervention"],
        }


def _load_episodes(src):
    if isinstance(src, (str, Path)):
        return [json.loads(line) for line in Path(src).read_text(encoding="utf-8").splitlines() if line.strip()]
    return list(src or [])


def _load_safety(src):
    if src is None:
        return {}
    return json.loads(Path(src).read_text(encoding="utf-8")) if isinstance(src, (str, Path)) else dict(src)


def _wilson95(hits, count):
    if count <= 0:
        return None
    rate, z = hits / count, 1.96
    denom = 1.0 + z * z / count
    center = (rate + z * z / (2 * count)) / denom
    half = z * math.sqrt(rate * (1.0 - rate) / count + z * z / (4 * count * count)) / denom
    return {"kind": "wilson95", "low": max(0.0, center - half), "high": min(1.0, center + half)}


def _normal95(values):
    count = len(values)
    if count < 2:
        return None
    mean = sum(values) / count
    half = 1.96 * math.sqrt(max(0.0, sum((v - mean) ** 2 for v in values) / (count - 1))) / math.sqrt(count)
    return {"kind": "normal95", "low": mean - half, "high": mean + half}


def render_trajectory_svg(
    trajectories, *, workspace_bounds=None, title="Rollout trajectories", width=480, height=320
):
    eps = trajectories.get("episodes", []) if isinstance(trajectories, dict) else list(trajectories or [])
    pts = [pt for ep in eps for pt in ep.get("points") or [] if len(pt) >= 2]
    xs, ys = [pt[0] for pt in pts], [pt[1] for pt in pts]
    has_wb = bool(
        workspace_bounds and len(workspace_bounds.get("low", [])) >= 2 and len(workspace_bounds.get("high", [])) >= 2
    )
    if has_wb:
        xs += [workspace_bounds["low"][0], workspace_bounds["high"][0]]
        ys += [workspace_bounds["low"][1], workspace_bounds["high"][1]]
    label = html.escape(title, quote=True)
    hdr = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{label}">'
    if not xs:
        return (
            f'{hdr}<text x="{width // 2}" y="{height // 2}" '
            'text-anchor="middle" fill="#5b6475">no trajectory points</text></svg>'
        )
    xmin, ymin, dx, dy, pad = min(xs), min(ys), (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0, 28

    def sx(val):
        return round(pad + (width - 2 * pad) * (val - xmin) / dx, 2)

    def sy(val):
        return round(height - pad - (height - 2 * pad) * (val - ymin) / dy, 2)

    parts = [hdr, f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fafbfc"/>']
    if has_wb:
        bx, by = sx(workspace_bounds["low"][0]), sy(workspace_bounds["high"][1])
        bw = max(round(sx(workspace_bounds["high"][0]) - bx, 2), 1)
        bh = max(round(sy(workspace_bounds["low"][1]) - by, 2), 1)
        parts.append(
            f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" '
            'fill="none" stroke="#a3231b" stroke-dasharray="4 3" stroke-width="1.2"/>'
        )
    for ep in eps:
        ep_pts = [pt for pt in ep.get("points") or [] if len(pt) >= 2]
        if not ep_pts:
            continue
        stroke = "#a3231b" if ep.get("violated") else ("#0f6b35" if ep.get("success") else "#2f6fde")
        poly = " ".join(f"{sx(pt[0])},{sy(pt[1])}" for pt in ep_pts)
        parts.append(
            f'<polyline points="{poly}" fill="none" stroke="{stroke}" stroke-width="1.8" opacity="0.85"/>'
            f'<circle cx="{sx(ep_pts[0][0])}" cy="{sy(ep_pts[0][1])}" r="3" fill="#5b6475"/>'
            f'<circle cx="{sx(ep_pts[-1][0])}" cy="{sy(ep_pts[-1][1])}" r="3.5" fill="{stroke}"/>'
        )
    return "".join(parts) + "</svg>"


def evaluate_rollout(
    episodes,
    safety=None,
    *,
    metric_name="success_rate",
    secondary_names=("violation_rate", "mean_reward"),
    trajectories=None,
    workspace_bounds=None,
):
    ep_list, saf = _load_episodes(episodes), _load_safety(safety)
    count, intervention = len(ep_list), saf.get("intervention", "not_triggered")
    if intervention not in INTERVENTION_STATES:
        raise ValueError(f"invalid intervention state: {intervention!r}")
    svg = render_trajectory_svg(trajectories, workspace_bounds=workspace_bounds) if trajectories is not None else None
    if count == 0:
        return {
            "metrics": {
                "schema": METRICS_SCHEMA,
                "primary": {"name": metric_name, "value": 0.0},
                "secondary": {key: 0.0 for key in secondary_names},
                "n": 0,
                "not_judged": 1,
                "official": "not_judged",
                "task": "unknown",
                "intervention": intervention,
            },
            "svg": svg,
        }
    hits, violated_ids = sum(1 for ep in ep_list if ep.get("success")), set(saf.get("violated_episodes") or [])
    success_rate = hits / count
    violation_rate = (
        sum(1 for ep in ep_list if (ep.get("safety_violations") or 0) > 0 or ep.get("episode_id") in violated_ids)
        / count
    )
    rewards = [float(ep.get("reward", 0.0)) for ep in ep_list]
    steps = [float(ep.get("steps", 0.0)) for ep in ep_list]
    mean_reward, mean_steps = sum(rewards) / count, sum(steps) / count
    if metric_name == "success_rate":
        primary_val, interval = success_rate, _wilson95(hits, count)
    elif metric_name == "mean_reward":
        primary_val, interval = mean_reward, _normal95(rewards)
    else:
        custom = [
            float((ep.get("metrics") or {})[metric_name])
            for ep in ep_list
            if isinstance(ep.get("metrics"), dict) and metric_name in ep["metrics"]
        ]
        if not custom:
            raise ValueError(f"metric {metric_name!r} not present in episodes")
        primary_val, interval = sum(custom) / len(custom), _normal95(custom)
    all_sec = {
        "success_rate": success_rate,
        "violation_rate": violation_rate,
        "mean_reward": mean_reward,
        "mean_steps": mean_steps,
    }
    for ep in ep_list:
        for key, val in (ep.get("metrics") or {}).items():
            if key not in all_sec and isinstance(val, (int, float)) and not isinstance(val, bool):
                vals = [
                    float((item.get("metrics") or {})[key])
                    for item in ep_list
                    if isinstance(item.get("metrics"), dict) and key in item["metrics"]
                ]
                all_sec[key] = sum(vals) / len(vals)
    metrics = {
        "schema": METRICS_SCHEMA,
        "primary": {"name": metric_name, "value": primary_val},
        "secondary": {key: all_sec[key] for key in secondary_names if key in all_sec},
        "n": count,
        "not_judged": 0,
        "official": "success",
        "task": "success" if hits > 0 else "failure",
        "intervention": intervention,
    }
    if interval is not None:
        metrics["interval"] = interval
    return {"metrics": metrics, "svg": svg}


def write_evaluation(
    out_dir,
    episodes,
    safety=None,
    *,
    metric_name="success_rate",
    secondary_names=("violation_rate", "mean_reward"),
    trajectories=None,
    workspace_bounds=None,
):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    res = evaluate_rollout(
        episodes,
        safety,
        metric_name=metric_name,
        secondary_names=secondary_names,
        trajectories=trajectories,
        workspace_bounds=workspace_bounds,
    )
    (out / "metrics.json").write_text(json.dumps(res["metrics"], indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if res["svg"] is not None:
        (out / "trajectory.svg").write_text(res["svg"], encoding="utf-8")
    return res
