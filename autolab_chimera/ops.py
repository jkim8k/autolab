"""Chimera operations: private-path firewall, full integrity audit, frozen winner export, reports & migration.

INPUT : (home, tournament_id, out_dir/fmt/lang) or (source_home, backup_dir, dest_home)
OUTPUT: autolab_chimera.{verify,winner_export,report,backup}.v1 (ZERO direct SQLite, strict fail-closed)
MODULE_VERSION 1.0
"""

from __future__ import annotations

import csv
import html
import io
import json
import math
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from autolab import envelope as envelope_module
from autolab.digest import digest_of
from autolab.store import file_sha256

from . import collect, compete, components, guards, recombine, store

MODULE_VERSION = "1.1"
VERIFY_SCHEMA = "autolab_chimera.verify.v1"
WINNER_EXPORT_SCHEMA = "autolab_chimera.winner_export.v1"
REPORT_SCHEMA = "autolab_chimera.report.v1"
CHIMERA_BACKUP_SCHEMA = "autolab_chimera.backup.v1"
CHIMERA_BACKUP_MANIFEST = "chimera_manifest.json"
_FORMATS = ("html", "csv", "json")
_LANGS = ("en", "ko")
_ALLOWED_ROOT_ENTRIES = frozenset({"sources", "components", "combinations", "tournaments", ".locks"})

_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "title": "AutoLab Chimera Competition Report",
        "subtitle": "Fair dev-only recombination leaderboard and ceteris-paribus component ablation",
        "winner": "Winning Combination", "no_winner": "No adoptable winner met all criteria",
        "adopt_yes": "Eligible for adopt / certify", "adopt_no": "Not eligible for adopt",
        "leaderboard": "Leaderboard", "ablation": "Component Marginal Ablation Delta",
        "trace": "Causal Message Chain Verification", "rank": "Rank", "combo": "Combination",
        "parts": "Composed From", "licenses": "Licenses", "score": "Primary Score",
        "delta": "Delta vs Baseline", "verdict": "Verdict", "constraints": "Constraints",
        "adopt": "Adoptable", "slot": "Slot", "component": "Component",
        "mean_delta": "Mean Delta", "pairs": "Matched Pairs", "win_rate": "Win Rate",
        "secondary": "Secondary Deltas", "status": "Status", "cert_cmd": "Next Certification Command",
        "ok": "OK", "fail": "Failed", "yes": "Yes", "no": "No",
        "v_improved": "Improved", "v_regressed": "Regressed", "v_tied": "Tied",
        "v_constraint_violated": "Constraint Violated", "v_supported": "Passed",
        "v_not_supported": "Not Supported", "v_measured": "Measured", "v_inconclusive": "Inconclusive",
        "v_not_judged": "Not Judged", "ab_ok": "Measured", "ab_insufficient_pairs": "Insufficient Pairs",
    },
    "ko": {
        "title": "AutoLab Chimera 경쟁 보고서",
        "subtitle": "동일 환경 dev 공정 재조합 리더보드 및 부품별 한계 기여도 분석",
        "winner": "우승 조합", "no_winner": "채택 자격 기준을 충족한 우승 조합이 없습니다",
        "adopt_yes": "채택·외부 인증 자격 충족", "adopt_no": "채택 자격 미충족",
        "leaderboard": "리더보드", "ablation": "부품별 한계 기여도 (Marginal Ablation Delta)",
        "trace": "인과 메시지 사슬 검증", "rank": "순위", "combo": "조합 ID",
        "parts": "구성 부품", "licenses": "라이선스", "score": "주 지표 점수",
        "delta": "기준선 대비 변화", "verdict": "판정", "constraints": "제약 충족",
        "adopt": "채택 가능", "slot": "슬롯", "component": "부품 핀",
        "mean_delta": "평균 기여도", "pairs": "동일 조건 쌍", "win_rate": "승률",
        "secondary": "보조 지표 변화", "status": "상태", "cert_cmd": "다음 외부 인증 명령",
        "ok": "정상", "fail": "오류", "yes": "예", "no": "아니오",
        "v_improved": "향상됨", "v_regressed": "하락함", "v_tied": "동일함",
        "v_constraint_violated": "제약 위반", "v_supported": "가설 통과",
        "v_not_supported": "가설 기각", "v_measured": "결과 기록", "v_inconclusive": "판단 보류",
        "v_not_judged": "평가 미완료", "ab_ok": "분석 완료", "ab_insufficient_pairs": "쌍 부족",
    },
}


