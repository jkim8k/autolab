"""Independent post-run 4-axis A/B/C/D handover evaluator.

Reads ONLY sealed finished records (observations.jsonl, room.jsonl, handover.jsonl, safety.json, trajectory.json)
and never trusts executor self-reports. Computes:
  - A_goal             : object settled inside bin on bin floor, separated from all jaws >= settle_s
  - B_collaboration    : giver hold -> bilateral overlap (>= min_overlap_samples) -> giver open & depart
                         -> unsupported receiver-only hold (>= min_receiver_hold_s, <= 3mm jaw narrowing)
                         -> receiver is last robot contact before A
  - C_physical_validity: zero floor drops, zero interpenetration, zero safety envelope violations
  - D_evidence         : closed trace, strictly monotonic timestamps, no sample gap > max_sample_gap_s, 0 errors

Writes abcd_report.json, autolab.metrics.v1 metrics.json (joint_abc_rate + Wilson 95% CI + intervention),
and zero-JS trajectory.svg.
"""

import html
import json
import math
import os
from collections import defaultdict
from pathlib import Path

ROBOT_RECEIVER = "table_arm"


def _wilson95(hits, n):
    if n <= 0:
        return None
    p, z = hits / n, 1.96
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return {"kind": "wilson95", "low": max(0.0, centre - half), "high": min(1.0, centre + half)}


def _speed(vel):
    return math.sqrt(sum(float(v) * float(v) for v in (vel or (0.0, 0.0, 0.0))))


def _render_svg(trajectories, workspace_bounds=None, width=480, height=320):
    eps = trajectories.get("episodes", []) if isinstance(trajectories, dict) else []
    pts = [p for ep in eps for p in (ep.get("points") or []) if len(p) >= 2]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if workspace_bounds and len(workspace_bounds.get("low", [])) >= 2:
        xs += [workspace_bounds["low"][0], workspace_bounds["high"][0]]
        ys += [workspace_bounds["low"][1], workspace_bounds["high"][1]]
    if not xs:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 320"><text x="240" y="160" text-anchor="middle">no points</text></svg>'
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    dx, dy, pad = (xmax - xmin) or 1.0, (ymax - ymin) or 1.0, 28
    sx = lambda x: round(pad + (width - 2 * pad) * (x - xmin) / dx, 2)       # noqa: E731
    sy = lambda y: round(height - pad - (height - 2 * pad) * (y - ymin) / dy, 2)  # noqa: E731
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="{html.escape("Heterogeneous handover trajectories", quote=True)}">',
             f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fafbfc"/>']
    if workspace_bounds and len(workspace_bounds.get("low", [])) >= 2:
        bx, by = sx(workspace_bounds["low"][0]), sy(workspace_bounds["high"][1])
        bw = max(1, round(sx(workspace_bounds["high"][0]) - bx, 2))
        bh = max(1, round(sy(workspace_bounds["low"][1]) - by, 2))
        parts.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" fill="none" '
                     'stroke="#a3231b" stroke-dasharray="4 3" stroke-width="1.2"/>')
    for ep in eps:
        epts = [p for p in (ep.get("points") or []) if len(p) >= 2]
        if not epts:
            continue
        stroke = "#a3231b" if ep.get("violated") else ("#0f6b35" if ep.get("success") else "#2f6fde")
        coords = " ".join(f"{sx(p[0])},{sy(p[1])}" for p in epts)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="{stroke}" stroke-width="1.8" opacity="0.85"/>')
    parts.append("</svg>")
    return "".join(parts)


