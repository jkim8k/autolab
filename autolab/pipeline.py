"""The one execution script: an experiment runs here from top to bottom, and only this file writes the ledger (I4).

    spec.plan -> for each slot: [exec: reuse or pool.place -> runner.run_stage -> store.seal] -> evals (the sealed
    exec outputs as inputs, I6) -> judge.compare -> ledger.record_conclusion

Synchronous and not resumable: a run whose controller died is found by the next run_experiment (recover_lost),
cleaned on its node and recorded lost or residual; its stage runs once more as attempt 2. One active run per
experiment (per-experiment flock on <home>/locks/<exp_id>.lock); distinct experiments run in parallel across
devices. CLI and MCP call the functions of this file only.

MODULE_VERSION 1.6 (1.1: launch with module pins and a target, on_ready; 1.2: read-only Lab and experiments()
for the UI; 1.3: trace(exp) runs also carry started_at, ended_at and metrics for the UI; 1.4: default
home/pool.yaml with hot reload, per-experiment lock with lock-aware recover_lost, filtered experiments();
1.5: unified setsid detached controller start_detached, 16 KiB log_tail, run_log, artifact_read;
1.6: capture_runtime, capture_cache, provision_runtime --from-python, provision_cache --skip-hidden;
1.7: additive leaderboard summary fields on experiments() and hypothesis/design on trace()). The
modules this script connects, in call order (versions in MODULE_VERSIONS):

  step  module (version)   IN                                              OUT
  [0]   spec     1.2        exp file or None, modules, options             exp document (compose; writes 0)
  [1]   spec     1.2        ledger, exp document                           Planned {plan_digest, slots, needs, compositions}
  [2]   ledger   1.1        exp_id                                         ExpLock (exp_busy) ; experiments row
  [3]   pool     1.2        stage need, runtime variants, probe, target    binding {node, device, runtime, venv, limits} | NoPlacement
  [4]   spec     1.2        stage, binding, sealed exec manifest           job {files {path: {sha256, size}}, entry, digest}
  [5]   runner   1.3        store, node, binding, run_id, job, seconds     Ended {state, exit_code, timed_out, outputs, environment}
  [6]   store    1.0        run_id, composition_digest, outputs            manifest {files, evidence_digest} (seal)
  [7]   judge    1.1        Ended, metrics.json, upstream axes             metrics, five axes
  [8]   ledger   1.1        run_id, state, axes, manifest, metrics         runs row ended (one write)
  [9]   judge    1.1        Planned, runs rows, audit_ok                   conclusion body (pure)
  [10]  ledger   1.1        exp_id, conclusion body                        aggregate digest; experiment done
  node.py 1.3 runs on the node, called by runner only. Module versions are recorded with every run (events
  kind run) and shown by plan and trace; they never enter plan_digest, composition_digest or stage_key.
"""

import argparse
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import digest, judge, ledger as ledger_module, node as node_module, pool as placement, runner, spec
from . import store as store_module
from .ledger import FINAL, Ledger, LedgerError, verify, weakest
from .node import NAME, SECRET
from .digest import digest_of
from .store import Store, StoreError, audit, file_sha256, seal

DEFAULT_HOME = Path.home() / ".local" / "share" / "autolab"
DEFAULT_SECONDS = 600
MAX_ATTEMPTS = 2                                  # a lost stage runs once more (docs/design.md, recovery)
MODULE_VERSION = "1.7"
MODULE_VERSIONS = {"digest": digest.MODULE_VERSION, "store": store_module.MODULE_VERSION,
                   "ledger": ledger_module.MODULE_VERSION, "spec": spec.MODULE_VERSION,
                   "pool": placement.MODULE_VERSION, "node": node_module.MODULE_VERSION,
                   "runner": runner.MODULE_VERSION, "judge": judge.MODULE_VERSION, "pipeline": MODULE_VERSION}


class PipelineError(RuntimeError):
    def __init__(self, reason, message=None, **detail):
        self.reason, self.detail = reason, detail
        super().__init__(f"{reason}: {message}" if message else reason)


class Lab:
    def __init__(self, home=None, pool=None, artifacts=None, read_only=False):
        """read_only: the ledger is opened mode=ro (it must exist; every write fails); for the UI."""
        self.home = Path(home or DEFAULT_HOME)
        self.ledger = Ledger(self.home, read_only=read_only)
        self.read_only, self.audits = read_only, {}
        self.store = Store(artifacts or os.environ.get("AUTOLAB_ARTIFACTS") or self.home / "artifacts")
        self._pool_static, self._pool_path, self._pool_cache, self._pool_explicit = None, None, None, False
        if isinstance(pool, (str, Path)):
            self._pool_path = Path(pool)
            self._pool_explicit = True
            self._load_pool()                     # explicit --pool fails fast if missing or invalid
        elif pool is not None:
            self._pool_static = pool
        else:
            self._pool_path = self.home / "pool.yaml"
        self.threads = {}

    def _load_pool(self):
        st = self._pool_path.stat()
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        cached = self._pool_cache
        if cached is None or cached[0] != key:
            try:
                cached = (key, spec.load(self._pool_path, "pool"))
            except Exception:
                self._pool_cache = None
                raise
            self._pool_cache = cached
        return cached[1]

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
            raise PipelineError("no_pool", f"no pool configured (create {self._pool_path or self.home / 'pool.yaml'} or pass --pool)")
        return pool


def _audit(lab, manifest):
    """store.audit (every file hashed again). A read-only Lab (the UI) keeps a result while the manifest and each
    file's size, mtime and inode stay the same; a writer Lab (CLI, MCP, a run) always hashes again."""
    if not lab.read_only or not manifest:
        return audit(lab.store, manifest)
    try:
        key = (digest_of(manifest), tuple((f["sha256"], *(lambda s: (s.st_size, s.st_mtime_ns, s.st_ino))(
            lab.store.path(f["sha256"]).stat())) for f in manifest["files"]))
    except (OSError, KeyError, TypeError, StoreError):
        return audit(lab.store, manifest)
    if key not in lab.audits:
        lab.audits[key] = audit(lab.store, manifest)
    return lab.audits[key]


def _exp(exp):
    return spec.load(exp, "exp") if isinstance(exp, (str, Path)) else spec.validate(exp, "exp")


def _document(lab, exp, modules=None, options=None):
    # [0] spec 1.1  IN: exp file/document or None, modules, options   OUT: the launch's exp document (writes 0)
    return spec.compose(lab.ledger, None if exp is None else _exp(exp), modules, options)