def _is_finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


assert_not_private_home_path = store.assert_not_private_home_path


def verify_chimera_home(home: Path | str) -> dict[str, Any]:
    """Read-only, zero-SQLite full integrity audit of <home>/chimera/ records, snapshots & message chains."""
    counts = {"sources": 0, "components": 0, "combinations": 0, "tournaments": 0, "traces_checked": 0}
    errors: list[dict[str, Any]] = []
    if Path(home).is_symlink():
        errors.append({"scope": "root", "path": str(home), "error": "symlink_forbidden: home is symlink"})
        return {"schema": VERIFY_SCHEMA, "ok": False, "counts": counts, "errors": errors}
    cdir = store.chimera_dir(home)
    if cdir.is_symlink():
        errors.append({"scope": "root", "path": str(cdir), "error": "symlink_forbidden: chimera root is symlink"})
        return {"schema": VERIFY_SCHEMA, "ok": False, "counts": counts, "errors": errors}
    if not cdir.exists():
        return {"schema": VERIFY_SCHEMA, "ok": True, "counts": counts, "errors": []}
    if not cdir.is_dir():
        errors.append({"scope": "root", "path": str(cdir), "error": "corrupt_root: chimera path is not a directory"})
        return {"schema": VERIFY_SCHEMA, "ok": False, "counts": counts, "errors": errors}

    for entry in sorted(cdir.iterdir()):
        if entry.is_symlink():
            errors.append({"scope": "root", "path": str(entry), "error": "symlink_forbidden"})
        elif entry.name not in _ALLOWED_ROOT_ENTRIES:
            errors.append({"scope": "root", "path": str(entry), "error": "unexpected_entry"})
        elif not entry.is_dir():
            errors.append({"scope": "root", "path": str(entry), "error": "not_a_directory"})

    trace_msgs: dict[str, set[str]] = {}
    known_sources: set[str] = set()
    known_components: set[str] = set()
    known_combinations: set[str] = set()
    _err_types = (store.ChimeraError, OSError, KeyError, TypeError, ValueError)

    def _audit_dir(sub_name: str) -> Path | None:
        d = cdir / sub_name
        if d.is_symlink() or not d.exists() or not d.is_dir():
            return None
        return d

    def _track_trace(rec: dict[str, Any]) -> None:
        tid = rec.get("trace_id")
        if tid:
            bucket = trace_msgs.setdefault(str(tid), set())
            if rec.get("msg_id"):
                bucket.add(str(rec["msg_id"]))

    sdir = _audit_dir("sources")
    if sdir is not None:
        jsons = {p.stem for p in sdir.glob("*.json")}
        for p in sorted(sdir.iterdir()):
            if p.is_symlink():
                errors.append({"scope": "sources", "path": str(p), "error": "symlink_forbidden"})
                continue
            if p.name.startswith("."):
                continue
            if p.suffix == ".json":
                try:
                    rec = collect.get_source(home, p.stem, verify_files=True)
                    known_sources.add(rec["source_id"])
                    counts["sources"] += 1
                    _track_trace(rec)
                except _err_types as err:
                    errors.append({"scope": "sources", "path": str(p), "error": str(err)})
            elif p.is_dir() and p.name.endswith("_files"):
                if p.name[:-6] not in jsons:
                    errors.append({"scope": "sources", "path": str(p), "error": "orphan_snapshot_dir"})
            else:
                errors.append({"scope": "sources", "path": str(p), "error": "unexpected_entry"})

    kdir = _audit_dir("components")
    if kdir is not None:
        jsons = {p.stem for p in kdir.glob("*.json")}
        for p in sorted(kdir.iterdir()):
            if p.is_symlink():
                errors.append({"scope": "components", "path": str(p), "error": "symlink_forbidden"})
                continue
            if p.name.startswith("."):
                continue
            if p.suffix == ".json":
                try:
                    raw = store.read_json(p)
                    rec = components.get_component(home, raw.get("pin"), verify_files=True)
                    want_stem = store.safe_pin_slug(rec["slot"], rec["name"], int(rec["version"]))
                    if p.stem != want_stem:
                        raise store.ChimeraError("corrupt_component", f"stem mismatch: {p.stem} != {want_stem}")
                    if rec.get("derived_from") not in known_sources:
                        raise store.ChimeraError("unknown_source", f"missing source {rec.get('derived_from')!r}")
                    known_components.add(rec["pin"])
                    counts["components"] += 1
                    _track_trace(rec)
                except _err_types as err:
                    errors.append({"scope": "components", "path": str(p), "error": str(err)})
            elif p.is_dir() and p.name.endswith("_files"):
                if p.name[:-6] not in jsons:
                    errors.append({"scope": "components", "path": str(p), "error": "orphan_snapshot_dir"})
            else:
                errors.append({"scope": "components", "path": str(p), "error": "unexpected_entry"})

    bdir = _audit_dir("combinations")
    if bdir is not None:
        jsons = {p.stem for p in bdir.glob("*.json")}
        for p in sorted(bdir.iterdir()):
            if p.is_symlink():
                errors.append({"scope": "combinations", "path": str(p), "error": "symlink_forbidden"})
                continue
            if p.name.startswith("."):
                continue
            if p.suffix == ".json":
                try:
                    rec = recombine.get_combination(home, p.stem, verify_files=True)
                    for cpin in rec.get("composed_from") or ():
                        if cpin not in known_components:
                            raise store.ChimeraError("unknown_component", f"missing parent component {cpin!r}")
                    known_combinations.add(rec["combo_id"])
                    counts["combinations"] += 1
                    _track_trace(rec)
                except _err_types as err:
                    errors.append({"scope": "combinations", "path": str(p), "error": str(err)})
            elif p.is_dir() and p.name.endswith("_executor"):
                if p.name[:-9] not in jsons:
                    errors.append({"scope": "combinations", "path": str(p), "error": "orphan_executor_dir"})
            else:
                errors.append({"scope": "combinations", "path": str(p), "error": "unexpected_entry"})

    tdir = _audit_dir("tournaments")
    if tdir is not None:
        for p in sorted(tdir.iterdir()):
            if p.is_symlink():
                errors.append({"scope": "tournaments", "path": str(p), "error": "symlink_forbidden"})
                continue
            if p.name.startswith("."):
                continue
            if p.suffix == ".json":
                try:
                    rec = compete.get_tournament(home, p.stem)
                    if rec.get("evaluation_scope") != "dev":
                        raise store.ChimeraError(
                            "private_split_forbidden", f"non-dev evaluation_scope: {rec.get('evaluation_scope')!r}",
                        )
                    for row in rec.get("leaderboard") or ():
                        cid = row.get("combo_id")
                        if cid not in known_combinations:
                            raise store.ChimeraError("unknown_combination", f"missing tournament combo {cid!r}")
                    win = rec.get("winner")
                    if isinstance(win, dict) and win.get("combo_id") not in known_combinations:
                        raise store.ChimeraError(
                            "unknown_combination", f"missing tournament winner combo {win.get('combo_id')!r}",
                        )
                    counts["tournaments"] += 1
                    _track_trace(rec)
                except _err_types as err:
                    errors.append({"scope": "tournaments", "path": str(p), "error": str(err)})
            else:
                errors.append({"scope": "tournaments", "path": str(p), "error": "unexpected_entry"})

    for tid, want_mids in sorted(trace_msgs.items()):
        counts["traces_checked"] += 1
        try:
            ver = envelope_module.verify_chain(home, tid)
            if not ver.get("ok") or int(ver.get("count") or 0) <= 0:
                probs = "; ".join(ver.get("problems") or ()) or "empty_trace_chain"
                errors.append({"scope": "messages", "trace_id": tid, "error": probs})
                continue
            if want_mids:
                present = {str(m.get("msg_id")) for m in envelope_module.list_messages(home, tid)}
                missing_mids = sorted(want_mids - present)
                if missing_mids:
                    errors.append({"scope": "messages", "trace_id": tid, "error": f"missing_msg_ids:{missing_mids}"})
        except (envelope_module.EnvelopeError, OSError, KeyError, TypeError, ValueError) as err:
            errors.append({"scope": "messages", "trace_id": tid, "error": str(err)})

    return {"schema": VERIFY_SCHEMA, "ok": not errors, "counts": counts, "errors": errors}


