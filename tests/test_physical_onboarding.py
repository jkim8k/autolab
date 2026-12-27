"""Onboarding & upgrade tests: one-line install.sh HTTP archive E2E + v0.2.2 -> v0.3.4 unified wheel upgrade."""

import io, json, os, subprocess, sys, tarfile, tempfile, unittest, venv
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import yaml

from support import ROOT, build_unified_wheel, build_wheel, local_node, pool_doc, serve_http, write_yaml

def _build_tutorials_tarball():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for p in sorted((ROOT / "tutorials").rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                data = p.read_bytes()
                info = tarfile.TarInfo(name=f"autolab-main/{p.relative_to(ROOT).as_posix()}")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        decoy = b"decoy-local-pool\n"
        info = tarfile.TarInfo(name="autolab-main/tutorials/physical/04-mujoco-control/pools/local.yaml")
        info.size = len(decoy)
        tf.addfile(info, io.BytesIO(decoy))
    return buf.getvalue()


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_install_sh_isolated_home_http_archive_and_bundled_tutorial1_e2e(self):
        routes = {"/archive.tar.gz": (_build_tutorials_tarball(), "application/gzip"),
                  "/CORE_SKILL.md": ((ROOT / "skills/autolab/SKILL.md").read_bytes(), "text/markdown"),
                  "/SKILL.md": ((ROOT / "skills/autolab-p/SKILL.md").read_bytes(), "text/markdown")}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path not in routes:
                    self.send_response(404)
                    self.end_headers()
                    return
                data, ctype = routes[self.path]
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, fmt, *args): pass
        port = serve_http(self, Handler)
        wheels = self.tmp / "wheels"
        wheels.mkdir()
        yaml_whl = build_wheel(wheels, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        p_whl = build_unified_wheel(wheels)
        fake_home, stub_bin, py_bin = self.tmp / "home", self.tmp / "stub-bin", self.tmp / "py-bin"
        for d in (fake_home, stub_bin, py_bin): d.mkdir()
        claude_log = self.tmp / "claude.log"
        (stub_bin / "claude").write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(claude_log)!r}\n", encoding="utf-8")
        (stub_bin / "claude").chmod(0o755)
        (py_bin / "python3").symlink_to(sys.executable)
        env = {"HOME": str(fake_home), "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin", "AUTOLAB_P_SPEC": str(p_whl),
               "AUTOLAB_SKILL_URL": f"http://127.0.0.1:{port}/CORE_SKILL.md", "AUTOLAB_P_SKILL_URL": f"http://127.0.0.1:{port}/SKILL.md",
               "AUTOLAB_P_ARCHIVE_URL": f"http://127.0.0.1:{port}/archive.tar.gz", "AUTOLAB_FORCE_VENV": "1",
               "AUTOLAB_PIP_ARGS": f"--no-deps --no-index --no-build-isolation {yaml_whl}"}
        proc = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        bin_dir = fake_home / ".local/bin"
        for name in ("autolab", "autolab-mcp", "autolab-p", "autolab-p-mcp"):
            self.assertTrue((bin_dir / name).is_file() and os.access(bin_dir / name, os.X_OK), name)
        self.assertEqual((fake_home / ".claude/skills/autolab/SKILL.md").read_bytes(), routes["/CORE_SKILL.md"][0])
        self.assertEqual((fake_home / ".claude/skills/autolab-p/SKILL.md").read_bytes(), routes["/SKILL.md"][0])
        tut_dir = fake_home / ".local/share/autolab/tutorials"
        t1 = tut_dir / "physical/01-reach-safety-sim"
        for rel in ("non_physical/01-linear-ab/exp-ab.yaml", "physical/01-reach-safety-sim/exp-safety-ab.yaml",
                    "physical/06-heterogeneous-handover-harness/exp-handover-ab.yaml", "physical/07-astra-robodojo-harness/exp-robodojo-ab.yaml"):
            self.assertTrue((tut_dir / rel).is_file(), rel)
        self.assertFalse((tut_dir / "physical/04-mujoco-control/pools").exists())
        self.assertIn(f"mcp add -s user autolab-p -- {bin_dir / 'autolab-p-mcp'} --caller owner", claude_log.read_text(encoding="utf-8").splitlines())
        lab_home = fake_home / ".local/share/autolab"
        write_yaml(lab_home / "pool.yaml", pool_doc("iso-pool", [local_node(self.tmp / "node", python=lab_home / "venv/bin/python")]))
        run_env, ap = {"HOME": str(fake_home), "PATH": f"{bin_dir}:/usr/bin:/bin"}, str(bin_dir / "autolab-p")
        def run_cli(*args):
            res = subprocess.run([ap, *args], env=run_env, capture_output=True, text=True, timeout=120)
            self.assertEqual(res.returncode, 0, f"cmd={args}\n{res.stdout}\n{res.stderr}")
            return json.loads(res.stdout)
        run_cli("env", "register", str(t1 / "environment/env.yaml"))
        run_cli("register", str(t1 / "runtime/runtime.yaml"), str(t1 / "policy-unsafe/executor.yaml"),
                str(t1 / "policy-safe/executor.yaml"), str(t1 / "benchmark/benchmark.yaml"))
        planned = run_cli("plan", str(t1 / "exp-safety-ab.yaml"), "--env", "planar-reach@1")
        done = run_cli("run", str(t1 / "exp-safety-ab.yaml"), "--granted-by", "owner", "--plan-digest", planned["plan_digest"])
        self.assertEqual(done["verdict"], "supported", done)
        insp = run_cli("inspect", done["exp_id"])
        self.assertEqual((insp["verdict"], insp["total_episodes"], set(insp["interventions"])), ("supported", 72, {"applied", "not_triggered"}))
        self.assertGreater(insp["total_violations"], 0)

    def test_upgrade_from_v022_autolab_wheel_to_v033_unified_wheel_has_zero_conflicts(self):
        wheels, vdir = self.tmp / "upg-wheels", self.tmp / "upg-venv"
        wheels.mkdir()
        yaml_whl = build_wheel(wheels, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        old_whl = build_wheel(wheels, {"autolab": ROOT / "autolab"}, "autolab", "0.2.2",
                              entry_points="[console_scripts]\nautolab = autolab.cli:main\nautolab-mcp = autolab.mcp:main\n")
        new_whl = build_unified_wheel(wheels)
        self.assertTrue(new_whl.name.startswith("autolab-"))
        venv.create(vdir, with_pip=True, symlinks=True)
        pip = str(vdir / "bin/pip")
        for whls in ([yaml_whl, old_whl], [new_whl]):
            p = subprocess.run([pip, "install", "--upgrade", "--no-deps", "--no-index", *map(str, whls)], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
        sp = next((vdir / "lib").glob("python*/site-packages"))
        dists = sorted(p.name for p in sp.glob("autolab*.dist-info"))
        self.assertEqual(len(dists), 1, dists)
        for cmd, marker in (("autolab", "register"), ("autolab-mcp", "autolab-mcp"), ("autolab-p", "inspect"), ("autolab-p-mcp", "autolab-p-mcp")):
            res = subprocess.run([str(vdir / "bin" / cmd), "--help"], capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(marker, res.stdout)


if __name__ == "__main__":
    unittest.main()