def _require(required):
    """require_modules {module: version}: any difference refuses before a plan or a write."""
    if not required:
        return
    if not isinstance(required, dict):
        raise PipelineError("module_version_mismatch", "require_modules is {module: version}")
    wrong = {m: {"required": v, "running": MODULE_VERSIONS.get(m)} for m, v in sorted(required.items())
             if MODULE_VERSIONS.get(m) != str(v)}
    if wrong:
        raise PipelineError("module_version_mismatch", f"{sorted(wrong)} differ", modules=wrong)


def _target(lab, target):
    try:
        return placement.target_of(lab.need_pool(), target) and dict(target)
    except placement.NoPlacement as refusal:
        raise PipelineError(refusal.reason, str(refusal), reasons=refusal.reasons) from None


# --- register and plan (plan writes nothing) --------------------------------------------------------------
def register(lab, paths):
    out = []
    for path in paths:
        # spec 1.1  IN: spec file   OUT: {kind, pin, digest, spec, files}; ledger 1.0 put_spec: specs row
        record = spec.register(lab.store, path)
        lab.ledger.put_spec(record["pin"], record["kind"], record["digest"], record["spec"], record["files"])
        lab.ledger.add_artifacts(None, record["files"])
        out.append({k: record[k] for k in ("kind", "pin", "digest")})
    return out


def _place(lab, runtime, need, target=None):
    variants = runtime["spec"]["variants"]
    return placement.place(lab.need_pool(), need, variants, runner.probe,
                           venv_of=lambda v: spec.venv_of(lab.store, runtime, v),
                           caches=runtime["spec"].get("caches") or [], target=target)


def plan(lab, exp=None, *, modules=None, options=None, target=None, require_modules=None):
    """The plan of a launch (exp file, module pins, options), with a placement preview on target. Writes 0."""
    _require(require_modules)
    planned = spec.plan(lab.ledger, _document(lab, exp, modules, options))
    target = _target(lab, target) if target else None
    runtime = spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"])
    preview = {}
    for name, need in planned["needs"].items():
        try:
            preview[name] = {"binding": _place(lab, runtime, need, target), "need": need}
        except placement.NoPlacement as refusal:
            preview[name] = {"refused": refusal.reason, "reasons": refusal.reasons, "need": need}
    return {**{k: v for k, v in planned.items() if k != "compositions"}, "exp_id": spec.exp_id_of(planned),
            "module_versions": MODULE_VERSIONS, "target": target,
            "placement": preview, "limits": {"slots": len(planned["slots"]), "max_seconds_sum": sum(
                s["max_seconds"] or DEFAULT_SECONDS for s in planned["slots"])}}


def _approved(lab, document, plan_digest, granted_by):
    planned = spec.plan(lab.ledger, document)
    if plan_digest and planned["plan_digest"] != plan_digest:
        raise PipelineError("plan_digest_mismatch", "the plan changed since it was reviewed",
                            expected=plan_digest, now=planned["plan_digest"])
    default = (lab.need_pool().get("approval") or {}).get("default")
    if not granted_by or (default and granted_by != default):
        raise PipelineError("not_approved", f"runs on this pool are granted by {default!r}")
    return planned


# --- run: the straight line ---------------------------------------------------------------------------------
def run_experiment(lab, exp, plan_digest, granted_by, *, modules=None, options=None, target=None,
                   require_modules=None, on_ready=None, actor="cli", surface=None, lock=None, wait_interval=30,
                   max_wait=3600):
    # Order: require_modules -> compose -> approve -> target check -> exp lock -> recover_lost ->
    # preflight (target only) -> lock_experiment -> run event -> on_ready. Every refusal before the lock writes 0.
    try:                                                     # a lock handed in is released on every path
        _require(require_modules)
        # [0] spec 1.1 + [1] spec 1.1 (via _approved)
        #     IN : ledger, exp (path, document or None), modules, options, reviewed plan_digest, granted_by
        #     OUT: Planned {exp, plan_digest, slots [{arm, seed, tier, max_seconds, composition_digest}], needs,
        #          compositions, criteria}; PipelineError plan_digest_mismatch | not_approved. Writes 0.
        planned = _approved(lab, _document(lab, exp, modules, options), plan_digest, granted_by)
        exp_id = spec.exp_id_of(planned)
        target = _target(lab, target) if target else None
        # [2] ledger 1.1
        #     IN : exp_id                 OUT: ExpLock held for this experiment (LedgerError exp_busy otherwise)
        lock = lock or lab.ledger.exp_lock(exp_id)
        recover_lost(lab, own_exp_id=exp_id)                 # clean orphaned rows; skip live locked experiments
        runtime = spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"])
        if target:
            # [3] pool 1.1 preflight  IN: every need, target   OUT: a binding each | PipelineError (writes 0)
            for need in planned["needs"].values():
                try:
                    _place(lab, runtime, need, target)
                except placement.NoPlacement as refusal:
                    raise PipelineError(refusal.reason, str(refusal)[:600], reasons=refusal.reasons) from None
        #     ledger 1.0  IN: exp_id, plan_digest, Planned, granted_by   OUT: experiments row (state running)
        lab.ledger.lock_experiment(exp_id, planned["plan_digest"], planned, granted_by)
        lab.ledger.event(actor, "run", exp_id, granted_by=granted_by, module_versions=MODULE_VERSIONS,
                         surface=surface, requested_target=target, modules=modules or None)
        if on_ready:
            on_ready({"exp_id": exp_id, "plan_digest": planned["plan_digest"], "target": target,
                      "modules": modules or None})
        if lab.ledger.conclusion(exp_id) is None:
            context = {"lab": lab, "exp_id": exp_id, "planned": planned, "runtime": runtime, "target": target,
                       "wait_interval": wait_interval, "max_wait": max_wait}
            for slot in planned["slots"]:
                if _stopped(lab, exp_id):
                    break
                run_slot(context, slot)
        if _stopped(lab, exp_id):
            return status(lab, exp_id)
        # [9] judge 1.0 + [10] ledger 1.0 (via compare)
        #     IN : Planned, runs rows of the experiment, audit_ok {run_id: bool} from store.audit
        #     OUT: conclusion {verdict, arms, delta, tier, problems, run_ids, final, aggregate_digest}
        return compare(lab, exp_id, record=True)
    finally:
        if lock:
            lock.release()


