"""M-R1 regression tests: setsid MCP exp_run survival, read-only run_log/run_artifact, and install.sh tutorial bundling."""

import hashlib, http.server, json, os, subprocess, sys, tarfile, unittest
from pathlib import Path
import yaml

from autolab import mcp, pipeline
from autolab.digest import digest_of
from support import EX, ROOT, LabCase, build_unified_wheel, build_wheel, local_node, pool_doc, serve_http, synthetic, wait_for, write_yaml

def _rpc(proc, msg):
    proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"MCP closed stdout; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
    return json.loads(line.decode("utf-8"))


class MR1aDetachedSurvival(LabCase):
    def test_mcp_exp_run_survives_mcp_process_exit_and_records_conclusion(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "survive", seconds=3, name="mcp-survive")
        pipeline.register(lab, fx["specs"])
        proc = subprocess.Popen([sys.executable, "-B", "-m", "autolab.mcp", "--home", str(lab.home),
                                 "--pool", str(self.tmp / "pool-home.yaml"), "--caller", "owner"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)})
        try:
            self.assertEqual(_rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["name"], "autolab")
            pr = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "exp_plan", "arguments": {"exp": str(fx["exp"])}}})
            self.assertFalse(pr["result"]["isError"], pr)
            dg = json.loads(pr["result"]["content"][0]["text"])["plan_digest"]
            rr = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "exp_run", "arguments": {"exp": str(fx["exp"]), "plan_digest": dg}}})
            self.assertFalse(rr["result"]["isError"], rr)
            started = json.loads(rr["result"]["content"][0]["text"])
            self.assertTrue(started["started"] and isinstance(started["pid"], int) and started["log"])
            exp_id = started["exp_id"]
            self.assertTrue(wait_for(lambda: any(r["exp_id"] == exp_id for r in lab.ledger.running()), 30))
            proc.terminate()
            proc.wait(timeout=15)
        finally:
            for p in (proc.stdin, proc.stdout, proc.stderr):
                try: p.close()
                except OSError: pass
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        self.assertTrue(wait_for(lambda: lab.ledger.conclusion(exp_id) is not None, 60))
        self.assertEqual(lab.ledger.conclusion(exp_id)["verdict"], "supported")
        self.assertTrue(Path(started["log"]).is_file() and wait_for(lambda: not pipeline._pid_alive(started["pid"]), 20))
        lab.ledger.exp_lock(exp_id).release()

    def test_mcp_exp_run_accepts_inline_exp_document_detached(self):
        lab = self.lab()
        self.examples(lab)
        srv = mcp.Server(lab, "owner")
        doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text(encoding="utf-8"))
        doc.update(name="inline-detached", seeds=[1])
        started = srv.call("exp_run", {"exp": doc, "plan_digest": srv.call("exp_plan", {"exp": doc})["plan_digest"]})
        self.assertTrue(started["started"] and isinstance(started["pid"], int))
        lab.threads[started["exp_id"]].join(60)
        self.assertEqual(lab.ledger.conclusion(started["exp_id"])["verdict"], "supported")


