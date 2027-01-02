"""Wave 3 (A09, A10 & Appendix First Public Demo Checklist 9-Item E2E Suite).

Verifies every item of the v0.8 Appendix First Public Demo Checklist end-to-end (CPU-only, offline, RW=0):
  1. Open Studio on a fresh empty folder without external accounts or CDN (HTTP 200, strict CSP, 0 sqlite).
  2. Connect non-ML Python experiment (autolab.project.v1) + explicitly designate approved_baseline.
  3. Inspect proposed code diff & eval contract before execution (project check 0-exec + stage diff).
  4. SIGKILL caller session during detached run -> restore exact state in fresh session via research_resume.
  5. Distinguish task_failure / infra_error / pending and resume ONLY missing/infra slots (0 duplicates).
  6. Verify identical metrics across CLI, MCP (39 tools), and Studio API.
  7. Side-by-side same-case failure <video>/trajectory/logs comparison + record human hold & conditions.
  8. Restore research home to a new location, reopen original decision evidence_refs, v0.7.1 migrate-verify & rollback.
  9. Separate Self-contained 2D example (smoke) vs External RoboDojo adapter (experimental, SIGKILL/flock resume, parity).
"""

from __future__ import annotations

import fcntl
import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode

from autolab import metrics_index, pipeline as core_pipeline
from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import (
    agent_loop,
    agent_sandbox,
    mcp as phys_mcp,
    migration,
    pipeline,
    resume as resume_module,
    robodojo_adapter,
    templates,
    ui,
)
from support import AUTOLAB_ROOT, ROOT, job_python, local_node, mcp_call, pool_doc, write_yaml

FAKE_MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 32
FAKE_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 20"><line x1="2" y1="10" x2="38" y2="10"/></svg>'


def _env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}


def _cli(home: Path | None, pool: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-B", "-m", "autolab_p.cli"]
    if home is not None:
        cmd += ["--home", str(home)]
    if pool is not None:
        cmd += ["--pool", str(pool)]
    cmd.extend(args)
    return subprocess.run(cmd, env=_env(), capture_output=True, text=True)


def _make_demo_workspace(ws: Path, *, sleep_s: float = 0.0, regress_case1: bool = False) -> None:
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "demo-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
        "provides": ["python3"],
    })
    (ws / "exec-v1/run.py").write_text(
        f"import json, os, time\nfrom pathlib import Path\n"
        f"BASE = 0.60\n"
        f"cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        f"p = cfg.get('params') or {{}}\n"
        f"if {sleep_s!r} > 0:\n"
        f"    time.sleep({sleep_s!r})\n"
        f"out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
        f"(out / 'out.json').write_text(json.dumps({{'score': BASE, 'variant': p.get('variant', 'base')}}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "demo-exec", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": {"variant": {"type": "string", "default": "base"}},
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/data.json").write_text('{"n": 2}\n', encoding="utf-8")
    (ws / "benchmark/eval.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
        "d = json.loads((inp / 'out.json').read_text())\n"
        "var, score = d.get('variant', 'base'), float(d['score'])\n"
        f"c1_ok = False if ({regress_case1!r} and var == 'cand') else True\n"
        "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
        "(out / 'eval_report.json').write_text(json.dumps({'dev_records': [\n"
        "    {'id': 'case-001', 'split': 'dev', 'passed': c1_ok, 'error': '' if c1_ok else 'collision_regression'},\n"
        "    {'id': 'case-002', 'split': 'dev', 'passed': True, 'error': ''},\n"
        "]}))\n"
        f"(out / 'case-001.mp4').write_bytes({FAKE_MP4!r})\n"
        f"(out / 'trajectory.svg').write_text({FAKE_SVG!r}, encoding='utf-8')\n"
        "(out / 'metrics.json').write_text(json.dumps({\n"
        "    'schema': 'autolab.metrics.v1', 'primary': {'name': 'solve_rate', 'value': score},\n"
        "    'secondary': {'latency_ms': 80.0 if var == 'cand' else 95.0},\n"
        "    'n': 2, 'not_judged': 0, 'official': 'success', 'task': 'success',\n"
        "}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "demo-bm", "version": "1", "evidence_tier": "smoke",
        "data": {
            "files": ["data.json"],
            "digest": "sha256:" + digest_of({"data.json": file_sha256(ws / "benchmark/data.json")}),
        },
        "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "solve_rate", "higher_is_better": True}},
    })