def run_slot(context, slot):
    exec_row = None
    for stage in spec.stages(context["planned"], slot):
        if _stopped(context["lab"], context["exp_id"]):
            return
        if stage["stage"] == "exec":
            exec_row = run_stage(context, slot, stage, None)
            if not _clean(exec_row):
                return                                          # the slot's evals stay not judged
        else:
            run_stage(context, slot, stage, exec_row if stage["phase"] != "before" else None)


def _clean(row):
    return bool(row) and row["state"] == "ended" and row["exit_code"] == 0 and not row["timed_out"] and \
        row["collection"] == "collected" and row["evidence_digest"] is not None


def run_stage(context, slot, stage, input_row):
    """One stage of a slot, to a final row: skipped when already final, retried once when lost."""
    lab, exp_id = context["lab"], context["exp_id"]
    name = judge.slot_name(slot)
    # an eval's key names its input by content (the sealed files), so equal bytes give equal keys on any home
    key = spec.stage_key(stage, digest_of(input_row["outputs"]["files"]) if input_row else None)
    while True:
        rows = [r for r in lab.ledger.runs_of(exp_id) if (r["slot"], r["stage"], r["evaluator"], r["phase"]) ==
                (name, stage["stage"], stage["evaluator"], stage["phase"])]
        last = max(rows, key=lambda r: r["attempt"]) if rows else None
        if last and (last["state"] in FINAL or last["attempt"] >= MAX_ATTEMPTS):
            return last
        if stage["stage"] == "exec" and last is None:
            reused = _reusable(lab, key, slot["tier"])
            if reused:
                lab.ledger.event("pipeline", "exec_reused", exp_id, reused["run_id"], slot=name)
                return reused
        row = {"slot": name, "stage": stage["stage"], "evaluator": stage["evaluator"], "phase": stage["phase"],
               "attempt": (last["attempt"] + 1) if last else 1, "stage_key": key,
               "composition_digest": slot["composition_digest"],
               "input_run": input_row["run_id"] if input_row else None}
        result = _attempt(context, slot, stage, row, input_row)
        if result is None or result["state"] != "lost":
            return result


def _reusable(lab, key, tier):
    for row in lab.ledger.reusable_exec(key, tier):
        if _audit(lab, row["outputs"]):
            return row
    return None


def _seconds_left(context, slot):
    used = sum((r["ended_at"] or time.time()) - r["started_at"] for r in context["lab"].ledger.runs_of(
        context["exp_id"]) if r["slot"] == judge.slot_name(slot) and r["state"] != "refused")
    return int((slot["max_seconds"] or DEFAULT_SECONDS) - used)


def _attempt(context, slot, stage, row, input_row):
    lab, exp_id, runtime = context["lab"], context["exp_id"], context["runtime"]
    waited, last_wait, started = 0.0, None, []
    while True:
        run_id = f"{exp_id[:40]}-{uuid.uuid4().hex[:12]}"
        # [3] pool 1.1
        #     IN : stage need {kind, min_vram_gb, min_memory_gb}, runtime variants, runner.probe (read-only)
        #     OUT: binding {node, device, gpu_uuid, accelerator, variant, mode, runtime, image, image_id, venv,
        #          python_version, limits} | NoPlacement(reasons) -> a refused row
        try:
            binding = _place(lab, runtime, stage["need"], context.get("target"))
        except placement.NoPlacement as refusal:
            return _refuse(lab, exp_id, run_id, row, str(refusal)[:600])
        tier = weakest(slot["tier"], "test_double" if binding["mode"] == "test-double" else None,
                       input_row["tier"] if input_row else None)
        node = placement.node_of(lab.need_pool(), binding["node"])
        # [4] spec 1.1
        #     IN : stage {stage, evaluator, phase, body}, binding, node, sealed exec manifest (eval) or None
        #     OUT: job {files {path: {sha256, size}} incl. config, env and inputs/, entry, digest}
        job = spec.job(lab.ledger, lab.store, stage, binding, node, input_row["outputs"] if input_row else None)
        lab.ledger.add_artifacts(None, [i for p, i in job["files"].items() if not p.startswith("inputs/")])
        seconds = _seconds_left(context, slot)
        if seconds < 1:
            return _refuse(lab, exp_id, run_id, row, "slot_time_exhausted", binding=binding, tier=tier)
        fields = {"binding": binding, "mode": binding["mode"], "tier": tier, "job_digest": job["digest"]}
        # [5] runner 1.1 (synchronous; node.py 1.1 on the node)
        #     IN : store, node, binding, run_id, job, max_seconds, quiet policy, caches {name: digest}
        #     OUT: Ended {state waiting|refused|ended|lost|residual, exit_code, timed_out, outputs {path: {sha256,
        #          size}}, collection, environment, refusal, log_tail}
        #     on_started(environment) -> ledger 1.0 add_run: the running row, written at the node's started line
        ended = runner.run_stage(
            lab.store, node, binding, run_id, job, max_seconds=seconds, quiet=node.get("require_quiet") or {},
            caches={c["name"]: c["digest"] for c in runtime["spec"].get("caches") or []},
            on_started=lambda env: (started.append(run_id),
                                    lab.ledger.add_run(run_id, exp_id, row, "running", environment=env, **fields)))
        if ended["state"] != "waiting":
            break
        if ended["refusal"] != last_wait:
            lab.ledger.event("pipeline", "waiting", exp_id, reason=ended["refusal"], slot=row["slot"])
            last_wait = ended["refusal"]
        if _stopped(lab, exp_id):
            return None
        if waited >= context["max_wait"]:
            return _refuse(lab, exp_id, run_id, row, f"wait_exhausted: {ended['refusal']}", **fields)
        time.sleep(context["wait_interval"])
        waited += context["wait_interval"]
    if ended["state"] == "refused" or run_id not in started:     # no running row: record the end as a new row
        return _refuse(lab, exp_id, run_id, row, ended["refusal"], state=ended["state"], **fields)
    return _finish(context, stage, run_id, ended, input_row)


def _refuse(lab, exp_id, run_id, row, reason, state="refused", **fields):
    """A final row for a stage that never had a running row (refused; or residual/lost before the started line)."""
    lab.ledger.add_run(run_id, exp_id, row, state, refusal=reason, launch="refused" if state == "refused" else
                       "crashed", collection="pending", task="unknown", official="not_judged",
                       intervention="not_triggered", **fields)
    lab.ledger.event("pipeline", state, exp_id, run_id, reason=reason)
    return lab.ledger.run(run_id)