def export_winner(
    home: Path | str, tournament_id: str, out_dir: Path | str, *, store_root: Path | str | None = None,
) -> dict[str, Any]:
    """Fail-closed frozen export of an eligible tournament winner into a fresh directory."""
    if not isinstance(out_dir, (str, Path)) or "\x00" in str(out_dir) or not str(out_dir).strip():
        raise store.ChimeraError("invalid_path", f"Invalid out_dir: {out_dir!r}")
    assert_not_private_home_path(home, out_dir, store_root=store_root)
    out_p = Path(out_dir)
    if out_p.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink out_dir forbidden: {out_p}")
    if out_p.exists():
        raise store.ChimeraError("export_out_exists", f"Export destination already exists: {out_p}")
    store.assert_not_claude(str(out_p), field="out_dir")

    doc = compete.get_tournament(home, tournament_id)
    if doc.get("evaluation_scope") != "dev":
        raise store.ChimeraError("private_split_forbidden", f"non-dev scope: {doc.get('evaluation_scope')!r}")
    winner = doc.get("winner")
    if not guards.is_adoptable_winner(winner):
        w_id = winner.get("combo_id") if isinstance(winner, dict) else None
        raise store.ChimeraError(
            "no_adoptable_winner",
            f"Tournament {doc['tournament_id']!r} has no adoptable winner meeting all gates",
            {"tournament_id": doc["tournament_id"], "winner": w_id},
        )
    assert isinstance(winner, dict)
    combo = recombine.get_combination(home, winner["combo_id"], verify_files=True)
    src_exec_dir = recombine.combination_executor_dir(home, combo["combo_id"])

    manifest: dict[str, Any] = {
        "schema": WINNER_EXPORT_SCHEMA, "tournament_id": doc["tournament_id"],
        "strategy": doc["strategy"], "evaluation_scope": doc["evaluation_scope"],
        "combo_id": combo["combo_id"], "executor_pin": combo["executor_pin"],
        "composed_from": list(combo["composed_from"]), "parent_sources": list(combo["parent_sources"]),
        "licenses": list(combo["licenses"]), "benchmark_pin": doc["benchmark_pin"],
        "runtime_pin": doc["runtime_pin"], "primary_metric": doc["primary_metric"],
        "higher_is_better": doc["higher_is_better"], "exp_id": winner.get("exp_id"),
        "review_id": winner.get("review_id"), "primary_score": winner["primary_score"],
        "baseline_score": winner.get("baseline_score"), "delta_vs_baseline": winner.get("delta_vs_baseline"),
        "marginal_ablation_delta": doc.get("marginal_ablation_delta") or [],
        "content_digest": combo["content_digest"],
        "next_certify_command": doc.get("next_certify_command"), "exported_at": time.time(),
    }

    out_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(out_p)
    except FileExistsError as err:
        raise store.ChimeraError("export_out_exists", f"Export destination already exists: {out_p}") from err
    try:
        shutil.copytree(src_exec_dir, out_p, symlinks=False, dirs_exist_ok=True)
        raw_m = (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n")
        (out_p / "chimera_winner_manifest.json").write_text(raw_m, encoding="utf-8")
    except Exception:
        shutil.rmtree(out_p, ignore_errors=True)
        raise

    return {**manifest, "out_dir": str(out_p), "manifest_path": str(out_p / "chimera_winner_manifest.json")}


_csv_cell = guards.csv_cell
_safe_rel_posix = guards.safe_rel_posix


def _fmt_num(val: Any, digits: int = 4) -> str:
    return f"{float(val):.{digits}f}" if _is_finite(val) else "—"


def _render_report_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([
        "section", "rank_or_slot", "id_or_component", "composed_from", "licenses",
        "primary_score_or_mean_delta", "delta_or_win_rate", "verdict_or_status",
        "can_propose_adopt_or_pairs", "secondary_deltas",
    ])
    for row in report.get("leaderboard") or ():
        parts = row.get("composed_from") if isinstance(row.get("composed_from"), (list, tuple)) else ()
        lics = row.get("licenses") if isinstance(row.get("licenses"), (list, tuple)) else ()
        w.writerow([
            _csv_cell("leaderboard"), _csv_cell(row.get("rank")), _csv_cell(row.get("combo_id")),
            _csv_cell(", ".join(str(x) for x in parts)), _csv_cell(", ".join(str(x) for x in lics)),
            _csv_cell(row.get("primary_score")), _csv_cell(row.get("delta_vs_baseline")),
            _csv_cell(row.get("verdict")), _csv_cell(bool(row.get("can_propose_adopt"))), _csv_cell(""),
        ])
    for row in report.get("marginal_ablation_delta") or ():
        sd = row.get("secondary_deltas") if isinstance(row.get("secondary_deltas"), dict) else {}
        sec = "; ".join(f"{k}={v}" for k, v in sorted(sd.items()))
        w.writerow([
            _csv_cell("ablation"), _csv_cell(row.get("slot")), _csv_cell(row.get("component")),
            _csv_cell(""), _csv_cell(""), _csv_cell(row.get("mean_delta")), _csv_cell(row.get("win_rate")),
            _csv_cell(row.get("status")), _csv_cell(row.get("pair_count")), _csv_cell(sec),
        ])
    return buf.getvalue()


def _render_report_html(report: dict[str, Any], lang: str) -> str:
    e = lambda s: html.escape(str(s), quote=True)  # noqa: E731
    L = _LABELS[lang]
    winner = report.get("winner") if isinstance(report.get("winner"), dict) else {}
    adoptable = guards.is_adoptable_winner(winner)
    lb_rows = []
    for row in report.get("leaderboard") or ():
        v_raw = str(row.get("verdict") or "").lower()
        v_lbl = L.get(f"v_{v_raw}", row.get("verdict") or "—")
        lb_rows.append(
            "<tr>"
            f"<td>{e(row.get('rank'))}</td>"
            f"<td><code>{e(row.get('combo_id'))}</code></td>"
            f"<td>{e(', '.join(str(x) for x in (row.get('composed_from') or ())))}</td>"
            f"<td>{e(', '.join(str(x) for x in (row.get('licenses') or ())))}</td>"
            f"<td>{e(_fmt_num(row.get('primary_score')))}</td>"
            f"<td>{e(_fmt_num(row.get('delta_vs_baseline')))}</td>"
            f"<td>{e(v_lbl)}</td>"
            f"<td>{e(L['yes'] if row.get('constraints_ok') else L['no'])}</td>"
            f"<td>{e(L['yes'] if guards.is_adoptable_winner(row) else L['no'])}</td>"
            "</tr>"
        )
    ab_rows = []
    for row in report.get("marginal_ablation_delta") or ():
        sd = row.get("secondary_deltas") if isinstance(row.get("secondary_deltas"), dict) else {}
        sec = ", ".join(f"{k}: {_fmt_num(v)}" for k, v in sorted(sd.items())) or "—"
        st_raw = str(row.get("status") or "").lower()
        st_lbl = L.get(f"ab_{st_raw}", row.get("status") or "—")
        ab_rows.append(
            "<tr>"
            f"<td><code>{e(row.get('slot'))}</code></td>"
            f"<td><code>{e(row.get('component'))}</code></td>"
            f"<td>{e(_fmt_num(row.get('mean_delta')))}</td>"
            f"<td>{e(row.get('pair_count'))}</td>"
            f"<td>{e(_fmt_num(row.get('win_rate'), 2))}</td>"
            f"<td>{e(sec)}</td>"
            f"<td>{e(st_lbl)}</td>"
            "</tr>"
        )
    tr = report.get("trace_verification") or {}
    tr_ok = bool(tr.get("ok"))
    cert_html = (
        f"<p><strong>{e(L['cert_cmd'])}:</strong> <code>{e(report['next_certify_command'])}</code></p>"
        if report.get("next_certify_command") else ""
    )
    win_html = (
        f"<p><code>{e(winner.get('combo_id'))}</code> · {e(L['score'])}: "
        f"<strong>{e(_fmt_num(winner.get('primary_score')))}</strong> "
        f"({e(L['adopt_yes'] if adoptable else L['adopt_no'])})</p>{cert_html}"
        if winner else f"<p>{e(L['no_winner'])}</p>"
    )
    return (
        f"<!doctype html><html lang=\"{e(lang)}\"><head><meta charset=\"utf-8\">"
        f"<title>{e(L['title'])} — {e(report['tournament_id'])}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;max-width:1040px;margin:24px auto;padding:0 16px;"
        "color:#18181b;background:#fafafa;line-height:1.5}"
        "h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:20px 0 8px}"
        ".sub{color:#52525b;font-size:13px;margin:0 0 16px}"
        ".card{background:#fff;border:1px solid #e4e4e7;border-radius:8px;padding:14px 16px;margin-bottom:14px}"
        "table{width:100%;border-collapse:collapse;font-size:13px}"
        "th,td{text-align:left;padding:7px 9px;border-bottom:1px solid #e4e4e7}"
        "th{background:#f4f4f5;font-weight:600}code{font-family:ui-monospace,monospace;font-size:12px}"
        "</style></head><body>"
        f"<h1>{e(L['title'])}: <code>{e(report['tournament_id'])}</code></h1>"
        f"<p class=\"sub\">{e(L['subtitle'])} · {e(report['benchmark_pin'])} · {e(report['runtime_pin'])} · "
        f"{e(report['strategy'])} · dev</p>"
        f"<section class=\"card\"><h2>{e(L['winner'])}</h2>{win_html}</section>"
        f"<section class=\"card\"><h2>{e(L['leaderboard'])}</h2><table><thead><tr>"
        f"<th>{e(L['rank'])}</th><th>{e(L['combo'])}</th><th>{e(L['parts'])}</th><th>{e(L['licenses'])}</th>"
        f"<th>{e(L['score'])}</th><th>{e(L['delta'])}</th><th>{e(L['verdict'])}</th>"
        f"<th>{e(L['constraints'])}</th><th>{e(L['adopt'])}</th>"
        f"</tr></thead><tbody>{''.join(lb_rows)}</tbody></table></section>"
        f"<section class=\"card\"><h2>{e(L['ablation'])}</h2><table><thead><tr>"
        f"<th>{e(L['slot'])}</th><th>{e(L['component'])}</th><th>{e(L['mean_delta'])}</th>"
        f"<th>{e(L['pairs'])}</th><th>{e(L['win_rate'])}</th><th>{e(L['secondary'])}</th><th>{e(L['status'])}</th>"
        f"</tr></thead><tbody>{''.join(ab_rows)}</tbody></table></section>"
        f"<section class=\"card\"><h2>{e(L['trace'])}</h2>"
        f"<p>{e(L['ok'] if tr_ok else L['fail'])} · <code>{e(tr.get('trace_id') or '—')}</code> "
        f"({e(tr.get('count', 0))})</p></section></body></html>\n"
    )


def export_tournament_report(
    home: Path | str,
    tournament_id: str,
    *,
    fmt: str = "html",
    lang: str = "en",
    out_path: Path | str | None = None,
    store_root: Path | str | None = None,
) -> dict[str, Any]:
    """Build self-contained HTML (Zero-JS), formula-safe CSV, or JSON report for a Chimera tournament."""
    if fmt not in _FORMATS:
        raise store.ChimeraError("invalid_format", f"format must be one of {_FORMATS}, got {fmt!r}")
    if lang not in _LANGS:
        raise store.ChimeraError("invalid_lang", f"lang must be one of {_LANGS}, got {lang!r}")
    doc = compete.get_tournament(home, tournament_id)
    trace_ver: dict[str, Any]
    if doc.get("trace_id"):
        try:
            trace_ver = envelope_module.verify_chain(home, doc["trace_id"])
        except (envelope_module.EnvelopeError, OSError) as err:
            trace_ver = {"ok": False, "trace_id": doc["trace_id"], "count": 0, "problems": [str(err)]}
    else:
        trace_ver = {"ok": False, "trace_id": None, "count": 0, "problems": ["no_trace_id"]}

    report = {
        "schema": REPORT_SCHEMA, "tournament_id": doc["tournament_id"], "strategy": doc["strategy"],
        "evaluation_scope": doc["evaluation_scope"], "benchmark_pin": doc["benchmark_pin"],
        "runtime_pin": doc["runtime_pin"], "primary_metric": doc["primary_metric"],
        "higher_is_better": doc["higher_is_better"], "seeds": doc.get("seeds") or [],
        "winner": doc.get("winner"), "leaderboard": doc.get("leaderboard") or [],
        "marginal_ablation_delta": doc.get("marginal_ablation_delta") or [],
        "next_certify_command": doc.get("next_certify_command"),
        "trace_verification": {
            "ok": bool(trace_ver.get("ok")), "trace_id": trace_ver.get("trace_id"),
            "count": int(trace_ver.get("count") or 0), "problems": list(trace_ver.get("problems") or ()),
        },
    }
    if fmt == "json":
        content = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    elif fmt == "csv":
        content = _render_report_csv(report)
    else:
        content = _render_report_html(report, lang)

    if out_path is not None:
        if not isinstance(out_path, (str, Path)) or "\x00" in str(out_path) or not str(out_path).strip():
            raise store.ChimeraError("invalid_path", f"Invalid out_path: {out_path!r}")
        assert_not_private_home_path(home, out_path, store_root=store_root)
        op = Path(out_path)
        if op.is_symlink():
            raise store.ChimeraError("symlink_forbidden", f"Symlink report path forbidden: {op}")
        op.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8")
        fd, tmp = tempfile.mkstemp(prefix=".chimera-rep-", dir=str(op.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, op)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise
        return {
            "schema": "autolab_chimera.report_file.v1", "tournament_id": doc["tournament_id"],
            "format": fmt, "lang": lang, "out": str(op), "bytes": len(raw), "sha256": file_sha256(op),
        }
    return {"format": fmt, "lang": lang, "content": content, "report": report}


def backup_chimera_tree(source_home: Path | str, backup_dir: Path | str) -> dict[str, Any]:
    """Copy <source_home>/chimera/ (excluding .locks) into backup_dir with SHA-256 chimera_manifest.json."""
    src_root = guards.assert_no_symlink_ancestors(source_home, "chimera")
    bdir = Path(backup_dir)
    if not src_root.exists():
        return {"present": False, "files": 0}
    entries: list[dict[str, Any]] = []
    dst_base = bdir / "chimera"
    for root_s, dirs, files in os.walk(src_root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != ".locks")
        rp = Path(root_s)
        for d in dirs:
            if (rp / d).is_symlink():
                raise store.ChimeraError("symlink_forbidden", f"Symlink dir in chimera backup: {rp / d}")
        for fn in sorted(files):
            fp = rp / fn
            st = os.lstat(fp)
            if stat.S_ISLNK(st.st_mode):
                raise store.ChimeraError("symlink_forbidden", f"Symlink file in chimera backup: {fp}")
            if not stat.S_ISREG(st.st_mode):
                raise store.ChimeraError("non_regular_file", f"Non-regular file in chimera backup: {fp}")
            rel = fp.relative_to(src_root).as_posix()
            dst = dst_base / rel
            written = store.copy_regular_bounded(fp, dst)
            entries.append({"path": rel, "sha256": file_sha256(dst), "size": written})
    manifest = {
        "schema": CHIMERA_BACKUP_SCHEMA,
        "files": entries,
        "tree_digest": "sha256:" + digest_of(entries),
    }
    store.atomic_write_json(bdir / CHIMERA_BACKUP_MANIFEST, manifest)
    return {"present": True, "files": len(entries), "tree_digest": manifest["tree_digest"]}


def restore_chimera_tree(
    source_home: Path | str, backup_dir: Path | str, dest_home: Path | str,
) -> dict[str, Any]:
    """Verify chimera_manifest.json SHA-256s, restore into dest_home, rewrite paths & run verify_chimera_home."""
    bdir = Path(backup_dir)
    mpath = bdir / CHIMERA_BACKUP_MANIFEST
    if mpath.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink chimera backup manifest forbidden: {mpath}")
    if not mpath.exists():
        if (bdir / "chimera").exists() or (bdir / "chimera").is_symlink():
            raise store.ChimeraError("missing_manifest", f"backup chimera/ exists without {CHIMERA_BACKUP_MANIFEST}")
        return {"present": False, "restored_files": 0, "rewritten": 0, "verified_ok": True}
    manifest = store.read_json(mpath)
    if manifest.get("schema") != CHIMERA_BACKUP_SCHEMA or not isinstance(manifest.get("files"), list):
        raise store.ChimeraError("corrupt_backup", f"Invalid {CHIMERA_BACKUP_MANIFEST}")
    files = manifest["files"]
    if manifest.get("tree_digest") != "sha256:" + digest_of(files):
        raise store.ChimeraError("corrupt_backup", f"tree_digest mismatch in {CHIMERA_BACKUP_MANIFEST}")
    b_ch = bdir / "chimera"
    if b_ch.is_symlink():
        raise store.ChimeraError("symlink_forbidden", f"Symlink chimera dir in backup: {b_ch}")
    src_base = b_ch.resolve()
    dst_root = guards.assert_no_symlink_ancestors(dest_home, "chimera")
    dst_base = dst_root.resolve()
    restored = 0
    for item in files:
        if not isinstance(item, dict):
            raise store.ChimeraError("corrupt_backup", "Manifest entry must be a JSON object")
        rel = _safe_rel_posix(item.get("path"))
        sz, want_sha = item.get("size"), item.get("sha256")
        bad_meta = (
            isinstance(sz, bool) or not isinstance(sz, int) or sz < 0
            or not isinstance(want_sha, str) or len(want_sha) != 64
        )
        if bad_meta:
            raise store.ChimeraError("corrupt_backup", f"Invalid size/sha256 for {rel!r}")
        src = b_ch / rel
        if src.is_symlink() or not src.is_file():
            raise store.ChimeraError("missing_backup_file", f"Missing chimera backup file: {rel}")
        try:
            src.resolve().relative_to(src_base)
        except ValueError as err:
            raise store.ChimeraError("unsafe_manifest_path", f"Backup path escapes root: {rel}") from err
        if src.stat().st_size != sz or file_sha256(src) != want_sha:
            raise store.ChimeraError("snapshot_tampered", f"Backup SHA-256 mismatch: {rel}")
        cur_d = dst_root
        for part in PurePosixPath(rel).parts[:-1]:
            cur_d = cur_d / part
            if cur_d.is_symlink():
                raise store.ChimeraError("symlink_forbidden", f"Symlink destination directory: {cur_d}")
        dst = dst_root / rel
        if dst.is_symlink():
            raise store.ChimeraError("symlink_forbidden", f"Symlink destination file: {dst}")
        try:
            dst.resolve().relative_to(dst_base)
        except ValueError as err:
            raise store.ChimeraError("unsafe_manifest_path", f"Destination path escapes root: {rel}") from err
        store.copy_regular_bounded(src, dst)
        if "_files/" in rel:
            os.chmod(dst, 0o444)
        restored += 1

    src_str = str(Path(source_home).expanduser().resolve()).rstrip("/")
    dst_str = str(Path(dest_home).expanduser().resolve()).rstrip("/")
    rewritten = 0
    for sub in ("sources", "combinations"):
        sdir = dst_root / sub
        if not sdir.is_dir():
            continue
        for jp in sorted(sdir.glob("*.json")):
            doc = store.read_json(jp)
            changed = False
            for key in ("origin", "executor_dir", "executor_yaml"):
                val = doc.get(key)
                if isinstance(val, str):
                    if val == src_str:
                        new_v = dst_str
                    elif val.startswith(src_str + "/"):
                        new_v = dst_str + val[len(src_str):]
                    else:
                        new_v = val
                    if new_v != val:
                        doc[key] = new_v
                        changed = True
            if changed:
                if sub == "sources" and not doc.get("files"):
                    doc["content_digest"] = "sha256:" + digest_of({
                        "origin": doc["origin"], "ref": doc["ref"], "license": doc["license"],
                    })
                store.atomic_write_json(jp, doc)
                rewritten += 1

    ver = verify_chimera_home(dest_home)
    if not ver["ok"]:
        raise store.ChimeraError("chimera_migration_verify_failed", f"Restored chimera failed verify: {ver['errors']}")
    return {"present": True, "restored_files": restored, "rewritten": rewritten, "verified_ok": True, "verify": ver}
