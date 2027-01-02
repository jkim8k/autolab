"""The linear execution pipeline: the only module that writes the ledger (I4).

MODULE_VERSION 2.8 (2.7: envelope & resume slots; 2.8: extra_env, allow_exec_reuse, retry/cancel fixes)
"""

import json
import math
import os
import sys
import time
import uuid
from pathlib import Path

from . import (
    digest, envelope as envelope_module, judge, metrics_index as metrics_index_module,
    ops, review as review_module, rpc, runner, spec,
)
from . import ledger as ledger_module
from . import node as node_module
from . import pool as placement
from . import store as store_module
from .digest import digest_of
from .ledger import DB_ERROR as DB_ERROR, FINAL, Ledger, LedgerError, weakest
from .ops import (
    DEFAULT_HOME as DEFAULT_HOME,
    NAME as NAME,
    PipelineError as PipelineError,
    _DetachedRun as _DetachedRun,
    _pid_alive as _pid_alive,
    backup_home,
    capture_cache as capture_cache,
    capture_runtime as capture_runtime,
    file_sha256 as file_sha256,
    hash_cache_dir as _hash_cache_dir,
    init_pool,
    verify_backup,
)
from .store import Store, StoreError, audit, seal

backup = backup_home
backup_verify = verify_backup
verify = verify_backup
pool_init = init_pool

DEFAULT_SECONDS, MAX_ATTEMPTS = 600, 2
MODULE_VERSION = "2.9"
MODULE_VERSIONS = {
    "digest": digest.MODULE_VERSION,
    "envelope": envelope_module.MODULE_VERSION,
    "store": store_module.MODULE_VERSION,
    "ledger": ledger_module.MODULE_VERSION,
    "spec": spec.MODULE_VERSION,
    "pool": placement.MODULE_VERSION,
    "node": node_module.MODULE_VERSION,
    "runner": runner.MODULE_VERSION,
    "judge": judge.MODULE_VERSION,
    "review": review_module.MODULE_VERSION,
    "metrics_index": metrics_index_module.MODULE_VERSION,
    "rpc": rpc.MODULE_VERSION,
    "ops": ops.MODULE_VERSION,
    "pipeline": MODULE_VERSION,
}
EnvelopeError = envelope_module.EnvelopeError
emit_message = envelope_module.emit_message
list_messages = envelope_module.list_messages
find_message = envelope_module.find_message
latest_message = envelope_module.latest_message
verify_message_chain = envelope_module.verify_chain
trace_id_for = envelope_module.trace_id_for
payload_digest_of = envelope_module.payload_digest_of
_TRACE_KEYS = (
    "run_id", "slot", "stage", "evaluator", "phase", "attempt", "state", "stage_key",
    "composition_digest", "input_run", "binding", "environment", "tier", "job_digest",
    "evidence_digest", "refusal", "launch", "collection", "task", "official",
    "intervention", "started_at", "ended_at", "metrics",
)
start_detached = start_background = ops.start_detached


class Lab:
    module_versions = MODULE_VERSIONS

    def __init__(self, home=None, pool=None, artifacts=None, read_only=False, allow_missing=False):
        self.home, self.read_only = Path(home or DEFAULT_HOME), read_only
        self.audits, self.threads = {}, {}
        self.ledger = Ledger(self.home, read_only=read_only, allow_missing=allow_missing)
        self.store = Store(artifacts or os.environ.get("AUTOLAB_ARTIFACTS") or (self.home / "artifacts"))
        self._pool_static, self._pool_path, self._pool_cache, self._pool_explicit = None, None, None, False
        if isinstance(pool, (str, Path)):
            self._pool_path, self._pool_explicit = Path(pool), True
            self._load_pool()
        elif pool is not None:
            self._pool_static = pool
        else:
            self._pool_path = self.home / "pool.yaml"

    def _load_pool(self):
        st = self._pool_path.stat()
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        if self._pool_cache is None or self._pool_cache[0] != key:
            try:
                self._pool_cache = (key, spec.load(self._pool_path, "pool"))
            except Exception:
                self._pool_cache = None
                raise
        return self._pool_cache[1]

    @property
    def pool(self):
        if self._pool_static is not None:
            return self._pool_static
        if not self._pool_path:
            return None
        try:
            return self._load_pool()
        except FileNotFoundError:
            self._pool_cache = None
            return None

    def need_pool(self):
        pool = self.pool
        if not pool:
            where = self._pool_path or (self.home / "pool.yaml")
            raise PipelineError("no_pool", f"no pool configured (create {where} or pass --pool)")
        return pool


def _audit(lab, manifest):
    if not lab.read_only or not manifest:
        return audit(lab.store, manifest)
    try:
        stats = []
        for item in manifest["files"]:
            st = lab.store.path(item["sha256"]).stat()
            stats.append((item["sha256"], st.st_size, st.st_mtime_ns, st.st_ino))
        key = (digest_of(manifest), tuple(stats))
    except (OSError, KeyError, TypeError, StoreError):
        return audit(lab.store, manifest)
    if key not in lab.audits:
        lab.audits[key] = audit(lab.store, manifest)
    return lab.audits[key]


def _exp(exp):
    return spec.load(exp, "exp") if isinstance(exp, (str, Path)) else spec.validate(exp, "exp")


def _document(lab, exp, modules=None, options=None):
    return spec.compose(lab.ledger, None if exp is None else _exp(exp), modules, options)


def _require(required):
    if not required:
        return
    if not isinstance(required, dict):
        raise PipelineError("module_version_mismatch", "require_modules is {module: version}")
    wrong = {
        mod: {"required": ver, "running": MODULE_VERSIONS.get(mod)}
        for mod, ver in sorted(required.items())
        if MODULE_VERSIONS.get(mod) != str(ver)
    }
    if wrong:
        raise PipelineError("module_version_mismatch", f"{sorted(wrong)} differ", modules=wrong)


def _target(lab, target):
    try:
        return placement.target_of(lab.need_pool(), target) and dict(target)
    except placement.NoPlacement as refusal:
        raise PipelineError(refusal.reason, str(refusal), reasons=refusal.reasons) from None


def _check_int(val, lo, hi, reason, name):
    if isinstance(val, bool) or not isinstance(val, int) or not lo <= val <= hi:
        raise PipelineError(reason, f"{name} must be an integer between {lo} and {hi}")


