"""AutoLab Studio v5.0 Chimera read-only view loader, pure HTML renderer & CSP-safe report handler.

INPUT : (home, optional tournament_id, lang, prop)
OUTPUT: (title, body_html, crumbs, "chimera") or JSON API dict or (mime, bytes, headers)
GUARDS: ZERO SQLite, ZERO autolab_p imports, ZERO <script>, ZERO inline style=, strict html.escape
MODULE_VERSION 1.3
"""

from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from autolab import envelope as envelope_module

from . import brief, collect, compete, components, guards, ops, recombine, store

MODULE_VERSION = "1.3"
_SAFE_EXP_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_LANGS = ("en", "ko")

_T: dict[str, dict[str, str]] = {
    "en": {
        "title": "Chimera Recombination Lab", "detail_title": "Tournament · {tid}",
        "m_sources": "Sources", "m_sources_sub": "Pinned repositories & snapshots",
        "m_components": "Components", "m_components_sub": "{slots} slot(s) registered",
        "m_combos": "Combinations", "m_combos_sub": "Multi-parent staged candidates",
        "m_tours": "Tournaments", "m_tours_sub": "Fair dev-only evaluations",
        "sec_tours": "Competition Tournaments", "sec_combos": "Recombined Candidate Registry",
        "sec_parts": "Slot Components & Collected Sources ({c} components · {s} sources)",
        "sec_winner": "Winning Combination", "sec_leaderboard": "Fair Dev Leaderboard",
        "sec_ablation": "Component Marginal Contribution", "sec_reports": "Export Reports & Verification",
        "sec_trace": "Causal Message Chain Verification", "empty_title": "No Chimera Lineage Recorded Yet",
        "empty_p1": (
            "Collect external ideas, decompose reusable slot components, recombine declaratively, "
            "and run fair dev-only competitions."
        ),
        "empty_p2": "Run the offline 2x2 Hybrid Demo in one command to populate this view:",
        "warn_title": "Corrupt or unreadable Chimera records isolated ({n})",
        "col_tid": "Tournament", "col_strategy": "Strategy", "col_bm": "Benchmark",
        "col_winner": "Winner", "col_adopt": "Adoption Gate", "col_action": "Inspect",
        "col_combo": "Combination", "col_parts": "Composed From", "col_pipeline": "Pipeline Flow",
        "col_licenses": "Licenses",
        "col_exec": "Executor Pin", "col_slot": "Slot", "col_pin": "Component Pin",
        "col_source": "Source", "col_entry": "Entrypoint", "col_ref": "Version Ref",
        "col_files": "Files", "col_rank": "Rank", "col_score": "Primary Score",
        "col_delta": "Delta vs Baseline", "col_constraints": "Constraints",
        "col_verdict": "Verdict", "col_exp": "Experiment", "col_mean_delta": "Mean Delta",
        "col_pairs": "Matched Pairs", "col_win_rate": "Win Rate", "col_secondary": "Secondary Deltas",
        "col_status": "Status", "adopt_yes": "Eligible for Adopt", "adopt_no": "Not Eligible",
        "sec_untried": "Untried Combinations ({n} shown of {total})",
        "sec_untried_all": "Untried Combinations ({n} remaining)",
        "col_idx": "#", "col_untried_combo": "Ordered Slot Combination",
        "untried_note": (
            "Ordered by pipeline slot sequence; ready for autolab-chimera recombine or compete."
        ),
        "no_winner": "No adoptable winner met all evaluation criteria.",
        "cert_next": "Next External Certification Command", "btn_detail": "Open →", "btn_exp": "View run",
        "btn_html": "HTML Report", "btn_csv": "Download CSV", "btn_json": "Download JSON",
        "yes": "Pass", "no": "Fail", "none": "None recorded",
        "s_grid": "Full Grid", "s_tournament": "Tournament", "s_ablation": "Ablation",
        "v_improved": "Improved", "v_regressed": "Regressed", "v_tied": "Tied",
        "v_constraint_violated": "Constraint Violated", "v_supported": "Passed",
        "v_not_supported": "Not Supported", "v_measured": "Measured",
        "v_inconclusive": "Inconclusive", "v_not_judged": "Not Judged",
        "ab_ok": "Measured", "ab_insuff": "Insufficient Pairs", "tr_ok": "Chain Verified",
        "tr_fail": "Verification Issue", "tr_meta": "Trace {tid} · {n} envelope(s)",
        "demo_comment": "# Then refresh this page to inspect leaderboard & ablation deltas",
        "crumb_chimera": "Chimera", "footer_api": "JSON API",
    },
    "ko": {
        "title": "키메라 재조합 연구실", "detail_title": "토너먼트 · {tid}",
        "m_sources": "수집 출처", "m_sources_sub": "고정된 원천 및 스냅샷",
        "m_components": "분해 부품", "m_components_sub": "슬롯 {slots}개 등록됨",
        "m_combos": "재조합 후보", "m_combos_sub": "다중 부모 조합 실행기",
        "m_tours": "경쟁 토너먼트", "m_tours_sub": "동일 조건 dev 공정 평가",
        "sec_tours": "경쟁 토너먼트 목록", "sec_combos": "재조합 후보 레지스트리",
        "sec_parts": "슬롯별 부품 및 수집 출처 (부품 {c}개 · 출처 {s}개)",
        "sec_winner": "우승 조합 요약", "sec_leaderboard": "공정 dev 리더보드",
        "sec_ablation": "부품별 한계 기여도 분석", "sec_reports": "보고서 내보내기 및 검증",
        "sec_trace": "인과 메시지 사슬 검증", "empty_title": "아직 등록된 키메라 계보가 없습니다",
        "empty_p1": "여러 오픈소스 아이디어를 수집·분해하고 선언적으로 재조합해 공정 경쟁을 실행하세요.",
        "empty_p2": "아래 한 줄 명령으로 오프라인 2×2 하이브리드 데모를 바로 실행해 볼 수 있습니다:",
        "warn_title": "손상되거나 읽을 수 없는 키메라 레코드 격리됨 ({n}건)",
        "col_tid": "토너먼트", "col_strategy": "전략", "col_bm": "평가 기준",
        "col_winner": "우승 조합", "col_adopt": "채택 자격", "col_action": "상세",
        "col_combo": "조합 ID", "col_parts": "구성 부품", "col_pipeline": "파이프라인 흐름",
        "col_licenses": "라이선스",
        "col_exec": "실행기 핀", "col_slot": "슬롯", "col_pin": "부품 핀",
        "col_source": "출처", "col_entry": "진입점", "col_ref": "버전 참조",
        "col_files": "파일 수", "col_rank": "순위", "col_score": "주 지표 점수",
        "col_delta": "기준선 대비 변화", "col_constraints": "제약 충족",
        "col_verdict": "판정", "col_exp": "실험 상세", "col_mean_delta": "평균 기여도",
        "col_pairs": "동일 조건 쌍", "col_win_rate": "승률", "col_secondary": "보조 지표 변화",
        "col_status": "상태", "adopt_yes": "채택·인증 자격 충족", "adopt_no": "자격 미충족",
        "sec_untried": "미시도 조합 (전체 {total}건 중 {n}건 표시)",
        "sec_untried_all": "미시도 조합 ({n}건 남음)",
        "col_idx": "#", "col_untried_combo": "슬롯 실행 순서별 조합",
        "untried_note": (
            "파이프라인 슬롯 순서대로 정렬되었습니다. autolab-chimera recombine 또는 compete로 바로 실행할 수 있습니다."
        ),
        "no_winner": "모든 평가 기준을 충족한 채택 가능 우승 조합이 없습니다.",
        "cert_next": "다음 외부 인증 명령", "btn_detail": "열기 →", "btn_exp": "실험 보기",
        "btn_html": "HTML 보고서", "btn_csv": "CSV 내려받기", "btn_json": "JSON 내려받기",
        "yes": "충족", "no": "미충족", "none": "기록 없음",
        "s_grid": "전체 격자", "s_tournament": "토너먼트", "s_ablation": "절제 분석",
        "v_improved": "향상됨", "v_regressed": "하락함", "v_tied": "동일함",
        "v_constraint_violated": "제약 위반", "v_supported": "가설 통과",
        "v_not_supported": "가설 기각", "v_measured": "결과 기록",
        "v_inconclusive": "판단 보류", "v_not_judged": "평가 미완료",
        "ab_ok": "분석 완료", "ab_insuff": "쌍 부족", "tr_ok": "사슬 검증 완료",
        "tr_fail": "검증 이상", "tr_meta": "추적 ID {tid} · 메시지 {n}건",
        "demo_comment": "# 실행 후 이 페이지를 새로고침하면 리더보드와 부품별 기여도를 볼 수 있습니다",
        "crumb_chimera": "키메라", "footer_api": "JSON API",
    },
}