def _finish(context, stage, run_id, ended, input_row):
    """Seal the outputs, judge an eval's metrics and end the run row in one write."""
    lab, exp_id = context["lab"], context["exp_id"]
    state = "cancelled" if _stopped(lab, exp_id) and ended["state"] == "ended" else ended["state"]
    manifest, metrics, problem = None, None, ended.get("refusal")
    # [6] store 1.0
    #     IN : run_id, composition_digest, outputs {path: {sha256, size}} (bytes already in the store)
    #     OUT: manifest {run_id, composition_digest, files, evidence_digest}
    if stage["stage"] == "exec" and ended.get("collection") == "collected" and ended.get("exit_code") == 0:
        missing = _missing_outputs(lab, stage, ended["outputs"])
        if missing:
            ended = {**ended, "collection": "partial"}
            problem = f"required_outputs_missing: {', '.join(missing)}"
    if ended.get("collection") == "collected":
        manifest = seal(run_id, lab.ledger.run(run_id)["composition_digest"], ended["outputs"])
        lab.ledger.add_artifacts(run_id, manifest["files"])
    if stage["stage"] == "eval" and manifest and ended["exit_code"] == 0 and not ended["timed_out"]:
        benchmark = spec.resolve(lab.ledger, "benchmark", stage["body"]["benchmark"]["pin"])
        item = ended["outputs"].get("metrics.json")
        try:
            if item is None:
                raise ValueError("the evaluator wrote no metrics.json")
            document = json.loads(lab.store.read_bytes(item["sha256"]), parse_constant=_no_constant)
            # [7] judge 1.0  IN: metrics.json document, benchmark metrics   OUT: checked metrics | ValueError
            metrics = judge.check_metrics(document, benchmark["spec"]["metrics"])
        except (ValueError, TypeError) as error:
            problem = f"metrics_rejected: {error}"[:400]
    upstream = None
    if input_row:
        upstream = {"launch": input_row["launch"], "collection": input_row["collection"]}
    # [7] judge 1.0  IN: Ended, metrics, input exec axes   OUT: {launch, collection, task, official, intervention}
    # [8] ledger 1.0 IN: run_id, state, exit_code, timed_out, manifest, metrics, axes   OUT: runs row ended
    lab.ledger.end_run(run_id, state=state, exit_code=ended.get("exit_code"), timed_out=int(bool(
        ended.get("timed_out"))), outputs=manifest, evidence_digest=manifest["evidence_digest"] if manifest else None,
                       metrics=metrics, refusal=problem, **judge.axes({**ended, "state": state}, metrics, upstream))
    lab.ledger.event("pipeline", "ended", exp_id, run_id, state=state, exit_code=ended.get("exit_code"),
                     log_tail=(ended.get("log_tail") or "")[-16384:])
    return lab.ledger.run(run_id)


def _missing_outputs(lab, stage, outputs):
    executor = spec.resolve(lab.ledger, "executor", stage["body"]["executor"]["pin"])
    return [o["name"] for o in executor["spec"].get("outputs", []) if o.get("required") and not (
        o["name"] in outputs if o["kind"] == "file" else any(p.startswith(o["name"] + "/") for p in outputs))]


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def _stopped(lab, exp_id):
    try:
        return lab.ledger.experiment(exp_id)["state"] == "stopped"
    except LedgerError:
        return False


def recover_lost(lab, own_exp_id=None):
    """Runs left running by a dead controller: cleaned on their node, then lost (or residual).
    Other experiments still holding their exp lock are running in parallel and are left untouched."""
    for exp_id in sorted({row["exp_id"] for row in lab.ledger.running()}):
        other_lock = None
        if exp_id != own_exp_id:
            try:
                other_lock = lab.ledger.exp_lock(exp_id)
            except LedgerError as error:
                if error.reason == "exp_busy":
                    continue
                raise
        try:
            for row in [r for r in lab.ledger.running() if r["exp_id"] == exp_id]:
                try:
                    node = placement.node_of(lab.need_pool(), row["binding"]["node"])
                    remaining = runner.clean(node, row["run_id"], row["binding"]["device"])
                except (KeyError, runner.NodeError, PipelineError, OSError) as error:
                    remaining = [f"clean failed: {error}"]
                state = "residual" if remaining else "lost"
                lab.ledger.end_run(row["run_id"], state=state,
                                   refusal=f"controller_lost; remaining {remaining}"[:400],
                                   launch="crashed", collection="pending", task="unknown", official="not_judged",
                                   intervention="not_triggered")
                lab.ledger.event("pipeline", state, row["exp_id"], row["run_id"], remaining=remaining)
        finally:
            if other_lock:
                other_lock.release()


# --- Detached controller (shared by CLI --detach and MCP exp_run; survives parent/MCP exit) --------------
_SPAWN_DETACHED = (
    "import json, os, sys\n"
    "log_path, argv = sys.argv[1], json.loads(sys.argv[2])\n"
    "pid = os.fork()\n"
    "if pid == 0:\n"
    "    try:\n"
    "        os.setsid()\n"
    "        null = os.open(os.devnull, os.O_RDONLY)\n"
    "        out = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
    "        os.dup2(null, 0)\n"
    "        os.dup2(out, 1)\n"
    "        os.dup2(out, 2)\n"
    "        if null > 2:\n"
    "            os.close(null)\n"
    "        if out > 2:\n"
    "            os.close(out)\n"
    "        os.execv(argv[0], argv)\n"
    "    finally:\n"
    "        os._exit(127)\n"
    "os.write(1, f'{pid}\\n'.encode())\n"
)


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if not Path("/proc").is_dir():
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            parts = stat.read().rsplit(")", 1)
            return len(parts) < 2 or parts[1].split()[0] != "Z"
    except OSError:
        return False


