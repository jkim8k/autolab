"""Shared experiment operations used by the CLI and the local operator server."""

import importlib.util
import json

from .composition import plan
from .cpu_worker import DEMO_ASSETS, REQUIRED_ARTIFACTS, CpuWorker, check_fixture, evaluate_fixture
from .local_runs import LocalRuns, RunError


PROFILES = {
    "autolab/cpu-basic@1": {"recipe": "recipe-basic.json", "edition": "AutoLab", "extension": None,
                            "summary": "기본판 CPU 실험. 피지컬 확장 없이 조립·실행·봉인·평가"},
    "autolab-p/cpu-synthetic@1": {"recipe": "recipe-physical.json", "edition": "AutoLab-P",
                                  "extension": "autolab_physical",
                                  "summary": "피지컬 확장 예. 같은 CPU 실행에 합성 로봇 관측과 메시지 방 결속"},
}
DEFAULT_PROFILE = "autolab/cpu-basic@1"
# Unlisted: the first-edition demo recipe. Its runs stay readable and collectable.
LEGACY_RECIPES = ("recipe.json",)


def plan_files(recipe, lock):
    return plan(json.loads(recipe.read_text(encoding="utf-8")),
                json.loads(lock.read_text(encoding="utf-8")), artifact_root=lock.parent)


def extension_installed(profile):
    package = PROFILES[profile]["extension"]
    return package is None or importlib.util.find_spec(package) is not None


def registered_plan(recipe_id=None):
    profile = DEFAULT_PROFILE if recipe_id is None else recipe_id
    if profile not in PROFILES:
        raise RunError("recipe is not registered")
    if not extension_installed(profile):
        raise RunError(f"{PROFILES[profile]['edition']} extension is not installed")
    return plan_files(DEMO_ASSETS / PROFILES[profile]["recipe"], DEMO_ASSETS / "lock.json")


def plan_demo():
    return registered_plan(DEFAULT_PROFILE)


def catalog():
    entries = []
    for profile, info in PROFILES.items():
        entry = {"id": profile, "edition": info["edition"], "summary": info["summary"],
                 "extension": info["extension"], "installed": extension_installed(profile)}
        if entry["installed"]:
            spec = registered_plan(profile)
            entry.update(modules=spec["modules"], execution=spec["execution"],
                         composition_digest=spec["composition_digest"])
        entries.append(entry)
    return {"recipes": entries}


def submit_reviewed_cpu(work_dir, study, slot, recipe_id, composition_digest):
    spec = registered_plan(recipe_id)
    if composition_digest != spec["composition_digest"]:
        raise RunError("reviewed composition does not match the registered plan")
    return launch_cpu(work_dir, study, slot, spec)


def launch_cpu(work_dir, study, slot, composition):
    check_fixture(composition)
    work_dir.mkdir(parents=True, exist_ok=True)
    runs = LocalRuns(work_dir / "runs.sqlite")
    run_id = runs.submit(study, slot, composition)  # refuses another composition or mode before any write
    worker = CpuWorker(work_dir / "worker.sqlite")
    runs.execute(run_id, worker)
    return _finish(runs, worker, run_id)


def _finish(runs, worker, run_id):
    if runs.collect(run_id, worker, required_artifacts=REQUIRED_ARTIFACTS) is not None:
        runs.evaluate(run_id, evaluate_fixture)
    return runs.view(run_id)


CPU_MODE = ("cpu", "cpu-fixture")
MOCK_MODE = ("mock", "mock-gpu")


def collect_cpu(work_dir, run_id):
    open_runs(work_dir).require_mode(run_id, *CPU_MODE)
    return _finish(LocalRuns(work_dir / "runs.sqlite"), CpuWorker(work_dir / "worker.sqlite"), run_id)


def open_runs(work_dir):
    database = work_dir / "runs.sqlite"
    if not database.is_file():
        raise RunError("run database does not exist")
    return LocalRuns(database, read_only=True)


# --- mock GPU lane: approval, lease and fence, cancel, timeout, new attempt. All mock. ---

def _lane(work_dir):
    from .lane import Lane
    from .mock_worker import MockGpuWorker
    work_dir.mkdir(parents=True, exist_ok=True)
    lane = Lane(work_dir / "lane.sqlite")
    return lane, MockGpuWorker(work_dir / "mock-worker.sqlite", lane)


def lane_submit(work_dir, study, slot, recipe_id, composition_digest):
    """Record a reviewed run for the mock lane without executing it."""
    spec = registered_plan(recipe_id)
    if composition_digest != spec["composition_digest"]:
        raise RunError("reviewed composition does not match the registered plan")
    work_dir.mkdir(parents=True, exist_ok=True)
    run_id = LocalRuns(work_dir / "runs.sqlite").submit(study, slot, spec, mode=MOCK_MODE[0], adapter=MOCK_MODE[1])
    return {"run_id": run_id, "mode": MOCK_MODE[0], "adapter": MOCK_MODE[1]}


def _mock_run(work_dir, run_id):
    """Refuse, before any lane write, a run that is not bound to the mock lane."""
    open_runs(work_dir).require_mode(run_id, *MOCK_MODE)


def lane_approve(work_dir, run_id, slots, ttl_seconds, max_seconds, granted_by):
    from .lane import duration
    duration("ttl_seconds", ttl_seconds)  # checked before the lane stores are opened or created
    duration("max_seconds", max_seconds)
    _mock_run(work_dir, run_id)
    return _lane(work_dir)[0].approve(run_id, slots, ttl_seconds=ttl_seconds, max_seconds=max_seconds,
                                      granted_by=granted_by)


def lane_claim(work_dir, run_id, slot, approval_id, lease_seconds):
    from .lane import duration
    duration("lease_seconds", lease_seconds)
    _mock_run(work_dir, run_id)
    return _lane(work_dir)[0].claim(run_id, slot, approval_id, lease_seconds=lease_seconds)


def lane_run(work_dir, run_id):
    """Run the attempt that holds the lease on the mock worker, then collect and evaluate."""
    _mock_run(work_dir, run_id)
    lane, worker = _lane(work_dir)
    runs = LocalRuns(work_dir / "runs.sqlite")
    runs.execute(run_id, worker)
    return {**_finish(runs, worker, run_id), "attempts": lane.attempts(run_id)}


def lane_cancel(work_dir, run_id):
    _mock_run(work_dir, run_id)
    return {"cancelled": _lane(work_dir)[0].cancel(run_id)}


def lane_status(work_dir, run_id=None):
    lane = _lane(work_dir)[0]
    result = lane.status()
    if run_id:
        result["attempts"] = lane.attempts(run_id)
    return result