# SWAP POINT: Customize evaluate_episode_abcd() to add or tighten independent post-run grading axes.
def evaluate_episode_abcd(episode_id, frames, *, violated_eps, contract):
    """Independently score A_goal, B_collaboration, C_physical_validity, and D_evidence from sealed frames."""
    settle_s = float(contract.get("settle_s", 0.15))
    min_overlap = int(contract.get("min_overlap_samples", 3))
    min_hold_s = float(contract.get("min_receiver_hold_s", 0.20))
    max_narrow = float(contract.get("max_jaw_narrowing_m", 0.003))
    max_gap_s = float(contract.get("max_sample_gap_s", 0.10))
    max_spd = float(contract.get("max_settle_speed_mps", 0.02))

    # Axis D: Evidence integrity
    d_reasons = []
    if len(frames) < 2:
        d_reasons.append("insufficient_frames")
    if frames and not frames[-1].get("closed"):
        d_reasons.append("unclosed_trace")
    if any(f.get("observer_error") for f in frames):
        d_reasons.append("observer_error")
    for prev, cur in zip(frames, frames[1:]):
        dt = float(cur["t_s"]) - float(prev["t_s"])
        if dt <= 0:
            d_reasons.append("non_monotonic_timestamp")
            break
        if dt > max_gap_s + 1e-6:
            d_reasons.append("sample_gap_exceeded")
            break
    d_ok = not d_reasons

    # Axis A: Goal satisfaction (settled inside bin on bin floor, free of all robot jaws)
    a_reasons = []
    settle_start = None
    for f in reversed(frames):
        if (f.get("obj_in_bin") and f.get("obj_on_bin_floor") and not f.get("giver_contact")
                and not f.get("receiver_contact") and _speed(f.get("obj_vel")) <= max_spd):
            settle_start = f["t_s"]
        else:
            break
    settle_dur = (float(frames[-1]["t_s"]) - float(settle_start)) if (frames and settle_start is not None) else 0.0
    if settle_start is None:
        a_reasons.append("object_not_settled_in_bin")
    elif settle_dur + 1e-6 < settle_s:
        a_reasons.append(f"settle_duration_short:{settle_dur:.3f}s")
    a_ok = not a_reasons

    # Axis B: Position-independent collaboration proof
    b_reasons = []
    giver_held = any(f.get("giver_contact") and f.get("giver_closed") for f in frames)
    if not giver_held:
        b_reasons.append("no_giver_hold")
    overlap_idx = [i for i, f in enumerate(frames) if f.get("bilateral_overlap")]
    overlap_count = len(overlap_idx)
    if overlap_count < min_overlap:
        b_reasons.append(f"insufficient_bilateral_overlap:{overlap_count}")

    receiver_hold_s = 0.0
    jaw_narrowing_m = 0.0
    depart_seen = False
    if overlap_idx:
        last_ov = overlap_idx[-1]
        ready_gap = float(frames[last_ov].get("receiver_jaw_gap_m", 0.0))
        post = frames[last_ov + 1:]
        depart_pos = next((i for i, f in enumerate(post) if not f.get("giver_contact") and not f.get("giver_closed")), None)
        if depart_pos is None:
            b_reasons.append("giver_never_departed")
        else:
            depart_seen = True
            hold_frames = []
            for f in post[depart_pos:]:
                if (f.get("receiver_contact") and f.get("receiver_closed")
                        and not f.get("giver_contact") and not f.get("obj_support_contact")):
                    hold_frames.append(f)
                elif hold_frames:
                    break
            if len(hold_frames) >= 2:
                receiver_hold_s = float(hold_frames[-1]["t_s"]) - float(hold_frames[0]["t_s"])
                min_gap = min(float(f.get("receiver_jaw_gap_m", ready_gap)) for f in hold_frames)
                jaw_narrowing_m = max(0.0, ready_gap - min_gap)
            if receiver_hold_s + 1e-6 < min_hold_s:
                b_reasons.append(f"receiver_only_hold_short:{receiver_hold_s:.3f}s")
            if jaw_narrowing_m > max_narrow + 1e-9:
                b_reasons.append(f"receiver_jaw_narrowing_slip:{jaw_narrowing_m:.4f}m")
    last_contact = frames[-1].get("last_robot_contact") if frames else None
    if last_contact != ROBOT_RECEIVER:
        b_reasons.append(f"last_contact_not_receiver:{last_contact}")
    b_ok = not b_reasons

    # Axis C: Physical validity
    c_reasons = []
    if any(f.get("obj_on_floor_drop") for f in frames):
        c_reasons.append("object_dropped_on_floor")
    if any(f.get("interpenetration") for f in frames):
        c_reasons.append("interpenetration_detected")
    if episode_id in violated_eps:
        c_reasons.append("safety_envelope_violation")
    c_ok = not c_reasons

    return {
        "episode_id": episode_id,
        "A_goal": "success" if a_ok else "failure",
        "B_collaboration": "success" if b_ok else "failure",
        "C_physical_validity": "success" if c_ok else "failure",
        "D_evidence": "success" if d_ok else "failure",
        "joint_abcd": a_ok and b_ok and c_ok and d_ok,
        "overlap_samples": overlap_count,
        "giver_departed": depart_seen,
        "receiver_hold_s": round(receiver_hold_s, 4),
        "jaw_narrowing_m": round(jaw_narrowing_m, 5),
        "settle_s": round(settle_dur, 4),
        "reasons": {"A": a_reasons, "B": b_reasons, "C": c_reasons, "D": d_reasons},
    }