class _DetachedRun:
    """Wait handle for an independent setsid controller process (compatible with Thread.join)."""

    def __init__(self, pid):
        self.pid = pid

    def join(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while _pid_alive(self.pid):
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(0.05)

    def is_alive(self):
        return _pid_alive(self.pid)


def start_detached(lab, exp, plan_digest, granted_by, actor="cli", surface=None, ready_timeout=120, *,
                   modules=None, options=None, target=None, require_modules=None,
                   wait_interval=30, max_wait=3600):
    """Run run_experiment in an independent setsid child process (survives CLI/MCP exit).
    Returns {exp_id, plan_digest, pid, target, modules, log, started: True} once the child holds exp_lock."""
    logs = lab.home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    tag = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    log = logs / f"run-{tag}.log"
    req_path = logs / f"req-{tag}.json"
    payload = {
        "home": str(lab.home.resolve()),
        "artifacts": str(lab.store.root.resolve()),
        "pool": lab._pool_static,
        "pool_path": str(lab._pool_path.resolve()) if lab._pool_path else None,
        "pool_explicit": lab._pool_explicit,
        "exp": str(Path(exp).resolve()) if isinstance(exp, (str, Path)) and str(exp) else exp,
        "plan_digest": plan_digest,
        "granted_by": granted_by,
        "modules": modules,
        "options": options,
        "target": target,
        "require_modules": require_modules,
        "actor": actor,
        "surface": surface,
        "wait_interval": wait_interval,
        "max_wait": max_wait,
    }
    req_fd = os.open(req_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(req_fd, "wb") as handle:
        handle.write(json.dumps(payload, default=str).encode("utf-8"))

    read_end, write_end = os.pipe()
    pkg_root = str(Path(__file__).resolve().parents[1])
    child_env = dict(os.environ)
    existing_pp = child_env.get("PYTHONPATH", "")
    if not existing_pp or existing_pp.split(os.pathsep)[0] != pkg_root:
        child_env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{existing_pp}" if existing_pp else pkg_root
    child_argv = [sys.executable, "-B", "-m", "autolab.pipeline",
                  "--detached-request", str(req_path), "--ready-fd", str(write_end)]
    try:
        try:
            spawned = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _SPAWN_DETACHED, str(log), json.dumps(child_argv)],
                env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                pass_fds=(write_end,), close_fds=True, timeout=30,
            )
        finally:
            os.close(write_end)
        if spawned.returncode != 0:
            req_path.unlink(missing_ok=True)
            raise PipelineError("detach_failed", f"spawner exit {spawned.returncode}: "
                                f"{spawned.stderr.decode('utf-8', 'replace')[-400:]}", log=str(log))
        pid = int(spawned.stdout.decode("utf-8").strip().splitlines()[-1])
        data, deadline = b"", time.monotonic() + ready_timeout
        while b"\n" not in data and time.monotonic() < deadline:
            if select.select([read_end], [], [], max(deadline - time.monotonic(), 0))[0]:
                chunk = os.read(read_end, 65536)
                if not chunk:
                    break
                data += chunk
    finally:
        os.close(read_end)

    if b"\n" not in data:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        req_path.unlink(missing_ok=True)
        raise PipelineError("detach_failed", f"no ready line within {ready_timeout} s", log=str(log))
    answer = json.loads(data.split(b"\n", 1)[0])
    if not answer.pop("ok"):
        req_path.unlink(missing_ok=True)
        err = answer.pop("error", "detach_failed")
        msg = answer.pop("message", err)
        prefix = f"{err}: "
        if isinstance(msg, str) and msg.startswith(prefix):
            msg = msg[len(prefix):]
        raise PipelineError(err, msg, **{**answer, "log": str(log)})
    lab.threads[answer["exp_id"]] = _DetachedRun(pid)
    return {**answer, "pid": pid, "log": str(log), "started": True}


start_background = start_detached


def _detached_main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-detached")
    parser.add_argument("--detached-request", required=True)
    parser.add_argument("--ready-fd", type=int, required=True)
    args = parser.parse_args(argv)
    req_path = Path(args.detached_request)
    ready_open = [True]

    def write_ready(doc):
        if ready_open[0]:
            os.write(args.ready_fd, (json.dumps(doc, default=str) + "\n").encode("utf-8"))
            os.close(args.ready_fd)
            ready_open[0] = False

    lab, req = None, {}
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        req_path.unlink(missing_ok=True)
        pool = req["pool"] if req.get("pool") is not None else (
            req["pool_path"] if req.get("pool_explicit") else None
        )
        lab = Lab(req["home"], pool, req.get("artifacts"))
        run_experiment(
            lab, req.get("exp"), req.get("plan_digest"), req["granted_by"],
            modules=req.get("modules"), options=req.get("options"), target=req.get("target"),
            require_modules=req.get("require_modules"),
            on_ready=lambda info: write_ready({"ok": True, **info}),
            actor=req.get("actor", "cli"), surface=req.get("surface"),
            wait_interval=req.get("wait_interval", 30), max_wait=req.get("max_wait", 3600),
        )
        return 0
    except Exception as error:
        req_path.unlink(missing_ok=True)
        if ready_open[0]:
            write_ready({
                "ok": False,
                "error": getattr(error, "reason", None) or type(error).__name__,
                "message": str(error),
                **(getattr(error, "detail", None) or {}),
                **({"problems": error.problems} if getattr(error, "problems", None) else {}),
            })
        elif lab is not None:
            try:
                lab.ledger.event(req.get("actor", "cli"), "run_failed", None, error=str(error)[:500])
            except Exception:
                pass
        return 1


def experiments(lab, state=None, verdict=None, limit=None):
    """Experiments, newest first, with summary fields from plan and conclusion (read only)."""
    if limit is not None and (isinstance(limit, bool) or int(limit) < 1):
        raise PipelineError("bad_limit", "limit must be a positive integer")
    rows = lab.ledger.rows("SELECT e.exp_id, e.state, e.plan_digest, e.plan, e.created_at, COUNT(r.run_id) AS runs "
                           "FROM experiments e LEFT JOIN runs r ON r.exp_id = e.exp_id GROUP BY e.exp_id "
                           "ORDER BY e.created_at DESC, e.exp_id")
    out = []
    for row in rows:
        plan_doc = json.loads(row.pop("plan")) if row.get("plan") else {}
        exp_doc = plan_doc.get("exp") or {}
        design_doc = exp_doc.get("design") or {}
        design_kind = design_doc.get("kind")
        crit = plan_doc.get("criteria") or {}
        executor = exp_doc.get("executor")
        if not executor and design_kind == "ab":
            arm_execs = sorted({a["executor"] for a in (design_doc.get("arms") or {}).values()
                                if isinstance(a, dict) and a.get("executor")})
            executor = ", ".join(arm_execs) if arm_execs else None
        try:
            conclusion = lab.ledger.conclusion(row["exp_id"]) or {}
            verdict_val, tier_val = conclusion.get("verdict"), conclusion.get("tier")
            delta_mean = (conclusion.get("delta") or {}).get("mean") if isinstance(conclusion.get("delta"), dict) else None
            single_mean = (((conclusion.get("arms") or {}).get("run") or {}).get("mean")
                           if design_kind == "single" else None)
        except LedgerError as error:
            verdict_val, tier_val, delta_mean, single_mean = f"tampered: {error}", None, None, None
        row.update(verdict=verdict_val, tier=tier_val, benchmark=exp_doc.get("benchmark"), executor=executor,
                   design=design_kind, hypothesis=exp_doc.get("hypothesis"), metric=crit.get("metric"),
                   compare=crit.get("compare"), delta_mean=delta_mean, single_mean=single_mean)
        if state and row["state"] != state:
            continue
        if verdict and row["verdict"] != verdict:
            continue
        out.append(row)
    return out[:int(limit)] if limit is not None else out


