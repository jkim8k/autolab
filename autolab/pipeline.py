"""The linear execution pipeline: the only module that writes the ledger (I4).

MODULE_VERSION 1.8 (1.1: pins/target; 1.2: read-only Lab; 1.3: trace metrics; 1.4: pool hot-reload/ExpLock;
1.5: setsid start_detached, run_log, artifact_read; 1.6: capture/adopt; 1.7: leaderboard; 1.8: local UDS bridges)
"""

import argparse, hashlib, json, os, re, select, shutil, signal, subprocess, sys, time, uuid
from pathlib import Path
from . import digest, judge, ledger as ledger_module, node as node_module, pool as placement, runner, spec, store as store_module
from .digest import digest_of
from .ledger import FINAL, Ledger, LedgerError, verify, weakest
from .node import NAME, SECRET
from .store import Store, StoreError, audit, file_sha256, seal

DEFAULT_HOME, DEFAULT_SECONDS, MAX_ATTEMPTS = Path.home() / ".local" / "share" / "autolab", 600, 2
MODULE_VERSION = "1.8"
MODULE_VERSIONS = {"digest": digest.MODULE_VERSION, "store": store_module.MODULE_VERSION, "ledger": ledger_module.MODULE_VERSION,
                   "spec": spec.MODULE_VERSION, "pool": placement.MODULE_VERSION, "node": node_module.MODULE_VERSION,
                   "runner": runner.MODULE_VERSION, "judge": judge.MODULE_VERSION, "pipeline": MODULE_VERSION}
_TRACE_KEYS = ("run_id", "slot", "stage", "evaluator", "phase", "attempt", "state", "stage_key", "composition_digest",
               "input_run", "binding", "environment", "tier", "job_digest", "evidence_digest", "refusal", "launch",
               "collection", "task", "official", "intervention", "started_at", "ended_at", "metrics")


class PipelineError(RuntimeError):
    def __init__(self, reason, message=None, **detail):
        self.reason, self.detail = reason, detail
        super().__init__(f"{reason}: {message}" if message else reason)


class Lab:
    def __init__(self, home=None, pool=None, artifacts=None, read_only=False):
        self.home, self.read_only, self.audits, self.threads = Path(home or DEFAULT_HOME), read_only, {}, {}
        self.ledger = Ledger(self.home, read_only=read_only)
        self.store = Store(artifacts or os.environ.get("AUTOLAB_ARTIFACTS") or self.home / "artifacts")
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
            raise PipelineError("no_pool", f"no pool configured (create {self._pool_path or self.home / 'pool.yaml'} or pass --pool)")
        return pool


def _audit(lab, manifest):
    if not lab.read_only or not manifest:
        return audit(lab.store, manifest)
    try:
        key = (digest_of(manifest), tuple((f["sha256"], *(lambda s: (s.st_size, s.st_mtime_ns, s.st_ino))(lab.store.path(f["sha256"]).stat())) for f in manifest["files"]))
    except (OSError, KeyError, TypeError, StoreError):
        return audit(lab.store, manifest)
    return lab.audits.setdefault(key, audit(lab.store, manifest)) if key not in lab.audits else lab.audits[key]

def _exp(exp): return spec.load(exp, "exp") if isinstance(exp, (str, Path)) else spec.validate(exp, "exp")
def _document(lab, exp, modules=None, options=None): return spec.compose(lab.ledger, None if exp is None else _exp(exp), modules, options)

def _require(required):
    if not required:
        return
    if not isinstance(required, dict):
        raise PipelineError("module_version_mismatch", "require_modules is {module: version}")
    wrong = {m: {"required": v, "running": MODULE_VERSIONS.get(m)} for m, v in sorted(required.items()) if MODULE_VERSIONS.get(m) != str(v)}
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
        out.append({k: rec[k] for k in ("kind", "pin", "digest")})
    return out

def _place(lab, runtime, need, target=None):
    return placement.place(lab.need_pool(), need, runtime["spec"]["variants"], runner.probe,
                           venv_of=lambda v: spec.venv_of(lab.store, runtime, v), caches=runtime["spec"].get("caches") or [], target=target)

