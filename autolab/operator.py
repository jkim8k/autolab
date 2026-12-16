"""Operator MCP tools backed by the same experiment service as the CLI."""

from .management import snapshot
from .records import compare
from .service import catalog, collect_cpu, launch_cpu, open_runs, plan_demo, registered_plan, submit_reviewed_cpu


def operator_tools(work_dir):
    def status(run_id):
        return open_runs(work_dir).view(run_id)

    def launch(study, slot):
        return launch_cpu(work_dir, study, slot, plan_demo())

    def submit(study, slot, recipe_id, composition_digest):
        return submit_reviewed_cpu(work_dir, study, slot, recipe_id, composition_digest)

    def plan_ui(port=8765):
        if not 1024 <= port <= 65535:
            raise ValueError("UI port must be between 1024 and 65535")
        base = f"http://127.0.0.1:{port}"
        return {"state": "planned", "bind": "127.0.0.1",
                "argv": ["autolab", "mori", "--work-dir", str(work_dir.resolve()), "--port", str(port)],
                "urls": {"runs": base + "/", "management": base + "/manage", "status": base + "/manage/status"}}

    return {
        "recipe_catalog": (catalog, {}, ()),
        "run_plan": (registered_plan, {"recipe_id": "string"}, ()),
        "run_launch": (launch, {"study": "string", "slot": "string"}, ("study", "slot")),
        "run_submit": (submit, {"study": "string", "slot": "string", "recipe_id": "string",
                                 "composition_digest": "string"},
                       ("study", "slot", "recipe_id", "composition_digest")),
        "run_status": (status, {"run_id": "string"}, ("run_id",)),
        "run_collect": (lambda run_id: collect_cpu(work_dir, run_id), {"run_id": "string"}, ("run_id",)),
        "run_replay": (lambda run_id: open_runs(work_dir).replay(run_id)["manifest"],
                       {"run_id": "string"}, ("run_id",)),
        "run_history": (lambda study=None, limit=25: {"runs": open_runs(work_dir).history(study, limit)},
                        {"study": "string", "limit": "integer"}, ()),
        "run_audit": (lambda run_id: open_runs(work_dir).audit(run_id), {"run_id": "string"}, ("run_id",)),
        "run_compare": (lambda run_a, run_b: compare(open_runs(work_dir), run_a, run_b),
                        {"run_a": "string", "run_b": "string"}, ("run_a", "run_b")),
        "ui_plan": (plan_ui, {"port": "integer"}, ()),
        "ui_status": (lambda: snapshot(work_dir / "runs.sqlite"), {}, ()),
    }