def specs(lab, kind=None):
    # spec 1.1  IN: kind or None   OUT: registered pins with summaries (read only)
    return spec.catalog(lab.ledger, kind)


# --- reads, cancel, compare -----------------------------------------------------------------------------
def status(lab, exp_id, wait_seconds=0):
    first = _status(lab, exp_id)
    deadline = time.monotonic() + min(max(float(wait_seconds or 0), 0), 300)
    while time.monotonic() < deadline:
        time.sleep(0.2)
        now = _status(lab, exp_id)
        if now["fingerprint"] != first["fingerprint"]:
            return now
    return first


def _status(lab, exp_id):
    exp = lab.ledger.experiment(exp_id)
    slots = {}
    for row in lab.ledger.runs_of(exp_id):
        slots.setdefault(row["slot"], []).append({k: row[k] for k in (
            "run_id", "stage", "evaluator", "phase", "attempt", "state", "refusal", "tier", "launch", "collection",
            "official")})
    try:
        conclusion = lab.ledger.conclusion(exp_id)
        verdict = conclusion["verdict"] if conclusion else None
    except LedgerError as error:
        verdict = f"tampered: {error}"
    out = {"exp_id": exp_id, "state": exp["state"], "plan_digest": exp["plan_digest"],
           "slots": [{"slot": judge.slot_name(s), "runs": slots.get(judge.slot_name(s), [])}
                     for s in exp["plan"]["slots"]], "conclusion": verdict}
    return {**out, "fingerprint": digest_of(out)[:16]}


def cancel(lab, target):
    """exp_id: the experiment stops (its running run is cleaned on its node and ends cancelled); run_id: that
    run's job is stopped."""
    try:
        lab.ledger.experiment(target)
        lab.ledger.set_experiment(target, "stopped")
        rows = [r for r in lab.ledger.runs_of(target) if r["state"] == "running"]
    except LedgerError:
        rows = [lab.ledger.run(target)]
    cleaned = []
    for row in rows:
        if row["state"] == "running":
            node = placement.node_of(lab.need_pool(), row["binding"]["node"])
            cleaned.append({"run_id": row["run_id"], "remaining": runner.clean(node, row["run_id"],
                                                                               row["binding"]["device"])})
    lab.ledger.event("pipeline", "cancel", target if not cleaned or target != cleaned[0]["run_id"] else None,
                     detail_target=target, cleaned=cleaned)
    return {"target": target, "cleaned": cleaned}


def compare(lab, exp_id, record=False):
    exp = lab.ledger.experiment(exp_id)
    rows = lab.ledger.runs_of(exp_id)
    by_id = {r["run_id"]: r for r in rows}
    for row in rows:
        if row["input_run"] and row["input_run"] not in by_id:
            by_id[row["input_run"]] = lab.ledger.run(row["input_run"])
    audit_ok = {run_id: _audit(lab, r["outputs"]) for run_id, r in by_id.items()}
    body = judge.compare(exp["plan"], exp_id, rows, by_id, audit_ok)
    if not record:
        return {**body, "recorded": False}
    if not body["final"]:
        raise PipelineError("not_final", "every slot must be final before a conclusion is recorded")
    existing = lab.ledger.conclusion(exp_id)
    if existing:
        return {**existing, "recorded": True}
    return {**body, "recorded": True, "aggregate_digest": lab.ledger.record_conclusion(exp_id, body)}


def label(lab, row):
    """verified: real mode, evidence that audits and (container) the image Id observed at launch."""
    if row["mode"] == "test-double":
        return "test_double"
    if not _audit(lab, row["outputs"]) or (row["binding"] or {}).get("runtime") == "container" and not (
            row["environment"] or {}).get("image_id"):
        return "unverified"
    return "verified"


def trace(lab, target):
    try:
        exp = lab.ledger.experiment(target)
    except LedgerError:
        row = lab.ledger.run(target)
        return {"run": {**row, "audit": _audit(lab, row["outputs"]), "label": label(lab, row),
                        "events": lab.ledger.events(run_id=target)}}
    try:
        conclusion = lab.ledger.conclusion(target)
    except LedgerError as error:
        conclusion = {"problem": str(error)}
    runs_events = [e for e in lab.ledger.events(exp_id=target) if e["kind"] == "run"]
    return {"exp_id": target, "plan_digest": exp["plan_digest"], "granted_by": exp["granted_by"],
            "module_versions": {"now": MODULE_VERSIONS, "runs": [e["detail"].get("module_versions") for e in
                                                                runs_events]},
            "specs": {k: exp["plan"]["exp"].get(k) for k in ("runtime", "executor", "benchmark")},
            "hypothesis": exp["plan"]["exp"].get("hypothesis"),
            "design": exp["plan"]["exp"].get("design"),
            "runs": [{**{k: r[k] for k in ("run_id", "slot", "stage", "evaluator", "phase", "attempt", "state",
                                             "stage_key", "composition_digest", "input_run", "binding", "environment",
                                             "tier", "job_digest", "evidence_digest", "refusal", "launch",
                                             "collection", "task", "official", "intervention", "started_at", "ended_at", "metrics")},
                      "audit": _audit(lab, r["outputs"]), "label": label(lab, r)}
                     for r in lab.ledger.runs_of(target)],
            "reused": [e for e in lab.ledger.events(exp_id=target) if e["kind"] == "exec_reused"],
            "conclusion": conclusion}


