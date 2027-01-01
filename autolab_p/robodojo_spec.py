"""External RoboDojo adapter spec validation (0-exec), verification scope metadata, and parity comparison (A09).

MODULE_VERSION 1.1 (1.0: experimental disclosure, pinned spec; 1.1: spec_digest, non-rounded parity, NaN/weight/cat)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import yaml

MODULE_VERSION = "1.1"
ADAPTER_SCHEMA = "autolab_p.robodojo_adapter.v1"
PARITY_SCHEMA = "autolab_p.robodojo_parity.v1"
ADAPTER_STATUS = "experimental"
VERIFIED_ON_OFFICIAL_ENV = False

_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_CLAUDE_RE = re.compile(r"(?:^|[^a-z])(?:claude|anthropic)(?:[^a-z]|$)", re.I)


class RobodojoError(RuntimeError):
    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def verification_scope() -> dict[str, Any]:
    """Return honest verification scope metadata separating 2D smoke example from external RoboDojo adapter."""
    return {
        "adapter_status": ADAPTER_STATUS,
        "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
        "self_contained_2d_example": {
            "label_en": "Self-contained 2D example (smoke)",
            "label_ko": "자체 2D 예제 (smoke)",
            "evidence_tier": "smoke",
            "can_promote_to_real": False,
        },
        "external_adapter": {
            "label_en": "External RoboDojo Adapter (experimental — unverified on official env)",
            "label_ko": "외부 RoboDojo 어댑터 (실험적 · 공식 환경 미검증)",
            "adapter_status": ADAPTER_STATUS,
            "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
            "verified_locally": [
                "pinned_spec_validation_0_exec",
                "episode_id_parity_and_raw_vs_weighted_mean",
                "episode_level_crash_recovery_zero_duplicate_zero_drop",
                "single_runner_reassignment_flock",
                "per_episode_agent_memory_isolation",
                "official_submission_freeze_separation",
            ],
            "unverified_external": [
                "official_robodojo_simulator_environment",
                "official_agent_track_submission_server",
            ],
            "unmanned_real_hardware": "out_of_scope",
        },
    }


def _bad(cfg_path: Path, field: str, msg: str) -> RobodojoError:
    return RobodojoError(
        "invalid_robodojo_spec", f"{cfg_path}: {msg}", {"file": str(cfg_path), "field": field},
    )


def load_spec(config_path: Path | str) -> tuple[Path, dict[str, Any], Path]:
    cfg_path = Path(config_path).expanduser().resolve()
    if not cfg_path.is_file():
        raise RobodojoError("missing_spec", f"RoboDojo adapter config not found: {cfg_path}", {"file": str(cfg_path)})
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise RobodojoError("invalid_yaml", f"{cfg_path}: {err}", {"file": str(cfg_path)}) from err
    if not isinstance(raw, dict) or raw.get("schema") != ADAPTER_SCHEMA:
        raise _bad(cfg_path, "schema", f"schema must be {ADAPTER_SCHEMA!r}")
    adapter = raw.get("adapter")
    if not isinstance(adapter, str) or not _NAME_RE.fullmatch(adapter):
        raise _bad(cfg_path, "adapter", f"invalid adapter name: {adapter!r}")
    repo_rev = raw.get("repo_rev")
    if not isinstance(repo_rev, str) or len(repo_rev.strip()) < 4:
        raise _bad(cfg_path, "repo_rev", "repo_rev must be a pinned revision string (>= 4 chars)")
    sub_revs = raw.get("submodule_revs") if raw.get("submodule_revs") is not None else {}
    if not isinstance(sub_revs, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and len(v.strip()) >= 4 for k, v in sub_revs.items()
    ):
        raise _bad(cfg_path, "submodule_revs", "submodule_revs must map strings to pinned revisions")
    asset_digest = raw.get("asset_digest")
    if not isinstance(asset_digest, str) or not _SHA_RE.fullmatch(asset_digest):
        raise _bad(cfg_path, "asset_digest", "asset_digest must match sha256:<64-hex>")

    ps = raw.get("policy_server")
    ep_ok = isinstance(ps, dict) and bool(str(ps.get("endpoint") or "").strip())
    mr_ok = isinstance(ps, dict) and bool(str(ps.get("model_rev") or "").strip())
    if not (ep_ok and mr_ok):
        raise _bad(cfg_path, "policy_server", "policy_server requires non-empty endpoint and model_rev")
    if _CLAUDE_RE.search(f"{ps.get('endpoint', '')} {ps.get('model_rev', '')}"):
        raise RobodojoError(
            "claude_code_prohibited",
            f"{cfg_path}: Claude/Anthropic policy backend is prohibited under MITNC-1.0",
            {"file": str(cfg_path), "field": "policy_server"},
        )

    ev = raw.get("eval_config")
    if not isinstance(ev, dict):
        raise _bad(cfg_path, "eval_config", "eval_config must be an object")
    track = ev.get("track")
    if track not in ("development", "official_frozen"):
        raise _bad(cfg_path, "eval_config.track", "track must be 'development' or 'official_frozen'")
    suite = str(ev.get("benchmark_suite") or "").strip()
    if not suite:
        raise _bad(cfg_path, "eval_config.benchmark_suite", "benchmark_suite must be non-empty")
    raw_eps = ev.get("episodes")
    if not isinstance(raw_eps, list) or not raw_eps:
        raise _bad(cfg_path, "eval_config.episodes", "episodes must be a non-empty list")
    episodes: list[dict[str, Any]] = []
    seen_ep: set[str] = set()
    for i, item in enumerate(raw_eps):
        if not isinstance(item, dict) or not isinstance(item.get("episode_id"), str):
            raise _bad(cfg_path, f"eval_config.episodes[{i}]", "each episode needs string episode_id")
        eid = item["episode_id"]
        if not _ID_RE.fullmatch(eid) or eid in seen_ep:
            raise _bad(cfg_path, f"eval_config.episodes[{i}].episode_id", f"invalid or duplicate episode_id: {eid!r}")
        seen_ep.add(eid)
        wt = item.get("weight", 1.0)
        if isinstance(wt, bool) or not isinstance(wt, (int, float)) or not math.isfinite(wt) or wt <= 0:
            raise _bad(cfg_path, f"eval_config.episodes[{i}].weight", "weight must be a positive finite number")
        episodes.append({"episode_id": eid, "category": str(item.get("category") or "default"), "weight": float(wt)})

    raw_w = ev.get("aggregation_weights") or {}
    if not isinstance(raw_w, dict) or not all(
        isinstance(k, str) and not isinstance(v, bool) and isinstance(v, (int, float))
        and math.isfinite(v) and v > 0
        for k, v in raw_w.items()
    ):
        raise _bad(
            cfg_path, "eval_config.aggregation_weights",
            "aggregation_weights must map keys to positive finite numbers",
        )

    raw_frozen = ev.get("submission_frozen", track == "official_frozen")
    if not isinstance(raw_frozen, bool):
        raise _bad(cfg_path, "eval_config.submission_frozen", "submission_frozen must be a boolean")
    raw_to = ps.get("timeout_s", 60.0)
    if isinstance(raw_to, bool) or not isinstance(raw_to, (int, float)) or not math.isfinite(raw_to) or raw_to <= 0:
        raise _bad(cfg_path, "policy_server.timeout_s", "policy_server.timeout_s must be a positive finite number")

    if raw.get("agent_memory_isolation") != "per_episode":
        raise _bad(
            cfg_path, "agent_memory_isolation",
            "agent_memory_isolation must be 'per_episode' (separate researcher memory from episode memory)",
        )
    runner = raw.get("runner")
    if not isinstance(runner, dict) or runner.get("recovery_unit") != "episode":
        raise _bad(cfg_path, "runner.recovery_unit", "runner.recovery_unit must be 'episode'")
    argv = runner.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x.strip() for x in argv):
        raise _bad(cfg_path, "runner.argv", "runner.argv must be a non-empty list of strings")
    if any(_CLAUDE_RE.search(tok) for tok in argv):
        raise RobodojoError(
            "claude_code_prohibited",
            f"{cfg_path}: Claude CLI invocation is prohibited under MITNC-1.0",
            {"file": str(cfg_path), "field": "runner.argv"},
        )
    workdir = (cfg_path.parent / str(runner.get("workdir") or ".")).resolve()

    bud = raw.get("budget")
    if not isinstance(bud, dict):
        raise _bad(cfg_path, "budget", "budget must be an object with positive wall_seconds")
    wall_s = bud.get("wall_seconds")
    if isinstance(wall_s, bool) or not isinstance(wall_s, (int, float)) or not math.isfinite(wall_s) or wall_s <= 0:
        raise _bad(cfg_path, "budget.wall_seconds", "budget.wall_seconds must be a positive finite number")
    raw_att = bud.get("max_attempts_per_episode", 3)
    if isinstance(raw_att, bool) or not isinstance(raw_att, int) or raw_att < 1 or raw_att > 10:
        raise _bad(
            cfg_path, "budget.max_attempts_per_episode",
            "max_attempts_per_episode must be an integer in [1, 10]",
        )

    spec = {
        "schema": ADAPTER_SCHEMA,
        "adapter": adapter,
        "description": str(raw.get("description") or "").strip(),
        "repo_rev": repo_rev.strip(),
        "submodule_revs": {str(k): str(v).strip() for k, v in sub_revs.items()},
        "asset_digest": asset_digest,
        "policy_server": {
            "endpoint": str(ps["endpoint"]).strip(),
            "model_rev": str(ps["model_rev"]).strip(),
            "timeout_s": float(raw_to),
        },
        "eval_config": {
            "track": track,
            "benchmark_suite": suite,
            "episodes": episodes,
            "aggregation_weights": {str(k): float(v) for k, v in raw_w.items()},
            "submission_frozen": raw_frozen,
        },
        "runner": {"argv": list(argv), "workdir": str(runner.get("workdir") or "."), "recovery_unit": "episode"},
        "agent_memory_isolation": "per_episode",
        "budget": {"wall_seconds": float(wall_s), "max_attempts_per_episode": raw_att},
    }
    return cfg_path, spec, workdir


def spec_digest(spec: dict[str, Any]) -> str:
    """Deterministic SHA-256 over the pinned RoboDojo adapter specification."""
    body = {
        "adapter": spec.get("adapter"),
        "repo_rev": spec.get("repo_rev"),
        "submodule_revs": spec.get("submodule_revs"),
        "asset_digest": spec.get("asset_digest"),
        "policy_server": spec.get("policy_server"),
        "eval_config": spec.get("eval_config"),
        "runner": {"argv": (spec.get("runner") or {}).get("argv"), "recovery_unit": "episode"},
        "agent_memory_isolation": spec.get("agent_memory_isolation"),
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def check_robodojo_adapter(config_path: Path | str) -> dict[str, Any]:
    """Validate an external RoboDojo adapter config without executing any command (0-exec)."""
    cfg_path, spec, workdir = load_spec(config_path)
    return {
        "schema": "autolab_p.robodojo_check.v1",
        "ok": True,
        "executed": False,
        "adapter": spec["adapter"],
        "adapter_status": ADAPTER_STATUS,
        "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
        "verification_scope": verification_scope(),
        "config_file": str(cfg_path),
        "workdir": str(workdir),
        "workdir_exists": workdir.is_dir(),
        "pinned": {
            "repo_rev": spec["repo_rev"],
            "submodule_revs": spec["submodule_revs"],
            "asset_digest": spec["asset_digest"],
            "policy_server": spec["policy_server"],
        },
        "track": spec["eval_config"]["track"],
        "submission_frozen": spec["eval_config"]["submission_frozen"],
        "episode_count": len(spec["eval_config"]["episodes"]),
        "recovery_unit": "episode",
        "agent_memory_isolation": "per_episode",
        "argv": spec["runner"]["argv"],
        "budget": spec["budget"],
        "isolation": "unverified_host",
        "isolation_unverified": True,
    }


def _normalize_episode_records(
    source: Path | str | dict[str, Any] | list[dict[str, Any]], label: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    if isinstance(source, (str, Path)):
        p = Path(source).expanduser().resolve()
        if not p.is_file():
            raise RobodojoError("missing_results", f"{label} results file not found: {p}", {"file": str(p)})
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise RobodojoError("invalid_json", f"{label} results unreadable ({p}): {err}", {"file": str(p)}) from err
    else:
        doc = source
    meta: dict[str, Any] = {}
    if isinstance(doc, dict):
        rows = doc.get("episodes")
        if not isinstance(rows, list):
            raise RobodojoError("invalid_results", f"{label} results JSON must include list field 'episodes'")
        meta = {
            k: doc[k] for k in ("raw_episode_mean", "benchmark_weighted_mean", "aggregation_weights")
            if k in doc
        }
    elif isinstance(doc, list):
        rows = doc
    else:
        raise RobodojoError("invalid_results", f"{label} results must be an object with 'episodes' or a list")

    by_id: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(rows):
        if not isinstance(item, dict) or not item.get("episode_id"):
            raise RobodojoError("invalid_results", f"{label} episode[{i}] missing episode_id")
        eid = str(item["episode_id"])
        if eid in by_id:
            raise RobodojoError("duplicate_episode_id", f"{label} contains duplicate episode_id: {eid}")
        excluded = bool(item.get("excluded", False))
        success = bool(item.get("success", False))
        pscore = item.get("partial_score")
        if pscore is None:
            score_val = 1.0 if success else 0.0
        elif isinstance(pscore, bool) or not isinstance(pscore, (int, float)) or not math.isfinite(pscore):
            raise RobodojoError("invalid_results", f"{label} episode {eid} has non-numeric partial_score")
        else:
            score_val = float(pscore)
        wt = item.get("weight", 1.0)
        if isinstance(wt, bool) or not isinstance(wt, (int, float)) or not math.isfinite(wt) or wt <= 0:
            raise RobodojoError("invalid_results", f"{label} episode {eid} has invalid weight")
        by_id[eid] = {
            "episode_id": eid,
            "category": str(item.get("category") or "default"),
            "success": success,
            "partial_score": score_val,
            "excluded": excluded,
            "exclusion_reason": str(item.get("exclusion_reason") or "").strip(),
            "weight": float(wt),
        }
    return by_id, meta


def _validate_weights_map(raw: Any, label: str) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RobodojoError("invalid_weights", f"{label} weights must be a mapping")
    out: dict[str, float] = {}
    for k, v in raw.items():
        valid_v = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
        if not isinstance(k, str) or not valid_v:
            raise RobodojoError(
                "invalid_weights", f"{label} weight for {k!r} must be a positive finite number, got {v!r}",
            )
        out[k] = float(v)
    return out


def compute_episode_aggregates(
    episodes_by_id: dict[str, dict[str, Any]],
    *,
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute unrounded raw_episode_mean and benchmark_weighted_mean with denominator disclosure."""
    wmap = _validate_weights_map(weights, "aggregation")
    included = [ep for ep in episodes_by_id.values() if not ep.get("excluded")]
    excluded = [ep for ep in episodes_by_id.values() if ep.get("excluded")]
    n_inc = len(included)
    raw_mean = (sum(float(ep["partial_score"]) for ep in included) / n_inc) if n_inc else None
    success_rate = (sum(1.0 for ep in included if ep.get("success")) / n_inc) if n_inc else None

    weighted_num = 0.0
    weighted_den = 0.0
    used_custom_weights = False
    for ep in included:
        eid, cat = ep["episode_id"], str(ep.get("category") or "default")
        if eid in wmap:
            w = wmap[eid]
            used_custom_weights = True
        elif cat in wmap:
            w = wmap[cat]
            used_custom_weights = True
        else:
            w = float(ep.get("weight", 1.0))
            if abs(w - 1.0) > 1e-12:
                used_custom_weights = True
        weighted_num += float(ep["partial_score"]) * w
        weighted_den += w
    weighted_mean = (weighted_num / weighted_den) if weighted_den > 0 else None
    return {
        "total_episodes": len(episodes_by_id),
        "included_count": n_inc,
        "excluded_count": len(excluded),
        "excluded_reasons": sorted({ep["exclusion_reason"] or "excluded" for ep in excluded}),
        "success_count": sum(1 for ep in included if ep.get("success")),
        "success_rate": success_rate,
        "raw_episode_mean": raw_mean,
        "benchmark_weighted_mean": weighted_mean,
        "weighting_basis": "benchmark_weights" if used_custom_weights else "uniform_weights",
    }


