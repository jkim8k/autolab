"""Pure sanitized local report exporter (Markdown, CSV, JSON) for experiments (A08, ZERO I/O).

INPUT : ViewData dict from ui_loader.load_exp (or pipeline review/trace/status)
OUTPUT: Sanitized report dict (autolab.report.v1) + Markdown / CSV / JSON renderings
GUARDS: Strips absolute host paths, secrets/API tokens, and gold/expect/full_test keys by default
MODULE_VERSION 1.0 (1.0: sanitized MD/CSV/JSON report export shared across Studio /exp/<id>/report and CLI)
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from typing import Any

MODULE_VERSION = "1.0"
REPORT_SCHEMA = "autolab.report.v1"

_FORBIDDEN_KEYS = frozenset({
    "gold", "expect", "expected", "answer", "full_test", "gt_split", "gt_obstacle_center",
    "privileged_state", "sim_handle", "api_key", "secret", "token", "password", "authorization",
    "private_key", "access_token", "refresh_token",
})
_SECRET_RES = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\b(?:AKIA[0-9A-Z]{16}|xox[bp]-[A-Za-z0-9-]{16,}|hf_[A-Za-z0-9]{20,})\b"),
    re.compile(r"(?i)\b(?:api_key|secret|password|token)\s*[=:]\s*['\"]?[^\s'\",;]{6,}['\"]?"),
)
_ABS_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])/(?:home|media|var|tmp|Users|root|etc|opt|srv|mnt|private)/[^\s\"'`<>|,;)\]}]+"
    r"|[A-Za-z]:\\[^\s\"'`<>|,;)\]}]+)"
)


def sanitize_text(text: Any) -> str:
    """Redact secrets and absolute host filesystem paths from free text."""
    s = "" if text is None else str(text)
    for pat in _SECRET_RES:
        s = pat.sub("<redacted-secret>", s)
    s = _ABS_PATH_RE.sub("<path-redacted>", s)
    return s


def sanitize_value(val: Any) -> Any:
    """Recursively strip forbidden keys and redact secrets / absolute paths."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        return sanitize_text(val)
    if isinstance(val, (list, tuple)):
        return [sanitize_value(v) for v in val]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            if str(k).lower() in _FORBIDDEN_KEYS:
                continue
            out[str(k)] = sanitize_value(v)
        return out
    return sanitize_text(val)


