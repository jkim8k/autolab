"""Frozen-candidate external certification on isolated final_certification split (EV-01, P1/P3 compliant).

Separates iterative dev exploration from one-shot external certification of a frozen candidate pin
against approved_baseline. Records immutable autolab_p.certification.v1 JSON under <home>/certifications/
and NEVER injects certification results back into observe_problem() or Auto Mode prompts.
MODULE_VERSION 1.2 (1.1: causal envelope; 1.2: pre-run atomic record & scoped extra_env without os.environ mutation)
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import agent_loop, agent_sandbox, pipeline
from .agent_backends import AutoModeError

MODULE_VERSION = "1.2"
CERT_SCHEMA = "autolab_p.certification.v1"
CERT_BACKUP_SCHEMA = "autolab_p.certifications_backup.v1"
CERT_BACKUP_MANIFEST = "certifications_manifest.json"
DEFAULT_SLOT_SECONDS = 600
_CERT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


def certifications_dir(home: Path | str) -> Path:
    return Path(home) / "certifications"


def _atomic_write_json(target: Path, doc: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cert-", dir=str(target.parent))
    try:
        raw = (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _cert_digest(body: dict[str, Any]) -> str:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _disk_tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts:
                rel = p.relative_to(root).as_posix()
                h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def get_certification(home: Path | str, cert_id: str) -> dict[str, Any] | None:
    if not isinstance(cert_id, str) or not _CERT_ID_RE.fullmatch(cert_id):
        raise AutoModeError("bad_cert_id", f"malformed cert_id: {cert_id!r}")
    path = certifications_dir(home) / f"{cert_id}.json"
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AutoModeError("corrupt_certification_record", f"Corrupt {path}: {err}", {"path": str(path)}) from err
    if not isinstance(doc, dict) or doc.get("schema") != CERT_SCHEMA or doc.get("cert_id") != cert_id:
        raise AutoModeError(
            "corrupt_certification_record", f"Invalid certification record {path}", {"path": str(path)}
        )
    expected = doc.get("cert_digest")
    unsigned = {k: v for k, v in doc.items() if k != "cert_digest"}
    if not isinstance(expected, str) or _cert_digest(unsigned) != expected:
        raise AutoModeError(
            "corrupt_certification_record", f"Certification digest mismatch in {path}", {"path": str(path)}
        )
    return doc


def list_certifications(
    home: Path | str, problem_id: str | None = None, *, errors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    root = certifications_dir(home)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        try:
            rec = get_certification(home, path.stem)
        except AutoModeError as err:
            if errors is None or err.reason not in ("corrupt_certification_record", "bad_cert_id"):
                raise
            errors.append({"path": str(path), "error": f"{err.reason}: {err}"})
            continue
        if rec is None:
            continue
        if problem_id is None or rec.get("problem_id") == problem_id:
            out.append(rec)
    out.sort(key=lambda r: (float(r.get("created_at") or 0.0), str(r.get("cert_id") or "")))
    return out


def certification_exp_ids(
    home: Path | str, *, errors: list[dict[str, Any]] | None = None,
) -> set[str]:
    if errors is None:
        return {str(r["exp_id"]) for r in list_certifications(home) if r.get("exp_id")}
    root = certifications_dir(home)
    if not root.is_dir():
        return set()
    out: set[str] = set()
    for path in sorted(root.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            errors.append({"path": str(path), "error": f"{type(err).__name__}: {err}"})
            continue
        if isinstance(doc, dict) and doc.get("exp_id"):
            out.add(str(doc["exp_id"]))
    return out


def _build_cert_exp(
    problem_id: str,
    cert_id: str,
    specs: agent_sandbox.WorkspaceSpecs,
    cand_pin: str,
    base_pin: str | None,
) -> dict[str, Any]:
    base_exp = specs.baseline_exp if isinstance(specs.baseline_exp, dict) else {}
    tier = str(base_exp.get("evidence_tier") or "smoke")
    seeds = list(base_exp.get("seeds") or [1])
    raw_compute = base_exp.get("compute")
    compute_doc = dict(raw_compute) if isinstance(raw_compute, dict) else {"max_seconds_per_run": 60}
    raw_per = compute_doc.get("max_seconds_per_run")
    per_slot_s = float(raw_per) if raw_per is not None else float(DEFAULT_SLOT_SECONDS)
    base_lim = dict(base_exp.get("limits") or {})
    base_crit = base_exp.get("criteria") if isinstance(base_exp.get("criteria"), dict) else {}
    use_ab = bool(base_pin and base_pin != cand_pin)
    n_slots = len(seeds) * (2 if use_ab else 1)
    limits_doc = {
        "total_seconds": max(math.ceil(per_slot_s * n_slots), math.ceil(float(base_lim.get("total_seconds") or 0))),
        "max_runs": max(n_slots, int(base_lim.get("max_runs") or 0)),
    }
    exp_name = agent_sandbox.sanitize_project_name(f"cert-{problem_id[:14]}-{cert_id[-8:]}", f"cert-{cert_id[-8:]}")
    if use_ab:
        sup_rule = str(base_crit.get("supported_if") or ("> 0.0" if specs.higher_is_better else "< 0.0"))
        not_sup_rule = str(base_crit.get("not_supported_if") or ("<= 0.0" if specs.higher_is_better else ">= 0.0"))
        design: dict[str, Any] = {
            "kind": "ab",
            "arms": {"baseline": {"executor": base_pin}, "candidate": {"executor": cand_pin}},
        }
        criteria: dict[str, Any] = {
            "evaluator": specs.evaluator,
            "metric": specs.metric,
            "compare": "candidate - baseline",
            "supported_if": sup_rule,
            "not_supported_if": not_sup_rule,
        }
        hyp = f"External final_certification of frozen candidate {cand_pin} vs baseline {base_pin}"
        extra_exec: dict[str, Any] = {}
    else:
        design = {"kind": "single"}
        criteria = {"evaluator": specs.evaluator, "metric": specs.metric}
        hyp = f"External final_certification of frozen candidate {cand_pin}"
        extra_exec = {"executor": cand_pin}
    exp_doc: dict[str, Any] = {
        "schema": "autolab.exp.v1",
        "name": exp_name,
        "version": "1",
        "evidence_tier": tier,
        "hypothesis": hyp[:1800],
        "description": f"Isolated final_certification run ({cert_id}) for problem {problem_id}."[:4000],
        "runtime": specs.runtime,
        "benchmark": specs.benchmark,
        **extra_exec,
        "design": design,
        "seeds": seeds,
        "criteria": criteria,
        "compute": compute_doc,
        "limits": limits_doc,
    }
    if specs.environment:
        exp_doc["environment"] = specs.environment
    return exp_doc


def certify_candidate(
    lab: pipeline.PhysLab,
    problem_id: str,
    *,
    pin: str,
    baseline_pin: str | None = None,
    granted_by: str = "owner",
    actor: str = "cli:autolab-p",
    surface: str | None = None,
    parent_msg_id: str | None = None,
) -> dict[str, Any]:
    """Run one isolated final_certification evaluation for a frozen registered candidate pin."""
    if not isinstance(pin, str) or "@" not in pin or not pin.strip():
        raise AutoModeError("invalid_candidate_pin", f"certification requires registered 'name@version' pin: {pin!r}")
    if not isinstance(granted_by, str) or not granted_by.strip():
        raise AutoModeError("missing_granted_by", "certification requires non-empty granted_by")
    cand_pin = pin.strip()
    writer, prob, ws = agent_loop.prepare_problem_workspace(lab, problem_id=problem_id, register=True)
    tid = pipeline.trace_id_for(prob["problem_id"])
    validated_parent: str | None = None
    if parent_msg_id is not None and str(parent_msg_id).strip():
        try:
            found_p = pipeline.find_message(writer.home, str(parent_msg_id).strip())
        except pipeline.EnvelopeError as err:
            raise AutoModeError("invalid_parent_msg_id", str(err), err.detail) from err
        if found_p is None or found_p.get("trace_id") != tid:
            raise AutoModeError(
                "invalid_parent_msg_id",
                f"parent_msg_id {parent_msg_id!r} does not belong to trace {tid!r}",
                {"parent_msg_id": parent_msg_id, "trace_id": tid},
            )
        validated_parent = str(found_p["msg_id"])
    agent_sandbox.assert_sim_only_workspace(ws=ws)
    specs = agent_sandbox.scan_workspace_specs(ws)
    if not specs.runtime or not specs.benchmark or not specs.evaluator or not specs.metric:
        raise AutoModeError("incomplete_workspace", f"workspace {ws} is missing runtime/benchmark/evaluator specs")

    exec_by_pin = {s["pin"]: s for s in pipeline.specs(writer, "executor")}
    if cand_pin not in exec_by_pin:
        raise AutoModeError(
            "unregistered_candidate_pin",
            f"candidate pin {cand_pin!r} is not registered in ledger; register and freeze before certifying",
            {"pin": cand_pin},
        )
    cand_digest = str(exec_by_pin[cand_pin]["digest"])

    eff_base: str | None = None
    if baseline_pin is not None and str(baseline_pin).strip():
        eff_base = str(baseline_pin).strip()
    elif prob.get("approved_baseline"):
        eff_base = str(prob["approved_baseline"]).strip()
    base_digest: str | None = None
    if eff_base is not None:
        if eff_base not in exec_by_pin:
            raise AutoModeError(
                "unregistered_baseline_pin",
                f"baseline pin {eff_base!r} is not registered in ledger",
                {"baseline_pin": eff_base},
            )
        base_digest = str(exec_by_pin[eff_base]["digest"])

    bm_by_pin = {s["pin"]: s for s in pipeline.specs(writer, "benchmark")}
    if specs.benchmark not in bm_by_pin:
        raise AutoModeError("unknown_benchmark", f"benchmark {specs.benchmark!r} is not registered")
    bm_ledger_digest = str(bm_by_pin[specs.benchmark]["digest"])
    bm_disk_before = _disk_tree_digest(ws / "benchmark")

    cert_id = f"cert-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:10]}"
    exp_doc = _build_cert_exp(prob["problem_id"], cert_id, specs, cand_pin, eff_base)
    is_phys = bool(specs.is_physical)
    plan_fn = pipeline.plan_physical if is_phys else pipeline.core_plan
    run_fn = pipeline.run_physical if is_phys else pipeline.core_run
    planned = plan_fn(writer, exp_doc)
    if planned.get("clearance_required"):
        raise AutoModeError("auto_mode_hardware_forbidden", "hardware clearance required; certification refused")

    surf = surface or f"autolab-p certify {MODULE_VERSION}"
    planned_eid = str(planned["exp_id"])
    started_at = time.time()
    target = certifications_dir(writer.home) / f"{cert_id}.json"
    pre_body: dict[str, Any] = {
        "schema": CERT_SCHEMA,
        "cert_id": cert_id,
        "status": "running",
        "problem_id": prob["problem_id"],
        "evaluation_scope": "final_certification",
        "candidate_pin": cand_pin,
        "candidate_digest": cand_digest,
        "baseline_pin": eff_base,
        "baseline_digest": base_digest,
        "benchmark_pin": specs.benchmark,
        "benchmark_digest": bm_ledger_digest,
        "environment_pin": specs.environment,
        "exp_id": planned_eid,
        "primary_metric": specs.metric,
        "granted_by": granted_by.strip(),
        "actor": actor,
        "created_at": started_at,
    }
    _atomic_write_json(target, {**pre_body, "cert_digest": _cert_digest(pre_body)})

    try:
        done = run_fn(
            writer, exp_doc, planned["plan_digest"], granted_by.strip(),
            detach=False, actor=actor, surface=surf,
            extra_env={"AUTOLAB_EVAL_SCOPE": "final_certification"},
        )
        bm_after = next(
            (s.get("digest") for s in pipeline.specs(writer, "benchmark") if s.get("pin") == specs.benchmark), None,
        )
        if bm_after != bm_ledger_digest or _disk_tree_digest(ws / "benchmark") != bm_disk_before:
            raise AutoModeError(
                "benchmark_mutated", f"immutable benchmark {specs.benchmark} changed during certification",
            )

        eid = str(done["exp_id"])
        comp = pipeline.compare(writer, eid, record=False)
        rev = pipeline.review(writer, eid, problem_id=prob["problem_id"])
        use_ab = bool(eff_base and eff_base != cand_pin)
        cand_arm = "candidate" if use_ab else "run"
        base_arm = "baseline" if use_ab else None
        arms_j = comp.get("arms") or {}
        c_raw = (arms_j.get(cand_arm) or {}).get("mean")
        b_raw = (arms_j.get(base_arm) or {}).get("mean") if base_arm else None
        cand_score = float(c_raw) if isinstance(c_raw, (int, float)) and not isinstance(c_raw, bool) else None
        base_score = float(b_raw) if isinstance(b_raw, (int, float)) and not isinstance(b_raw, bool) else None
        gen = agent_loop.extract_generalization(writer, eid, target_arm=cand_arm)
        eff_parent = validated_parent
        if eff_parent is None:
            prev = (
                pipeline.latest_message(writer.home, tid, kind="review")
                or pipeline.latest_message(writer.home, tid, kind="run")
                or pipeline.latest_message(writer.home, tid, kind="stage")
            )
            eff_parent = prev["msg_id"] if prev else None
        cert_env = pipeline.emit_message(
            writer.home,
            trace_id=tid,
            producer="certification.certify_candidate",
            kind="certification",
            subject_id=cert_id,
            payload={
                "cert_id": cert_id, "problem_id": prob["problem_id"], "candidate_pin": cand_pin,
                "baseline_pin": eff_base, "exp_id": eid, "review_id": rev.get("review_id"),
                "verdict": comp.get("verdict"), "review_verdict": rev.get("verdict"),
            },
            parent_msg_id=eff_parent,
        )

        body: dict[str, Any] = {
            **pre_body,
            "status": "certified",
            "exp_id": eid,
            "review_id": rev.get("review_id"),
            "verdict": comp.get("verdict"),
            "review_verdict": rev.get("verdict"),
            "candidate_score": cand_score,
            "baseline_score": base_score,
            "delta": (comp.get("delta") or {}).get("mean"),
            "held_out_score": gen.get("held_out_score"),
            "secondary": gen.get("secondary") or {},
            "finished_at": time.time(),
            "msg_id": cert_env["msg_id"],
            "parent_msg_id": cert_env["parent_msg_id"],
            "trace_id": cert_env["trace_id"],
        }
        record = {**body, "cert_digest": _cert_digest(body)}
        _atomic_write_json(target, record)
        return {**record, "path": str(target)}
    except BaseException as err:
        fail_body = {
            **pre_body,
            "status": "failed",
            "error": f"{getattr(err, 'reason', type(err).__name__)}: {err}"[:500],
            "finished_at": time.time(),
        }
        _atomic_write_json(target, {**fail_body, "cert_digest": _cert_digest(fail_body)})
        raise


def register_cli(sub: Any) -> None:
    p = sub.add_parser(
        "certify",
        help="run isolated final_certification on a frozen candidate pin (never injected into exploration)",
    )
    p.add_argument("problem_id")
    p.add_argument("--pin", dest="pin")
    p.add_argument("--baseline", dest="baseline_pin")
    p.add_argument("--granted-by", dest="granted_by", default="owner")
    p.add_argument("--list", dest="list_only", action="store_true")


def dispatch_cli(lab: pipeline.PhysLab, args: Any) -> Any:
    if args.list_only:
        return list_certifications(lab.home, problem_id=args.problem_id)
    if not args.pin:
        raise AutoModeError("missing_pin", "certify requires --pin <frozen_pin> (or --list)")
    return certify_candidate(
        lab,
        args.problem_id,
        pin=args.pin,
        baseline_pin=args.baseline_pin,
        granted_by=args.granted_by,
        actor="cli:autolab-p",
        surface=f"autolab-p cli certify {MODULE_VERSION}",
    )
