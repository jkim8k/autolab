"""M-R1 regression tests:
  M-R1a: MCP exp_run runs in an independent setsid process that survives MCP server termination
         (including inline dict exp documents).
  M-R1b: Read-only run_log (live job.log while running + 16 KiB ledger log_tail after exit)
         and run_artifact (list, UTF-8 text, multibyte truncation, binary, traversal refusal, tamper refusal)
         via both MCP and CLI.
  M-R1c: install.sh bundles tutorials into ~/.local/share/autolab/tutorials/ (both local copy and tarball URL)
         and 01-linear-ab executes immediately using the installed binaries.
"""

import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
import unittest
from pathlib import Path

import yaml

from support import EX, ROOT, LabCase, synthetic, write_yaml
from test_onboarding import _build_offline_wheel, _pool_doc

from autolab import mcp, pipeline
from autolab.digest import digest_of


def _wait_for(predicate, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def _rpc(proc, msg):
    proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"MCP server closed stdout unexpectedly; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
    return json.loads(line.decode("utf-8"))


class MR1aDetachedSurvival(LabCase):
    def test_mcp_exp_run_survives_mcp_process_exit_and_records_conclusion(self):
        lab = self.lab()
        self.examples(lab)
        fixture = synthetic(self.tmp / "survive", seconds=3, name="mcp-survive")
        pipeline.register(lab, fixture["specs"])
        pool_path = self.tmp / "pool-home.yaml"

        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "autolab.mcp", "--home", str(lab.home),
             "--pool", str(pool_path), "--caller", "owner"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(ROOT), env=env,
        )
        try:
            init = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "autolab")

            plan_reply = _rpc(proc, {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "exp_plan", "arguments": {"exp": str(fixture["exp"])}},
            })
            self.assertFalse(plan_reply["result"]["isError"], plan_reply)
            planned = json.loads(plan_reply["result"]["content"][0]["text"])

            run_reply = _rpc(proc, {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "exp_run", "arguments": {
                    "exp": str(fixture["exp"]), "plan_digest": planned["plan_digest"],
                }},
            })
            self.assertFalse(run_reply["result"]["isError"], run_reply)
            started = json.loads(run_reply["result"]["content"][0]["text"])
            self.assertTrue(started["started"])
            self.assertIsInstance(started["pid"], int)
            self.assertTrue(started["log"])
            exp_id = started["exp_id"]

            # Wait until the job is actively running, then KILL the MCP server process immediately!
            self.assertTrue(_wait_for(lambda: any(r["exp_id"] == exp_id for r in lab.ledger.running()), 30))
            proc.terminate()
            proc.wait(timeout=15)
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()
                proc.wait()

        # After MCP process is dead, the detached setsid controller MUST finish and record the conclusion
        self.assertTrue(_wait_for(lambda: lab.ledger.conclusion(exp_id) is not None, 60),
                        f"detached run did not conclude after MCP exit; status={pipeline.status(lab, exp_id)}")
        con = lab.ledger.conclusion(exp_id)
        self.assertEqual(con["verdict"], "supported", con)
        self.assertTrue(Path(started["log"]).is_file())
        # Experiment lock is released cleanly once detached controller exits
        self.assertTrue(_wait_for(lambda: not pipeline._pid_alive(started["pid"]), 20))
        lab.ledger.exp_lock(exp_id).release()

    def test_mcp_exp_run_accepts_inline_exp_document_detached(self):
        lab = self.lab()
        self.examples(lab)
        server = mcp.Server(lab, "owner")
        exp_doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text(encoding="utf-8"))
        exp_doc["name"] = "inline-detached"
        exp_doc["seeds"] = [1]
        planned = server.call("exp_plan", {"exp": exp_doc})
        started = server.call("exp_run", {"exp": exp_doc, "plan_digest": planned["plan_digest"]})
        self.assertTrue(started["started"] and isinstance(started["pid"], int))
        lab.threads[started["exp_id"]].join(60)
        self.assertEqual(lab.ledger.conclusion(started["exp_id"])["verdict"], "supported")