def pool_status(lab):
    pool = lab.need_pool()
    nodes = []
    for node in pool["nodes"]:
        entry = {"node": node["name"], "transport": node["transport"], "test_double": bool(node.get("test_double")),
                 "require_quiet": node.get("require_quiet"), "allow_gpus": node.get("allow_gpus")}
        try:
            seen = runner.probe(node)
            entry.update(host=seen["host"], devices=seen["devices"], venvs=seen["venvs"], caches=seen["caches"])
            units = (node.get("require_quiet") or {}).get("units")
            if units:
                answer = runner.call(node, "quiet", 60, units=units)
                entry["active_units"] = answer.get("active", answer.get("refused"))
        except (runner.NodeError, OSError) as error:
            entry["error"] = str(error)
        nodes.append(entry)
    return {"pool": pool["name"], "nodes": nodes, "approval": pool.get("approval")}


def record_call(lab, caller, tool, arguments, outcome):
    """events: the caller, tool, outcome and the digest of the arguments (never the arguments themselves)."""
    lab.ledger.event(f"mcp:{caller}", "call", None, tool=tool, outcome=outcome, arguments_digest=digest_of(arguments))


# --- provisioning & capture (operator steps before a run; the only steps that may use a package index) -----
def _scan_cache_dir(source, skip_hidden=False):
    source = Path(source)
    if not source.is_dir():
        raise PipelineError("not_a_directory", f"{source} is not a directory")
    files, unsafe, skipped_hidden = {}, [], []
    for path in sorted(p for p in source.rglob("*") if not p.is_dir() or p.is_symlink()):
        rel = path.relative_to(source).as_posix()
        parts = rel.split("/")
        if path.is_symlink():
            unsafe.append(rel)
            continue
        if skip_hidden and any(p.startswith(".") for p in parts):
            skipped_hidden.append(rel)
            continue
        if not path.is_file() or any(not NAME.match(p) or SECRET.search(p) for p in parts):
            unsafe.append(rel)
        else:
            files[rel] = path
    if unsafe:
        raise PipelineError("unsafe_name", f"names refused before the digest check: {unsafe[:10]}", names=unsafe)
    if not files:
        raise PipelineError("empty_cache", f"{source} contains no cacheable files")
    return files, skipped_hidden


def capture_runtime(name, python_path, out, *, version="1", accelerator="cpu", arch=None, provides=None, tier="real"):
    """Capture an existing Python environment into a machine-free autolab.runtime.v1 spec + requirements.lock."""
    import yaml

    py_path = Path(python_path).parent.resolve() / Path(python_path).name
    if not py_path.is_file() or not os.access(py_path, os.X_OK):
        raise PipelineError("python_unavailable", f"{python_path} is not an executable Python interpreter")
    info = subprocess.run(
        [str(py_path), "-c", "import platform, sys; print(f'{sys.version_info[0]}.{sys.version_info[1]} {platform.machine()}')"],
        capture_output=True, text=True, timeout=30,
    )
    if info.returncode != 0 or len(info.stdout.strip().split()) != 2:
        raise PipelineError("python_unavailable", f"failed to inspect {python_path}: {info.stderr.strip()[:200]}")
    py_ver, raw_arch = info.stdout.strip().split()
    arch_val = arch or placement.ARCH.get(raw_arch)
    pip_env = {**os.environ, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    frozen = subprocess.run([str(py_path), "-m", "pip", "freeze", "--all"], capture_output=True, text=True,
                            timeout=300, env=pip_env)
    if frozen.returncode != 0:
        raise PipelineError("freeze_failed", f"pip freeze failed: {frozen.stderr.strip()[-200:]}")
    lines = sorted(l.strip() for l in frozen.stdout.splitlines() if l.strip() and not l.strip().startswith("#"))
    bad = [l for l in lines if l.startswith("-")]
    if bad:
        raise PipelineError("unpinned_package", f"pip freeze contains non-pinned entries: {bad[:5]}")
    freeze_digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    lock_text = f"# captured by autolab (python {py_ver})\n" + ("\n".join(lines) + "\n" if lines else "")
    lock_bytes = lock_text.encode("utf-8")
    lock_sha256 = hashlib.sha256(lock_bytes).hexdigest()
    match = {"accelerator": accelerator}
    if arch_val in ("x86_64", "aarch64"):
        match["arch"] = arch_val
    runtime_doc = {
        "schema": "autolab.runtime.v1",
        "name": name,
        "version": str(version),
        "evidence_tier": tier,
        "variants": [{"match": match, "kind": "venv", "lock": "requirements.lock", "python": py_ver}],
        "provides": sorted({"python3", *(provides or [])}),
    }
    spec.validate(runtime_doc, "runtime")
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path, runtime_path = out_dir / "requirements.lock", out_dir / "runtime.yaml"
    lock_path.write_bytes(lock_bytes)
    runtime_path.write_text(yaml.safe_dump(runtime_doc, sort_keys=False), encoding="utf-8")
    return {
        "runtime_yaml": str(runtime_path), "lock": str(lock_path), "lock_sha256": lock_sha256,
        "python_version": py_ver, "packages": len(lines), "freeze_digest": freeze_digest, "spec": runtime_doc,
    }


def capture_cache(name, ref, source, *, out=None):
    """Hash a local model/data directory (skipping hidden dot-files/dirs) into a pinned runtime cache entry."""
    if not isinstance(name, str) or not NAME.match(name):
        raise PipelineError("unsafe_name", f"invalid cache name: {name!r}")
    files, skipped_hidden = _scan_cache_dir(source, skip_hidden=True)
    listed = {rel: {"sha256": file_sha256(path), "size": path.stat().st_size} for rel, path in files.items()}
    digest = "sha256:" + digest_of({rel: item["sha256"] for rel, item in listed.items()})
    cache_entry = {"name": name, "ref": str(ref), "digest": digest}
    if out is not None:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"name": name, "ref": str(ref), "digest": digest, "files": listed},
                                       indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "name": name, "ref": str(ref), "digest": digest, "file_count": len(listed),
        "total_bytes": sum(i["size"] for i in listed.values()), "skipped_hidden": skipped_hidden,
        "cache_entry": cache_entry, **({"manifest": str(Path(out))} if out is not None else {}),
    }