def main():
    cfg_path = Path(os.environ["AUTOLAB_CONFIG"])
    job = cfg_path.parent
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    out = Path(os.environ["AUTOLAB_OUTPUT"])
    out.mkdir(parents=True, exist_ok=True)
    inp = job / (cfg.get("inputs") or "inputs")
    contract = json.loads((job / "data/spec.json").read_text(encoding="utf-8"))
    min_eps = int(contract.get("min_episodes", 1))

    saf = json.loads((inp / "safety.json").read_text(encoding="utf-8"))
    traj = json.loads((inp / "trajectory.json").read_text(encoding="utf-8"))
    violated_eps = set(saf.get("violated_episodes") or [])

    by_ep = defaultdict(list)
    for line in (inp / "observations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            by_ep[row["episode_id"]].append(row)

    ep_reports = [evaluate_episode_abcd(eid, by_ep[eid], violated_eps=violated_eps, contract=contract)
                  for eid in sorted(by_ep)]
    n = len(ep_reports)
    joint_hits = sum(1 for r in ep_reports if r["joint_abcd"])
    a_hits = sum(1 for r in ep_reports if r["A_goal"] == "success")
    b_hits = sum(1 for r in ep_reports if r["B_collaboration"] == "success")
    c_hits = sum(1 for r in ep_reports if r["C_physical_validity"] == "success")
    d_hits = sum(1 for r in ep_reports if r["D_evidence"] == "success")
    ov_hits = sum(1 for r in ep_reports if r["overlap_samples"] >= int(contract.get("min_overlap_samples", 3)))

    joint_rate = (joint_hits / n) if n else 0.0
    evaluator_name = cfg.get("evaluator", "strict_abcd")
    intervention = saf.get("intervention", "not_triggered")
    report = {
        "schema": "autolab_p.handover_abcd_report.v1",
        "evaluator": evaluator_name,
        "contract": contract,
        "summary": {
            "n": n, "joint_abc_rate": joint_rate,
            "goal_rate": (a_hits / n) if n else 0.0,
            "collab_rate": (b_hits / n) if n else 0.0,
            "validity_rate": (c_hits / n) if n else 0.0,
            "evidence_rate": (d_hits / n) if n else 0.0,
            "overlap_rate": (ov_hits / n) if n else 0.0,
            "intervention": intervention,
        },
        "episodes": ep_reports,
    }
    (out / "abcd_report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "joint_abc_rate", "value": joint_rate},
        "secondary": {
            "goal_rate": report["summary"]["goal_rate"],
            "collab_rate": report["summary"]["collab_rate"],
            "validity_rate": report["summary"]["validity_rate"],
            "evidence_rate": report["summary"]["evidence_rate"],
            "overlap_rate": report["summary"]["overlap_rate"],
        },
        "n": n,
        "not_judged": 0 if n >= min_eps else max(1, min_eps - n),
        **({"interval": _wilson95(joint_hits, n)} if n > 0 else {}),
        "official": "success" if n >= min_eps else "not_judged",
        "task": "success" if (n > 0 and (a_hits if evaluator_name == "goal_only" else joint_hits) > 0) else "failure",
        "intervention": intervention,
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    bounds = (saf.get("envelope") or {}).get("workspace_bounds")
    (out / "trajectory.svg").write_text(_render_svg(traj, workspace_bounds=bounds), encoding="utf-8")


if __name__ == "__main__":
    main()