_METRIC_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "accuracy": "Accuracy", "latency_ms": "Latency (ms)", "score": "Score",
        "f1": "F1 Score", "exact_f1": "Exact F1", "resolve_rate": "Resolve Rate",
        "solve_rate": "Solve Rate", "pass_rate": "Pass Rate", "success_rate": "Success Rate",
        "task_success": "Task Success", "policy_compliance": "Policy Compliance",
        "avg_tool_calls": "Avg Tool Calls", "avg_turns": "Avg Turns",
        "groundedness": "Groundedness", "ungrounded_rate": "Ungrounded Rate",
        "verified_ratio": "Verified Ratio", "robodojo_score": "RoboDojo Score",
        "composite_score": "Composite Score", "safety_violations": "Safety Violations",
        "held_out_score": "Held-out Score", "generalization_gap": "Generalization Gap",
    },
    "ko": {
        "accuracy": "정확도", "latency_ms": "지연 시간 (ms)", "score": "점수",
        "f1": "F1 점수", "exact_f1": "정확 F1", "resolve_rate": "해결률",
        "solve_rate": "풀이율", "pass_rate": "통과율", "success_rate": "성공률",
        "task_success": "과업 성공률", "policy_compliance": "정책 준수율",
        "avg_tool_calls": "평균 도구 호출", "avg_turns": "평균 턴 수",
        "groundedness": "근거 충실도", "ungrounded_rate": "비근거 비율",
        "verified_ratio": "검증 통과율", "robodojo_score": "로보도조 점수",
        "composite_score": "종합 점수", "safety_violations": "안전 위반 건수",
        "held_out_score": "홀드아웃 점수", "generalization_gap": "일반화 격차",
    },
}


