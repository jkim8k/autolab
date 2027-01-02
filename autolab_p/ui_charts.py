"""Zero-JS inline SVG charts for AutoLab Studio (Arm CI comparison & Problem progression).

INPUT : (arms dict, metric_label) | (problem dict, lang)
OUTPUT: Deterministic inline <svg> string (or empty-state HTML fragment)
PURITY: 100% pure function (zero pipeline, zero agent, zero I/O, zero JS)
MODULE_VERSION 1.0
"""

import math

from .ui_common import e, is_finite_num, num, tr

MODULE_VERSION = "1.0"


def _arm_ci(seeds):
    n = len(seeds)
    if n < 2:
        return None
    mean = sum(seeds) / n
    if not math.isfinite(mean):
        return None
    var = sum((v - mean) ** 2 for v in seeds) / (n - 1)
    if not math.isfinite(var):
        return None
    half = 1.96 * math.sqrt(max(0.0, var)) / math.sqrt(n)
    lo, hi = mean - half, mean + half
    return (lo, hi) if math.isfinite(lo) and math.isfinite(hi) else None


def arm_chart(arms, label, lang="en"):
    rows = [
        (
            name,
            float(arm["mean"]) if is_finite_num(arm.get("mean")) else None,
            [float(v) for v in (arm.get("values") or {}).values() if is_finite_num(v)],
        )
        for name, arm in arms.items()
    ]
    cis = {name: _arm_ci(seeds) for name, _, seeds in rows}
    vals = [v for _, m, seeds in rows for v in ([m] if m is not None else []) + seeds]
    for bounds in cis.values():
        if bounds:
            vals.extend(bounds)
    if not vals:
        return f'<p class="muted">{e(tr(lang, "chart_no_judged"))}</p>'
    lo, hi = min(0.0, min(vals)), max(vals)
    hi = 1.0 if lo >= 0 and hi <= 1 else (hi * 1.05 if hi > 0 and math.isfinite(hi * 1.05) else hi if hi > 0 else 0.0)
    hi = hi if hi > lo else lo + 1.0
    x0, height = 128, 30 + 44 * len(rows)

    def x_pos(val):
        span = hi - lo
        frac = (val / 2.0 - lo / 2.0) / (hi / 2.0 - lo / 2.0) if not math.isfinite(span) else (val - lo) / span
        return round(x0 + 340 * frac, 2)

    parts = [f'<svg class="chart" viewBox="0 0 620 {height}" role="img" aria-label="{e(label)}">']
    mid_t = (lo / 2.0 + hi / 2.0) if not math.isfinite(lo + hi) else (lo + hi) / 2.0
    for tick in (lo, mid_t, hi):
        tx = x_pos(tick)
        parts.append(
            f'<line class="grid-line" x1="{tx}" y1="6" x2="{tx}" y2="{height - 18}"/>'
            f'<text class="tick" x="{tx}" y="{height - 4}" text-anchor="middle">{num(tick, 2)}</text>'
        )
    best = max((m for _, m, _ in rows if m is not None), default=None)
    base = x_pos(max(lo, 0.0))
    for idx, (name, mean, seeds) in enumerate(rows):
        top = 10 + idx * 44
        parts.append(f'<text class="lbl" x="{x0 - 12}" y="{top + 18}" text-anchor="end">{e(name)}</text>')
        if mean is not None:
            lx, rx = sorted((base, x_pos(mean)))
            top_cls = " top" if mean == best else ""
            w = max(round(rx - lx, 2), 1)
            parts.append(
                f'<rect class="bar{top_cls}" x="{lx}" y="{top + 4}" width="{w}" height="18" rx="4">'
                f"<title>{e(name)} mean {num(mean)}</title></rect>"
                f'<text class="val" x="614" y="{top + 18}" text-anchor="end">{num(mean)}</text>'
            )
        if cis[name]:
            c_lo, c_hi = x_pos(cis[name][0]), x_pos(cis[name][1])
            parts.append(
                f'<line class="ci" x1="{c_lo}" y1="{top + 13}" x2="{c_hi}" y2="{top + 13}"/>'
                f'<line class="ci" x1="{c_lo}" y1="{top + 8}" x2="{c_lo}" y2="{top + 18}"/>'
                f'<line class="ci" x1="{c_hi}" y1="{top + 8}" x2="{c_hi}" y2="{top + 18}"/>'
            )
        for sv in seeds:
            parts.append(
                f'<circle class="dot" cx="{x_pos(sv)}" cy="{top + 13}" r="3.5">'
                f"<title>seed value {num(sv)}</title></circle>"
            )
    return "".join(parts) + f'<line class="zero" x1="{base}" y1="6" x2="{base}" y2="{height - 18}"/></svg>'