def build_exp_report(data: dict[str, Any]) -> dict[str, Any]:
    """Build a sanitized autolab.report.v1 payload from loaded experiment ViewData."""
    exp_id = str(data.get("exp_id") or "")
    status = data.get("status") or {}
    compared = data.get("compare") or {}
    traced = data.get("trace") or {}
    rev = data.get("review") or {}
    ov = data.get("overview") or {}
    saved = data.get("saved_overview") or {}
    parent = data.get("problem") or {}
    dd = data.get("drilldown") or {}
    decs = data.get("decisions") or []

    run_ids = [str(r.get("run_id")) for r in (traced.get("runs") or []) if r.get("run_id")]
    metric_rows = []
    for row in (rev.get("metrics") or ()):
        metric_rows.append({
            "key": row.get("key"),
            "primary": bool(row.get("primary")),
            "direction": row.get("direction"),
            "unit": row.get("unit"),
            "baseline": row.get("baseline"),
            "candidate": row.get("candidate"),
            "delta": row.get("delta"),
            "relative_delta": row.get("relative_delta"),
            "relative_delta_note": row.get("relative_delta_note"),
            "outcome_label": row.get("outcome_label"),
            "symbol": row.get("symbol"),
            "constraint_violations": row.get("constraint_violations") or [],
        })

    limitations: list[str] = []
    tier = compared.get("tier") or status.get("tier")
    if tier and tier != "real":
        limitations.append(f"evidence_tier={tier} (not a production real-tier claim)")
    if rev.get("isolation_unverified", True):
        limitations.append(f"isolation={rev.get('isolation') or 'unverified_host'} (host isolation unverified)")
    if rev.get("sample_mismatch"):
        limitations.append("sample_mismatch: comparison withheld as inconclusive")
    if rev.get("incomplete"):
        limitations.append("incomplete_outcomes: some planned runs had infra_error or pending status")
    if dd.get("incomplete_aggregation"):
        limitations.append("incomplete_aggregation: " + "; ".join(dd.get("incomplete_reasons") or ()))
    for prob_msg in compared.get("problems") or ():
        limitations.append(str(prob_msg))

    raw_report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "question": {
            "problem_id": parent.get("problem_id"),
            "problem_title": parent.get("title"),
            "hypothesis": traced.get("hypothesis") or "",
            "description": traced.get("description") or "",
        },
        "changes": {
            "specs": traced.get("specs") or {},
            "design": traced.get("design") or {},
            "overview_summary": ov.get("summary") or "",
            "comparison_note": ov.get("comparison") or "",
            "findings": ov.get("findings") or "",
            "next_steps": ov.get("next_steps") or "",
            "code_diff": (saved.get("code_diff") or "")[:16000],
        },
        "metrics": {
            "verdict": compared.get("verdict"),
            "review_verdict": rev.get("verdict"),
            "evaluation_mode": rev.get("evaluation_mode") or "pre_registered",
            "primary": rev.get("primary"),
            "rows": metric_rows,
            "arms": compared.get("arms") or {},
            "delta": compared.get("delta") or {},
            "item_intervals": compared.get("item_intervals") or {},
            "constraint_violations": rev.get("constraint_violations") or [],
            "total_evaluated": int(dd.get("total_evaluated") or 0),
            "total_failures": int(dd.get("total_failures") or 0),
        },
        "limitations": {
            "evidence_tier": tier,
            "isolation": rev.get("isolation") or "unverified_host",
            "isolation_unverified": bool(rev.get("isolation_unverified", True)),
            "comparable": rev.get("comparable", True),
            "comparability_issues": rev.get("comparability_issues") or [],
            "sample_mismatch": bool(rev.get("sample_mismatch")),
            "incomplete_aggregation": bool(dd.get("incomplete_aggregation")),
            "incomplete_reasons": dd.get("incomplete_reasons") or [],
            "prior_hold_conditions": rev.get("prior_hold_conditions") or [],
            "notes": limitations,
        },
        "evidence": {
            "exp_id": exp_id,
            "plan_digest": status.get("plan_digest"),
            "review_id": rev.get("review_id"),
            "run_ids": run_ids,
            "evidence_refs": rev.get("evidence_refs") or [],
            "decisions": [
                {
                    "decision_id": d.get("decision_id"),
                    "action": d.get("action"),
                    "target_pin": d.get("target_pin"),
                    "previous_baseline": d.get("previous_baseline"),
                    "new_baseline": d.get("new_baseline"),
                    "reason": d.get("reason"),
                    "conditions": d.get("conditions") or [],
                    "actor": d.get("actor"),
                }
                for d in decs
                if not d.get("exp_id") or d.get("exp_id") == exp_id
            ],
        },
    }
    return sanitize_value(raw_report)