class MR1bLogAndArtifact(LabCase):
    def _fixture(self, folder):
        folder = Path(folder)
        (folder / "executor").mkdir(parents=True, exist_ok=True)
        (folder / "executor/run_job.py").write_text(
            "import os, time\nfrom pathlib import Path\nout = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "print('LIVE_MARKER_STEP_1', flush=True)\ntime.sleep(2.5)\nprint('PAD:' + ('A' * 6000), flush=True)\n"
            "print('FINAL_MARKER_STEP_2', flush=True)\n"
            "(out / 'report.txt').write_text('hello-autolab-한글-데이터-' + ('x' * 64), encoding='utf-8')\n"
            "(out / 'weights.bin').write_bytes(b'\\x00\\x01\\xff\\xfeBINARY_PAYLOAD')\n", encoding="utf-8")
        ex_yaml = write_yaml(folder / "executor/executor.yaml", {
            "schema": "autolab.executor.v1", "name": "log-art", "version": "1", "evidence_tier": "smoke",
            "entry": "run_job.py", "files": ["run_job.py"], "requires": {"runtime_provides": ["python3"]},
            "outputs": [{"name": "report.txt", "kind": "file", "required": True}, {"name": "weights.bin", "kind": "file", "required": True}]})
        (folder / "bench/data").mkdir(parents=True, exist_ok=True)
        data = b'{"ok": true}'
        (folder / "bench/data/data.json").write_bytes(data)
        (folder / "bench/score.py").write_text(
            "import json, os\nfrom pathlib import Path\n"
            "cfg, job = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text()), Path(os.environ['AUTOLAB_CONFIG']).parent\n"
            "val = 1.0 if cfg['inputs'] and (job / cfg['inputs'] / 'report.txt').is_file() else 0.0\n"
            "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': val}, 'n': 1}))\n", encoding="utf-8")
        bm_yaml = write_yaml(folder / "bench/benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": "log-check", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/data.json"], "digest": "sha256:" + digest_of({"data/data.json": hashlib.sha256(data).hexdigest()})},
            "evaluators": [{"name": "plain", "entry": "score.py", "version": "1"}], "requires": {"runtime_provides": ["python3"]},
            "metrics": {"primary": {"name": "score", "higher_is_better": True}}})
        exp_yaml = write_yaml(folder / "exp.yaml", {
            "schema": "autolab.exp.v1", "name": "log-art-exp", "version": "1", "evidence_tier": "smoke", "hypothesis": "log check",
            "runtime": "cpu-python@1", "executor": "log-art@1", "benchmark": "log-check@1",
            "design": {"kind": "ab", "arms": {"base": {"executor": None}, "work": {}}}, "seeds": [1],
            "criteria": {"evaluator": "plain", "metric": "score", "compare": "work - base", "supported_if": ">= 0.5", "not_supported_if": "<= 0.0"},
            "compute": {"max_seconds_per_run": 60}})
        return [ex_yaml, bm_yaml], exp_yaml

    def test_live_and_ended_run_log_and_verified_run_artifact_via_mcp_and_cli(self):
        lab = self.lab()
        self.examples(lab)
        specs, exp_yaml = self._fixture(self.tmp / "fx")
        pipeline.register(lab, specs)
        srv, pool_path = mcp.Server(lab, "owner"), self.tmp / "pool-home.yaml"
        exp_id = srv.call("exp_run", {"exp": str(exp_yaml), "plan_digest": srv.call("exp_plan", {"exp": str(exp_yaml)})["plan_digest"]})["exp_id"]
        exec_id = []
        def saw_live():
            rows = [r for r in lab.ledger.running() if r["exp_id"] == exp_id and r["stage"] == "exec"]
            if not rows: return False
            lg = srv.call("run_log", {"run_id": rows[0]["run_id"], "tail_bytes": 4096})
            if lg["source"] == "live" and "LIVE_MARKER_STEP_1" in lg["log_tail"]:
                exec_id.append(rows[0]["run_id"])
                return True
            return False
        self.assertTrue(wait_for(saw_live, 30), "did not observe live job.log marker")
        rid = exec_id[0]
        lab.threads[exp_id].join(60)
        self.assertEqual(lab.ledger.conclusion(exp_id)["verdict"], "supported")
        ended = srv.call("run_log", {"run_id": rid})
        self.assertEqual((ended["source"], ended["state"], ended["exit_code"], set(ended["axes"])),
                         ("ledger", "ended", 0, {"launch", "collection", "task", "official", "intervention"}))
        self.assertTrue("LIVE_MARKER_STEP_1" in ended["log_tail"] and "FINAL_MARKER_STEP_2" in ended["log_tail"] and len(ended["log_tail"]) > 6000)
        short = srv.call("run_log", {"run_id": rid, "tail_bytes": 64})
        self.assertTrue(short["truncated"] and "FINAL_MARKER_STEP_2" in short["log_tail"])
        cli_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        p_log = subprocess.run([sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool", str(pool_path), "log", rid, "--tail", "128"],
                               capture_output=True, text=True, timeout=30, cwd=str(ROOT), env=cli_env)
        self.assertTrue(p_log.returncode == 0 and "FINAL_MARKER_STEP_2" in json.loads(p_log.stdout)["log_tail"])
        self.assertEqual({f["path"] for f in srv.call("run_artifact", {"run_id": rid})["files"]}, {"report.txt", "weights.bin"})
        full = srv.call("run_artifact", {"run_id": rid, "path": "report.txt"})
        self.assertTrue(not full["is_binary"] and not full["truncated"] and full["text"].startswith("hello-autolab-한글-데이터-"))
        cut = srv.call("run_artifact", {"run_id": rid, "path": "report.txt", "max_bytes": 16})
        self.assertTrue(not cut["is_binary"] and cut["truncated"] and cut["text"].startswith("hello-autolab-"))
        bin_art = srv.call("run_artifact", {"run_id": rid, "path": "weights.bin"})
        self.assertTrue(bin_art["is_binary"] and bin_art["text"] is None)
        p_art = subprocess.run([sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool", str(pool_path), "artifact", rid, "report.txt"],
                               capture_output=True, text=True, timeout=30, cwd=str(ROOT), env=cli_env)
        self.assertEqual((p_art.returncode, json.loads(p_art.stdout)["sha256"]), (0, full["sha256"]))
        for bad in ("../etc/passwd", "/etc/passwd", "nonexistent.txt"):
            rep = srv._tool("run_artifact", {"run_id": rid, "path": bad})
            self.assertEqual((rep["isError"], json.loads(rep["content"][0]["text"])["error"]), (True, "artifact_not_found"))
        stored = lab.store.path(full["sha256"])
        os.chmod(stored, 0o644)
        stored.write_bytes(b"Z" + stored.read_bytes()[1:])
        rep = srv._tool("run_artifact", {"run_id": rid, "path": "report.txt"})
        self.assertEqual((rep["isError"], json.loads(rep["content"][0]["text"])["error"]), (True, "artifact_tampered"))


class MR1cInstallBundledTutorials(LabCase):
    def test_install_sh_tarball_bundles_tutorials_and_runs_01_linear_ab_immediately(self):
        fake_home, stub_bin, py_bin, serve_dir = (self.tmp / n for n in ("iso-home", "stub-bin", "py-bin", "http"))
        for d in (fake_home, stub_bin, py_bin, serve_dir): d.mkdir()
        (stub_bin / "codex").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (stub_bin / "codex").chmod(0o755)
        (py_bin / "python3").symlink_to(sys.executable)
        with tarfile.open(serve_dir / "main.tar.gz", "w:gz") as tf:
            for p in sorted((ROOT / "tutorials").rglob("*")):
                rel = p.relative_to(ROOT).as_posix()
                if p.is_file() and "/pools/" not in rel and not rel.endswith("/pools"):
                    tf.add(p, arcname=f"autolab-main/{rel}")
        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw): super().__init__(*a, directory=str(serve_dir), **kw)
            def log_message(self, *args): pass
        port = serve_http(self, QuietHandler)
        yaml_whl = build_wheel(self.tmp, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        env = {"HOME": str(fake_home), "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin", "AUTOLAB_P_SPEC": str(build_unified_wheel(self.tmp)),
               "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"), "AUTOLAB_P_SKILL_SRC": str(ROOT / "skills/autolab-p/SKILL.md"),
               "AUTOLAB_ARCHIVE_URL": f"http://127.0.0.1:{port}/main.tar.gz", "AUTOLAB_TUTORIALS": "all",
               "AUTOLAB_FORCE_VENV": "1", "AUTOLAB_PIP_ARGS": f"--no-deps --no-index --no-build-isolation {yaml_whl}"}
        proc = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        tut_dir = fake_home / ".local/share/autolab/tutorials/starters/01-linear-ab"
        self.assertTrue((tut_dir / "exp-ab.yaml").is_file() and (fake_home / ".local/share/autolab/tutorials/benchmarks/01-swe-agent-harness/README.md").is_file())
        self.assertFalse((fake_home / ".local/share/autolab/tutorials/starters/04-mujoco-control/pools").exists())
        write_yaml(fake_home / ".local/share/autolab/pool.yaml", pool_doc("iso-lab", [local_node(self.tmp / "iso-node", python=sys.executable)]))
        run_env = {"HOME": str(fake_home), "PATH": f"{py_bin}:/usr/bin:/bin", "PYTHONPATH": str(Path(yaml.__file__).resolve().parents[1])}
        ab = str(fake_home / ".local/bin/autolab")
        reg = subprocess.run([ab, "register", str(tut_dir / "runtime/runtime.yaml"), str(tut_dir / "executor/executor.yaml"), str(tut_dir / "benchmark/benchmark.yaml")],
                             env=run_env, capture_output=True, text=True, timeout=60, cwd=str(fake_home))
        self.assertEqual(reg.returncode, 0, reg.stderr)
        pl = subprocess.run([ab, "plan", str(tut_dir / "exp-ab.yaml")], env=run_env, capture_output=True, text=True, timeout=60, cwd=str(fake_home))
        self.assertEqual(pl.returncode, 0, pl.stderr)
        run = subprocess.run([ab, "run", str(tut_dir / "exp-ab.yaml"), "--granted-by", "owner", "--plan-digest", json.loads(pl.stdout)["plan_digest"]],
                             env=run_env, capture_output=True, text=True, timeout=120, cwd=str(fake_home))
        self.assertEqual((run.returncode, json.loads(run.stdout)["verdict"]), (0, "supported"))


if __name__ == "__main__":
    unittest.main()