def _nice_axis_bounds(vals, metric_name, has_delta):
    """Auto-scale y-axis tightly to data [min, max] with clean padding so subtle trends remain legible."""
    m_low = str(metric_name or "").lower()
    lo_v, hi_v = min(vals), max(vals)
    unit_names = ("success_rate", "violation_rate", "accuracy", "pass_rate", "precision", "recall", "f1")
    is_unit = (
        not has_delta
        and (m_low in unit_names or m_low.endswith("_rate") or (0.0 <= lo_v and hi_v <= 1.0))
    )
    span = hi_v - lo_v
    if not math.isfinite(span):
        return lo_v, hi_v, (lo_v, lo_v / 2.0 + hi_v / 2.0, hi_v)
    if span < 1e-9:
        pad = 0.05 if is_unit else max(0.05, abs(hi_v) * 0.1)
        lo, hi = lo_v - pad, hi_v + pad
    else:
        pad = max(span * 0.22, 1e-4)
        lo, hi = lo_v - pad, hi_v + pad
    if is_unit:
        lo = max(0.0, lo)
        hi = min(1.0, hi)
        if hi - lo < 1e-4:
            lo, hi = max(0.0, lo_v - 0.02), min(1.0, hi_v + 0.02)
            if hi - lo < 1e-4:
                lo, hi = 0.0, 1.0
    if not (math.isfinite(lo) and math.isfinite(hi) and hi > lo):
        return lo_v, hi_v if hi_v > lo_v else lo_v + 1.0, (lo_v, lo_v / 2.0 + hi_v / 2.0, hi_v)
    return lo, hi, (lo, (lo + hi) / 2.0, hi)


def problem_trend_chart(prob, lang="en"):
    pts = [x for x in (prob.get("experiments") or []) if is_finite_num(x.get("score"))]
    if not pts:
        return f'<p class="muted">{e(tr(lang, "prob_trend_empty"))}</p>'
    vals = [float(p["score"]) for p in pts]
    lo, hi, ticks = _nice_axis_bounds(vals, prob.get("metric"), any(p.get("score_is_delta") for p in pts))
    w, h, pad_l, pad_r, pad_t, pad_b = 760, 225, 62, 34, 42, 36
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b

    def x_at(i):
        if len(pts) == 1:
            return round(pad_l + plot_w / 2.0, 1)
        return round(pad_l + 28 + (plot_w - 56) * i / (len(pts) - 1), 1)

    def y_at(v):
        span = hi - lo
        frac = (hi / 2.0 - v / 2.0) / (hi / 2.0 - lo / 2.0) if not math.isfinite(span) else (hi - v) / span
        return round(pad_t + plot_h * frac, 1)

    title_lbl = tr(lang, "prob_trend_title", metric=prob.get("metric") or "score")
    tick_digits = 3 if (hi - lo) < 0.08 else 2
    out = [f'<svg class="trend-svg" viewBox="0 0 {w} {h}" role="img" aria-label="{e(title_lbl)}">']
    for gv in ticks:
        gy = y_at(gv)
        out.append(
            f'<line class="grid-line" x1="{pad_l}" y1="{gy}" x2="{w - pad_r}" y2="{gy}"/>'
            f'<text class="tick" x="{pad_l - 8}" y="{gy + 4}" text-anchor="end">{num(gv, tick_digits)}</text>'
        )
    if lo < 0.0 < hi:
        zy = y_at(0.0)
        out.append(f'<line class="zero" x1="{pad_l}" y1="{zy}" x2="{w - pad_r}" y2="{zy}"/>')
    coords = [(x_at(i), y_at(float(p["score"])), p) for i, p in enumerate(pts)]
    if len(coords) >= 2:
        poly = " ".join(f"{x},{y}" for x, y, _ in coords)
        out.append(f'<polyline class="trend-line" points="{poly}"/>')
    n_pts = len(coords)
    stride = max(1, math.ceil(n_pts / 14))
    for idx, (x, y, p) in enumerate(coords):
        v = p.get("verdict")
        cls = "ok" if v in ("supported", "measured") else ("bad" if v == "not_supported" else "warn")
        if p.get("intervention_triggered"):
            cls = "warn"
        if p.get("is_champion"):
            out.append(f'<circle class="trend-halo" cx="{x}" cy="{y}" r="10"/>')
        sign = bool(p.get("score_is_delta"))
        val_txt = num(p["score"], 3, sign=sign)
        lbl_y = max(16.0, y - 16.0)
        show_lbl = (idx == 0) or (idx == n_pts - 1) or (idx % stride == 0) or bool(p.get("is_champion"))
        lbl_svg = (
            f'<text class="val" x="{x}" y="{lbl_y}" text-anchor="middle">{val_txt}</text>'
            f'<text class="tick" x="{x}" y="{h - 10}" text-anchor="middle">#{e(p["index"])}</text>'
        ) if show_lbl else ""
        out.append(
            f'<circle class="trend-pt {cls}" cx="{x}" cy="{y}" r="5.5">'
            f'<title>#{e(p["index"])} {e(p["exp_id"])}: {val_txt}</title></circle>'
            f"{lbl_svg}"
        )
    return "".join(out) + "</svg>"