def render_report_md(report: dict[str, Any], lang: str = "en") -> str:
    """Render sanitized autolab.report.v1 to clean Markdown."""
    ko = lang == "ko"
    q = report.get("question") or {}
    ch = report.get("changes") or {}
    m = report.get("metrics") or {}
    lim = report.get("limitations") or {}
    ev = report.get("evidence") or {}
    lines = [
        f"# {'실험 보고서' if ko else 'Experiment Report'}: `{ev.get('exp_id') or '-'}`",
        "",
        f"## 1. {'연구 질문' if ko else 'Question'}",
        f"- **{'문제' if ko else 'Problem'}**: {q.get('problem_title') or q.get('problem_id') or '-'}",
        f"- **{'가설' if ko else 'Hypothesis'}**: {q.get('hypothesis') or '-'}",
    ]
    if q.get("description"):
        lines.append(f"- **{'설명' if ko else 'Description'}**: {q['description']}")
    lines += [
        "",
        f"## 2. {'변경점' if ko else 'Changes'}",
        f"- **{'스펙' if ko else 'Specs'}**: `{json.dumps(ch.get('specs') or {}, sort_keys=True)}`",
    ]
    if ch.get("overview_summary"):
        lines.append(f"- **{'요약' if ko else 'Summary'}**: {ch['overview_summary']}")
    if ch.get("code_diff"):
        lines += ["", "```diff", str(ch["code_diff"]).strip(), "```"]
    lines += [
        "",
        f"## 3. {'수치 및 비교' if ko else 'Metrics & Comparison'}",
        f"- **{'판정' if ko else 'Verdict'}**: `{m.get('verdict')}` "
        f"(review: `{m.get('review_verdict')}`, mode: `{m.get('evaluation_mode')}`)",
        f"- **{'전량 집계' if ko else 'Full aggregation'}**: "
        f"evaluated={m.get('total_evaluated', 0)}, failures={m.get('total_failures', 0)}",
        "",
        "| Metric | Direction | Baseline | Candidate | Delta | Relative | Outcome |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in m.get("rows") or ():
        rel = row.get("relative_delta_note") or (
            f"{row['relative_delta']:+.4%}" if isinstance(row.get("relative_delta"), (int, float)) else "-"
        )
        lines.append(
            f"| `{row.get('key')}` | `{row.get('direction')}` | {row.get('baseline')} | "
            f"{row.get('candidate')} | {row.get('delta')} | {rel} | "
            f"{row.get('outcome_label')} ({row.get('symbol')}) |"
        )
    if m.get("constraint_violations"):
        lines += ["", f"### {'제약 위반' if ko else 'Constraint Violations'}"]
        for v in m["constraint_violations"]:
            lines.append(f"- `{v.get('metric')}` {v.get('kind')}={v.get('limit')} (observed={v.get('observed')})")
    lines += ["", f"## 4. {'제한점' if ko else 'Limitations'}"]
    for note in (lim.get("notes") or ()):
        lines.append(f"- {note}")
    if not (lim.get("notes") or ()):
        lines.append(f"- {'특이 제한 없음' if ko else 'None recorded'}")
    lines += [
        "",
        f"## 5. {'판단 근거' if ko else 'Evidence & Decisions'}",
        f"- **exp_id**: `{ev.get('exp_id')}`",
        f"- **plan_digest**: `{ev.get('plan_digest')}`",
        f"- **review_id**: `{ev.get('review_id')}`",
        f"- **run_ids**: {', '.join(f'`{r}`' for r in (ev.get('run_ids') or ())) or '-'}",
    ]
    for dec in ev.get("decisions") or ():
        lines.append(
            f"- **Decision `{dec.get('decision_id')}`**: `{dec.get('action')}` `{dec.get('target_pin') or '-'}` "
            f"({dec.get('previous_baseline')} -> {dec.get('new_baseline')}) — {dec.get('reason')}"
        )
    return "\n".join(lines) + "\n"


def _csv_cell(val: Any) -> Any:
    """Neutralize spreadsheet formula injection while preserving finite numeric cells."""
    if val is None or isinstance(val, bool):
        return "" if val is None else str(val)
    if isinstance(val, (int, float)):
        return val if math.isfinite(val) else str(val)
    s = str(val)
    if not s:
        return s
    if s[0] in ("\t", "\r") or s.lstrip(" \t\r").startswith(("=", "+", "-", "@")):
        return "'" + s
    return s


def render_report_csv(report: dict[str, Any]) -> str:
    """Render sanitized autolab.report.v1 metric & evidence rows to CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)

    def _row(*cells: Any) -> None:
        writer.writerow([_csv_cell(c) for c in cells])

    _row("section", "key", "baseline", "candidate", "delta", "relative_delta", "direction", "outcome", "note")
    ev = report.get("evidence") or {}
    m = report.get("metrics") or {}
    lim = report.get("limitations") or {}
    _row("meta", "exp_id", "", "", "", "", "", str(m.get("verdict") or ""), str(ev.get("exp_id") or ""))
    _row(
        "meta", "review_verdict", "", "", "", "", "",
        str(m.get("review_verdict") or ""), str(ev.get("review_id") or ""),
    )
    _row(
        "meta", "review_id", "", "", "", "", "",
        str(m.get("evaluation_mode") or ""), str(ev.get("review_id") or ""),
    )
    _row(
        "meta", "isolation", "", "", "", "", "",
        "unverified" if lim.get("isolation_unverified") else "verified", str(lim.get("isolation") or ""),
    )
    for row in m.get("rows") or ():
        rel = row.get("relative_delta_note") if row.get("relative_delta") is None else row.get("relative_delta")
        _row(
            "metric", row.get("key"), row.get("baseline"), row.get("candidate"),
            row.get("delta"), rel, row.get("direction"), row.get("outcome_label"),
            "; ".join(f"{v.get('kind')}={v.get('limit')}" for v in (row.get("constraint_violations") or ())),
        )
    for note in lim.get("notes") or ():
        _row("limitation", "note", "", "", "", "", "", "", note)
    return buf.getvalue()


def render_report_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