def _effective_ep_weight(ep: dict[str, Any], wmap: dict[str, float]) -> float:
    eid, cat = ep["episode_id"], str(ep.get("category") or "default")
    if eid in wmap:
        return wmap[eid]
    if cat in wmap:
        return wmap[cat]
    return float(ep.get("weight", 1.0))


def compare_robodojo_parity(
    external_source: Path | str | dict[str, Any] | list[dict[str, Any]],
    adapter_source: Path | str | dict[str, Any] | list[dict[str, Any]],
    *,
    weights: dict[str, float] | None = None,
    tol: float = 1e-9,
) -> dict[str, Any]:
    """Compare raw external RoboDojo outputs against AutoLab adapter outputs (unrounded, NaN/weight/category safe)."""
    ext_eps, ext_meta = _normalize_episode_records(external_source, "external")
    adp_eps, adp_meta = _normalize_episode_records(adapter_source, "adapter")
    ext_w = (
        _validate_weights_map(ext_meta.get("aggregation_weights"), "external")
        if "aggregation_weights" in ext_meta else None
    )
    adp_w = (
        _validate_weights_map(adp_meta.get("aggregation_weights"), "adapter")
        if "aggregation_weights" in adp_meta else None
    )
    explicit_w = _validate_weights_map(weights, "explicit") if weights is not None else None
    eff_w = explicit_w if explicit_w is not None else (ext_w or adp_w or {})
    ext_agg = compute_episode_aggregates(ext_eps, weights=eff_w)
    adp_agg = compute_episode_aggregates(adp_eps, weights=eff_w)

    mismatches: list[dict[str, Any]] = []
    if ext_w is not None and adp_w is not None and ext_w != adp_w:
        mismatches.append({"kind": "aggregation_weights_mismatch", "external": ext_w, "adapter": adp_w})
    ext_ids, adp_ids = set(ext_eps), set(adp_eps)
    for eid in sorted(ext_ids - adp_ids):
        mismatches.append({"kind": "missing_in_adapter", "episode_id": eid})
    for eid in sorted(adp_ids - ext_ids):
        mismatches.append({"kind": "extra_in_adapter", "episode_id": eid})
    for eid in sorted(ext_ids & adp_ids):
        a, b = ext_eps[eid], adp_eps[eid]
        if a["category"] != b["category"]:
            mismatches.append({
                "kind": "category_mismatch", "episode_id": eid,
                "external": a["category"], "adapter": b["category"],
            })
        aw = _effective_ep_weight(a, eff_w)
        bw = _effective_ep_weight(b, eff_w)
        if abs(aw - bw) > tol:
            mismatches.append({
                "kind": "weight_mismatch", "episode_id": eid,
                "external": aw, "adapter": bw,
            })
        if a["success"] != b["success"]:
            mismatches.append({
                "kind": "success_mismatch", "episode_id": eid,
                "external": a["success"], "adapter": b["success"],
            })
        if abs(a["partial_score"] - b["partial_score"]) > tol:
            mismatches.append({
                "kind": "partial_score_mismatch", "episode_id": eid,
                "external": a["partial_score"], "adapter": b["partial_score"],
            })
        if a["excluded"] != b["excluded"] or a["exclusion_reason"] != b["exclusion_reason"]:
            mismatches.append({
                "kind": "exclusion_mismatch", "episode_id": eid,
                "external": {"excluded": a["excluded"], "reason": a["exclusion_reason"]},
                "adapter": {"excluded": b["excluded"], "reason": b["exclusion_reason"]},
            })

    for key in ("raw_episode_mean", "benchmark_weighted_mean"):
        ev, av = ext_agg[key], adp_agg[key]
        if (ev is None) != (av is None) or (ev is not None and av is not None and abs(ev - av) > tol):
            mismatches.append({"kind": f"{key}_mismatch", "external": ev, "adapter": av})
        for side, meta_d, comp_v in (("external", ext_meta, ev), ("adapter", adp_meta, av)):
            if key not in meta_d or meta_d[key] is None:
                continue
            rep_v = meta_d[key]
            if isinstance(rep_v, bool) or not isinstance(rep_v, (int, float)) or not math.isfinite(rep_v):
                mismatches.append({
                    "kind": f"{side}_reported_{key}_invalid", "reported": str(rep_v), "computed": comp_v,
                })
            elif comp_v is None or abs(float(rep_v) - comp_v) > tol:
                mismatches.append({
                    "kind": f"{side}_reported_{key}_mismatch", "reported": rep_v, "computed": comp_v,
                })

    return {
        "schema": PARITY_SCHEMA,
        "parity_ok": not mismatches,
        "mismatches": mismatches,
        "external_summary": ext_agg,
        "adapter_summary": adp_agg,
        "raw_episode_mean": adp_agg["raw_episode_mean"],
        "benchmark_weighted_mean": adp_agg["benchmark_weighted_mean"],
        "denominator": {
            "total": adp_agg["total_episodes"],
            "included": adp_agg["included_count"],
            "excluded": adp_agg["excluded_count"],
            "excluded_reasons": adp_agg["excluded_reasons"],
        },
        "adapter_status": ADAPTER_STATUS,
        "verified_on_official_env": VERIFIED_ON_OFFICIAL_ENV,
        "verification_scope": verification_scope(),
    }