def _e(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _tr(lang: str, key: str, **kw: Any) -> str:
    lmap = _T[lang if lang in _LANGS else "en"]
    raw = lmap.get(key, _T["en"].get(key, key))
    return raw.format(**kw) if kw else raw


def _with_lang(href: str, lang: str, prop: bool) -> str:
    if not prop:
        return href
    sep = "&" if "?" in href else "?"
    return f"{href}{sep}lang={lang}"


def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _fmt_num(val: Any, digits: int = 4, *, sign: bool = False) -> str:
    if not _is_finite(val):
        return '<span class="muted">-</span>'
    return _e(f"{float(val):+.{digits}f}" if sign else f"{float(val):.{digits}f}")


def _human_metric(key: Any, lang: str) -> str:
    raw = str(key or "").strip()
    if not raw:
        return "-"
    lmap = _METRIC_LABELS[lang if lang in _LANGS else "en"]
    if raw in lmap:
        return lmap[raw]
    return raw.replace(".", " · ").replace("_", " ").title()


def _badge(label: str, tone: str) -> str:
    return f'<span class="b {_e(tone)}">{_e(label)}</span>'


def _strategy_label(raw: Any, lang: str) -> str:
    k = f"s_{str(raw or '').lower()}"
    return _tr(lang, k) if k in _T["en"] else str(raw or "-")


def _verdict_badge(raw: Any, lang: str) -> str:
    v = str(raw or "").lower()
    tones = {
        "improved": "ok", "supported": "ok", "regressed": "bad", "not_supported": "bad",
        "constraint_violated": "bad", "tied": "info", "measured": "info", "inconclusive": "warn",
    }
    k = f"v_{v}"
    lbl = _tr(lang, k) if k in _T["en"] else v.replace("_", " ").title() or "-"
    return _badge(lbl, tones.get(v, "na"))


def _chips(items: Any) -> str:
    if not isinstance(items, (list, tuple)) or not items:
        return '<span class="muted">-</span>'
    return "".join(f'<span class="chip"><code>{_e(x)}</code></span>' for x in items)


def _short_pin(val: Any, n: int = 22) -> str:
    text = "" if val is None else str(val)
    if not text:
        return '<span class="muted">-</span>'
    if len(text) <= n:
        return f'<code class="pin-short">{_e(text)}</code>'
    return f'<code class="pin-short" title="{_e(text)}">…{_e(text[-n:])}</code>'


def _pipe_flow_html(row: dict[str, Any]) -> str:
    raw_order = row.get("slot_order")
    if isinstance(raw_order, list) and raw_order:
        slots_ord = [str(s) for s in raw_order if str(s).strip()]
    else:
        slots_ord = [
            str(p).split(":", 1)[0]
            for p in (row.get("composed_from") or ())
            if ":" in str(p)
        ]
    if not slots_ord:
        return '<span class="muted">-</span>'
    out_file = row.get("output_file")
    if not out_file and row.get("default_harness"):
        out_file = "pred.json"
    nodes = '<span class="pipe-arr">→</span>'.join(
        f'<span class="pipe-node">{_e(s)}</span>' for s in slots_ord
    )
    tail = (
        f'<span class="pipe-arr">→</span><span class="pipe-out"><code>{_e(out_file)}</code></span>'
        if out_file else ""
    )
    return f'<span class="pipe-flow">{nodes}{tail}</span>'


def _untried_fold_html(untried: list[Any], total_cart: int, lang: str) -> str:
    shown = list(untried or ())[:12]
    if not shown:
        return ""
    t = lambda k, **kw: _tr(lang, k, **kw)
    summary = (
        t("sec_untried", n=len(shown), total=total_cart)
        if total_cart > len(shown) else t("sec_untried_all", n=len(shown))
    )
    rows = [
        {
            "idx": i + 1,
            "pins": item.get("components") if isinstance(item, dict) else item,
        }
        for i, item in enumerate(shown)
    ]
    tbl = _table(rows, [
        (t("col_idx"), lambda r: _e(r["idx"]), "num"),
        (t("col_untried_combo"), lambda r: _chips(r["pins"]), "wrap"),
    ], t("none"))
    return (
        f'<section class="card"><details class="untried-fold"><summary>{_e(summary)}</summary>'
        f'<p class="sub">{_e(t("untried_note"))}</p>{tbl}</details></section>'
    )


def _ablation_svg_bar(md: float, hib: bool, max_abs: float) -> str:
    scale = max(0.05, float(max_abs))
    w = max(2.0, min(36.0, round(abs(md) / scale * 36.0, 1)))
    x = 40.0 if md >= 0.0 else round(40.0 - w, 1)
    gain = md if hib else -md
    cls = "ab-pos" if gain > 0.0 else ("ab-neg" if gain < 0.0 else "ab-zero")
    return (
        '<svg class="ab-bar" viewBox="0 0 80 12" width="80" height="12" aria-hidden="true">'
        '<rect class="track" x="0" y="3" width="80" height="6" rx="3"/>'
        '<line class="zero" x1="40" y1="1" x2="40" y2="11"/>'
        f'<rect class="{cls}" x="{x}" y="3" width="{w}" height="6" rx="2"/></svg>'
    )


def _table(rows: list[Any], cols: list[tuple[Any, ...]], empty_txt: str) -> str:
    head = "".join(f"<th>{_e(c[0])}</th>" for c in cols)
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="{_e(c[2])}">{c[1](r)}</td>' if len(c) > 2 and c[2] else f"<td>{c[1](r)}</td>"
            for c in cols
        )
        + "</tr>"
        for r in rows
    )
    if not body:
        body = f'<tr><td class="muted" colspan="{len(cols)}">{_e(empty_txt)}</td></tr>'
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _warnings_html(warns: list[str], lang: str) -> str:
    if not warns:
        return ""
    items = "".join(f"<li><code>{_e(w)}</code></li>" for w in warns[:20])
    return (
        f'<div class="alert"><b>{_e(_tr(lang, "warn_title", n=len(warns)))}</b>'
        f"<ul>{items}</ul></div>"
    )