def plan(lab, exp=None, *, modules=None, options=None, target=None, require_modules=None):
    _require(require_modules)
    planned = spec.plan(lab.ledger, _document(lab, exp, modules, options))
    target, runtime, preview = _target(lab, target) if target else None, spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"]), {}
    for name, need in planned["needs"].items():
        try:
            preview[name] = {"binding": _place(lab, runtime, need, target), "need": need}
        except placement.NoPlacement as refusal:
            preview[name] = {"refused": refusal.reason, "reasons": refusal.reasons, "need": need}
    return {**{k: v for k, v in planned.items() if k != "compositions"}, "exp_id": spec.exp_id_of(planned), "module_versions": MODULE_VERSIONS,
            "target": target, "placement": preview, "limits": {"slots": len(planned["slots"]), "max_seconds_sum": sum(s["max_seconds"] or DEFAULT_SECONDS for s in planned["slots"])}}

def _approved(lab, doc, plan_digest, granted_by):
    planned = spec.plan(lab.ledger, doc)
    if plan_digest and planned["plan_digest"] != plan_digest:
        raise PipelineError("plan_digest_mismatch", "the plan changed since it was reviewed", expected=plan_digest, now=planned["plan_digest"])
    default = (lab.need_pool().get("approval") or {}).get("default")
    if not granted_by or (default and granted_by != default):
        raise PipelineError("not_approved", f"runs on this pool are granted by {default!r}")
    return planned

def run_experiment(lab, exp, plan_digest, granted_by, *, modules=None, options=None, target=None, require_modules=None,
                   on_ready=None, actor="cli", surface=None, lock=None, wait_interval=30, max_wait=3600):
    try:
        _require(require_modules)
        planned = _approved(lab, _document(lab, exp, modules, options), plan_digest, granted_by)
        exp_id, target = spec.exp_id_of(planned), _target(lab, target) if target else None
        lock = lock or lab.ledger.exp_lock(exp_id)
        recover_lost(lab, own_exp_id=exp_id)
        runtime = spec.resolve(lab.ledger, "runtime", planned["exp"]["runtime"])
        if target:
            for need in planned["needs"].values():
                try:
                    _place(lab, runtime, need, target)
                except placement.NoPlacement as refusal:
                    raise PipelineError(refusal.reason, str(refusal)[:600], reasons=refusal.reasons) from None
        lab.ledger.lock_experiment(exp_id, planned["plan_digest"], planned, granted_by)
        lab.ledger.event(actor, "run", exp_id, granted_by=granted_by, module_versions=MODULE_VERSIONS, surface=surface, requested_target=target, modules=modules or None)
        if on_ready:
            on_ready({"exp_id": exp_id, "plan_digest": planned["plan_digest"], "target": target, "modules": modules or None})
        if lab.ledger.conclusion(exp_id) is None:
            ctx = {"lab": lab, "exp_id": exp_id, "planned": planned, "runtime": runtime, "target": target, "wait_interval": wait_interval, "max_wait": max_wait}
            for slot in planned["slots"]:
                if _stopped(lab, exp_id):
                    break
                run_slot(ctx, slot)
        return status(lab, exp_id) if _stopped(lab, exp_id) else compare(lab, exp_id, record=True)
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
            if not (bool(exec_row) and exec_row["state"] == "ended" and exec_row["exit_code"] == 0 and not exec_row["timed_out"]
                    and exec_row["collection"] == "collected" and exec_row["evidence_digest"] is not None):
                return
        else:
            run_stage(ctx, slot, stage, exec_row if stage["phase"] != "before" else None)

