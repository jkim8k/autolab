"""Rollout artifact recording, statistical evaluation to autolab.metrics.v1, and zero-JS SVG trajectory plots.

MODULE_VERSION 1.0 (RolloutRecorder, evaluate_rollout with Wilson/normal 95% CIs, render_trajectory_svg)
"""

import html, json, math
from pathlib import Path
from .safety import INTERVENTION_STATES, SAFETY_SCHEMA

MODULE_VERSION = "1.0"
TRAJECTORY_SCHEMA, METRICS_SCHEMA = "autolab_p.trajectory.v1", "autolab.metrics.v1"

class RolloutRecorder:
    def __init__(self, out_dir, *, env_pin=None, env_digest=None, safety_monitor=None):
        self.out_dir, self.env_pin, self.env_digest, self.safety_monitor = Path(out_dir), env_pin, env_digest, safety_monitor
        self.episodes, self.trajectories = [], []

    def record_episode(self, episode_id, *, success, reward=0.0, steps=0, metrics=None, trajectory=None, safety_violations=0, info=None):
        entry = {"episode_id": episode_id, "success": bool(success), "reward": float(reward), "steps": int(steps),
                 "safety_violations": int(safety_violations), **({"metrics": dict(metrics)} if metrics else {}),
                 **({"info": dict(info)} if info else {})}
        self.episodes.append(entry)
        if trajectory is not None:
            self.trajectories.append({"episode_id": episode_id, "success": bool(success), "violated": int(safety_violations) > 0,
                                      "points": [[float(p[0]), float(p[1])] for p in trajectory if len(p) >= 2]})
        return entry

    def write(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        ep_path, saf_path, traj_path = self.out_dir / "episodes.jsonl", self.out_dir / "safety.json", self.out_dir / "trajectory.json"
        ep_lines = [json.dumps(e, sort_keys=True, separators=(",", ":")) for e in self.episodes]
        ep_path.write_text("\n".join(ep_lines) + ("\n" if ep_lines else ""), encoding="utf-8")
        safety_doc = (self.safety_monitor.to_dict() if self.safety_monitor is not None else {
            "schema": SAFETY_SCHEMA, "armed": False, "envelope": {}, "intervention": "not_triggered",
            "steps_checked": 0, "violation_count": 0, "violated_episodes": [], "violations": [], "observations": []})
        saf_path.write_text(json.dumps(safety_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        traj_path.write_text(json.dumps({"schema": TRAJECTORY_SCHEMA, "env_pin": self.env_pin, "env_digest": self.env_digest,
                                         "episodes": self.trajectories}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return {"episodes": str(ep_path), "safety": str(saf_path), "trajectory": str(traj_path),
                "episode_count": len(self.episodes), "intervention": safety_doc["intervention"]}

def _load_episodes(src):
    return [json.loads(l) for l in Path(src).read_text(encoding="utf-8").splitlines() if l.strip()] if isinstance(src, (str, Path)) else list(src or [])

def _load_safety(src):
    return {} if src is None else json.loads(Path(src).read_text(encoding="utf-8")) if isinstance(src, (str, Path)) else dict(src)

def _wilson95(hits, n):
    if n <= 0: return None
    p, z = hits / n, 1.96
    denom = 1.0 + z * z / n
    c, h = (p + z * z / (2 * n)) / denom, z * math.sqrt(p * (1.0 - p) / n + z * z / (4 * n * n)) / denom
    return {"kind": "wilson95", "low": max(0.0, c - h), "high": min(1.0, c + h)}

def _normal95(values):
    n = len(values)
    if n < 2: return None
    mean = sum(values) / n
    h = 1.96 * math.sqrt(max(0.0, sum((v - mean) ** 2 for v in values) / (n - 1))) / math.sqrt(n)
    return {"kind": "normal95", "low": mean - h, "high": mean + h}

def render_trajectory_svg(trajectories, *, workspace_bounds=None, title="Rollout trajectories", width=480, height=320):
    eps = trajectories.get("episodes", []) if isinstance(trajectories, dict) else list(trajectories or [])
    pts = [p for ep in eps for p in ep.get("points") or [] if len(p) >= 2]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    has_wb = bool(workspace_bounds and len(workspace_bounds.get("low", [])) >= 2 and len(workspace_bounds.get("high", [])) >= 2)
    if has_wb:
        xs += [workspace_bounds["low"][0], workspace_bounds["high"][0]]
        ys += [workspace_bounds["low"][1], workspace_bounds["high"][1]]
    hdr = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title, quote=True)}">'
    if not xs:
        return f'{hdr}<text x="{width // 2}" y="{height // 2}" text-anchor="middle" fill="#5b6475">no trajectory points</text></svg>'
    xmin, ymin, dx, dy, pad = min(xs), min(ys), (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0, 28
    sx = lambda x: round(pad + (width - 2 * pad) * (x - xmin) / dx, 2)
    sy = lambda y: round(height - pad - (height - 2 * pad) * (y - ymin) / dy, 2)
    parts = [hdr, f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fafbfc"/>']
    if has_wb:
        bx, by = sx(workspace_bounds["low"][0]), sy(workspace_bounds["high"][1])
        parts.append(f'<rect x="{bx}" y="{by}" width="{max(round(sx(workspace_bounds["high"][0]) - bx, 2), 1)}" '
                     f'height="{max(round(sy(workspace_bounds["low"][1]) - by, 2), 1)}" fill="none" stroke="#a3231b" stroke-dasharray="4 3" stroke-width="1.2"/>')
    for ep in eps:
        ep_pts = [p for p in ep.get("points") or [] if len(p) >= 2]
        if not ep_pts: continue
        stroke = "#a3231b" if ep.get("violated") else ("#0f6b35" if ep.get("success") else "#2f6fde")
        parts.append(f'<polyline points="{" ".join(f"{sx(p[0])},{sy(p[1])}" for p in ep_pts)}" fill="none" stroke="{stroke}" stroke-width="1.8" opacity="0.85"/>'
                     f'<circle cx="{sx(ep_pts[0][0])}" cy="{sy(ep_pts[0][1])}" r="3" fill="#5b6475"/>'
                     f'<circle cx="{sx(ep_pts[-1][0])}" cy="{sy(ep_pts[-1][1])}" r="3.5" fill="{stroke}"/>')
    return "".join(parts) + "</svg>"

def evaluate_rollout(episodes, safety=None, *, metric_name="success_rate", secondary_names=("violation_rate", "mean_reward"),
                     trajectories=None, workspace_bounds=None):
    ep_list, saf = _load_episodes(episodes), _load_safety(safety)
    n, intervention = len(ep_list), saf.get("intervention", "not_triggered")
    if intervention not in INTERVENTION_STATES:
        raise ValueError(f"invalid intervention state: {intervention!r}")
    svg = render_trajectory_svg(trajectories, workspace_bounds=workspace_bounds) if trajectories is not None else None
    if n == 0:
        return {"metrics": {"schema": METRICS_SCHEMA, "primary": {"name": metric_name, "value": 0.0}, "secondary": {k: 0.0 for k in secondary_names},
                            "n": 0, "not_judged": 1, "official": "not_judged", "task": "unknown", "intervention": intervention}, "svg": svg}
    hits, v_eps = sum(1 for e in ep_list if e.get("success")), set(saf.get("violated_episodes") or [])
    success_rate = hits / n
    violation_rate = sum(1 for e in ep_list if (e.get("safety_violations") or 0) > 0 or e.get("episode_id") in v_eps) / n
    rewards, steps = [float(e.get("reward", 0.0)) for e in ep_list], [float(e.get("steps", 0.0)) for e in ep_list]
    mean_reward, mean_steps = sum(rewards) / n, sum(steps) / n
    if metric_name == "success_rate":
        primary_val, interval = success_rate, _wilson95(hits, n)
    elif metric_name == "mean_reward":
        primary_val, interval = mean_reward, _normal95(rewards)
    else:
        custom = [float((e.get("metrics") or {})[metric_name]) for e in ep_list if isinstance(e.get("metrics"), dict) and metric_name in e["metrics"]]
        if not custom:
            raise ValueError(f"metric {metric_name!r} not present in episodes")
        primary_val, interval = sum(custom) / len(custom), _normal95(custom)
    all_sec = {"success_rate": success_rate, "violation_rate": violation_rate, "mean_reward": mean_reward, "mean_steps": mean_steps}
    for e in ep_list:
        for k, v in (e.get("metrics") or {}).items():
            if k not in all_sec and isinstance(v, (int, float)) and not isinstance(v, bool):
                vals = [float((x.get("metrics") or {})[k]) for x in ep_list if isinstance(x.get("metrics"), dict) and k in x["metrics"]]
                all_sec[k] = sum(vals) / len(vals)
    metrics = {"schema": METRICS_SCHEMA, "primary": {"name": metric_name, "value": primary_val},
               "secondary": {k: all_sec[k] for k in secondary_names if k in all_sec}, "n": n, "not_judged": 0,
               **({"interval": interval} if interval is not None else {}), "official": "success", "task": "success", "intervention": intervention}
    return {"metrics": metrics, "svg": svg}

def write_evaluation(out_dir, episodes, safety=None, *, metric_name="success_rate",
                     secondary_names=("violation_rate", "mean_reward"), trajectories=None, workspace_bounds=None):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    res = evaluate_rollout(episodes, safety, metric_name=metric_name, secondary_names=secondary_names,
                           trajectories=trajectories, workspace_bounds=workspace_bounds)
    (out / "metrics.json").write_text(json.dumps(res["metrics"], indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if res["svg"] is not None:
        (out / "trajectory.svg").write_text(res["svg"], encoding="utf-8")
    return res