def _safe_scan_dir(
    home: Path, sub: str, loader: Any, warnings: list[str], scope: str,
) -> list[dict[str, Any]]:
    try:
        directory = guards.assert_no_symlink_ancestors(home, "chimera", sub)
    except store.ChimeraError as err:
        warnings.append(f"{scope}: {err}")
        return []
    if not directory.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(directory.glob("*.json")):
        try:
            out.append(loader(p))
        except (store.ChimeraError, OSError, ValueError, KeyError, TypeError) as err:
            warnings.append(f"{scope}/{p.name}: {err}")
    return out


def _load_comp_strict(home_p: Path, p: Path) -> dict[str, Any]:
    rec = components.get_component(home_p, store.read_json(p).get("pin"), verify_files=False)
    want_stem = store.safe_pin_slug(rec["slot"], rec["name"], int(rec["version"]))
    if p.stem != want_stem:
        raise store.ChimeraError("corrupt_component", f"stem mismatch: {p.stem} != {want_stem}")
    return rec


def load_chimera_overview(home: Path | str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read-only 0-SQLite loader for GET /chimera & GET /api/chimera with corrupt isolation."""
    home_p = Path(home)
    warns: list[str] = []
    sources = _safe_scan_dir(
        home_p, "sources", lambda p: collect.get_source(home_p, p.stem, verify_files=False), warns, "sources",
    )
    comps = _safe_scan_dir(home_p, "components", lambda p: _load_comp_strict(home_p, p), warns, "components")
    combos = _safe_scan_dir(
        home_p, "combinations", lambda p: recombine.get_combination(home_p, p.stem, verify_files=False),
        warns, "combinations",
    )
    tours = _safe_scan_dir(
        home_p, "tournaments", lambda p: compete.get_tournament(home_p, p.stem), warns, "tournaments",
    )
    tours.sort(
        key=lambda r: (
            float(r["created_at"]) if _is_finite(r.get("created_at")) else 0.0,
            str(r.get("tournament_id") or ""),
        ),
        reverse=True,
    )
    slots = sorted({str(c.get("slot") or "") for c in comps if c.get("slot")})
    untried: list[list[str]] = []
    total_cart = 0
    slot_order: list[str] = []
    if comps:
        try:
            br = brief.chimera_brief(home_p, max_untried=12)
            untried = list(br.get("untried_combinations") or ())[:12]
            total_cart = int(br.get("total_cartesian_size") or 0)
            slot_order = list(br.get("slot_order") or ())
        except (store.ChimeraError, OSError, ValueError) as err:
            warns.append(f"brief: {err}")
    counts = {
        "sources": len(sources), "components": len(comps), "slots": len(slots),
        "combinations": len(combos), "tournaments": len(tours),
    }
    data = {
        "home": str(home_p), "counts": counts, "slots": slots, "slot_order": slot_order,
        "sources": sources, "components": comps, "combinations": combos,
        "tournaments": tours, "untried_combinations": untried,
        "total_cartesian_size": total_cart, "corrupt_warnings": warns,
    }
    api_doc = {
        "schema": "autolab_chimera.studio_overview.v1",
        "counts": counts, "slots": slots, "slot_order": slot_order,
        "tournaments": [
            {
                "tournament_id": t["tournament_id"], "strategy": t["strategy"],
                "benchmark_pin": t["benchmark_pin"], "runtime_pin": t["runtime_pin"],
                "evaluation_scope": t["evaluation_scope"],
                "winner": (t.get("winner") or {}).get("combo_id") if isinstance(t.get("winner"), dict) else None,
                "can_propose_adopt": guards.is_adoptable_winner(t.get("winner")),
                "primary_score": (
                    (t.get("winner") or {}).get("primary_score") if isinstance(t.get("winner"), dict) else None
                ),
            }
            for t in tours
        ],
        "combinations": [
            {
                "combo_id": c["combo_id"], "composed_from": c["composed_from"],
                "slot_order": c.get("slot_order") or [],
                "output_file": c.get("output_file") or ("pred.json" if c.get("default_harness") else None),
                "default_harness": bool(c.get("default_harness")),
                "licenses": c["licenses"], "executor_pin": c["executor_pin"],
            }
            for c in combos
        ],
        "untried_combinations": untried,
        "total_cartesian_size": total_cart,
        "sources": [{"source_id": s["source_id"], "license": s["license"], "ref": s["ref"]} for s in sources],
        "components": [{"pin": c["pin"], "slot": c["slot"], "derived_from": c["derived_from"]} for c in comps],
        **({"corrupt_warnings": warns} if warns else {}),
    }
    return data, api_doc


def render_chimera_overview(data: dict[str, Any], lang: str = "en", prop: bool = False) -> tuple[str, str, tuple, str]:
    counts = data["counts"]
    t = lambda k, **kw: _tr(lang, k, **kw)
    strip_items = (
        (t("m_sources"), _e(counts["sources"]), _e(t("m_sources_sub"))),
        (t("m_components"), _e(counts["components"]), _e(t("m_components_sub", slots=counts["slots"]))),
        (t("m_combos"), _e(counts["combinations"]), _e(t("m_combos_sub"))),
        (t("m_tours"), _e(counts["tournaments"]), _e(t("m_tours_sub"))),
    )
    strip = '<div class="metric-strip">' + "".join(
        f'<div class="metric-item"><span class="metric-lbl">{_e(lbl)}</span>'
        f'<span class="metric-val">{val}</span><span class="metric-sub">{sub}</span></div>'
        for lbl, val, sub in strip_items
    ) + "</div>"
    warn_box = _warnings_html(data.get("corrupt_warnings") or [], lang)
    empty_all = all(counts[k] == 0 for k in ("sources", "components", "combinations", "tournaments"))
    if empty_all:
        demo_cmd = f"autolab-chimera demo\n{t('demo_comment')}"
        body = (
            strip + warn_box
            + f'<section class="card hero"><h2>{_e(t("empty_title"))}</h2>'
            f'<p>{_e(t("empty_p1"))}</p><p class="muted">{_e(t("empty_p2"))}</p>'
            f'<pre>{_e(demo_cmd)}</pre></section>'
            f'<footer>{_e(t("footer_api"))}: <a href="/api/chimera">/api/chimera</a></footer>'
        )
        return t("title"), body, (), "chimera"

    def _tour_href(tid: str) -> str:
        return _with_lang(f"/chimera/{quote(tid, safe='')}", lang, prop)

    def _win_cell(tr_doc: dict[str, Any]) -> str:
        w = tr_doc.get("winner") or {}
        if not w:
            return '<span class="muted">-</span>'
        sc = _fmt_num(w.get("primary_score"))
        return f'<code>{_e(w.get("combo_id"))}</code> · <b>{sc}</b>'

    def _adopt_cell(tr_doc: dict[str, Any]) -> str:
        ok = guards.is_adoptable_winner(tr_doc.get("winner"))
        return _badge(t("adopt_yes") if ok else t("adopt_no"), "ok" if ok else "na")

    def _tid_link(r: dict[str, Any]) -> str:
        u = _e(_tour_href(r["tournament_id"]))
        return f'<a href="{u}"><code>{_e(r["tournament_id"])}</code></a>'

    def _act_btn(r: dict[str, Any]) -> str:
        return f'<a class="btn" href="{_e(_tour_href(r["tournament_id"]))}">{_e(t("btn_detail"))}</a>'

    tour_tbl = _table(data["tournaments"], [
        (t("col_tid"), _tid_link),
        (t("col_strategy"), lambda r: _e(_strategy_label(r.get("strategy"), lang))),
        (t("col_bm"), lambda r: _short_pin(r.get("benchmark_pin"), 22)),
        (t("col_winner"), _win_cell), (t("col_adopt"), _adopt_cell), (t("col_action"), _act_btn),
    ], t("none"))
    combo_tbl = _table(data["combinations"], [
        (t("col_combo"), lambda r: f'<code>{_e(r["combo_id"])}</code>'),
        (t("col_pipeline"), _pipe_flow_html),
        (t("col_parts"), lambda r: _chips(r.get("composed_from") or ()), "wrap"),
        (t("col_licenses"), lambda r: _chips(r.get("licenses") or ()), "wrap"),
        (t("col_exec"), lambda r: _short_pin(r.get("executor_pin"), 22)),
    ], t("none"))
    untried_fold = _untried_fold_html(
        data.get("untried_combinations") or [], int(data.get("total_cartesian_size") or 0), lang,
    )
    comp_tbl = _table(data["components"], [
        (t("col_slot"), lambda r: f'<code>{_e(r["slot"])}</code>'),
        (t("col_pin"), lambda r: f'<code>{_e(r["pin"])}</code>'),
        (t("col_source"), lambda r: f'<code>{_e(r["derived_from"])}</code>'),
        (t("col_licenses"), lambda r: _badge(str(r.get("license") or "-"), "info")),
        (t("col_entry"), lambda r: f'<code>{_e(r["entrypoint"])}</code>'),
    ], t("none"))
    src_tbl = _table(data["sources"], [
        (t("col_source"), lambda r: f'<code>{_e(r["source_id"])}</code>'),
        (t("col_licenses"), lambda r: _badge(str(r.get("license") or "-"), "info")),
        (t("col_ref"), lambda r: f'<code>{_e(r["ref"])}</code>'),
        (t("col_files"), lambda r: _e(len(r.get("files") or {}))),
    ], t("none"))
    parts_fold = (
        f'<section class="card"><details><summary>'
        f'{_e(t("sec_parts", c=counts["components"], s=counts["sources"]))}</summary>'
        f"{comp_tbl}{src_tbl}</details></section>"
    )
    body = (
        strip + warn_box
        + f'<section class="card"><h2>{_e(t("sec_tours"))}</h2>{tour_tbl}</section>'
        + f'<section class="card"><h2>{_e(t("sec_combos"))}</h2>{combo_tbl}</section>'
        + untried_fold
        + parts_fold
        + f'<footer>{_e(t("footer_api"))}: <a href="/api/chimera">/api/chimera</a></footer>'
    )
    return t("title"), body, (), "chimera"


def load_chimera_tournament(home: Path | str, tournament_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read-only 0-SQLite loader for GET /chimera/<tid> & GET /api/chimera/<tid>."""
    home_p = Path(home)
    doc = compete.get_tournament(home_p, tournament_id)
    warns: list[str] = []
    combos = _safe_scan_dir(
        home_p, "combinations", lambda p: recombine.get_combination(home_p, p.stem, verify_files=False),
        warns, "combinations",
    )
    combo_meta = {
        c["combo_id"]: {
            "slot_order": c.get("slot_order") or [],
            "output_file": c.get("output_file") or ("pred.json" if c.get("default_harness") else None),
            "default_harness": bool(c.get("default_harness")),
        }
        for c in combos
        if isinstance(c, dict) and c.get("combo_id")
    }
    untried: list[list[str]] = []
    total_cart = 0
    try:
        br = brief.chimera_brief(home_p, tournament_id=tournament_id, max_untried=12)
        untried = list(br.get("untried_combinations") or ())[:12]
        total_cart = int(br.get("total_cartesian_size") or 0)
    except (store.ChimeraError, OSError, ValueError) as err:
        warns.append(f"brief: {err}")
    tid_trace = doc.get("trace_id")
    trace_ver: dict[str, Any]
    if tid_trace:
        try:
            trace_ver = envelope_module.verify_chain(home_p, tid_trace)
        except (envelope_module.EnvelopeError, OSError) as err:
            trace_ver = {"ok": False, "trace_id": tid_trace, "count": 0, "problems": [str(err)]}
    else:
        trace_ver = {"ok": False, "trace_id": None, "count": 0, "problems": ["missing trace"]}
    data = {
        "tournament": doc, "trace_verification": trace_ver, "combo_meta": combo_meta,
        "untried_combinations": untried, "total_cartesian_size": total_cart, "corrupt_warnings": warns,
    }
    api_doc = {
        "schema": "autolab_chimera.studio_tournament.v1",
        "tournament": doc,
        "trace_verification": trace_ver,
        "untried_combinations": untried,
        "total_cartesian_size": total_cart,
        **({"corrupt_warnings": warns} if warns else {}),
    }
    return data, api_doc


def render_chimera_tournament(
    data: dict[str, Any], lang: str = "en", prop: bool = False,
) -> tuple[str, str, tuple, str]:
    doc = data["tournament"]
    tid = doc["tournament_id"]
    hib = bool(doc.get("higher_is_better", True))
    t = lambda k, **kw: _tr(lang, k, **kw)
    w = doc.get("winner") if isinstance(doc.get("winner"), dict) else {}
    combo_meta = data.get("combo_meta") or {}
    adoptable = guards.is_adoptable_winner(w)
    p_metric = _human_metric(doc.get("primary_metric"), lang)
    if w:
        w_meta = {**w, **(combo_meta.get(w.get("combo_id")) or {})}
        cert_blk = (
            f'<p><b>{_e(t("cert_next"))}</b></p><pre>{_e(doc["next_certify_command"])}</pre>'
            if doc.get("next_certify_command") else ""
        )
        win_inner = (
            f'<p><code>{_e(w.get("combo_id"))}</code> '
            f'{_badge(t("adopt_yes") if adoptable else t("adopt_no"), "ok" if adoptable else "warn")} · '
            f'{_e(p_metric)}: <b>{_fmt_num(w.get("primary_score"))}</b> '
            f'({_fmt_num(w.get("delta_vs_baseline"), sign=True)})</p>'
            f'<p>{_pipe_flow_html(w_meta)}</p>'
            f'<p>{_chips(w.get("composed_from") or ())} {_chips(w.get("licenses") or ())}</p>{cert_blk}'
        )
    else:
        win_inner = f'<p class="muted">{_e(t("no_winner"))}</p>'

    def _exp_cell(row: dict[str, Any]) -> str:
        eid = str(row.get("exp_id") or "")
        if not eid or not _SAFE_EXP_RE.fullmatch(eid):
            return '<span class="muted">-</span>'
        href = _with_lang(f"/exp/{quote(eid, safe='')}", lang, prop)
        return f'<a href="{_e(href)}">{_e(t("btn_exp"))}</a>'

    def _ok_cell(row: dict[str, Any]) -> str:
        ok = bool(row.get("constraints_ok"))
        return _badge(t("yes") if ok else t("no"), "ok" if ok else "bad")

    def _lb_pipe_cell(row: dict[str, Any]) -> str:
        merged = {**row, **(combo_meta.get(row.get("combo_id")) or {})}
        return _pipe_flow_html(merged)

    lb_tbl = _table(doc.get("leaderboard") or [], [
        (t("col_rank"), lambda r: _e(r.get("rank")), "num"),
        (t("col_combo"), lambda r: f'<code>{_e(r.get("combo_id"))}</code>'),
        (t("col_pipeline"), _lb_pipe_cell),
        (t("col_parts"), lambda r: _chips(r.get("composed_from") or ()), "wrap"),
        (t("col_licenses"), lambda r: _chips(r.get("licenses") or ()), "wrap"),
        (t("col_score"), lambda r: _fmt_num(r.get("primary_score")), "num"),
        (t("col_delta"), lambda r: _fmt_num(r.get("delta_vs_baseline"), sign=True), "num"),
        (t("col_constraints"), _ok_cell),
        (t("col_verdict"), lambda r: _verdict_badge(r.get("verdict"), lang)),
        (t("col_exp"), _exp_cell),
    ], t("none"))

    ab_rows = doc.get("marginal_ablation_delta") or []
    max_abs_delta = max(
        (abs(float(r["mean_delta"])) for r in ab_rows if r.get("status") == "ok" and _is_finite(r.get("mean_delta"))),
        default=0.05,
    )

    def _ab_delta_cell(row: dict[str, Any]) -> str:
        md = row.get("mean_delta")
        if row.get("status") != "ok" or not _is_finite(md):
            return '<span class="muted">-</span>'
        val = float(md)
        gain = val if hib else -val
        tone = "ok" if gain > 0.0 else ("bad" if gain < 0.0 else "na")
        return f'<span class="dbar-cell">{_badge(f"{val:+.4f}", tone)}{_ablation_svg_bar(val, hib, max_abs_delta)}</span>'

    def _ab_sec_cell(row: dict[str, Any]) -> str:
        sd = row.get("secondary_deltas") or {}
        if not sd:
            return '<span class="muted">-</span>'
        parts = [f"{_e(_human_metric(k, lang))}: {_fmt_num(v, sign=True)}" for k, v in sorted(sd.items())]
        return " · ".join(parts)

    def _ab_status_cell(row: dict[str, Any]) -> str:
        ok = row.get("status") == "ok"
        return _badge(t("ab_ok") if ok else t("ab_insuff"), "ok" if ok else "warn")

    ab_tbl = _table(ab_rows, [
        (t("col_slot"), lambda r: f'<code>{_e(r.get("slot"))}</code>'),
        (t("col_pin"), lambda r: f'<code>{_e(r.get("component"))}</code>'),
        (t("col_mean_delta"), _ab_delta_cell, "num"), (t("col_pairs"), lambda r: _e(r.get("pair_count")), "num"),
        (t("col_win_rate"), lambda r: _fmt_num(r.get("win_rate"), 2), "num"),
        (t("col_secondary"), _ab_sec_cell), (t("col_status"), _ab_status_cell),
    ], t("none"))
    untried_fold = _untried_fold_html(
        data.get("untried_combinations") or [], int(data.get("total_cartesian_size") or 0), lang,
    )
    warn_box = _warnings_html(data.get("corrupt_warnings") or [], lang)

    base_rep = f"/chimera/{quote(tid, safe='')}/report"
    rep_links = (
        '<div class="filters">'
        f'<a class="on" href="{_e(f"{base_rep}?format=html&lang={lang}")}">{_e(t("btn_html"))}</a>'
        f'<a href="{_e(f"{base_rep}?format=csv")}">{_e(t("btn_csv"))}</a>'
        f'<a href="{_e(f"{base_rep}?format=json")}">{_e(t("btn_json"))}</a>'
        "</div>"
    )
    tv = data["trace_verification"]
    tr_ok = bool(tv.get("ok"))
    tr_head = (
        f'{_badge(t("tr_ok") if tr_ok else t("tr_fail"), "ok" if tr_ok else "bad")} '
        f'{_e(t("tr_meta", tid=tv.get("trace_id") or "-", n=tv.get("count", 0)))}'
    )
    tr_body = (
        f'<section class="card"><details><summary>{_e(t("sec_trace"))}</summary>'
        f"<p>{tr_head}</p><pre>{_e(json.dumps(tv, indent=2, sort_keys=True, ensure_ascii=False))}</pre>"
        "</details></section>"
    )
    meta_chips = (
        f'<p class="muted">{_e(_strategy_label(doc.get("strategy"), lang))} · '
        f'<code>{_e(doc.get("benchmark_pin"))}</code> · <code>{_e(doc.get("runtime_pin"))}</code></p>'
    )
    back_href = _with_lang("/chimera", lang, prop)
    body = (
        warn_box
        + f'<section class="card hero"><h2>{_e(t("sec_winner"))}</h2>{meta_chips}{win_inner}</section>'
        + f'<section class="card"><h2>{_e(t("sec_leaderboard"))}</h2>{lb_tbl}</section>'
        + f'<section class="card"><h2>{_e(t("sec_ablation"))}</h2>{ab_tbl}</section>'
        + untried_fold
        + f'<section class="card"><h2>{_e(t("sec_reports"))}</h2>{rep_links}</section>'
        + tr_body
        + f'<footer><a href="{_e(back_href)}">← {_e(t("crumb_chimera"))}</a> · '
        f'{_e(t("footer_api"))}: <a href="/api/chimera/{_e(quote(tid, safe=""))}">'
        f'/api/chimera/{_e(tid)}</a></footer>'
    )
    crumbs = (("chimera", "", t("crumb_chimera")), ("", "", tid))
    return t("detail_title", tid=tid), body, crumbs, "chimera"


def serve_chimera_report(
    home: Path | str, tournament_id: str, query: dict[str, list[str]], lang: str = "en",
) -> tuple[str, bytes, dict[str, str] | None]:
    """CSP-safe HTTP report responder for GET /chimera/<tid>/report?format=html|csv|json."""
    eff_lang = lang if lang in _LANGS else "en"
    fmt = ((query.get("format") or ["html"])[0] or "html").strip().lower()
    if fmt not in ("html", "csv", "json"):
        raise store.ChimeraError("invalid_format", f"report format must be html, csv, or json, got {fmt!r}")
    if fmt == "html":
        data, _ = load_chimera_tournament(home, tournament_id)
        title, body, _, _ = render_chimera_tournament(data, lang=eff_lang, prop=(eff_lang != "en"))
        doc_html = (
            f'<!DOCTYPE html><html lang="{_e(eff_lang)}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_e(title)}</title>"
            '<link rel="stylesheet" href="/static/style.css"></head>'
            f'<body><main><div class="page-head"><div><h1>{_e(title)}</h1></div></div>'
            f"{body}</main></body></html>\n"
        )
        return "text/html; charset=utf-8", doc_html.encode("utf-8"), None
    res = ops.export_tournament_report(home, tournament_id, fmt=fmt, lang=eff_lang)
    safe_tid = store.validate_id(tournament_id, field="tournament_id")
    disp = {"Content-Disposition": f'attachment; filename="chimera-report-{safe_tid}.{fmt}"'}
    mime = "text/csv; charset=utf-8" if fmt == "csv" else "application/json; charset=utf-8"
    return mime, str(res["content"]).encode("utf-8"), disp