def run_stage(ctx, slot, stage, input_row):
    lab, exp_id, name = ctx["lab"], ctx["exp_id"], judge.slot_name(slot)
    key = spec.stage_key(stage, digest_of(input_row["outputs"]["files"]) if input_row else None)
    while True:
        rows = [r for r in lab.ledger.runs_of(exp_id) if (r["slot"], r["stage"], r["evaluator"], r["phase"]) == (name, stage["stage"], stage["evaluator"], stage["phase"])]
        last = max(rows, key=lambda r: r["attempt"]) if rows else None
        if last and (last["state"] in FINAL or last["attempt"] >= MAX_ATTEMPTS):
            return last
        if stage["stage"] == "exec" and last is None:
            reused = next((r for r in lab.ledger.reusable_exec(key, slot["tier"]) if _audit(lab, r["outputs"])), None)
            if reused:
                lab.ledger.event("pipeline", "exec_reused", exp_id, reused["run_id"], slot=name)
                return reused
        row = {"slot": name, "stage": stage["stage"], "evaluator": stage["evaluator"], "phase": stage["phase"], "attempt": (last["attempt"] + 1) if last else 1,
               "stage_key": key, "composition_digest": slot["composition_digest"], "input_run": input_row["run_id"] if input_row else None}
        result = _attempt(ctx, slot, stage, row, input_row)
        if result is None or result["state"] != "lost":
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
        tier = weakest(slot["tier"], "test_double" if binding["mode"] == "test-double" else None, input_row["tier"] if input_row else None)
        node = placement.node_of(lab.need_pool(), binding["node"])
        job = spec.job(lab.ledger, lab.store, stage, binding, node, input_row["outputs"] if input_row else None)
        lab.ledger.add_artifacts(None, [i for p, i in job["files"].items() if not p.startswith("inputs/")])
        used = sum((r["ended_at"] or time.time()) - r["started_at"] for r in lab.ledger.runs_of(exp_id) if r["slot"] == judge.slot_name(slot) and r["state"] != "refused")
        seconds = int((slot["max_seconds"] or DEFAULT_SECONDS) - used)
        if seconds < 1:
            return _refuse(lab, exp_id, run_id, row, "slot_time_exhausted", binding=binding, tier=tier)
        fields = {"binding": binding, "mode": binding["mode"], "tier": tier, "job_digest": job["digest"]}
        ended = runner.run_stage(lab.store, node, binding, run_id, job, max_seconds=seconds, quiet=node.get("require_quiet") or {},
                                 caches={c["name"]: c["digest"] for c in runtime["spec"].get("caches") or []},
                                 on_started=lambda env: (started.append(run_id), lab.ledger.add_run(run_id, exp_id, row, "running", environment=env, **fields)))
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
    lab.ledger.add_run(run_id, exp_id, row, state, refusal=reason, launch="refused" if state == "refused" else "crashed",
                       collection="pending", task="unknown", official="not_judged", intervention="not_triggered", **fields)
    lab.ledger.event("pipeline", state, exp_id, run_id, reason=reason)
    return lab.ledger.run(run_id)

def _finish(ctx, stage, run_id, ended, input_row):
    lab, exp_id = ctx["lab"], ctx["exp_id"]
    state = "cancelled" if _stopped(lab, exp_id) and ended["state"] == "ended" else ended["state"]
    manifest, metrics, problem = None, None, ended.get("refusal")
    if stage["stage"] == "exec" and ended.get("collection") == "collected" and ended.get("exit_code") == 0:
        ex = spec.resolve(lab.ledger, "executor", stage["body"]["executor"]["pin"])
        missing = [o["name"] for o in ex["spec"].get("outputs", []) if o.get("required") and not (
            o["name"] in ended["outputs"] if o["kind"] == "file" else any(p.startswith(o["name"] + "/") for p in ended["outputs"]))]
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
            doc = json.loads(lab.store.read_bytes(item["sha256"]), parse_constant=lambda n: (_ for _ in ()).throw(ValueError(f"{n} is not JSON")))
            metrics = judge.check_metrics(doc, bm["spec"]["metrics"])
        except (ValueError, TypeError) as err:
            problem = f"metrics_rejected: {err}"[:400]
    upstream = {"launch": input_row["launch"], "collection": input_row["collection"]} if input_row else None
    lab.ledger.end_run(run_id, state=state, exit_code=ended.get("exit_code"), timed_out=int(bool(ended.get("timed_out"))), outputs=manifest,
                       evidence_digest=manifest["evidence_digest"] if manifest else None, metrics=metrics, refusal=problem,
                       **judge.axes({**ended, "state": state}, metrics, upstream))
    lab.ledger.event("pipeline", "ended", exp_id, run_id, state=state, exit_code=ended.get("exit_code"), log_tail=(ended.get("log_tail") or "")[-16384:])
    return lab.ledger.run(run_id)

def _stopped(lab, exp_id):
    try:
        return lab.ledger.experiment(exp_id)["state"] == "stopped"
    except LedgerError:
        return False

def recover_lost(lab, own_exp_id=None):
    for exp_id in sorted({r["exp_id"] for r in lab.ledger.running()}):
        other_lock = None
        if exp_id != own_exp_id:
            try:
                other_lock = lab.ledger.exp_lock(exp_id)
            except LedgerError as err:
                if err.reason == "exp_busy":
                    continue
                raise
        try:
            for row in [r for r in lab.ledger.running() if r["exp_id"] == exp_id]:
                try:
                    remaining = runner.clean(placement.node_of(lab.need_pool(), row["binding"]["node"]), row["run_id"], row["binding"]["device"])
                except (KeyError, runner.NodeError, PipelineError, OSError) as err:
                    remaining = [f"clean failed: {err}"]
                state = "residual" if remaining else "lost"
                lab.ledger.end_run(row["run_id"], state=state, refusal=f"controller_lost; remaining {remaining}"[:400],
                                   launch="crashed", collection="pending", task="unknown", official="not_judged", intervention="not_triggered")
                lab.ledger.event("pipeline", state, row["exp_id"], row["run_id"], remaining=remaining)
        finally:
            if other_lock:
                other_lock.release()