class Wave3FirstPublicDemoTests(unittest.TestCase):
    """Appendix 9-item First Public Demo Checklist + A09 External RoboDojo + A10 v0.7.1 Migration & Rollback."""

    def _serve(self, lab: pipeline.PhysLab, *, manage_enabled: bool = False) -> int:
        httpd = ui.server(lab, "127.0.0.1", 0, manage_enabled=manage_enabled)
        thr = threading.Thread(target=httpd.serve_forever, daemon=True)
        thr.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
        return httpd.server_address[1]

    def _req(
        self, port: int, path: str, *, method: str = "GET", body: bytes | None = None, ctype: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            hdrs = {"Host": f"127.0.0.1:{port}"}
            if ctype:
                hdrs["Content-Type"] = ctype
            conn.request(method, path, body=body, headers=hdrs)
            ans = conn.getresponse()
            return ans.status, dict(ans.getheaders()), ans.read()
        finally:
            conn.close()

    def test_demo_01_open_studio_fresh_folder_no_account_no_cdn(self):
        """Item 1: Open Studio on a fresh empty folder without external accounts or CDN (HTTP 200, CSP, 0 sqlite)."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            home = Path(td) / "fresh_home"
            home.mkdir()
            lab = pipeline.PhysLab(home, None, read_only=True, allow_missing=True)
            port = self._serve(lab, manage_enabled=False)
            for path in ("/", "/?lang=ko", "/templates", "/templates?lang=ko", "/pool", "/specs", "/static/style.css"):
                st, hdrs, raw = self._req(port, path)
                self.assertEqual(st, 200, path)
                if not path.endswith(".css"):
                    csp = hdrs.get("Content-Security-Policy", "")
                    self.assertIn("default-src 'none'", csp)
                    self.assertIn("media-src 'self'", csp)
                    txt = raw.decode("utf-8").lower()
                    self.assertNotIn("<script", txt)
                    self.assertNotIn("cdn.", txt)
                    self.assertNotIn("wandb", txt)
            self.assertFalse((home / "autolab.sqlite").exists())

    def test_demo_02_03_nonml_project_explicit_baseline_and_pre_exec_review(self):
        """Items 2 & 3: Connect non-ML Python experiment, inspect diff & check 0-exec, set approved_baseline."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            proj = tmp / "py_search"
            proj.mkdir()
            canary = proj / "ran_flag.txt"
            (proj / "eval_search.py").write_text(
                "import json\nfrom pathlib import Path\n"
                "Path('ran_flag.txt').write_text('ran')\n"
                "Path('res.json').write_text(json.dumps({\n"
                "  'evaluator': 'bm25-ev@1', 'dataset': 'queries@1', 'aggregation': 'mean',\n"
                "  'metrics': {'quality.ndcg': {'value': 0.84, 'unit': 'ratio'},\n"
                "              'latency.p95': {'value': 42.0, 'unit': 'ms'}},\n"
                "}))\n",
                encoding="utf-8",
            )
            p_yaml = write_yaml(proj / "project.yaml", {
                "schema": "autolab.project.v1", "project": "py-search",
                "runner": {
                    "type": "command", "argv": [sys.executable, "eval_search.py"],
                    "workdir": ".", "result": "res.json", "recovery_unit": "run",
                },
                "metrics": [
                    {"key": "quality.ndcg", "direction": "max", "unit": "ratio", "primary": True},
                    {"key": "latency.p95", "direction": "min", "unit": "ms", "maximum": 100.0},
                ],
                "fixed": ["queries@1"], "budget": {"wall_seconds": 10}, "storage": {"backend": "local"},
            })

            # Item 3a: project check NEVER executes command
            chk = _cli(None, None, "project", "check", str(p_yaml))
            self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertFalse(json.loads(chk.stdout)["executed"])
            self.assertFalse(canary.exists())

            # Item 2a: run non-ML Python project
            prun = _cli(home, pool, "project", "run", str(p_yaml), "--granted-by", "owner")
            self.assertEqual(prun.returncode, 0, prun.stderr)
            self.assertTrue(canary.exists())
            self.assertEqual(json.loads(prun.stdout)["evaluation_mode"], "pre_registered")

            # Item 2b & 3b: stage candidate diff & plan BEFORE execution, then explicitly set approved_baseline
            ws = home / "workspaces/demo-p2"
            _make_demo_workspace(ws)
            pipeline.create_problem(lab, "Demo P2", "Explicit baseline + diff check", problem_id="demo-p2", workspace_dir=str(ws))
            obs0 = agent_loop.observe_problem(lab, "demo-p2")
            staged = agent_sandbox.stage_candidate(
                obs0.workspace, obs0.specs,
                patches={"run.py": [{"old": "BASE = 0.60", "new": "BASE = 0.80"}]},
                hypothesis="Raise score from 0.60 to 0.80",
            )
            self.assertIn("-BASE = 0.60", staged.code_diff)
            self.assertIn("+BASE = 0.80", staged.code_diff)
            self.assertEqual(pipeline.experiments(lab), [])  # 0 executed while reviewing diff!

            out = agent_loop.run_candidate(lab, staged, "demo-p2", lang="en")
            self.assertIsNone(pipeline.get_problem(lab, "demo-p2")["approved_baseline"])
            dec = _cli(
                home, pool, "decide", "demo-p2", "--action", "adopt", "--exp", out.exp_id,
                "--pin", staged.new_pin, "--expected-baseline", "none", "--reason", "Human baseline adoption",
            )
            self.assertEqual(dec.returncode, 0, dec.stderr)
            self.assertEqual(pipeline.get_problem(lab, "demo-p2")["approved_baseline"], staged.new_pin)

    def test_demo_04_05_sigkill_resume_and_missing_only_zero_duplicate(self):
        """Items 4 & 5: SIGKILL caller mid-run -> fresh-session resume; resume ONLY infra_error/pending (0 dupes)."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)

            # Item 4: Spawn caller subprocess -> detached run -> SIGKILL caller -> fresh session research_resume
            ws4 = home / "workspaces/demo-sigkill"
            _make_demo_workspace(ws4, sleep_s=0.0)
            pipeline.create_problem(lab, "SIGKILL Demo", "Survive caller crash", problem_id="demo-sigkill", workspace_dir=str(ws4))
            obs = agent_loop.observe_problem(lab, "demo-sigkill")
            staged = agent_sandbox.stage_candidate(
                obs.workspace, obs.specs,
                patches={"run.py": [{"old": "BASE = 0.60", "new": "time.sleep(0.6)\nBASE = 0.75"}]},
                hypothesis="Detached SIGKILL survival",
            )
            req_id = "demo-sigkill-req-001"
            ready_file = tmp / "launched.json"
            caller_code = (
                "import json, os, time\nfrom pathlib import Path\n"
                "from autolab_p import agent_loop, agent_sandbox, pipeline\n"
                f"lab = pipeline.PhysLab({str(home)!r}, {str(pool)!r})\n"
                f"st = agent_sandbox.StagedCandidate(\n"
                f"  cand_dir=Path({str(staged.cand_dir)!r}), cand_yaml=Path({str(staged.cand_yaml)!r}),\n"
                f"  exp_yaml=Path({str(staged.exp_yaml)!r}), prev_pin={staged.prev_pin!r},\n"
                f"  new_pin={staged.new_pin!r}, version={staged.version!r},\n"
                f"  code_diff='diff', edit_summary='sigkill', is_physical={staged.is_physical!r},\n"
                f"  code_parent={staged.code_parent!r}, baseline_pin={staged.baseline_pin!r},\n"
                f")\n"
                f"res = agent_loop.run_candidate(lab, st, 'demo-sigkill', detach=True, request_id={req_id!r})\n"
                f"rf = Path({str(ready_file)!r})\n"
                f"rf_tmp = rf.with_suffix('.tmp')\n"
                f"rf_tmp.write_text(json.dumps({{'exp_id': res['exp_id'], 'job_id': res['job_id']}}))\n"
                f"os.replace(rf_tmp, rf)\n"
                "time.sleep(30)\n"
            )
            proc = subprocess.Popen([sys.executable, "-B", "-c", caller_code], env=_env())
            try:
                deadline = time.monotonic() + 60
                while not ready_file.is_file() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertTrue(ready_file.is_file(), "caller did not launch detached job in time")
                launched = json.loads(ready_file.read_text(encoding="utf-8"))
                os.kill(proc.pid, signal.SIGKILL)
            finally:
                proc.wait(timeout=20)

            # Fresh session inspects via MCP research_resume & waits for detached job completion
            fresh_lab = pipeline.PhysLab(home, pool)
            srv = phys_mcp.Server(fresh_lab, "owner")
            err, rs_live = mcp_call(srv, "research_resume", {"problem_id": "demo-sigkill"})
            self.assertFalse(err, rs_live)
            self.assertEqual(rs_live["schema"], "autolab.research_state.v1")
            self.assertIn(rs_live["state"], ("running", "done"))
            self.assertEqual(rs_live["candidate"], staged.new_pin)

            # Wait for detached run to finish and release lock despite SIGKILLed caller
            t_wait = time.monotonic() + 90.0
            rs_done = resume_module.research_resume(fresh_lab, "demo-sigkill", apply=False)
            while rs_done["state"] == "running" and time.monotonic() < t_wait:
                time.sleep(0.15)
                rs_done = resume_module.research_resume(fresh_lab, "demo-sigkill", apply=False)
            self.assertEqual(rs_done["state"], "done")
            evs = fresh_lab.core.ledger.events_all(exp_id=launched["exp_id"])
            self.assertEqual(sum(1 for ev in evs if ev["kind"] == "job_finished"), 1)
            dup = agent_loop.run_candidate(fresh_lab, staged, "demo-sigkill", detach=True, request_id=req_id)
            self.assertTrue(dup["deduplicated"])
            self.assertFalse(dup["started"])

            # Item 5: 4-slot outcome classification (success / task_failure / infra_error / pending) + missing-only resume
            ws5 = home / "workspaces/demo-slots"
            for sub in ("runtime", "exec-v1", "benchmark"):
                (ws5 / sub).mkdir(parents=True, exist_ok=True)
            cnt_file = tmp / "slot_counts.log"
            py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
            (ws5 / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
            write_yaml(ws5 / "runtime/runtime.yaml", {
                "schema": "autolab.runtime.v1", "name": "slot-cpu", "version": "1", "evidence_tier": "smoke",
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
                "provides": ["python3"],
            })
            (ws5 / "exec-v1/run.py").write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "seed = int(cfg['seed'])\n"
                f"cf = Path({str(cnt_file)!r})\n"
                "with open(cf, 'a', encoding='utf-8') as f:\n"
                "    f.write(f'{seed}\\n')\n"
                "seen = cf.read_text(encoding='utf-8').splitlines().count(str(seed))\n"
                "if seed == 3 and seen == 1:\n"
                "    sys.exit(2)\n"
                "(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text(json.dumps({'seed': seed}))\n",
                encoding="utf-8",
            )
            write_yaml(ws5 / "exec-v1/executor.yaml", {
                "schema": "autolab.executor.v1", "name": "slot-exec", "version": "1", "evidence_tier": "smoke",
                "entry": "run.py", "files": ["run.py"],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "outputs": [{"name": "out.json", "kind": "file", "required": True}],
            })
            (ws5 / "benchmark/data.json").write_text('{"n": 1}\n', encoding="utf-8")
            (ws5 / "benchmark/eval.py").write_text(
                "import json, os\nfrom pathlib import Path\n"
                "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
                "seed = int(cfg['seed'])\n"
                "task_st = 'failure' if seed == 2 else 'success'\n"
                "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
                "  'schema': 'autolab.metrics.v1', 'primary': {'name': 's', 'value': 0.0 if seed == 2 else 1.0},\n"
                "  'secondary': {}, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': task_st,\n"
                "}))\n",
                encoding="utf-8",
            )
            write_yaml(ws5 / "benchmark/benchmark.yaml", {
                "schema": "autolab.benchmark.v1", "name": "slot-bm", "version": "1", "evidence_tier": "smoke",
                "data": {
                    "files": ["data.json"],
                    "digest": "sha256:" + digest_of({"data.json": file_sha256(ws5 / "benchmark/data.json")}),
                },
                "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "metrics": {"primary": {"name": "s", "higher_is_better": True}},
            })
            pipeline.register(fresh_lab, [
                ws5 / "runtime/runtime.yaml", ws5 / "exec-v1/executor.yaml", ws5 / "benchmark/benchmark.yaml",
            ])
            exp5_y = write_yaml(ws5 / "exp5.yaml", {
                "schema": "autolab.exp.v1", "name": "slot-resume-exp", "version": "1",
                "runtime": "slot-cpu@1", "executor": "slot-exec@1", "benchmark": "slot-bm@1",
                "design": {"kind": "single"}, "seeds": [1, 2, 3, 4],
                "criteria": {"evaluator": "ev", "metric": "s"},
                "compute": {"max_seconds_per_run": 30},
                "limits": {"max_runs": 6, "total_seconds": 300},
            })
            planned5 = core_pipeline.spec.plan(fresh_lab.core.ledger, core_pipeline._document(fresh_lab.core, exp5_y))
            exp5_id = core_pipeline.spec.exp_id_of(planned5)
            rt5 = core_pipeline.spec.resolve(fresh_lab.core.ledger, "runtime", planned5["exp"]["runtime"])
            fresh_lab.core.ledger.lock_experiment(exp5_id, planned5["plan_digest"], planned5, "owner")
            pipeline.create_problem(
                fresh_lab, "Slot Resume", "4-slot check", problem_id="demo-slots", workspace_dir=str(ws5),
            )
            pipeline.attach_experiment_to_problem(fresh_lab, "demo-slots", exp5_id)
            ctx5 = {
                "lab": fresh_lab.core, "exp_id": exp5_id, "planned": planned5, "runtime": rt5,
                "target": None, "wait_interval": 1, "max_wait": 10, "retry_infra_errors": False,
            }
            # Execute first 3 slots (seed 1=success, seed 2=task_failure, seed 3=infra_error); leave seed 4 pending!
            for sl in planned5["slots"][:3]:
                core_pipeline.run_slot(ctx5, sl)
            rs5_pre = resume_module.research_resume(fresh_lab, "demo-slots", apply=False)
            self.assertEqual(rs5_pre["outcomes"], {"success": 1, "task_failure": 1, "infra_error": 1, "pending": 1})
            self.assertEqual(rs5_pre["eligible_to_resume"], 2)

            before_lines = cnt_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual((before_lines.count("1"), before_lines.count("2"), before_lines.count("3")), (1, 1, 1))
            self.assertEqual(before_lines.count("4"), 0)

            rs5_post = resume_module.research_resume(fresh_lab, "demo-slots", apply=True, granted_by="owner")
            self.assertEqual(rs5_post["outcomes"], {"success": 3, "task_failure": 1, "infra_error": 0, "pending": 0})
            after_lines = cnt_file.read_text(encoding="utf-8").splitlines()
            # Valid completed seeds (1=success, 2=task_failure) NEVER re-executed (0 duplicates)!
            self.assertEqual((after_lines.count("1"), after_lines.count("2")), (1, 1))
            # Only infra_error seed 3 (retried once) & pending seed 4 (executed once) ran!
            self.assertEqual((after_lines.count("3"), after_lines.count("4")), (2, 1))

    def test_demo_06_07_08_parity_media_hold_and_v071_migration_rollback(self):
        """Items 6, 7 & 8: CLI=MCP=Studio parity, <video>/SVG compare + hold, v0.7.1 copy migrate-verify & rollback."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            v071_home = tmp / "v071_home"
            pool = write_yaml(
                v071_home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]),
            )
            lab = pipeline.PhysLab(v071_home, pool)
            ws = v071_home / "workspaces/demo-cmp"
            _make_demo_workspace(ws, regress_case1=True)
            pipeline.create_problem(
                lab, "Demo Compare & Migrate", "Parity, video compare, hold, migration",
                problem_id="demo-cmp", workspace_dir=str(ws),
            )
            pipeline.register(lab, [
                ws / "runtime/runtime.yaml", ws / "exec-v1/executor.yaml", ws / "benchmark/benchmark.yaml",
            ])

            exp_a_y = write_yaml(ws / "exp-a.yaml", {
                "schema": "autolab.exp.v1", "name": "cmp-base", "version": "1",
                "runtime": "demo-cpu@1", "executor": "demo-exec@1", "benchmark": "demo-bm@1",
                "design": {"kind": "single", "params": {"variant": "base"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "solve_rate"},
            })
            pl_a = pipeline.core_plan(lab, exp_a_y)
            exp_a = pipeline.core_run(lab, exp_a_y, pl_a["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "demo-cmp", exp_a)

            exp_b_y = write_yaml(ws / "exp-b.yaml", {
                "schema": "autolab.exp.v1", "name": "cmp-cand", "version": "1",
                "runtime": "demo-cpu@1", "executor": "demo-exec@1", "benchmark": "demo-bm@1",
                "design": {"kind": "single", "params": {"variant": "cand"}},
                "seeds": [1], "criteria": {"evaluator": "ev", "metric": "solve_rate"},
            })
            pl_b = pipeline.core_plan(lab, exp_b_y)
            exp_b = pipeline.core_run(lab, exp_b_y, pl_b["plan_digest"], "owner", detach=False)["exp_id"]
            pipeline.attach_experiment_to_problem(lab, "demo-cmp", exp_b)

            # Item 6: CLI == MCP (43 tools) == Studio API metric parity
            cli_rev = json.loads(_cli(v071_home, pool, "review", exp_a, "--problem", "demo-cmp").stdout)
            srv = phys_mcp.Server(lab, "owner")
            self.assertEqual(len(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]), 43)
            err, mcp_cmp = mcp_call(srv, "exp_compare", {"exp_id": exp_a})
            self.assertFalse(err, mcp_cmp)
            port = self._serve(pipeline.PhysLab(v071_home, pool, read_only=True), manage_enabled=True)
            st_api, _, raw_api = self._req(port, f"/api/exp/{exp_a}")
            self.assertEqual(st_api, 200)
            stu_exp = json.loads(raw_api)
            cli_val = cli_rev["primary"]["candidate"]
            mcp_val = next(iter(mcp_cmp["arms"].values()))["mean"]
            stu_val = stu_exp["review"]["primary"]["candidate"]
            self.assertAlmostEqual(cli_val, mcp_val, places=6)
            self.assertAlmostEqual(cli_val, stu_val, places=6)

            # Item 7: Same-case regression filter + side-by-side <video controls> + trajectory.svg + hold decision
            st_c, _, raw_c = self._req(port, f"/problem/demo-cmp/compare?a={exp_a}&b={exp_b}&regressions=1")
            self.assertEqual(st_c, 200)
            cmp_html = raw_c.decode("utf-8")
            self.assertIn("case-001", cmp_html)
            self.assertNotIn("<code>case-002</code>", cmp_html)
            self.assertIn("<video controls", cmp_html)
            self.assertIn("/artifact/trajectory.svg", cmp_html)
            rid_b = next(r["run_id"] for r in core_pipeline.trace(lab.core, exp_b)["runs"] if r["stage"] == "eval")
            st_v, hdr_v, body_v = self._req(port, f"/run/{rid_b}/artifact/case-001.mp4")
            self.assertEqual((st_v, hdr_v.get("Content-Type"), body_v), (200, "video/mp4", FAKE_MP4))

            # Record human HOLD decision with reason & review conditions via Studio --manage POST
            import re as _re
            dec_page = self._req(port, "/problem/demo-cmp?tab=decisions")[2].decode("utf-8")
            csrf_demo = _re.search(r'name="csrf_token" value="([^"]+)"', dec_page).group(1)
            hold_form = urlencode({
                "action": "hold", "exp_id": exp_b, "target_pin": "demo-exec@1",
                "expected_baseline": "none", "reason": "case-001 collision regression observed in video",
                "conditions": "fix case-001 collision, keep latency_ms <= 85", "csrf_token": csrf_demo,
            }).encode("utf-8")
            st_h, _, _ = self._req(
                port, "/problem/demo-cmp/decide", method="POST",
                body=hold_form, ctype="application/x-www-form-urlencoded",
            )
            self.assertEqual(st_h, 303)
            decs_before = pipeline.list_decisions(lab, "demo-cmp", include_drafts=False)
            self.assertEqual(len(decs_before), 1)
            self.assertEqual(decs_before[0]["action"], "hold")
            self.assertTrue(decs_before[0]["evidence_refs"])
            # Next review automatically attaches prior hold conditions!
            rev_with_hold = pipeline.review(lab, exp_b, problem_id="demo-cmp")
            self.assertTrue(rev_with_hold["prior_hold_conditions"])

            # Item 8 (A10): Simulate pre-v0.8 v0.7.1 home (no index/ dir) -> migrate-verify -> reopen -> rollback
            idx_dir = metrics_index.index_dir(v071_home)
            if idx_dir.is_dir():
                for p in idx_dir.glob("*"):
                    p.unlink()
                idx_dir.rmdir()
            orig_db_sha = file_sha256(v071_home / "autolab.sqlite")

            # Active lock on source MUST fail closed with source_active_writes
            locks_d = v071_home / "locks"
            locks_d.mkdir(exist_ok=True)
            lfd = os.open(str(locks_d / "active.lock"), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                blocked = _cli(None, None, "migrate-verify", "--source", str(v071_home), "--dest", str(tmp / "copy_fail"))
                self.assertEqual(blocked.returncode, 1)
                self.assertEqual(json.loads(blocked.stderr)["error"], "source_active_writes")
            finally:
                fcntl.flock(lfd, fcntl.LOCK_UN)
                os.close(lfd)
            (locks_d / "active.lock").unlink()

            copy_home = tmp / "migrated_v08_copy"
            bdir = tmp / "verified_backup"
            mig = _cli(
                None, None, "migrate-verify",
                "--source", str(v071_home), "--dest", str(copy_home), "--backup-dir", str(bdir),
            )
            self.assertEqual(mig.returncode, 0, mig.stderr)
            mig_doc = json.loads(mig.stdout)
            self.assertTrue(mig_doc["ok"])
            self.assertTrue(mig_doc["source_unmodified"])
            self.assertTrue(mig_doc["counts_match"])
            self.assertTrue(mig_doc["hashes_match"])
            self.assertTrue(mig_doc["decisions_match"])
            self.assertTrue(mig_doc["index_rebuilt_ok"])
            self.assertGreaterEqual(mig_doc["counts"]["verified_store_blobs"], 2)

            # Reopen restored home at new path and open original decision's evidence_refs cleanly!
            copy_lab = pipeline.PhysLab(copy_home, copy_home / "pool.yaml")
            restored_decs = pipeline.list_decisions(copy_lab, "demo-cmp", include_drafts=False)
            self.assertEqual(len(restored_decs), 1)
            traced_refs = 0
            for ref in restored_decs[0]["evidence_refs"]:
                if str(ref).startswith("rev-"):
                    recomp = pipeline.review(copy_lab, restored_decs[0]["exp_id"])
                    self.assertEqual(recomp["review_id"], ref)
                else:
                    tr_ref = pipeline.trace(copy_lab, ref)
                    self.assertTrue(tr_ref.get("exp_id") or tr_ref.get("run"))
                    traced_refs += 1
            self.assertGreaterEqual(traced_refs, 1)

            # Record new decision on copy -> rollback-export -> reopen untouched original v0.7.1 home!
            pipeline.record_decision(
                copy_lab, "demo-cmp", action="adopt", exp_id=exp_a, target_pin="demo-exec@1",
                expected_baseline="none", reason="v0.8 trial adoption to export on rollback",
            )
            rb_out = tmp / "exported_decisions.json"
            rb = _cli(None, None, "rollback-export", "--home", str(copy_home), "--out", str(rb_out))
            self.assertEqual(rb.returncode, 0, rb.stderr)
            rb_doc = json.loads(rb.stdout)
            self.assertEqual(rb_doc["decision_count"], 2)
            self.assertTrue(rb_doc["older_versions_do_not_parse_newer_events"])
            self.assertTrue(rb_out.is_file())
            orig_ok = migration.verify_preserved_original(v071_home, expected_ledger_sha256=orig_db_sha)
            self.assertTrue(orig_ok["ok"])
            self.assertEqual(orig_ok["experiments"], 2)
            self.assertEqual(len(pipeline.list_decisions(lab, "demo-cmp", include_drafts=False)), 1)

    def test_demo_09_2d_smoke_vs_external_robodojo_experimental_parity_and_sigkill_resume(self):
        """Item 9 (A09): Separate 2D smoke vs external RoboDojo (experimental), parity, SIGKILL/flock resume."""
        # Stage 0: README, catalog & Studio explicitly label 2D smoke vs experimental external RoboDojo
        rd_readme = (ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/README.md").read_text(encoding="utf-8")
        self.assertIn("Self-contained 2D example (smoke)", rd_readme)
        self.assertIn("자체 2D 예제 (smoke)", rd_readme)
        rd_cat = templates.catalog_entry("benchmarks/05-astra-robodojo-isaac-bench")
        self.assertEqual(rd_cat["example_scope"], "self_contained_2d_smoke")
        self.assertIn("Self-contained 2D example (smoke)", rd_cat["benchmark_family"])

        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            home = tmp / "home"
            pool = write_yaml(home / "pool.yaml", pool_doc("local", [local_node(tmp / "node", python=job_python())]))
            lab = pipeline.PhysLab(home, pool)
            rd_dir = tmp / "ext_robodojo"
            rd_dir.mkdir()
            canary = rd_dir / "runner_ran.txt"
            exec_log = rd_dir / "ep_exec.log"

            # External RoboDojo runner: verifies empty per-episode memory dir, ep-2 task_failure,
            # ep-3 infra crash on attempt 1, ep-4 sleeps briefly on attempt 1 for real SIGKILL injection!
            (rd_dir / "rd_runner.py").write_text(
                "import json, os, sys, time\nfrom pathlib import Path\n"
                "eid = os.environ['AUTOLAB_ROBODOJO_EPISODE_ID']\n"
                "out_p = Path(os.environ['AUTOLAB_ROBODOJO_OUTPUT'])\n"
                "mem_d = Path(os.environ['AUTOLAB_ROBODOJO_AGENT_MEMORY_DIR'])\n"
                "if any(mem_d.iterdir()):\n"
                "    sys.stderr.write('memory_leak_across_episodes\\n')\n"
                "    sys.exit(9)\n"
                "(mem_d / 'scratch.txt').write_text(f'private-{eid}')\n"
                f"Path({str(canary)!r}).write_text('ran')\n"
                f"lf = Path({str(exec_log)!r})\n"
                "with open(lf, 'a', encoding='utf-8') as f:\n"
                "    f.write(f'{eid}\\n')\n"
                "cnt = lf.read_text(encoding='utf-8').splitlines().count(eid)\n"
                "if eid == 'ep-3' and cnt == 1:\n"
                "    sys.exit(3)\n"
                "if eid == 'ep-4' and cnt == 1:\n"
                f"    ep4_p = Path({str(rd_dir / 'ep4_started.flag')!r})\n"
                "    ep4_t = ep4_p.with_suffix('.tmp')\n"
                "    ep4_t.write_text('1')\n"
                "    os.replace(ep4_t, ep4_p)\n"
                "    time.sleep(20)\n"
                "scores = {'ep-1': (True, 1.0), 'ep-2': (False, 0.25), 'ep-3': (True, 0.80),\n"
                "          'ep-4': (True, 0.90), 'ep-5': (True, 1.0)}\n"
                "ok, sc = scores[eid]\n"
                "out_p.write_text(json.dumps({'episode_id': eid, 'success': ok, 'partial_score': sc}))\n",
                encoding="utf-8",
            )
            rd_cfg = write_yaml(rd_dir / "robodojo.yaml", {
                "schema": "autolab_p.robodojo_adapter.v1",
                "adapter": "ext-robodojo-dev",
                "repo_rev": "deadbeef1234",
                "submodule_revs": {"allenai_vla_harness": "cafe0123"},
                "asset_digest": "sha256:" + "a" * 64,
                "policy_server": {"endpoint": "local-policy-rpc", "model_rev": "policy-v1"},
                "eval_config": {
                    "track": "development", "benchmark_suite": "robodojo-dev-5",
                    "episodes": [
                        {"episode_id": "ep-1", "category": "nav", "weight": 1.0},
                        {"episode_id": "ep-2", "category": "nav", "weight": 1.0},
                        {"episode_id": "ep-3", "category": "manip", "weight": 3.0},
                        {"episode_id": "ep-4", "category": "manip", "weight": 3.0},
                        {"episode_id": "ep-5", "category": "manip", "weight": 3.0},
                    ],
                    "aggregation_weights": {"nav": 1.0, "manip": 3.0},
                },
                "runner": {
                    "argv": [sys.executable, "rd_runner.py"], "workdir": ".", "recovery_unit": "episode",
                },
                "agent_memory_isolation": "per_episode",
                "budget": {"wall_seconds": 30, "max_attempts_per_episode": 3},
            })

            # Stage 1: check via CLI & MCP (0-exec, experimental, verified_on_official_env=False)
            chk = _cli(None, None, "robodojo", "check", str(rd_cfg))
            self.assertEqual(chk.returncode, 0, chk.stderr)
            chk_doc = json.loads(chk.stdout)
            self.assertFalse(chk_doc["executed"])
            self.assertEqual(chk_doc["adapter_status"], "experimental")
            self.assertFalse(chk_doc["verified_on_official_env"])
            self.assertFalse(canary.exists())

            srv = phys_mcp.Server(lab, "owner")
            err, m_chk = mcp_call(srv, "robodojo_check", {"config": str(rd_cfg)})
            self.assertFalse(err, m_chk)
            self.assertEqual((m_chk["executed"], m_chk["adapter_status"], m_chk["verified_on_official_env"]),
                             (False, "experimental", False))

            # Claude policy backend prohibited under MITNC-1.0
            bad_claude = write_yaml(rd_dir / "bad_claude.yaml", {
                "schema": "autolab_p.robodojo_adapter.v1", "adapter": "bad-rd",
                "repo_rev": "deadbeef", "asset_digest": "sha256:" + "b" * 64,
                "policy_server": {"endpoint": "anthropic-api", "model_rev": "claude-3"},
                "eval_config": {"track": "development", "benchmark_suite": "s", "episodes": [{"episode_id": "e1"}]},
                "runner": {"argv": ["python3", "x.py"], "workdir": ".", "recovery_unit": "episode"},
                "agent_memory_isolation": "per_episode", "budget": {"wall_seconds": 10},
            })
            with self.assertRaises(robodojo_adapter.RobodojoError) as cm_cl:
                robodojo_adapter.check_robodojo_adapter(bad_claude)
            self.assertEqual(cm_cl.exception.reason, "claude_code_prohibited")

            # Stage 3: Real SIGKILL crash injection mid-run on ep-4 + concurrent single-runner flock busy check!
            eval_id = "eval-sigkill-001"
            p_run = subprocess.Popen(
                [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), "--pool", str(pool),
                 "robodojo", "run", str(rd_cfg), "--eval-id", eval_id, "--granted-by", "owner"],
                env=_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            ep4_flag = rd_dir / "ep4_started.flag"
            try:
                deadline = time.monotonic() + 60
                while not ep4_flag.is_file() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertTrue(ep4_flag.is_file(), "runner did not reach ep-4")
                # Concurrent second runner MUST be blocked by single-runner flock!
                busy = _cli(
                    home, pool, "robodojo", "resume", str(rd_cfg),
                    "--eval-id", eval_id, "--granted-by", "owner",
                )
                self.assertEqual(busy.returncode, 1)
                self.assertEqual(json.loads(busy.stderr)["error"], "runner_lock_busy")
                # Now SIGKILL the first runner mid-episode!
                os.kill(p_run.pid, signal.SIGKILL)
            finally:
                out_s, err_s = p_run.communicate(timeout=20)
                _ = (out_s, err_s)

            # Resume same eval_id -> ep-1 & ep-2 skipped (0 duplicates!), ep-3/ep-4/ep-5 completed (0 drops!)
            res_cli = _cli(
                home, pool, "robodojo", "resume", str(rd_cfg),
                "--eval-id", eval_id, "--granted-by", "owner",
            )
            self.assertEqual(res_cli.returncode, 0, res_cli.stderr)
            res_doc = json.loads(res_cli.stdout)
            self.assertEqual(res_doc["adapter_status"], "experimental")
            self.assertFalse(res_doc["verified_on_official_env"])
            self.assertEqual(res_doc["reassigned_interrupted"], ["ep-4"])
            self.assertEqual(res_doc["skipped_already_done"], ["ep-1", "ep-2"])
            self.assertEqual(res_doc["executed_this_call"], ["ep-3", "ep-4", "ep-5"])
            self.assertEqual(res_doc["episode_counts"], {
                "total": 5, "completed": 4, "task_failure": 1, "infra_error": 0, "pending": 0,
            })
            # Check raw execution counts: ep-1, ep-2, ep-5 ran ONCE (0 duplicates!); ep-3 & ep-4 ran TWICE (crash+resume)
            ran_lines = exec_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(ran_lines.count("ep-1"), 1)
            self.assertEqual(ran_lines.count("ep-2"), 1)
            self.assertEqual(ran_lines.count("ep-5"), 1)
            self.assertEqual(ran_lines.count("ep-3"), 2)
            self.assertEqual(ran_lines.count("ep-4"), 2)

            # Stage 2: Parity comparison separating raw_episode_mean vs benchmark_weighted_mean!
            # raw mean = (1.0 + 0.25 + 0.80 + 0.90 + 1.0) / 5 = 0.79
            # weighted mean = (1*1.0 + 1*0.25 + 3*0.80 + 3*0.90 + 3*1.0) / 11 = 9.35 / 11 = 0.85
            self.assertAlmostEqual(res_doc["raw_episode_mean"], 0.79, places=6)
            self.assertAlmostEqual(res_doc["benchmark_weighted_mean"], 0.85, places=6)
            self.assertNotAlmostEqual(res_doc["raw_episode_mean"], res_doc["benchmark_weighted_mean"], places=3)

            ext_raw = rd_dir / "external_tool.json"
            adp_raw = home / "robodojo_evals" / eval_id / "summary.json"
            ext_raw.write_text(json.dumps({
                "aggregation_weights": {"nav": 1.0, "manip": 3.0},
                "raw_episode_mean": 0.79, "benchmark_weighted_mean": 0.85,
                "episodes": [
                    {"episode_id": "ep-1", "category": "nav", "success": True, "partial_score": 1.0},
                    {"episode_id": "ep-2", "category": "nav", "success": False, "partial_score": 0.25},
                    {"episode_id": "ep-3", "category": "manip", "success": True, "partial_score": 0.80},
                    {"episode_id": "ep-4", "category": "manip", "success": True, "partial_score": 0.90},
                    {"episode_id": "ep-5", "category": "manip", "success": True, "partial_score": 1.0},
                ],
            }), encoding="utf-8")
            par_cli = _cli(None, None, "robodojo", "parity", "--external", str(ext_raw), "--adapter", str(adp_raw))
            self.assertEqual(par_cli.returncode, 0, par_cli.stderr)
            par_doc = json.loads(par_cli.stdout)
            self.assertTrue(par_doc["parity_ok"], par_doc)
            self.assertEqual(par_doc["denominator"]["included"], 5)
            # MCP robodojo_parity matches too, and detects tampered score!
            err, m_par = mcp_call(srv, "robodojo_parity", {"external": str(ext_raw), "adapter": str(adp_raw)})
            self.assertFalse(err, m_par)
            self.assertTrue(m_par["parity_ok"])
            bad_par = robodojo_adapter.compare_robodojo_parity(
                json.loads(ext_raw.read_text(encoding="utf-8")),
                {"episodes": [{"episode_id": "ep-1", "success": True, "partial_score": 0.5}]},
            )
            self.assertFalse(bad_par["parity_ok"])
            self.assertTrue(bad_par["mismatches"])

            # Official frozen submission track rejects dev episode-resume!
            frozen_cfg = write_yaml(rd_dir / "frozen.yaml", {
                "schema": "autolab_p.robodojo_adapter.v1", "adapter": "ext-robodojo-dev",
                "repo_rev": "deadbeef1234", "asset_digest": "sha256:" + "a" * 64,
                "policy_server": {"endpoint": "local-policy-rpc", "model_rev": "policy-v1"},
                "eval_config": {
                    "track": "official_frozen", "benchmark_suite": "official", "submission_frozen": True,
                    "episodes": [{"episode_id": "ep-1"}],
                },
                "runner": {"argv": [sys.executable, "rd_runner.py"], "workdir": ".", "recovery_unit": "episode"},
                "agent_memory_isolation": "per_episode", "budget": {"wall_seconds": 10},
            })
            with self.assertRaises(robodojo_adapter.RobodojoError) as cm_fr:
                robodojo_adapter.run_robodojo_episodes(
                    lab, frozen_cfg, eval_id=eval_id, granted_by="owner", resume=True,
                )
            self.assertEqual(cm_fr.exception.reason, "official_submission_frozen")

            # Studio UI separates built-in 2D smoke example from External RoboDojo Adapter (experimental) in EN & KO!
            port = self._serve(pipeline.PhysLab(home, pool, read_only=True))
            tpl_en = self._req(port, "/templates")[2].decode("utf-8")
            tpl_ko = self._req(port, "/templates?lang=ko")[2].decode("utf-8")
            self.assertIn("Self-contained 2D example (smoke)", tpl_en)
            self.assertIn("External RoboDojo Adapter (experimental", tpl_en)
            self.assertIn("verified_on_official_env", tpl_en)
            self.assertIn("자체 2D 예제 (smoke)", tpl_ko)
            self.assertIn("외부 RoboDojo 어댑터 (실험적", tpl_ko)
            # Also verify the 05 benchmark card itself renders the 2D smoke badge!
            self.assertGreaterEqual(tpl_en.count("Self-contained 2D example (smoke)"), 2)
            self.assertGreaterEqual(tpl_ko.count("자체 2D 예제 (smoke)"), 2)

            prob_en = self._req(port, "/problem/ext-robodojo-dev")[2].decode("utf-8")
            self.assertIn(eval_id, prob_en)
            self.assertIn("Experimental", prob_en)
            self.assertIn("0.7900", prob_en)
            self.assertIn("0.8500", prob_en)


if __name__ == "__main__":
    unittest.main()