class MR1bLogAndArtifact(LabCase):
    def _build_logging_fixture(self, folder):
        folder = Path(folder)
        (folder / "executor").mkdir(parents=True, exist_ok=True)
        (folder / "executor/run_job.py").write_text(
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "out = Path(os.environ['AUTOLAB_OUTPUT'])\n"
            "print('LIVE_MARKER_STEP_1', flush=True)\n"
            "time.sleep(2.5)\n"
            "print('PAD:' + ('A' * 6000), flush=True)\n"
            "print('FINAL_MARKER_STEP_2', flush=True)\n"
            "(out / 'report.txt').write_text('hello-autolab-한글-데이터-' + ('x' * 64), encoding='utf-8')\n"
            "(out / 'weights.bin').write_bytes(b'\\x00\\x01\\xff\\xfeBINARY_PAYLOAD')\n",
            encoding="utf-8",
        )
        ex_yaml = write_yaml(folder / "executor/executor.yaml", {
            "schema": "autolab.executor.v1", "name": "log-art", "version": "1", "evidence_tier": "smoke",
            "entry": "run_job.py", "files": ["run_job.py"],
            "requires": {"runtime_provides": ["python3"]},
            "outputs": [
                {"name": "report.txt", "kind": "file", "required": True},
                {"name": "weights.bin", "kind": "file", "required": True},
            ],
        })
        (folder / "bench/data").mkdir(parents=True, exist_ok=True)
        data = b'{"ok": true}'
        (folder / "bench/data/data.json").write_bytes(data)
        digest = "sha256:" + digest_of({"data/data.json": hashlib.sha256(data).hexdigest()})
        (folder / "bench/score.py").write_text(
            "import json, os\n"
            "from pathlib import Path\n"
            "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text(encoding='utf-8'))\n"
            "job = Path(os.environ['AUTOLAB_CONFIG']).parent\n"
            "val = 1.0 if cfg['inputs'] and (job / cfg['inputs'] / 'report.txt').is_file() else 0.0\n"
            "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
            "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': val}, 'n': 1\n"
            "}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        bm_yaml = write_yaml(folder / "bench/benchmark.yaml", {
            "schema": "autolab.benchmark.v1", "name": "log-check", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/data.json"], "digest": digest},
            "evaluators": [{"name": "plain", "entry": "score.py", "version": "1"}],
            "requires": {"runtime_provides": ["python3"]},
            "metrics": {"primary": {"name": "score", "higher_is_better": True}},
        })
        exp_yaml = write_yaml(folder / "exp.yaml", {
            "schema": "autolab.exp.v1", "name": "log-art-exp", "version": "1", "evidence_tier": "smoke",
            "hypothesis": "log and artifact inspection check",
            "runtime": "cpu-python@1", "executor": "log-art@1", "benchmark": "log-check@1",
            "design": {"kind": "ab", "arms": {"base": {"executor": None}, "work": {}}},
            "seeds": [1],
            "criteria": {"evaluator": "plain", "metric": "score", "compare": "work - base",
                         "supported_if": ">= 0.5", "not_supported_if": "<= 0.0"},
            "compute": {"max_seconds_per_run": 60},
        })
        return [ex_yaml, bm_yaml], exp_yaml

    def test_live_and_ended_run_log_and_verified_run_artifact_via_mcp_and_cli(self):
        lab = self.lab()
        self.examples(lab)
        specs, exp_yaml = self._build_logging_fixture(self.tmp / "fx")
        pipeline.register(lab, specs)
        server = mcp.Server(lab, "owner")
        pool_path = self.tmp / "pool-home.yaml"

        planned = server.call("exp_plan", {"exp": str(exp_yaml)})
        started = server.call("exp_run", {"exp": str(exp_yaml), "plan_digest": planned["plan_digest"]})
        exp_id = started["exp_id"]

        # 1. Wait until exec run is actively running and live log shows LIVE_MARKER_STEP_1
        exec_id = []

        def saw_live_marker():
            rows = [r for r in lab.ledger.running() if r["exp_id"] == exp_id and r["stage"] == "exec"]
            if not rows:
                return False
            rid = rows[0]["run_id"]
            log = server.call("run_log", {"run_id": rid, "tail_bytes": 4096})
            if log["source"] == "live" and "LIVE_MARKER_STEP_1" in log["log_tail"]:
                exec_id.append(rid)
                return True
            return False

        self.assertTrue(_wait_for(saw_live_marker, 30), "did not observe live job.log marker while running")
        rid = exec_id[0]

        # Wait for full experiment completion
        lab.threads[exp_id].join(60)
        self.assertEqual(lab.ledger.conclusion(exp_id)["verdict"], "supported")

        # 2. Ended run_log retains > 4 KiB (up to 16 KiB) + exit_code + 5 axes
        ended_log = server.call("run_log", {"run_id": rid})
        self.assertEqual(ended_log["source"], "ledger")
        self.assertEqual(ended_log["state"], "ended")
        self.assertEqual(ended_log["exit_code"], 0)
        self.assertIn("LIVE_MARKER_STEP_1", ended_log["log_tail"])
        self.assertIn("FINAL_MARKER_STEP_2", ended_log["log_tail"])
        self.assertGreater(len(ended_log["log_tail"]), 6000)
        self.assertEqual(set(ended_log["axes"]), {"launch", "collection", "task", "official", "intervention"})

        short_log = server.call("run_log", {"run_id": rid, "tail_bytes": 64})
        self.assertTrue(short_log["truncated"])
        self.assertIn("FINAL_MARKER_STEP_2", short_log["log_tail"])

        # CLI `autolab log` matches
        cli_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        p_log = subprocess.run(
            [sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool", str(pool_path),
             "log", rid, "--tail", "128"],
            capture_output=True, text=True, timeout=30, cwd=str(ROOT), env=cli_env,
        )
        self.assertEqual(p_log.returncode, 0, p_log.stderr)
        self.assertIn("FINAL_MARKER_STEP_2", json.loads(p_log.stdout)["log_tail"])

        # 3. run_artifact list (path omitted)
        listed = server.call("run_artifact", {"run_id": rid})
        self.assertEqual({f["path"] for f in listed["files"]}, {"report.txt", "weights.bin"})

        # 4. run_artifact UTF-8 text (full + multibyte-safe truncation)
        full_txt = server.call("run_artifact", {"run_id": rid, "path": "report.txt"})
        self.assertFalse(full_txt["is_binary"])
        self.assertFalse(full_txt["truncated"])
        self.assertTrue(full_txt["text"].startswith("hello-autolab-한글-데이터-"))

        cut_txt = server.call("run_artifact", {"run_id": rid, "path": "report.txt", "max_bytes": 16})
        self.assertFalse(cut_txt["is_binary"])
        self.assertTrue(cut_txt["truncated"])
        self.assertTrue(cut_txt["text"].startswith("hello-autolab-"))

        # 5. run_artifact binary detection
        bin_art = server.call("run_artifact", {"run_id": rid, "path": "weights.bin"})
        self.assertTrue(bin_art["is_binary"])
        self.assertIsNone(bin_art["text"])

        # 6. CLI `autolab artifact` works for list and read
        p_art = subprocess.run(
            [sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool", str(pool_path),
             "artifact", rid, "report.txt"],
            capture_output=True, text=True, timeout=30, cwd=str(ROOT), env=cli_env,
        )
        self.assertEqual(p_art.returncode, 0, p_art.stderr)
        self.assertEqual(json.loads(p_art.stdout)["sha256"], full_txt["sha256"])

        # 7. Path traversal & unknown artifact refused cleanly
        for bad_path in ("../etc/passwd", "/etc/passwd", "nonexistent.txt"):
            reply = server._tool("run_artifact", {"run_id": rid, "path": bad_path})
            self.assertTrue(reply["isError"])
            self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "artifact_not_found")

        # 8. Tampered artifact file in store refused with artifact_tampered
        stored = lab.store.path(full_txt["sha256"])
        os.chmod(stored, 0o644)
        original = stored.read_bytes()
        stored.write_bytes(b"Z" + original[1:])
        reply = server._tool("run_artifact", {"run_id": rid, "path": "report.txt"})
        self.assertTrue(reply["isError"])
        self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "artifact_tampered")


