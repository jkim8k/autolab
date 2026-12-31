"""Server-side decision evidence verification & causal envelope binding (DC-01 / DC-02 / 9ebf6de8).

Verifies experiment/run existence, problem ownership, target_pin match, fresh review_id, and causal
parent_msg_id across SQLite ledger, project_runs, imports, and robodojo_evals with 0 writes on failure.
MODULE_VERSION 1.0 (1.0: DC-01 multi-store evidence verifier, manual_override guard, causal envelope chain)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from autolab import envelope as envelope_module
from autolab import pipeline as core_pipeline

from . import decisions as decisions_module
from . import problems as problems_module

MODULE_VERSION = "1.0"
_SAFE_STEM_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
DecisionError = decisions_module.DecisionError


def _read_json_if_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise DecisionError(
            "corrupt_evidence_record", f"Corrupt JSON evidence {path}: {err}", {"path": str(path)},
        ) from err
    return doc if isinstance(doc, dict) else None


def _scan_dir_exp_owners(
    root: Path, id_key: str, *, errors: list[dict[str, Any]] | None = None,
) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    if not root.is_dir():
        return owners
    for path in sorted(root.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            doc = _read_json_if_file(path)
        except DecisionError as err:
            if errors is None:
                raise
            errors.append({"path": str(path), "error": f"{err.reason}: {err}"})
            continue
        if not doc:
            continue
        eid, pid = doc.get(id_key), doc.get("problem_id")
        if isinstance(eid, str) and eid and isinstance(pid, str) and pid:
            owners.setdefault(eid, set()).add(pid)
    return owners


def _verify_sqlite_ownership(
    lab: Any, problem_id: str, prob: dict[str, Any], exp_id: str, traced: dict[str, Any],
) -> None:
    home = Path(lab.home)
    explicit_owners: set[str] = set()
    scan_warnings: list[dict[str, Any]] = []
    for rec in problems_module.list_problem_records(home, errors=scan_warnings):
        if exp_id in (rec.get("experiment_ids") or []):
            explicit_owners.add(rec["problem_id"])
    for store_dir in (home / "certifications", home / "jobs"):
        explicit_owners |= _scan_dir_exp_owners(store_dir, "exp_id", errors=scan_warnings).get(exp_id, set())

    if problem_id in explicit_owners:
        return
    if explicit_owners:
        raise DecisionError(
            "experiment_problem_mismatch",
            f"Experiment {exp_id!r} belongs to {sorted(explicit_owners)}, not {problem_id!r}",
            {"problem_id": problem_id, "exp_id": exp_id, "owners": sorted(explicit_owners)},
        )
    exp_bm = (traced.get("specs") or {}).get("benchmark")
    prob_bm = prob.get("benchmark_pin")
    if prob_bm and exp_bm and exp_bm == prob_bm:
        return
    raise DecisionError(
        "experiment_problem_mismatch",
        f"Experiment {exp_id!r} (benchmark={exp_bm!r}) is not owned by problem {problem_id!r} (benchmark={prob_bm!r})",
        {"problem_id": problem_id, "exp_id": exp_id, "exp_benchmark": exp_bm, "problem_benchmark": prob_bm},
    )


def _ledger_exp_pins(traced: dict[str, Any], rev: dict[str, Any]) -> set[str]:
    pins: set[str] = set()
    ex = (traced.get("specs") or {}).get("executor")
    if isinstance(ex, str) and ex.strip():
        pins.add(ex.strip())
    for cfg in ((traced.get("design") or {}).get("arms") or {}).values():
        if isinstance(cfg, dict) and isinstance(cfg.get("executor"), str) and cfg["executor"].strip():
            pins.add(cfg["executor"].strip())
    for side in ("baseline", "candidate"):
        p = (rev.get(side) or {}).get("pin")
        if isinstance(p, str) and p.strip():
            pins.add(p.strip())
    return pins


def _ensure_review_envelope(home: Path, problem_id: str, exp_id: str, rev: dict[str, Any]) -> str:
    tid = envelope_module.trace_id_for(problem_id)
    existing_cert = envelope_module.latest_message(home, tid, kind="certification")
    if existing_cert is not None:
        certs_dir = home / "certifications"
        if certs_dir.is_dir():
            for cp in sorted(certs_dir.glob("*.json")):
                cdoc = _read_json_if_file(cp)
                if cdoc and cdoc.get("exp_id") == exp_id and cdoc.get("cert_id") == existing_cert.get("subject_id"):
                    return str(existing_cert["msg_id"])
    rev_id = str(rev.get("review_id") or exp_id)
    existing_rev = envelope_module.latest_message(home, tid, kind="review", subject_id=rev_id)
    if existing_rev is not None:
        return str(existing_rev["msg_id"])
    parent = (
        envelope_module.latest_message(home, tid, kind="run", subject_id=exp_id)
        or envelope_module.latest_message(home, tid, kind="job", subject_id=exp_id)
    )
    env = envelope_module.emit_message(
        home,
        trace_id=tid,
        producer="pipeline.review",
        kind="review",
        subject_id=rev_id,
        payload={
            "exp_id": exp_id, "review_id": rev_id, "verdict": rev.get("verdict"),
            "candidate_pin": (rev.get("candidate") or {}).get("pin"),
            "baseline_pin": (rev.get("baseline") or {}).get("pin"),
        },
        parent_msg_id=parent["msg_id"] if parent else None,
        deduplicate=True,
    )
    return str(env["msg_id"])


def _verify_sqlite_evidence(
    lab: Any, problem_id: str, prob: dict[str, Any], action: str, exp_id: str,
    target_pin: str | None, caller_rev_id: str | None, review_fn: Any,
) -> tuple[str | None, str | None, list[str], str | None]:
    traced = core_pipeline.trace(lab.core, exp_id)
    if "run" in traced:
        raise DecisionError("invalid_decision", f"exp_id must identify an experiment, not a run: {exp_id!r}")
    _verify_sqlite_ownership(lab, problem_id, prob, exp_id, traced)
    rev = review_fn(lab, exp_id, problem_id=problem_id)
    actual_rev_id = str(rev["review_id"])
    if caller_rev_id is not None and caller_rev_id != actual_rev_id:
        raise DecisionError(
            "stale_review_id",
            f"review_id {caller_rev_id!r} does not match current review {actual_rev_id!r} for {exp_id!r}",
            {"expected_review_id": actual_rev_id, "provided_review_id": caller_rev_id, "exp_id": exp_id},
        )
    exp_pins = _ledger_exp_pins(traced, rev)
    reg_execs = {s["pin"] for s in core_pipeline.specs(lab.core, "executor")}
    eff_pin = target_pin
    if not eff_pin and action == "adopt":
        eff_pin = (rev.get("candidate") or {}).get("pin")
    if eff_pin:
        if eff_pin not in exp_pins or eff_pin not in reg_execs:
            raise DecisionError(
                "invalid_target_pin",
                f"target_pin {eff_pin!r} is not a registered executor pin in experiment {exp_id!r}",
                {"target_pin": eff_pin, "exp_id": exp_id, "valid_pins": sorted(exp_pins & reg_execs)},
            )
    rev_refs = [str(r) for r in (rev.get("evidence_refs") or [])[:12] if str(r).strip()]
    ev_refs = [actual_rev_id, *(rev_refs if rev_refs else [exp_id])]
    parent_mid = _ensure_review_envelope(Path(lab.home), problem_id, exp_id, rev)
    return eff_pin, actual_rev_id, ev_refs, parent_mid


def _verify_external_evidence(
    home: Path, problem_id: str, action: str, exp_id: str, target_pin: str | None, caller_rev_id: str | None,
) -> tuple[str | None, str | None, list[str], str | None] | None:
    if not _SAFE_STEM_RE.fullmatch(exp_id):
        return None
    stores = (
        ("project_run", home / "project_runs" / f"{exp_id}.json", "autolab.project_run.v1", "run_id"),
        ("import", home / "imports" / f"{exp_id}.json", "autolab.imported_results.v1", "import_id"),
        ("robodojo_eval", home / "robodojo_evals" / exp_id / "summary.json", "autolab_p.robodojo_run.v1", "eval_id"),
    )
    for kind, path, schema, id_field in stores:
        doc = _read_json_if_file(path)
        if not doc or doc.get("schema") != schema or doc.get(id_field) != exp_id:
            continue
        if doc.get("problem_id") != problem_id:
            raise DecisionError(
                "experiment_problem_mismatch",
                f"{kind} {exp_id!r} belongs to problem {doc.get('problem_id')!r}, not {problem_id!r}",
                {"problem_id": problem_id, "exp_id": exp_id, "owner": doc.get("problem_id")},
            )
        rev = doc.get("review") if isinstance(doc.get("review"), dict) else {}
        actual_rev_id = str(rev["review_id"]) if rev.get("review_id") else None
        if caller_rev_id is not None and caller_rev_id != actual_rev_id:
            raise DecisionError(
                "stale_review_id",
                f"review_id {caller_rev_id!r} does not match current review {actual_rev_id!r} for {exp_id!r}",
                {"expected_review_id": actual_rev_id, "provided_review_id": caller_rev_id, "exp_id": exp_id},
            )
        valid_pins: set[str] = set()
        default_pin: str | None = None
        if kind == "project_run":
            proj = str(doc.get("project") or "")
            default_pin = (rev.get("candidate") or {}).get("pin") or f"{proj}@{exp_id}"
            valid_pins = {
                x for x in (
                    f"{proj}@{exp_id}", exp_id, (rev.get("candidate") or {}).get("pin"),
                    (rev.get("baseline") or {}).get("pin"),
                ) if isinstance(x, str) and x.strip()
            }
        elif kind == "import":
            default_pin = (rev.get("candidate") or {}).get("pin") or doc.get("candidate_label")
            valid_pins = {
                x for x in (
                    doc.get("candidate_label"), doc.get("baseline_label"),
                    (rev.get("candidate") or {}).get("pin"), (rev.get("baseline") or {}).get("pin"),
                ) if isinstance(x, str) and x.strip()
            }
        else:
            adp = str(doc.get("adapter") or "")
            default_pin = f"{adp}@{exp_id}" if adp else exp_id
            valid_pins = {x for x in (exp_id, f"{adp}@{exp_id}", adp) if x}
        eff_pin = target_pin or (default_pin if action == "adopt" else None)
        if eff_pin and eff_pin not in valid_pins:
            raise DecisionError(
                "invalid_target_pin",
                f"target_pin {eff_pin!r} does not match {kind} {exp_id!r} (valid: {sorted(valid_pins)})",
                {"target_pin": eff_pin, "exp_id": exp_id, "valid_pins": sorted(valid_pins)},
            )
        ev_refs = [x for x in (actual_rev_id, f"{kind}:{exp_id}") if x]
        parent_mid = None
        if actual_rev_id:
            parent_mid = _ensure_review_envelope(home, problem_id, exp_id, rev)
        return eff_pin, actual_rev_id, ev_refs, parent_mid
    return None


def _validate_caller_parent_msg(home: Path, problem_id: str, parent_msg_id: str) -> str:
    try:
        found = envelope_module.find_message(home, parent_msg_id)
    except envelope_module.EnvelopeError as err:
        raise DecisionError("invalid_parent_msg_id", str(err), err.detail) from err
    want_tid = envelope_module.trace_id_for(problem_id)
    if found is None or found.get("trace_id") != want_tid:
        raise DecisionError(
            "invalid_parent_msg_id",
            f"parent_msg_id {parent_msg_id!r} does not belong to trace {want_tid!r}",
            {"parent_msg_id": parent_msg_id, "trace_id": want_tid},
        )
    return str(found["msg_id"])


def verify_and_record_decision(
    lab: Any, problem_id: str, review_fn: Any, **kw: Any,
) -> dict[str, Any]:
    """Server-side DC-01 verifier + DC-02 single-lock atomic decision recorder."""
    try:
        pid = problems_module.validate_problem_id(problem_id)
    except problems_module.ProblemError as err:
        raise DecisionError("invalid_problem_id", str(err), err.detail) from err

    home = Path(lab.home)
    action = kw.get("action")
    exp_id = kw.get("exp_id")
    reason = kw.get("reason")
    manual_override = bool(kw.get("manual_override", False))
    raw_pin = kw.get("target_pin")
    clean_pin = str(raw_pin).strip() if isinstance(raw_pin, str) and raw_pin.strip() else None
    raw_rev = kw.get("review_id")
    caller_rev_id = str(raw_rev).strip() if isinstance(raw_rev, str) and raw_rev.strip() else None
    raw_parent = kw.get("parent_msg_id")
    caller_parent = str(raw_parent).strip() if isinstance(raw_parent, str) and raw_parent.strip() else None

    with problems_module.problem_lock(home, pid):
        prob = problems_module.load_problem_record(home, pid)
        needs_materialize = False
        if prob is None and core_pipeline.has_ledger(lab.core):
            synth = next(
                (
                    p for p in problems_module.assemble_problems(
                        home, core_pipeline.experiments(lab.core), errors=[],
                    )
                    if p["problem_id"] == pid
                ),
                None,
            )
            if synth is not None:
                prob = synth
                needs_materialize = True
        if prob is None:
            raise DecisionError("unknown_problem", f"problem {pid!r} not found", {"problem_id": pid})
        if action not in decisions_module.ACTIONS:
            raise DecisionError("invalid_decision_action", f"invalid action {action!r}", {"action": action})
        if not isinstance(exp_id, str) or not exp_id.strip():
            raise DecisionError("invalid_decision", "exp_id must be a non-empty string")
        eid = exp_id.strip()
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise DecisionError("invalid_decision", "reason must be a non-empty string (<= 2000 chars)")

        if caller_parent is not None:
            caller_parent = _validate_caller_parent_msg(home, pid, caller_parent)

        if manual_override:
            refs = decisions_module._norm_str_list(kw.get("evidence_refs"))
            if not refs:
                raise DecisionError(
                    "manual_override_requires_evidence",
                    "manual_override=True requires non-empty evidence_refs and reason",
                )
            if needs_materialize:
                problems_module.ensure_explicit_problem(home, prob)
            rec_kw = {
                **kw,
                "exp_id": eid,
                "target_pin": clean_pin,
                "review_id": caller_rev_id,
                "evidence_refs": refs,
                "parent_msg_id": caller_parent,
                "manual_override": True,
                "_evidence_verified": True,
            }
            return decisions_module.record_decision(home, pid, **rec_kw)

        in_ledger = False
        if core_pipeline.has_ledger(lab.core):
            in_ledger = any(e["exp_id"] == eid for e in core_pipeline.experiments(lab.core))

        if in_ledger:
            eff_pin, srv_rev_id, srv_refs, auto_parent = _verify_sqlite_evidence(
                lab, pid, prob, action, eid, clean_pin, caller_rev_id, review_fn,
            )
        else:
            ext = _verify_external_evidence(home, pid, action, eid, clean_pin, caller_rev_id)
            if ext is None:
                raise DecisionError(
                    "unknown_experiment",
                    f"Evidence {eid!r} not found in ledger, project_runs, imports, or robodojo_evals for {pid!r}",
                    {"problem_id": pid, "exp_id": eid},
                )
            eff_pin, srv_rev_id, srv_refs, auto_parent = ext

        if needs_materialize:
            problems_module.ensure_explicit_problem(home, prob)
        rec_kw = {
            **kw,
            "exp_id": eid,
            "target_pin": eff_pin,
            "review_id": srv_rev_id,
            "evidence_refs": srv_refs,
            "parent_msg_id": caller_parent or auto_parent,
            "manual_override": False,
            "_evidence_verified": True,
        }
        return decisions_module.record_decision(home, pid, **rec_kw)