def register(lab, paths):
    out = []
    for path in paths:
        rec = spec.register(lab.store, path)
        lab.ledger.put_spec(rec["pin"], rec["kind"], rec["digest"], rec["spec"], rec["files"])
        lab.ledger.add_artifacts(None, rec["files"])
        out.append({key: rec[key] for key in ("kind", "pin", "digest")})
    return out


def _place(lab, runtime, need, target=None):
    return placement.place(
        lab.need_pool(), need, runtime["spec"]["variants"], runner.probe,
        venv_of=lambda var: spec.venv_of(lab.store, runtime, var),
        caches=runtime["spec"].get("caches") or [], target=target,
    )


def plan(lab, exp=None, *, modules=None, options=None, target=None, require_modules=None):
    _require(require_modules)
    planned = spec.plan(lab.ledger, _document(lab, exp, modules, options))
    resolved_target = _target(lab, target) if target else None
    runtime = spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"])
    preview = {}
    for name, need in planned["needs"].items():
        try:
            preview[name] = {"binding": _place(lab, runtime, need, resolved_target), "need": need}
        except placement.NoPlacement as refusal:
            preview[name] = {"refused": refusal.reason, "reasons": refusal.reasons, "need": need}
    base = {key: val for key, val in planned.items() if key != "compositions"}
    max_sec_sum = sum(slot["max_seconds"] or DEFAULT_SECONDS for slot in planned["slots"])
    return {
        **base, "exp_id": spec.exp_id_of(planned), "module_versions": MODULE_VERSIONS,
        "target": resolved_target, "placement": preview,
        "limits": {"slots": len(planned["slots"]), "max_seconds_sum": max_sec_sum},
    }


def _approved(lab, doc, plan_digest, granted_by):
    planned = spec.plan(lab.ledger, doc)
    if plan_digest is not None and planned["plan_digest"] != plan_digest:
        raise PipelineError(
            "plan_digest_mismatch", "the plan changed since it was reviewed",
            expected=plan_digest, now=planned["plan_digest"],
        )
    default = (lab.need_pool().get("approval") or {}).get("default")
    if not granted_by or (default and granted_by != default):
        raise PipelineError("not_approved", f"runs on this pool are granted by {default!r}")
    return planned


def _slot_max_map(planned):
    return {judge.slot_name(s): float(s["max_seconds"] or DEFAULT_SECONDS) for s in planned["slots"]}


def _exp_used_seconds(planned, runs, now=None):
    cur_t = time.time() if now is None else now
    smax = _slot_max_map(planned)
    total = 0.0
    for r in runs:
        if r.get("state") == "refused":
            continue
        cap = smax.get(r.get("slot"), float(DEFAULT_SECONDS))
        if r.get("ended_at") is None:
            total += min(max(0.0, cur_t - r["started_at"]), cap)
        else:
            raw = max(0.0, r["ended_at"] - r["started_at"])
            ref = str(r.get("refusal") or "")
            if r.get("state") in ("lost", "residual") and ref.startswith("controller_lost"):
                total += min(raw, cap)
            else:
                total += raw
    return total


def _used_slot_attempts(runs):
    return {(r["slot"], r["attempt"]) for r in runs if r.get("state") != "refused"}


_NON_RETRY_REFUSALS = ("budget_exceeded", "slot_time_exhausted", "max_runs_exceeded")