class MR1cInstallBundledTutorials(LabCase):
    def _make_archive(self, dest_tar):
        with tarfile.open(dest_tar, "w:gz") as tf:
            for path in sorted((ROOT / "tutorials").rglob("*")):
                rel = path.relative_to(ROOT).as_posix()
                if "/pools/" in rel or rel.endswith("/pools"):
                    continue
                if path.is_file():
                    tf.add(path, arcname=f"autolab-main/{rel}")
        return dest_tar

    def test_install_sh_tarball_bundles_tutorials_and_runs_01_linear_ab_immediately(self):
        fake_home = self.tmp / "iso-home"
        fake_home.mkdir()
        stub_bin = self.tmp / "stub-bin"
        stub_bin.mkdir()
        (stub_bin / "claude").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (stub_bin / "claude").chmod(0o755)
        py_bin = self.tmp / "py-bin"
        py_bin.mkdir()
        (py_bin / "python3").symlink_to(sys.executable)

        # Serve a local tarball over loopback HTTP to test install.sh's online archive extraction path
        serve_dir = self.tmp / "http"
        serve_dir.mkdir()
        self._make_archive(serve_dir / "main.tar.gz")

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=str(serve_dir), **kw)

            def log_message(self, *args):
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thread.join(5)))
        port = httpd.server_address[1]

        wheel = _build_offline_wheel(self.tmp)
        env = {
            "HOME": str(fake_home),
            "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin",
            "AUTOLAB_SPEC": str(wheel),
            "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"),
            "AUTOLAB_ARCHIVE_URL": f"http://127.0.0.1:{port}/main.tar.gz",
            "AUTOLAB_FORCE_VENV": "1",
            "AUTOLAB_PIP_ARGS": "--no-deps --no-index",
        }
        proc = subprocess.run(
            ["bash", str(ROOT / "install.sh")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)

        tut_dir = fake_home / ".local/share/autolab/tutorials/01-linear-ab"
        self.assertTrue((tut_dir / "exp-ab.yaml").is_file())
        self.assertTrue((fake_home / ".local/share/autolab/tutorials/04-math-grpo/README.md").is_file())
        self.assertFalse((fake_home / ".local/share/autolab/tutorials/04-math-grpo/pools").exists())

        # Write default ~/.local/share/autolab/pool.yaml and run bundled 01-linear-ab immediately via installed autolab!
        write_yaml(fake_home / ".local/share/autolab/pool.yaml", _pool_doc("iso-lab", self.tmp / "iso-node"))
        yaml_site = str(Path(yaml.__file__).resolve().parents[1])
        run_env = {"HOME": str(fake_home), "PATH": f"{py_bin}:/usr/bin:/bin", "PYTHONPATH": yaml_site}
        autolab_bin = str(fake_home / ".local/bin/autolab")

        reg = subprocess.run(
            [autolab_bin, "register",
             str(tut_dir / "runtime/runtime.yaml"),
             str(tut_dir / "executor/executor.yaml"),
             str(tut_dir / "benchmark/benchmark.yaml")],
            env=run_env, capture_output=True, text=True, timeout=60, cwd=str(fake_home),
        )
        self.assertEqual(reg.returncode, 0, reg.stderr)

        pl = subprocess.run(
            [autolab_bin, "plan", str(tut_dir / "exp-ab.yaml")],
            env=run_env, capture_output=True, text=True, timeout=60, cwd=str(fake_home),
        )
        self.assertEqual(pl.returncode, 0, pl.stderr)
        digest = json.loads(pl.stdout)["plan_digest"]

        run = subprocess.run(
            [autolab_bin, "run", str(tut_dir / "exp-ab.yaml"), "--granted-by", "owner", "--plan-digest", digest],
            env=run_env, capture_output=True, text=True, timeout=120, cwd=str(fake_home),
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["verdict"], "supported")


if __name__ == "__main__":
    unittest.main()