def provision_runtime(lab, runtime_ref, node_name, variant=None, timeout=1800, from_python=None):
    runtime = spec.resolve(lab.ledger, "runtime", runtime_ref)
    node = placement.node_of(lab.need_pool(), node_name)
    variants = runtime["spec"]["variants"]
    indexes = [variant] if variant is not None else [i for i, v in enumerate(variants) if v["kind"] == "venv" and (
        v["match"].get("accelerator") in (None, "cpu", "none")) == ("nvidia" not in (node.get("accelerators") or []))]
    if not indexes or variants[indexes[0]]["kind"] != "venv":
        raise PipelineError("no_venv_variant", f"{runtime_ref} has no venv variant for {node_name}")
    chosen = variants[indexes[0]]
    sha = spec.venv_of(lab.store, runtime, chosen)
    if sha is None:
        return {"node": node_name, "variant": indexes[0], "venv": None, "note": "the lock names no packages"}
    answer = runner.provision_venv(node, lab.store.read_bytes(sha), sha, chosen.get("python"), timeout,
                                   from_python=from_python)
    lab.ledger.event("pipeline", "provisioned", None, node=node_name, runtime=runtime_ref, answer=answer)
    if not answer["ok"]:
        raise PipelineError(answer["refused"].split(":")[0], answer["refused"])
    return {"node": node_name, "variant": indexes[0], **answer}


def provision_cache(lab, runtime_ref, name, node_name, source, skip_hidden=False):
    """A runtime cache from a folder: names checked, every file hashed streaming, the digest compared with the
    pin before anything is sent; then the files go to the store and the node, which assembles the cache."""
    runtime = spec.resolve(lab.ledger, "runtime", runtime_ref)
    node = placement.node_of(lab.need_pool(), node_name)
    cache = next((c for c in runtime["spec"].get("caches") or [] if c["name"] == name), None)
    if cache is None:
        raise PipelineError("unknown_cache", f"{runtime_ref} has no cache {name}")
    files, _ = _scan_cache_dir(source, skip_hidden=skip_hidden)
    listed = {rel: {"sha256": file_sha256(path), "size": path.stat().st_size} for rel, path in files.items()}
    found = "sha256:" + digest_of({rel: item["sha256"] for rel, item in listed.items()})
    if found != cache["digest"]:
        raise PipelineError("cache_mismatch", f"the folder digests to {found}, the pin is {cache['digest']}")
    for path in files.values():
        lab.store.put_file(path)
    lab.ledger.add_artifacts(None, list(listed.values()))
    runner.push(node, lab.store, listed.values())
    answer = runner.cache_assemble(node, name, cache["digest"], listed)
    lab.ledger.event("pipeline", "provisioned", None, node=node_name, cache=name, answer=answer)
    if not answer["ok"]:
        raise PipelineError(answer["refused"].split(":")[0], answer["refused"])
    return {"node": node_name, **answer}


def run_log(lab, run_id, tail_bytes=16384):
    """Read-only log tail of a run (live job.log while running, ledger log_tail after exit) + 5 axes."""
    if isinstance(tail_bytes, bool) or not isinstance(tail_bytes, int) or not 1 <= tail_bytes <= 65536:
        raise PipelineError("bad_tail_bytes", "tail_bytes must be an integer between 1 and 65536")
    row = lab.ledger.run(run_id)
    meta = {
        "run_id": row["run_id"], "exp_id": row["exp_id"], "slot": row["slot"],
        "stage": row["stage"], "evaluator": row["evaluator"], "phase": row["phase"],
        "state": row["state"], "exit_code": row["exit_code"], "refusal": row["refusal"],
        "axes": {k: row[k] for k in ("launch", "collection", "task", "official", "intervention")},
    }
    if row["state"] == "running":
        try:
            node = placement.node_of(lab.need_pool(), row["binding"]["node"])
            live = runner.read_log(node, run_id, tail_bytes=tail_bytes)
            return {**meta, "source": "live", "log_tail": live["log_tail"],
                    "size": live["size"], "truncated": live["truncated"]}
        except (KeyError, TypeError, runner.NodeError, PipelineError, OSError) as error:
            return {**meta, "source": "live_unavailable", "log_tail": "",
                    "size": 0, "truncated": False, "note": f"live log unavailable: {error}"}
    ended_events = [e for e in lab.ledger.events(run_id=run_id) if e["kind"] == "ended"]
    raw = (ended_events[-1]["detail"].get("log_tail") or "") if ended_events else ""
    encoded = raw.encode("utf-8")
    truncated = len(encoded) > tail_bytes
    text = encoded[-tail_bytes:].decode("utf-8", "replace") if truncated else raw
    return {**meta, "source": "ledger", "log_tail": text, "size": len(encoded), "truncated": truncated}


def artifact_read(lab, run_id, path=None, max_bytes=32768):
    """Read-only access to a run's sealed outputs: omit path to list files, or pass exact manifest path to read
    after SHA-256 verification."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 262144:
        raise PipelineError("bad_max_bytes", "max_bytes must be an integer between 1 and 262144")
    row = lab.ledger.run(run_id)
    files = (row.get("outputs") or {}).get("files") or []
    if path is None:
        return {
            "run_id": row["run_id"], "exp_id": row["exp_id"], "state": row["state"],
            "evidence_digest": row["evidence_digest"],
            "files": [{"path": f["path"], "sha256": f["sha256"], "size": f["size"]} for f in files],
        }
    entry = next((f for f in files if f["path"] == path), None)
    if entry is None:
        raise PipelineError("artifact_not_found", f"run {run_id} has no sealed artifact {path!r}")
    if not lab.store.verify(entry["sha256"], entry["size"]):
        raise PipelineError("artifact_tampered", f"artifact {path!r} ({entry['sha256']}) failed SHA-256 verification")
    with open(lab.store.path(entry["sha256"]), "rb") as handle:
        chunk = handle.read(max_bytes)
    truncated = entry["size"] > max_bytes
    is_binary, text = False, None
    if b"\x00" in chunk:
        is_binary = True
    else:
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            if truncated and exc.start >= len(chunk) - 4:
                text = chunk[:exc.start].decode("utf-8")
            else:
                is_binary = True
    return {
        "run_id": row["run_id"], "exp_id": row["exp_id"],
        "path": entry["path"], "sha256": entry["sha256"], "size": entry["size"],
        "truncated": truncated, "is_binary": is_binary, "text": text,
    }


def backup(lab, out, with_artifacts=True):
    return lab.ledger.backup(out, lab.store, with_artifacts)


def backup_verify(out):
    return verify(out)


if __name__ == "__main__":
    sys.exit(_detached_main())