_SPAWN_DETACHED = (
    "import json, os, sys\nlog_path, argv = sys.argv[1], json.loads(sys.argv[2])\npid = os.fork()\n"
    "if pid == 0:\n  try:\n    os.setsid()\n    n, o = os.open(os.devnull, os.O_RDONLY), os.open(log_path, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)\n"
    "    os.dup2(n, 0); os.dup2(o, 1); os.dup2(o, 2)\n    for fd in (n, o):\n      if fd > 2: os.close(fd)\n    os.execv(argv[0], argv)\n"
    "  finally:\n    os._exit(127)\nos.write(1, f'{pid}\\n'.encode())\n")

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
        parts = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)
        return len(parts) < 2 or parts[1].split()[0] != "Z"
    except OSError:
        return False

class _DetachedRun:
    def __init__(self, pid): self.pid = pid
    def is_alive(self): return _pid_alive(self.pid)
    def join(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while _pid_alive(self.pid) and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.05)

def start_detached(lab, exp, plan_digest, granted_by, actor="cli", surface=None, ready_timeout=120, *,
                   modules=None, options=None, target=None, require_modules=None, wait_interval=30, max_wait=3600):
    logs = lab.home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    tag = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    log, req_path = logs / f"run-{tag}.log", logs / f"req-{tag}.json"
    payload = {"home": str(lab.home.resolve()), "artifacts": str(lab.store.root.resolve()), "pool": lab._pool_static,
               "pool_path": str(lab._pool_path.resolve()) if lab._pool_path else None, "pool_explicit": lab._pool_explicit,
               "exp": str(Path(exp).resolve()) if isinstance(exp, (str, Path)) and str(exp) else exp, "plan_digest": plan_digest,
               "granted_by": granted_by, "modules": modules, "options": options, "target": target, "require_modules": require_modules,
               "actor": actor, "surface": surface, "wait_interval": wait_interval, "max_wait": max_wait}
    with os.fdopen(os.open(req_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(json.dumps(payload, default=str).encode("utf-8"))
    read_end, write_end = os.pipe()
    pkg_root, child_env = str(Path(__file__).resolve().parents[1]), dict(os.environ)
    pp = child_env.get("PYTHONPATH", "")
    if not pp or pp.split(os.pathsep)[0] != pkg_root:
        child_env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{pp}" if pp else pkg_root
    child_argv = [sys.executable, "-B", "-m", "autolab.pipeline", "--detached-request", str(req_path), "--ready-fd", str(write_end)]
    try:
        try:
            spawned = subprocess.run([sys.executable, "-I", "-B", "-c", _SPAWN_DETACHED, str(log), json.dumps(child_argv)],
                                     env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(write_end,), close_fds=True, timeout=30)
        finally:
            os.close(write_end)
        if spawned.returncode != 0:
            req_path.unlink(missing_ok=True)
            raise PipelineError("detach_failed", f"spawner exit {spawned.returncode}: {spawned.stderr.decode('utf-8', 'replace')[-400:]}", log=str(log))
        pid, data, deadline = int(spawned.stdout.decode("utf-8").strip().splitlines()[-1]), b"", time.monotonic() + ready_timeout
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
        err, msg = answer.pop("error", "detach_failed"), answer.pop("message", "")
        raise PipelineError(err, (msg[len(err) + 2:] if isinstance(msg, str) and msg.startswith(f"{err}: ") else msg) or err, **{**answer, "log": str(log)})
    lab.threads[answer["exp_id"]] = _DetachedRun(pid)
    return {**answer, "pid": pid, "log": str(log), "started": True}

start_background = start_detached

def _detached_main(argv=None):
    parser = argparse.ArgumentParser(prog="autolab-detached")
    parser.add_argument("--detached-request", required=True)
    parser.add_argument("--ready-fd", type=int, required=True)
    args = parser.parse_args(argv)
    req_path, ready_open, lab, req = Path(args.detached_request), [True], None, {}
    def write_ready(doc):
        if ready_open[0]:
            os.write(args.ready_fd, (json.dumps(doc, default=str) + "\n").encode("utf-8"))
            os.close(args.ready_fd)
            ready_open[0] = False
    try:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        req_path.unlink(missing_ok=True)
        pool = req["pool"] if req.get("pool") is not None else (req["pool_path"] if req.get("pool_explicit") else None)
        lab = Lab(req["home"], pool, req.get("artifacts"))
        run_experiment(lab, req.get("exp"), req.get("plan_digest"), req["granted_by"],
                       modules=req.get("modules"), options=req.get("options"), target=req.get("target"), require_modules=req.get("require_modules"),
                       on_ready=lambda info: write_ready({"ok": True, **info}), actor=req.get("actor", "cli"), surface=req.get("surface"),
                       wait_interval=req.get("wait_interval", 30), max_wait=req.get("max_wait", 3600))
        return 0
    except Exception as err:
        req_path.unlink(missing_ok=True)
        if ready_open[0]:
            write_ready({"ok": False, "error": getattr(err, "reason", None) or type(err).__name__, "message": str(err),
                         **(getattr(err, "detail", None) or {}), **({"problems": err.problems} if getattr(err, "problems", None) else {})})
        elif lab is not None:
            try:
                lab.ledger.event(req.get("actor", "cli"), "run_failed", None, error=str(err)[:500])
            except Exception:
                pass
        return 1

def experiments(lab, state=None, verdict=None, limit=None):
    if limit is not None and (isinstance(limit, bool) or int(limit) < 1):
        raise PipelineError("bad_limit", "limit must be a positive integer")
    rows = lab.ledger.rows("SELECT e.exp_id, e.state, e.plan_digest, e.plan, e.created_at, COUNT(r.run_id) AS runs "
                           "FROM experiments e LEFT JOIN runs r ON r.exp_id = e.exp_id GROUP BY e.exp_id ORDER BY e.created_at DESC, e.exp_id")
    out = []
    for row in rows:
        plan_doc = json.loads(row.pop("plan")) if row.get("plan") else {}
        exp_doc, crit = plan_doc.get("exp") or {}, plan_doc.get("criteria") or {}
        design_doc = exp_doc.get("design") or {}
        kind = design_doc.get("kind")
        executor = exp_doc.get("executor") or (", ".join(sorted({a["executor"] for a in (design_doc.get("arms") or {}).values() if isinstance(a, dict) and a.get("executor")})) if kind == "ab" else None) or None
        try:
            conc = lab.ledger.conclusion(row["exp_id"]) or {}
            v_val, t_val = conc.get("verdict"), conc.get("tier")
            d_mean = (conc.get("delta") or {}).get("mean") if isinstance(conc.get("delta"), dict) else None
            s_mean = ((conc.get("arms") or {}).get("run") or {}).get("mean") if kind == "single" else None
        except LedgerError as err:
            v_val, t_val, d_mean, s_mean = f"tampered: {err}", None, None, None
        row.update(verdict=v_val, tier=t_val, benchmark=exp_doc.get("benchmark"), executor=executor, design=kind,
                   hypothesis=exp_doc.get("hypothesis"), metric=crit.get("metric"), compare=crit.get("compare"), delta_mean=d_mean, single_mean=s_mean)
        if (not state or row["state"] == state) and (not verdict or row["verdict"] == verdict):
            out.append(row)
    return out[:int(limit)] if limit is not None else out

def specs(lab, kind=None): return spec.catalog(lab.ledger, kind)
def backup(lab, out, with_artifacts=True): return lab.ledger.backup(out, lab.store, with_artifacts)
def backup_verify(out): return verify(out)
def record_call(lab, caller, tool, arguments, outcome): lab.ledger.event(f"mcp:{caller}", "call", None, tool=tool, outcome=outcome, arguments_digest=digest_of(arguments))

def status(lab, exp_id, wait_seconds=0):
    first, deadline = _status(lab, exp_id), time.monotonic() + min(max(float(wait_seconds or 0), 0), 300)
    while time.monotonic() < deadline:
        time.sleep(0.2)
        now = _status(lab, exp_id)
        if now["fingerprint"] != first["fingerprint"]:
            return now
    return first

def _status(lab, exp_id):
    exp, slots = lab.ledger.experiment(exp_id), {}
    for row in lab.ledger.runs_of(exp_id):
        slots.setdefault(row["slot"], []).append({k: row[k] for k in ("run_id", "stage", "evaluator", "phase", "attempt", "state", "refusal", "tier", "launch", "collection", "official")})
    try:
        conc = lab.ledger.conclusion(exp_id)
        verdict = conc["verdict"] if conc else None
    except LedgerError as err:
        verdict = f"tampered: {err}"
    out = {"exp_id": exp_id, "state": exp["state"], "plan_digest": exp["plan_digest"],
           "slots": [{"slot": judge.slot_name(s), "runs": slots.get(judge.slot_name(s), [])} for s in exp["plan"]["slots"]], "conclusion": verdict}
    return {**out, "fingerprint": digest_of(out)[:16]}

def cancel(lab, target):
    try:
        lab.ledger.experiment(target)
        lab.ledger.set_experiment(target, "stopped")
        rows = [r for r in lab.ledger.runs_of(target) if r["state"] == "running"]
    except LedgerError:
        rows = [lab.ledger.run(target)]
    cleaned = [{"run_id": r["run_id"], "remaining": runner.clean(placement.node_of(lab.need_pool(), r["binding"]["node"]), r["run_id"], r["binding"]["device"])}
               for r in rows if r["state"] == "running"]
    lab.ledger.event("pipeline", "cancel", target if not cleaned or target != cleaned[0]["run_id"] else None, detail_target=target, cleaned=cleaned)
    return {"target": target, "cleaned": cleaned}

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
    return {**existing, "recorded": True} if existing else {**body, "recorded": True, "aggregate_digest": lab.ledger.record_conclusion(exp_id, body)}

def label(lab, row):
    if row["mode"] == "test-double":
        return "test_double"
    return "unverified" if not _audit(lab, row["outputs"]) or ((row["binding"] or {}).get("runtime") == "container" and not (row["environment"] or {}).get("image_id")) else "verified"

def trace(lab, target):
    try:
        exp = lab.ledger.experiment(target)
    except LedgerError:
        row = lab.ledger.run(target)
        return {"run": {**row, "audit": _audit(lab, row["outputs"]), "label": label(lab, row), "events": lab.ledger.events(run_id=target)}}
    try:
        conclusion = lab.ledger.conclusion(target)
    except LedgerError as err:
        conclusion = {"problem": str(err)}
    events = lab.ledger.events(exp_id=target)
    return {"exp_id": target, "plan_digest": exp["plan_digest"], "granted_by": exp["granted_by"],
            "module_versions": {"now": MODULE_VERSIONS, "runs": [e["detail"].get("module_versions") for e in events if e["kind"] == "run"]},
            "specs": {k: exp["plan"]["exp"].get(k) for k in ("runtime", "executor", "benchmark")},
            "hypothesis": exp["plan"]["exp"].get("hypothesis"), "design": exp["plan"]["exp"].get("design"),
            "runs": [{**{k: r[k] for k in _TRACE_KEYS}, "audit": _audit(lab, r["outputs"]), "label": label(lab, r)} for r in lab.ledger.runs_of(target)],
            "reused": [e for e in events if e["kind"] == "exec_reused"], "conclusion": conclusion}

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

def _hash_cache_dir(source, skip_hidden=False):
    source = Path(source)
    if not source.is_dir():
        raise PipelineError("not_a_directory", f"{source} is not a directory")
    files, unsafe, skipped = {}, [], []
    for path in sorted(p for p in source.rglob("*") if not p.is_dir() or p.is_symlink()):
        rel, parts = path.relative_to(source).as_posix(), path.relative_to(source).as_posix().split("/")
        if path.is_symlink():
            unsafe.append(rel)
        elif skip_hidden and any(p.startswith(".") for p in parts):
            skipped.append(rel)
        elif not path.is_file() or any(not NAME.match(p) or SECRET.search(p) for p in parts):
            unsafe.append(rel)
        else:
            files[rel] = path
    if unsafe:
        raise PipelineError("unsafe_name", f"names refused before the digest check: {unsafe[:10]}", names=unsafe)
    if not files:
        raise PipelineError("empty_cache", f"{source} contains no cacheable files")
    listed = {rel: {"sha256": file_sha256(p), "size": p.stat().st_size} for rel, p in files.items()}
    return files, listed, "sha256:" + digest_of({r: i["sha256"] for r, i in listed.items()}), skipped

def capture_runtime(name, python_path, out, *, version="1", accelerator="cpu", arch=None, provides=None, tier="real"):
    import yaml
    py_path = Path(python_path).parent.resolve() / Path(python_path).name
    if not py_path.is_file() or not os.access(py_path, os.X_OK):
        raise PipelineError("python_unavailable", f"{python_path} is not an executable Python interpreter")
    info = subprocess.run([str(py_path), "-c", "import platform, sys; print(f'{sys.version_info[0]}.{sys.version_info[1]} {platform.machine()}')"], capture_output=True, text=True, timeout=30)
    if info.returncode != 0 or len(info.stdout.strip().split()) != 2:
        raise PipelineError("python_unavailable", f"failed to inspect {python_path}: {info.stderr.strip()[:200]}")
    py_ver, raw_arch = info.stdout.strip().split()
    arch_val = arch or placement.ARCH.get(raw_arch)
    pip_env = {**os.environ, "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
    frz = subprocess.run([str(py_path), "-m", "pip", "freeze", "--all"], capture_output=True, text=True, timeout=300, env=pip_env)
    if frz.returncode != 0:
        raise PipelineError("freeze_failed", f"pip freeze failed: {frz.stderr.strip()[-200:]}")
    lines = sorted(l.strip() for l in frz.stdout.splitlines() if l.strip() and not l.strip().startswith("#"))
    if any(l.startswith("-") for l in lines):
        raise PipelineError("unpinned_package", f"pip freeze contains non-pinned entries: {[l for l in lines if l.startswith('-')][:5]}")
    freeze_digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    lock_bytes = (f"# captured by autolab (python {py_ver})\n" + ("\n".join(lines) + "\n" if lines else "")).encode("utf-8")
    match = {"accelerator": accelerator, **({"arch": arch_val} if arch_val in ("x86_64", "aarch64") else {})}
    doc = spec.validate({"schema": "autolab.runtime.v1", "name": name, "version": str(version), "evidence_tier": tier,
                         "variants": [{"match": match, "kind": "venv", "lock": "requirements.lock", "python": py_ver}],
                         "provides": sorted({"python3", *(provides or [])})}, "runtime")
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path, runtime_path = out_dir / "requirements.lock", out_dir / "runtime.yaml"
    lock_path.write_bytes(lock_bytes)
    runtime_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return {"runtime_yaml": str(runtime_path), "lock": str(lock_path), "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
            "python_version": py_ver, "packages": len(lines), "freeze_digest": freeze_digest, "spec": doc}

def capture_cache(name, ref, source, *, out=None):
    if not isinstance(name, str) or not NAME.match(name):
        raise PipelineError("unsafe_name", f"invalid cache name: {name!r}")
    _, listed, dval, skipped = _hash_cache_dir(source, skip_hidden=True)
    if out is not None:
        p = Path(out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"name": name, "ref": str(ref), "digest": dval, "files": listed}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"name": name, "ref": str(ref), "digest": dval, "file_count": len(listed), "total_bytes": sum(i["size"] for i in listed.values()),
            "skipped_hidden": skipped, "cache_entry": {"name": name, "ref": str(ref), "digest": dval}, **({"manifest": str(Path(out))} if out is not None else {})}

def _provision_finish(lab, answer, node_name, extra=None, **ev):
    lab.ledger.event("pipeline", "provisioned", None, node=node_name, answer=answer, **ev)
    if not answer["ok"]:
        raise PipelineError(answer["refused"].split(":")[0], answer["refused"])
    return {"node": node_name, **(extra or {}), **answer}

def provision_runtime(lab, runtime_ref, node_name, variant=None, timeout=1800, from_python=None):
    runtime, node = spec.resolve(lab.ledger, "runtime", runtime_ref), placement.node_of(lab.need_pool(), node_name)
    variants = runtime["spec"]["variants"]
    indexes = [variant] if variant is not None else [i for i, v in enumerate(variants) if v["kind"] == "venv" and (
        v["match"].get("accelerator") in (None, "cpu", "none")) == ("nvidia" not in (node.get("accelerators") or []))]
    if not indexes or variants[indexes[0]]["kind"] != "venv":
        raise PipelineError("no_venv_variant", f"{runtime_ref} has no venv variant for {node_name}")
    chosen = variants[indexes[0]]
    sha = spec.venv_of(lab.store, runtime, chosen)
    if sha is None:
        return {"node": node_name, "variant": indexes[0], "venv": None, "note": "the lock names no packages"}
    ans = runner.provision_venv(node, lab.store.read_bytes(sha), sha, chosen.get("python"), timeout, from_python=from_python)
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
    meta = {**{k: row[k] for k in ("run_id", "exp_id", "slot", "stage", "evaluator", "phase", "state", "exit_code", "refusal")},
            "axes": {k: row[k] for k in ("launch", "collection", "task", "official", "intervention")}}
    if row["state"] == "running":
        try:
            live = runner.read_log(placement.node_of(lab.need_pool(), row["binding"]["node"]), run_id, tail_bytes=tail_bytes)
            return {**meta, "source": "live", "log_tail": live["log_tail"], "size": live["size"], "truncated": live["truncated"]}
        except (KeyError, TypeError, runner.NodeError, PipelineError, OSError) as err:
            return {**meta, "source": "live_unavailable", "log_tail": "", "size": 0, "truncated": False, "note": f"live log unavailable: {err}"}
    evs = [e for e in lab.ledger.events(run_id=run_id) if e["kind"] == "ended"]
    raw = (evs[-1]["detail"].get("log_tail") or "") if evs else ""
    enc = raw.encode("utf-8")
    trunc = len(enc) > tail_bytes
    return {**meta, "source": "ledger", "log_tail": enc[-tail_bytes:].decode("utf-8", "replace") if trunc else raw, "size": len(enc), "truncated": trunc}

def artifact_read(lab, run_id, path=None, max_bytes=32768):
    _check_int(max_bytes, 1, 262144, "bad_max_bytes", "max_bytes")
    row = lab.ledger.run(run_id)
    files = (row.get("outputs") or {}).get("files") or []
    if path is None:
        return {"run_id": row["run_id"], "exp_id": row["exp_id"], "state": row["state"], "evidence_digest": row["evidence_digest"],
                "files": [{"path": f["path"], "sha256": f["sha256"], "size": f["size"]} for f in files]}
    entry = next((f for f in files if f["path"] == path), None)
    if entry is None:
        raise PipelineError("artifact_not_found", f"run {run_id} has no sealed artifact {path!r}")
    if not lab.store.verify(entry["sha256"], entry["size"]):
        raise PipelineError("artifact_tampered", f"artifact {path!r} ({entry['sha256']}) failed SHA-256 verification")
    with open(lab.store.path(entry["sha256"]), "rb") as handle:
        chunk = handle.read(max_bytes)
    truncated, is_binary, text = entry["size"] > max_bytes, False, None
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
    return {"run_id": row["run_id"], "exp_id": row["exp_id"], "path": entry["path"], "sha256": entry["sha256"],
            "size": entry["size"], "truncated": truncated, "is_binary": is_binary, "text": text}

def pool_init(home=DEFAULT_HOME, out=None, *, name="local", force=False, dry_run=False):
    import yaml
    home_dir = Path(home).expanduser().resolve()
    target = Path(out).expanduser().resolve() if out else (home_dir / "pool.yaml")
    if target.exists() and not force and not dry_run:
        raise PipelineError("pool_exists", f"{target} already exists (pass --force to overwrite)")
    cpus, gpus, runtimes = os.cpu_count() or 1, [], ["host"]
    if shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=uuid,name,memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    p = [x.strip() for x in line.split(",")]
                    if len(p) >= 3 and re.fullmatch(r"GPU-[0-9a-f-]{36}", p[0]):
                        gpus.append({"uuid": p[0], "name": p[1], "memory_mib": p[2]})
        except (OSError, subprocess.SubprocessError): pass
    if shutil.which("docker"):
        try:
            if subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, timeout=3).returncode == 0:
                runtimes.append("container")
        except (OSError, subprocess.SubprocessError): pass
    node = {"name": name, "transport": "local", "accelerators": ["cpu", "nvidia"] if gpus else ["cpu"], "runtimes": runtimes,
            "root": str(home_dir / "nodes" / name), "cache_root": str(home_dir / "cache"), "python": sys.executable,
            **({"allow_gpus": [g["uuid"] for g in gpus], "require_quiet": {"gpu_processes": "none"}} if gpus else {})}
    doc = spec.validate({"schema": "autolab.pool.v1", "name": name, "version": "1", "nodes": [node], "approval": {"default": "owner"}}, "pool")
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return {"path": str(target), "written": not dry_run, "cpus": cpus, "gpus": gpus, "runtimes": runtimes, "pool": doc}

if __name__ == "__main__":
    sys.exit(_detached_main())