def _validate_extra_env(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise PipelineError("bad_extra_env", "extra_env must be a {name: value} mapping")
    clean = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            raise PipelineError("bad_extra_env", f"extra_env key must be string, got {k!r}")
        err = spec.check_pass_env_name(k)
        if err is not None:
            raise PipelineError("bad_extra_env", err)
        if not isinstance(v, str) or "\x00" in v:
            raise PipelineError("bad_extra_env", f"extra_env value for {k!r} must be a NUL-free string")
        clean[k] = v
    return clean


def _has_retryable_infra_slots(lab, planned, exp_id, retry_infra):
    if exp_budget(lab, exp_id)["exhausted"]:
        return False
    rows = lab.ledger.runs_of(exp_id)
    last = judge.latest(rows)
    kind = planned["exp"]["design"]["kind"]
    crit_ev = planned["criteria"]["evaluator"]
    max_att = MAX_ATTEMPTS + 1 if retry_infra else MAX_ATTEMPTS
    transient = ("wait_exhausted", "node_unreachable", "controller_lost")
    for slot in planned["slots"]:
        sname = judge.slot_name(slot)
        exec_row = last.get((sname, "exec", "", ""))
        if exec_row:
            ref = str(exec_row.get("refusal") or "")
            if any(ref.startswith(p) for p in transient) and exec_row["attempt"] < max_att:
                return True
            if _slot_stage_retryable(exec_row, max_att, retry_infra):
                return True
        phases = ["before", "after"] if kind == "before_after" else [""]
        for phase in phases:
            ev_row = last.get((sname, "eval", crit_ev, phase))
            if ev_row:
                ref = str(ev_row.get("refusal") or "")
                if any(ref.startswith(p) for p in transient) and ev_row["attempt"] < max_att:
                    return True
                if _slot_stage_retryable(ev_row, max_att, retry_infra):
                    return True
    return False


def _slot_stage_retryable(row, max_att, retry_infra):
    if row is None:
        return True
    if row["state"] in ("lost", "cancelled"):
        return True
    if row["state"] in FINAL and not _is_infra_failed_run(row):
        return False
    ref = str(row.get("refusal") or "")
    if any(ref.startswith(p) for p in _NON_RETRY_REFUSALS):
        return False
    if not retry_infra:
        return row["state"] not in FINAL and row["attempt"] < MAX_ATTEMPTS
    return row["attempt"] < max_att


def _check_pos_num(val, reason, label, *, allow_zero=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise PipelineError(reason, f"{label} must be a finite number, got {val!r}")
    if (val < 0) if allow_zero else (val <= 0):
        bound = ">= 0" if allow_zero else "> 0"
        raise PipelineError(reason, f"{label} must be {bound}, got {val!r}")
    return float(val)


def eligible_resume_slots(lab, exp_id, *, retry_infra_errors=True):
    """Count planned (slot, phase) units eligible to resume under run_stage retry rules."""
    if exp_budget(lab, exp_id)["exhausted"]:
        return 0
    exp = lab.ledger.experiment(exp_id)
    planned = exp["plan"]
    rows = lab.ledger.runs_of(exp_id)
    last = judge.latest(rows)
    kind = planned["exp"]["design"]["kind"]
    crit_ev = planned["criteria"]["evaluator"]
    max_att = MAX_ATTEMPTS + 1 if retry_infra_errors else MAX_ATTEMPTS
    eligible = 0
    for slot in planned["slots"]:
        sname = judge.slot_name(slot)
        exec_row = last.get((sname, "exec", "", ""))
        phases = ["before", "after"] if kind == "before_after" else [""]
        for phase in phases:
            ev_row = last.get((sname, "eval", crit_ev, phase))
            if ev_row is not None:
                if _slot_stage_retryable(ev_row, max_att, retry_infra_errors):
                    eligible += 1
            elif exec_row is None:
                eligible += 1
            elif exec_row["state"] == "ended" and not _is_infra_failed_run(exec_row):
                eligible += 1
            elif _slot_stage_retryable(exec_row, max_att, retry_infra_errors):
                eligible += 1
    return eligible


def run_experiment(
    lab, exp, plan_digest, granted_by, *, modules=None, options=None, target=None, require_modules=None,
    on_ready=None, actor="cli", surface=None, lock=None, wait_interval=30, max_wait=3600,
    request_id=None, job_id=None, retry_infra_errors=False, refuse_if_stopped=False,
    extra_env=None, allow_exec_reuse=True, _request_claimed=False,
):
    exp_id = None
    eff_job_id = job_id
    track_job = bool(request_id or job_id or _request_claimed)
    locked_exp = False
    try:
        wait_interval = _check_pos_num(wait_interval, "bad_wait_interval", "wait_interval")
        max_wait = _check_pos_num(max_wait, "bad_max_wait", "max_wait", allow_zero=True)
        _require(require_modules)
        clean_extra_env = _validate_extra_env(extra_env)
        planned = _approved(lab, _document(lab, exp, modules, options), plan_digest, granted_by)
        exp_id = spec.exp_id_of(planned)
        eff_job_id = eff_job_id or f"job-{uuid.uuid4().hex[:12]}"
        if request_id and not _request_claimed:
            existing, is_dup = lab.ledger.claim_request(
                request_id, actor, exp_id, {"job_id": eff_job_id, "plan_digest": planned["plan_digest"]},
            )
            if is_dup:
                return {**existing, "started": False, "deduplicated": True}
            track_job = True
        resolved_target = _target(lab, target) if target else None
        lock = lock or lab.ledger.exp_lock(exp_id)
        recover_lost(lab, own_exp_id=exp_id)
        runtime = spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"])
        if resolved_target:
            for need in planned["needs"].values():
                try:
                    _place(lab, runtime, need, resolved_target)
                except placement.NoPlacement as refusal:
                    raise PipelineError(refusal.reason, str(refusal)[:600], reasons=refusal.reasons) from None
        lab.ledger.lock_experiment(
            exp_id, planned["plan_digest"], planned, granted_by, refuse_if_stopped=bool(refuse_if_stopped),
        )
        locked_exp = True
        lab.ledger.event(
            actor, "run", exp_id, granted_by=granted_by, module_versions=MODULE_VERSIONS,
            surface=surface, requested_target=resolved_target, modules=modules or None,
            job_id=eff_job_id, request_id=request_id, retry_infra_errors=bool(retry_infra_errors),
        )
        if on_ready:
            on_ready({"exp_id": exp_id, "plan_digest": planned["plan_digest"], "job_id": eff_job_id,
                      "request_id": request_id, "target": resolved_target, "modules": modules or None})
        if lab.ledger.conclusion(exp_id) is None:
            ctx = {
                "lab": lab, "exp_id": exp_id, "planned": planned, "runtime": runtime,
                "target": resolved_target, "wait_interval": wait_interval, "max_wait": max_wait,
                "retry_infra_errors": bool(retry_infra_errors),
                "extra_env": clean_extra_env, "allow_exec_reuse": bool(allow_exec_reuse),
            }
            for slot in planned["slots"]:
                if _stopped(lab, exp_id):
                    break
                run_slot(ctx, slot)
        if _stopped(lab, exp_id):
            out, job_state = status(lab, exp_id), "stopped"
        else:
            preview = compare(lab, exp_id, record=False)
            defer = (not preview["final"]) or _has_retryable_infra_slots(lab, planned, exp_id, bool(retry_infra_errors))
            if defer:
                out, job_state = preview, "interrupted"
            else:
                out, job_state = compare(lab, exp_id, record=True), "done"
        lab.ledger.record_job_finished(
            eff_job_id, actor, exp_id,
            {"request_id": request_id, "state": job_state,
             "verdict": out.get("verdict") if isinstance(out, dict) else None},
        )
        return out
    except BaseException as err:
        if (track_job or locked_exp) and eff_job_id:
            try:
                lab.ledger.record_job_finished(
                    eff_job_id, actor, exp_id,
                    {"request_id": request_id, "state": "failed",
                     "error": getattr(err, "reason", None) or type(err).__name__, "message": str(err)[:500]},
                )
            except Exception as log_err:
                sys.stderr.write(f"autolab-pipeline: failed to record job_finished: {log_err}\n")
        raise
    finally:
        if lock:
            lock.release()


def run_slot(ctx, slot):
    exec_row = None
    for stage in spec.stages(ctx["planned"], slot):
        if _stopped(ctx["lab"], ctx["exp_id"]):
            return
        if stage["stage"] == "exec":
            exec_row = run_stage(ctx, slot, stage, None)
            exec_ok = (
                bool(exec_row) and exec_row["state"] == "ended" and exec_row["exit_code"] == 0
                and not exec_row["timed_out"] and exec_row["collection"] == "collected"
                and exec_row["evidence_digest"] is not None
            )
            if not exec_ok:
                return
        else:
            run_stage(ctx, slot, stage, exec_row if stage["phase"] != "before" else None)


def _is_infra_failed_run(row):
    if row["state"] in ("refused", "lost", "residual", "cancelled"):
        return True
    if row["state"] != "ended":
        return True
    if row.get("exit_code") != 0 or row.get("timed_out") or row.get("collection") != "collected":
        return True
    if row["stage"] == "eval" and (row.get("official") == "not_judged" or not row.get("metrics")):
        return True
    return False


def run_stage(ctx, slot, stage, input_row):
    lab, exp_id, name = ctx["lab"], ctx["exp_id"], judge.slot_name(slot)
    key = spec.stage_key(stage, digest_of(input_row["outputs"]["files"]) if input_row else None)
    sig = (name, stage["stage"], stage["evaluator"], stage["phase"])
    retry_infra = bool(ctx.get("retry_infra_errors"))
    max_att = MAX_ATTEMPTS + 1 if retry_infra else MAX_ATTEMPTS
    non_retry_refusals = ("budget_exceeded", "slot_time_exhausted", "max_runs_exceeded", "wait_exhausted")
    lost_retries = 0
    while True:
        rows = [r for r in lab.ledger.runs_of(exp_id) if (r["slot"], r["stage"], r["evaluator"], r["phase"]) == sig]
        last = max(rows, key=lambda r: r["attempt"]) if rows else None
        if last:
            valid_done = last["state"] in FINAL and not _is_infra_failed_run(last)
            if valid_done:
                return last
            is_unbounded_resume = last["state"] in ("lost", "cancelled")
            if not is_unbounded_resume:
                if not retry_infra and (last["state"] in FINAL or last["attempt"] >= MAX_ATTEMPTS):
                    return last
                if retry_infra and last["attempt"] >= max_att:
                    return last
        if stage["stage"] == "exec" and last is None and ctx.get("allow_exec_reuse", True):
            reused = next((r for r in lab.ledger.reusable_exec(key, slot["tier"]) if _audit(lab, r["outputs"])), None)
            if reused:
                lab.ledger.event("pipeline", "exec_reused", exp_id, reused["run_id"], slot=name)
                return reused
        row = {
            "slot": name, "stage": stage["stage"], "evaluator": stage["evaluator"], "phase": stage["phase"],
            "attempt": (last["attempt"] + 1) if last else 1, "stage_key": key,
            "composition_digest": slot["composition_digest"], "input_run": input_row["run_id"] if input_row else None,
        }
        result = _attempt(ctx, slot, stage, row, input_row)
        if result is None or _stopped(lab, exp_id) or result["state"] == "cancelled":
            return result
        if result["state"] == "lost":
            lost_retries += 1
            if lost_retries < MAX_ATTEMPTS:
                continue
            return result
        if retry_infra and _is_infra_failed_run(result):
            ref = str(result.get("refusal") or "")
            if not any(ref.startswith(p) for p in non_retry_refusals) and result["attempt"] < max_att:
                continue
        return result


def _attempt(ctx, slot, stage, row, input_row):
    lab, exp_id, runtime = ctx["lab"], ctx["exp_id"], ctx["runtime"]
    waited, last_wait, started = 0.0, None, []
    while True:
        run_id = f"{exp_id[:40]}-{uuid.uuid4().hex[:12]}"
        try:
            binding = _place(lab, runtime, stage["need"], ctx.get("target"))
        except placement.NoPlacement as refusal:
            return _refuse(lab, exp_id, run_id, row, str(refusal)[:600])
        tier = weakest(
            slot["tier"], "test_double" if binding["mode"] == "test-double" else None,
            input_row["tier"] if input_row else None,
        )
        node = placement.node_of(lab.need_pool(), binding["node"])
        job = spec.job(lab.ledger, lab.store, stage, binding, node, input_row["outputs"] if input_row else None)
        lab.ledger.add_artifacts(None, [i for p, i in job["files"].items() if not p.startswith("inputs/")])
        all_runs = lab.ledger.runs_of(exp_id)
        lim = ctx["planned"]["exp"].get("limits") or {}
        max_runs = lim.get("max_runs")
        if max_runs is not None:
            used_pairs = _used_slot_attempts(all_runs)
            if (row["slot"], row["attempt"]) not in used_pairs and len(used_pairs) >= int(max_runs):
                return _refuse(lab, exp_id, run_id, row, "max_runs_exceeded", binding=binding, tier=tier)
        seconds = int(slot["max_seconds"] or DEFAULT_SECONDS)
        if seconds < 1:
            return _refuse(lab, exp_id, run_id, row, "slot_time_exhausted", binding=binding, tier=tier)
        exp_budget = lim.get("total_seconds")
        if exp_budget is not None:
            exp_used = _exp_used_seconds(ctx["planned"], all_runs)
            exp_remaining = int(exp_budget - exp_used)
            if exp_remaining < 1:
                return _refuse(lab, exp_id, run_id, row, "budget_exceeded", binding=binding, tier=tier)
            seconds = min(seconds, exp_remaining)
        fields = {"binding": binding, "mode": binding["mode"], "tier": tier, "job_digest": job["digest"]}

        def _on_started(env):
            started.append(run_id)
            lab.ledger.add_run(run_id, exp_id, row, "running", environment=env, **fields)

        ended = runner.run_stage(
            lab.store, node, binding, run_id, job, max_seconds=seconds,
            quiet=node.get("require_quiet") or {},
            caches={c["name"]: c["digest"] for c in runtime["spec"].get("caches") or []},
            on_started=_on_started,
            extra_env=ctx.get("extra_env"),
        )
        if ended["state"] != "waiting":
            break
        if ended["refusal"] != last_wait:
            lab.ledger.event("pipeline", "waiting", exp_id, reason=ended["refusal"], slot=row["slot"])
            last_wait = ended["refusal"]
        if _stopped(lab, exp_id):
            return None
        if waited >= ctx["max_wait"]:
            return _refuse(lab, exp_id, run_id, row, f"wait_exhausted: {ended['refusal']}", **fields)
        time.sleep(ctx["wait_interval"])
        waited += ctx["wait_interval"]
    if ended["state"] == "refused" or run_id not in started:
        return _refuse(lab, exp_id, run_id, row, ended["refusal"], state=ended["state"], **fields)
    return _finish(ctx, stage, run_id, ended, input_row)


def _refuse(lab, exp_id, run_id, row, reason, state="refused", **fields):
    lab.ledger.add_run(
        run_id, exp_id, row, state, refusal=reason, launch="refused" if state == "refused" else "crashed",
        collection="pending", task="unknown", official="not_judged", intervention="not_triggered", **fields,
    )
    lab.ledger.event("pipeline", state, exp_id, run_id, reason=reason)
    return lab.ledger.run(run_id)


def _reject_constant(name):
    raise ValueError(f"{name} is not JSON")


def _run_cancelled(lab, run_id):
    return any(ev["kind"] == "cancel" for ev in lab.ledger.events(run_id=run_id))


def _finish(ctx, stage, run_id, ended, input_row):
    lab, exp_id = ctx["lab"], ctx["exp_id"]
    was_cancelled = _stopped(lab, exp_id) or _run_cancelled(lab, run_id)
    state = "cancelled" if was_cancelled and ended["state"] == "ended" else ended["state"]
    manifest, metrics, problem = None, None, ended.get("refusal")
    if stage["stage"] == "exec" and ended.get("collection") == "collected" and ended.get("exit_code") == 0:
        ex = spec.resolve(lab.ledger, "executor", stage["body"]["executor"]["pin"])
        missing = []
        for out_decl in ex["spec"].get("outputs", []):
            if not out_decl.get("required"):
                continue
            present = (
                out_decl["name"] in ended["outputs"] if out_decl["kind"] == "file"
                else any(p.startswith(out_decl["name"] + "/") for p in ended["outputs"])
            )
            if not present:
                missing.append(out_decl["name"])
        if missing:
            ended, problem = {**ended, "collection": "partial"}, f"required_outputs_missing: {', '.join(missing)}"
    if ended.get("collection") == "collected":
        manifest = seal(run_id, lab.ledger.run(run_id)["composition_digest"], ended["outputs"])
        lab.ledger.add_artifacts(run_id, manifest["files"])
    if stage["stage"] == "eval" and manifest and ended["exit_code"] == 0 and not ended["timed_out"]:
        bm = spec.resolve(lab.ledger, "benchmark", stage["body"]["benchmark"]["pin"])
        item = ended["outputs"].get("metrics.json")
        try:
            if item is None:
                raise ValueError("the evaluator wrote no metrics.json")
            doc = json.loads(lab.store.read_bytes(item["sha256"]), parse_constant=_reject_constant)
            metrics = judge.check_metrics(doc, bm["spec"]["metrics"])
        except (ValueError, TypeError) as err:
            problem = f"metrics_rejected: {err}"[:400]
    upstream = {"launch": input_row["launch"], "collection": input_row["collection"]} if input_row else None
    lab.ledger.end_run(
        run_id, state=state, exit_code=ended.get("exit_code"), timed_out=int(bool(ended.get("timed_out"))),
        outputs=manifest, evidence_digest=manifest["evidence_digest"] if manifest else None,
        metrics=metrics, refusal=problem, **judge.axes({**ended, "state": state}, metrics, upstream),
    )
    lab.ledger.event(
        "pipeline", "ended", exp_id, run_id, state=state,
        exit_code=ended.get("exit_code"), log_tail=(ended.get("log_tail") or "")[-16384:],
    )
    final_row = lab.ledger.run(run_id)
    if final_row.get("evidence_digest") and not lab.read_only:
        try:
            metrics_index_module.get_run_index(lab.home, lab.store, final_row, persist=True, force_rebuild=True)
        except Exception as idx_err:
            lab.ledger.event(
                "pipeline", "index_build_failed", exp_id, run_id,
                error=f"{type(idx_err).__name__}: {idx_err}"[:400],
            )
    return final_row


def _stopped(lab, exp_id):
    try:
        return lab.ledger.experiment(exp_id)["state"] == "stopped"
    except LedgerError:
        return False


def recover_lost(lab, own_exp_id=None):
    for exp_id in sorted({row["exp_id"] for row in lab.ledger.running()}):
        other_lock = None
        if exp_id != own_exp_id:
            try:
                other_lock = lab.ledger.exp_lock(exp_id)
            except LedgerError as err:
                if err.reason == "exp_busy":
                    continue
                raise
        try:
            try:
                exp_smax = _slot_max_map(lab.ledger.experiment(exp_id)["plan"])
            except LedgerError:
                exp_smax = {}
            for row in [r for r in lab.ledger.running() if r["exp_id"] == exp_id]:
                try:
                    node = placement.node_of(lab.need_pool(), row["binding"]["node"])
                    remaining = runner.clean(node, row["run_id"], row["binding"]["device"])
                except (KeyError, runner.NodeError, PipelineError, OSError) as err:
                    remaining = [f"clean failed: {err}"]
                state = "residual" if remaining else "lost"
                cap = exp_smax.get(row["slot"], float(DEFAULT_SECONDS))
                clamped_end = min(lab.ledger.clock(), row["started_at"] + cap)
                lab.ledger.end_run(
                    row["run_id"], state=state, ended_at=clamped_end,
                    refusal=f"controller_lost; remaining {remaining}"[:400],
                    launch="crashed", collection="pending", task="unknown",
                    official="not_judged", intervention="not_triggered",
                )
                lab.ledger.event("pipeline", state, row["exp_id"], row["run_id"], remaining=remaining)
        finally:
            if other_lock:
                other_lock.release()


def _detached_main(argv=None):
    return ops.run_detached_main(Lab, run_experiment, argv)


def has_ledger(lab):
    return lab.ledger.exists()


def events_all(lab, exp_id=None, run_id=None, kind=None, after_seq=0):
    return lab.ledger.events_all(exp_id=exp_id, run_id=run_id, kind=kind, after_seq=after_seq)


def find_request(lab, request_id):
    return lab.ledger.find_request(request_id)


def claim_request(lab, request_id, actor, exp_id, detail):
    return lab.ledger.claim_request(request_id, actor, exp_id, detail)


def is_exp_active(lab, exp_id):
    holder = lab.ledger.exp_lock_holder(exp_id)
    if holder is None:
        return False
    if holder.get("alive") is True:
        return True
    pid = holder.get("pid")
    return _pid_alive(int(pid)) if isinstance(pid, int) else True


def exp_budget(lab, exp_id):
    exp = lab.ledger.experiment(exp_id)
    runs = lab.ledger.runs_of(exp_id)
    lim = (exp["plan"]["exp"].get("limits") or {})
    total = lim.get("total_seconds")
    used = round(_exp_used_seconds(exp["plan"], runs), 3)
    remaining = None if total is None else round(max(0.0, float(total) - used), 3)
    max_runs = lim.get("max_runs")
    slot_runs_used = len(_used_slot_attempts(runs))
    time_exhausted = bool(total is not None and (float(total) - used) < 1.0)
    runs_exhausted = bool(max_runs is not None and slot_runs_used >= int(max_runs))
    return {
        "total_seconds": float(total) if total is not None else None,
        "used_seconds": used,
        "remaining_seconds": remaining,
        "max_runs": max_runs,
        "slot_runs_used": slot_runs_used,
        "attempts_recorded": len(runs),
        "exhausted": bool(time_exhausted or runs_exhausted),
    }


def exp_document(lab, exp_id):
    exp = lab.ledger.experiment(exp_id)
    return {
        "exp_id": exp_id,
        "plan_digest": exp["plan_digest"],
        "exp": exp["plan"]["exp"],
        "compositions": exp["plan"].get("compositions") or {},
        "state": exp["state"],
        "granted_by": exp["granted_by"],
    }


compare_runs = review_module.compare_runs


def run_index(lab, run_id, *, force_rebuild=False, max_report_bytes=metrics_index_module.DEFAULT_MAX_REPORT_BYTES):
    row = lab.ledger.run(run_id)
    return metrics_index_module.get_run_index(
        lab.home, lab.store, row, persist=not lab.read_only,
        force_rebuild=force_rebuild, max_report_bytes=max_report_bytes,
    )


def rebuild_index(lab, exp_id=None, *, max_report_bytes=metrics_index_module.DEFAULT_MAX_REPORT_BYTES):
    if lab.read_only:
        raise PipelineError("read_only", "cannot rebuild index on a read-only Lab")
    if exp_id:
        rows = lab.ledger.runs_of(exp_id)
    else:
        rows = [
            lab.ledger.run(r["run_id"])
            for r in lab.ledger.rows("SELECT run_id FROM runs ORDER BY started_at, rowid")
        ]
    return metrics_index_module.rebuild_all(lab.home, lab.store, rows, max_report_bytes=max_report_bytes)


def exp_failures(
    lab, exp_id, *, page=1, page_size=40, max_report_bytes=metrics_index_module.DEFAULT_MAX_REPORT_BYTES,
):
    rows = list(judge.latest(lab.ledger.runs_of(exp_id)).values())
    idxs = [
        metrics_index_module.get_run_index(
            lab.home, lab.store, r, persist=not lab.read_only, max_report_bytes=max_report_bytes,
        )
        for r in rows
    ]
    return metrics_index_module.paginate_failures(idxs, page=page, page_size=page_size)


def exp_case_outcomes(
    lab, exp_id, *, arm=None, max_report_bytes=metrics_index_module.DEFAULT_MAX_REPORT_BYTES,
):
    rows = list(judge.latest(lab.ledger.runs_of(exp_id)).values())
    idxs = [
        metrics_index_module.get_run_index(
            lab.home, lab.store, r, persist=not lab.read_only, max_report_bytes=max_report_bytes,
        )
        for r in rows
    ]
    return metrics_index_module.extract_case_outcomes(idxs, arm=arm)


def review(lab, exp_id, *, prior_holds=None, constraints=None, expected_samples=None):
    exp, rows = lab.ledger.experiment(exp_id), lab.ledger.runs_of(exp_id)
    by_id = {r["run_id"]: r for r in rows}
    for row in rows:
        if row["input_run"] and row["input_run"] not in by_id:
            by_id[row["input_run"]] = lab.ledger.run(row["input_run"])
    audit_ok = {rid: _audit(lab, r["outputs"]) for rid, r in by_id.items()}
    conc = judge.compare(exp["plan"], exp_id, rows, by_id, audit_ok)
    bm_pin = exp["plan"]["exp"].get("benchmark")
    crit_metric = (exp["plan"].get("criteria") or {}).get("metric")
    hib = None
    if bm_pin:
        bm_rec = spec.resolve(lab.ledger, "benchmark", bm_pin)
        prim = (bm_rec["spec"].get("metrics") or {}).get("primary") or {}
        if crit_metric and prim.get("name") == crit_metric:
            hib = bool(prim.get("higher_is_better", True))
    reused = lab.ledger.events_all(exp_id=exp_id, kind="exec_reused")
    return review_module.review_experiment(
        exp["plan"], exp_id, rows, by_id, audit_ok,
        conclusion=conc, reused_events=reused, prior_holds=prior_holds or (),
        higher_is_better=hib, constraints=constraints, expected_samples=expected_samples,
        controller_alive=is_exp_active(lab, exp_id),
    )


def experiments(lab, state=None, verdict=None, limit=None):
    if limit is not None and (isinstance(limit, bool) or int(limit) < 1):
        raise PipelineError("bad_limit", "limit must be a positive integer")
    sql = (
        "SELECT e.exp_id, e.state, e.plan_digest, e.plan, e.created_at, COUNT(r.run_id) AS runs "
        "FROM experiments e LEFT JOIN runs r ON r.exp_id = e.exp_id "
        "GROUP BY e.exp_id ORDER BY e.created_at DESC, e.exp_id"
    )
    out = []
    for row in lab.ledger.rows(sql):
        plan_doc = json.loads(row.pop("plan")) if row.get("plan") else {}
        exp_doc, crit = plan_doc.get("exp") or {}, plan_doc.get("criteria") or {}
        design_doc = exp_doc.get("design") or {}
        kind = design_doc.get("kind")
        executor = exp_doc.get("executor")
        if not executor and kind == "ab":
            arm_ex = sorted({a["executor"] for a in (design_doc.get("arms") or {}).values()
                             if isinstance(a, dict) and a.get("executor")})
            executor = ", ".join(arm_ex) or None
        try:
            conc = lab.ledger.conclusion(row["exp_id"]) or {}
            v_val, t_val = conc.get("verdict"), conc.get("tier")
            d_mean = (conc.get("delta") or {}).get("mean") if isinstance(conc.get("delta"), dict) else None
            s_mean = ((conc.get("arms") or {}).get("run") or {}).get("mean") if kind == "single" else None
        except LedgerError as err:
            v_val, t_val, d_mean, s_mean = f"tampered: {err}", None, None, None
        row.update(
            verdict=v_val, tier=t_val, benchmark=exp_doc.get("benchmark"), executor=executor, design=kind,
            hypothesis=exp_doc.get("hypothesis"), description=exp_doc.get("description"),
            metric=crit.get("metric"), compare=crit.get("compare"), delta_mean=d_mean, single_mean=s_mean,
        )
        if (not state or row["state"] == state) and (not verdict or row["verdict"] == verdict):
            out.append(row)
    return out[:int(limit)] if limit is not None else out


def specs(lab, kind=None):
    return spec.catalog(lab.ledger, kind)


def record_call(lab, caller, tool, arguments, outcome):
    lab.ledger.event(
        f"mcp:{caller}", "call", None, tool=tool, outcome=outcome, arguments_digest=digest_of(arguments),
    )


def status(lab, exp_id, wait_seconds=0):
    wait_s = _check_pos_num(wait_seconds or 0, "bad_wait_seconds", "wait_seconds", allow_zero=True)
    first, deadline = _status(lab, exp_id), time.monotonic() + min(wait_s, 300.0)
    while time.monotonic() < deadline:
        time.sleep(0.2)
        now = _status(lab, exp_id)
        if now["fingerprint"] != first["fingerprint"]:
            return now
    return first


def _status(lab, exp_id):
    exp, slots = lab.ledger.experiment(exp_id), {}
    run_fields = ("run_id", "stage", "evaluator", "phase", "attempt", "state",
                  "refusal", "tier", "launch", "collection", "official")
    for row in lab.ledger.runs_of(exp_id):
        slots.setdefault(row["slot"], []).append({k: row[k] for k in run_fields})
    try:
        conc = lab.ledger.conclusion(exp_id)
        verdict = conc["verdict"] if conc else None
    except LedgerError as err:
        verdict = f"tampered: {err}"
    slot_list = [{"slot": judge.slot_name(s), "runs": slots.get(judge.slot_name(s), [])}
                 for s in exp["plan"]["slots"]]
    out = {
        "exp_id": exp_id, "state": exp["state"], "plan_digest": exp["plan_digest"],
        "slots": slot_list, "conclusion": verdict,
    }
    return {**out, "fingerprint": digest_of(out)[:16]}


def cancel(lab, target):
    is_exp = False
    already_done = False
    try:
        exp_row = lab.ledger.experiment(target)
        is_exp = True
        if exp_row["state"] == "done":
            already_done = True
            rows = []
        else:
            lab.ledger.set_experiment(target, "stopped")
            rows = [r for r in lab.ledger.runs_of(target) if r["state"] == "running"]
    except LedgerError:
        rows = [lab.ledger.run(target)]
    cleaned = []
    for row in rows:
        if row["state"] == "running":
            try:
                node = placement.node_of(lab.need_pool(), row["binding"]["node"])
                rem = runner.clean(node, row["run_id"], row["binding"]["device"])
                cleaned.append({"run_id": row["run_id"], "remaining": rem})
            except (KeyError, runner.NodeError, PipelineError, OSError) as err:
                cleaned.append({"run_id": row["run_id"], "error": str(err)})
    exp_ref = target if is_exp else rows[0]["exp_id"]
    run_ref = None if is_exp else rows[0]["run_id"]
    lab.ledger.event(
        "pipeline", "cancel", exp_ref, run_ref, detail_target=target, cleaned=cleaned, already_done=already_done,
    )
    return {"target": target, "cleaned": cleaned, **({"already_done": True} if already_done else {})}


def compare(lab, exp_id, record=False):
    exp, rows = lab.ledger.experiment(exp_id), lab.ledger.runs_of(exp_id)
    by_id = {r["run_id"]: r for r in rows}
    for row in rows:
        if row["input_run"] and row["input_run"] not in by_id:
            by_id[row["input_run"]] = lab.ledger.run(row["input_run"])
    body = judge.compare(exp["plan"], exp_id, rows, by_id, {rid: _audit(lab, r["outputs"]) for rid, r in by_id.items()})
    if not record:
        return {**body, "recorded": False}
    if not body["final"]:
        raise PipelineError("not_final", "every slot must be final before a conclusion is recorded")
    existing = lab.ledger.conclusion(exp_id)
    if existing:
        return {**existing, "recorded": True}
    return {**body, "recorded": True, "aggregate_digest": lab.ledger.record_conclusion(exp_id, body)}


def label(lab, row):
    if row["mode"] == "test-double":
        return "test_double"
    bad_img = (row["binding"] or {}).get("runtime") == "container" and not (row["environment"] or {}).get("image_id")
    return "unverified" if not _audit(lab, row["outputs"]) or bad_img else "verified"


def trace(lab, target):
    try:
        exp = lab.ledger.experiment(target)
    except LedgerError:
        row = lab.ledger.run(target)
        return {"run": {**row, "audit": _audit(lab, row["outputs"]), "label": label(lab, row),
                        "events": lab.ledger.events(run_id=target)}}
    try:
        conclusion = lab.ledger.conclusion(target)
    except LedgerError as err:
        conclusion = {"problem": str(err)}
    events = lab.ledger.events_all(exp_id=target)
    run_mods = [e["detail"].get("module_versions") for e in events if e["kind"] == "run"]
    return {
        "exp_id": target, "plan_digest": exp["plan_digest"], "granted_by": exp["granted_by"],
        "module_versions": {"now": MODULE_VERSIONS, "runs": run_mods},
        "specs": {k: exp["plan"]["exp"].get(k) for k in ("runtime", "executor", "benchmark")},
        "hypothesis": exp["plan"]["exp"].get("hypothesis"), "description": exp["plan"]["exp"].get("description"),
        "design": exp["plan"]["exp"].get("design"),
        "runs": [{**{k: r[k] for k in _TRACE_KEYS}, "audit": _audit(lab, r["outputs"]), "label": label(lab, r)}
                 for r in lab.ledger.runs_of(target)],
        "reused": [e for e in events if e["kind"] == "exec_reused"], "conclusion": conclusion,
    }


def pool_status(lab):
    pool, nodes = lab.need_pool(), []
    for node in pool["nodes"]:
        entry = {"node": node["name"], "transport": node["transport"], "test_double": bool(node.get("test_double")),
                 "require_quiet": node.get("require_quiet"), "allow_gpus": node.get("allow_gpus")}
        try:
            seen = runner.probe(node)
            entry.update(host=seen["host"], devices=seen["devices"], venvs=seen["venvs"], caches=seen["caches"])
            units = (node.get("require_quiet") or {}).get("units")
            if units:
                ans = runner.call(node, "quiet", 60, units=units)
                entry["active_units"] = ans.get("active", ans.get("refused"))
        except (runner.NodeError, OSError) as err:
            entry["error"] = str(err)
        nodes.append(entry)
    return {"pool": pool["name"], "nodes": nodes, "approval": pool.get("approval")}


def _provision_finish(lab, answer, node_name, extra=None, **ev):
    lab.ledger.event("pipeline", "provisioned", None, node=node_name, answer=answer, **ev)
    if not answer["ok"]:
        raise PipelineError(answer["refused"].split(":")[0], answer["refused"])
    return {"node": node_name, **(extra or {}), **answer}


def provision_runtime(lab, runtime_ref, node_name, variant=None, timeout=1800, from_python=None):
    timeout = _check_pos_num(timeout, "bad_timeout", "timeout")
    runtime, node = spec.resolve(lab.ledger, "runtime", runtime_ref), placement.node_of(lab.need_pool(), node_name)
    variants = runtime["spec"]["variants"]
    if variant is not None:
        if isinstance(variant, bool) or not isinstance(variant, int) or not (0 <= variant < len(variants)):
            raise PipelineError("bad_variant", f"variant index {variant!r} out of range (0..{len(variants) - 1})")
        indexes = [variant]
    else:
        accs = set(node.get("accelerators") or ["cpu"])
        nv_idx = [
            i for i, v in enumerate(variants)
            if v["kind"] == "venv" and "nvidia" in accs and v["match"].get("accelerator") == "nvidia"
        ]
        cpu_idx = [
            i for i, v in enumerate(variants)
            if v["kind"] == "venv" and v["match"].get("accelerator") in (None, "cpu", "none")
            and ("cpu" in accs or v["match"].get("accelerator") in (None, "none"))
        ]
        indexes = nv_idx + cpu_idx
    if not indexes or variants[indexes[0]]["kind"] != "venv":
        raise PipelineError("no_venv_variant", f"{runtime_ref} has no venv variant for {node_name}")
    chosen = variants[indexes[0]]
    sha = spec.venv_of(lab.store, runtime, chosen)
    if sha is None:
        return {"node": node_name, "variant": indexes[0], "venv": None, "note": "the lock names no packages"}
    ans = runner.provision_venv(
        node, lab.store.read_bytes(sha), sha, chosen.get("python"), timeout, from_python=from_python,
    )
    return _provision_finish(lab, ans, node_name, {"variant": indexes[0]}, runtime=runtime_ref)


def provision_cache(lab, runtime_ref, name, node_name, source, skip_hidden=False):
    runtime, node = spec.resolve(lab.ledger, "runtime", runtime_ref), placement.node_of(lab.need_pool(), node_name)
    cache = next((c for c in runtime["spec"].get("caches") or [] if c["name"] == name), None)
    if cache is None:
        raise PipelineError("unknown_cache", f"{runtime_ref} has no cache {name}")
    files, listed, found, _ = _hash_cache_dir(source, skip_hidden=skip_hidden)
    if found != cache["digest"]:
        raise PipelineError("cache_mismatch", f"the folder digests to {found}, the pin is {cache['digest']}")
    for path in files.values():
        lab.store.put_file(path)
    lab.ledger.add_artifacts(None, list(listed.values()))
    runner.push(node, lab.store, listed.values())
    return _provision_finish(lab, runner.cache_assemble(node, name, cache["digest"], listed), node_name, cache=name)


def run_log(lab, run_id, tail_bytes=16384):
    _check_int(tail_bytes, 1, 65536, "bad_tail_bytes", "tail_bytes")
    row = lab.ledger.run(run_id)
    meta_k = ("run_id", "exp_id", "slot", "stage", "evaluator", "phase", "state", "exit_code", "refusal")
    axis_k = ("launch", "collection", "task", "official", "intervention")
    meta = {**{k: row[k] for k in meta_k}, "axes": {k: row[k] for k in axis_k}}
    if row["state"] == "running":
        try:
            node = placement.node_of(lab.need_pool(), row["binding"]["node"])
            live = runner.read_log(node, run_id, tail_bytes=tail_bytes)
            return {**meta, "source": "live", "log_tail": live["log_tail"],
                    "size": live["size"], "truncated": live["truncated"]}
        except (KeyError, TypeError, runner.NodeError, PipelineError, OSError) as err:
            return {**meta, "source": "live_unavailable", "log_tail": "", "size": 0,
                    "truncated": False, "note": f"live log unavailable: {err}"}
    ended_evs = [ev for ev in lab.ledger.events(run_id=run_id) if ev["kind"] == "ended"]
    raw = (ended_evs[-1]["detail"].get("log_tail") or "") if ended_evs else ""
    enc = raw.encode("utf-8")
    trunc = len(enc) > tail_bytes
    tail = enc[-tail_bytes:].decode("utf-8", "replace") if trunc else raw
    return {**meta, "source": "ledger", "log_tail": tail, "size": len(enc), "truncated": trunc}


def artifact_read(lab, run_id, path=None, max_bytes=32768, offset=0):
    _check_int(max_bytes, 1, 262144, "bad_max_bytes", "max_bytes")
    _check_int(offset, 0, 1 << 30, "bad_offset", "offset")
    row = lab.ledger.run(run_id)
    files = (row.get("outputs") or {}).get("files") or []
    if path is None:
        return {
            "run_id": row["run_id"], "exp_id": row["exp_id"], "state": row["state"],
            "evidence_digest": row["evidence_digest"],
            "files": [{"path": f["path"], "sha256": f["sha256"], "size": f["size"]} for f in files],
        }
    entry = next((item for item in files if item["path"] == path), None)
    if entry is None:
        raise PipelineError("artifact_not_found", f"run {run_id} has no sealed artifact {path!r}")
    if not lab.store.verify(entry["sha256"], entry["size"]):
        raise PipelineError("artifact_tampered", f"artifact {path!r} ({entry['sha256']}) failed SHA-256 verification")
    with open(lab.store.path(entry["sha256"]), "rb") as handle:
        if offset:
            handle.seek(offset)
        chunk = handle.read(max_bytes)
    truncated, is_binary, text = (offset + len(chunk)) < entry["size"], False, None
    next_offset = offset + len(chunk)
    if b"\x00" in chunk:
        is_binary = True
    else:
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            if truncated and exc.start > 0 and exc.start >= len(chunk) - 4:
                text = chunk[: exc.start].decode("utf-8")
                next_offset = offset + exc.start
            else:
                is_binary = True
    return {
        "run_id": row["run_id"], "exp_id": row["exp_id"], "path": entry["path"], "sha256": entry["sha256"],
        "size": entry["size"], "offset": offset, "next_offset": next_offset,
        "truncated": truncated, "is_binary": is_binary, "text": text,
    }


if __name__ == "__main__":
    sys.exit(_detached_main())
