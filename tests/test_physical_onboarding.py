"""Onboarding & upgrade tests: one-line install.sh HTTP archive + auto pool init + 50/50 selective tutorials + upgrade."""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import venv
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
        info = tarfile.TarInfo(name="autolab-main/tutorials/starters/04-mujoco-control/pools/local.yaml")
        info.size = len(decoy)
        tf.addfile(info, io.BytesIO(decoy))
    return buf.getvalue()


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_install_sh_isolated_home_auto_pool_init_http_archive_and_bundled_defaults_e2e(self):
        routes = {
            "/archive.tar.gz": (_build_tutorials_tarball(), "application/gzip"),
            "/CORE_SKILL.md": ((ROOT / "skills/autolab/SKILL.md").read_bytes(), "text/markdown"),
            "/SKILL.md": ((ROOT / "skills/autolab-p/SKILL.md").read_bytes(), "text/markdown"),
        }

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

            def log_message(self, fmt, *args):
                pass

        port = serve_http(self, Handler)
        wheels = self.tmp / "wheels"
        wheels.mkdir()
        yaml_whl = build_wheel(wheels, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        p_whl = build_unified_wheel(wheels)
        fake_home, stub_bin, py_bin = self.tmp / "home", self.tmp / "stub-bin", self.tmp / "py-bin"
        for d in (fake_home, stub_bin, py_bin):
            d.mkdir()
        codex_log, gemini_log = self.tmp / "codex.log", self.tmp / "gemini.log"
        for tool, log in (("codex", codex_log), ("gemini", gemini_log)):
            (stub_bin / tool).write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(log)!r}\n", encoding="utf-8")
            (stub_bin / tool).chmod(0o755)
        (py_bin / "python3").symlink_to(sys.executable)
        env = {
            "HOME": str(fake_home), "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin", "AUTOLAB_P_SPEC": str(p_whl),
            "AUTOLAB_SKILL_URL": f"http://127.0.0.1:{port}/CORE_SKILL.md",
            "AUTOLAB_P_SKILL_URL": f"http://127.0.0.1:{port}/SKILL.md",
            "AUTOLAB_P_ARCHIVE_URL": f"http://127.0.0.1:{port}/archive.tar.gz",
            "AUTOLAB_FORCE_VENV": "1",
            "AUTOLAB_PIP_ARGS": f"--no-deps --no-index --no-build-isolation {yaml_whl}",
        }
        proc = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        bin_dir = fake_home / ".local/bin"
        for name in ("autolab", "autolab-mcp", "autolab-p", "autolab-p-mcp"):
            self.assertTrue((bin_dir / name).is_file() and os.access(bin_dir / name, os.X_OK), name)
        for base in (".codex/skills", ".gemini/skills"):
            self.assertEqual((fake_home / base / "autolab/SKILL.md").read_bytes(), routes["/CORE_SKILL.md"][0])
            self.assertEqual((fake_home / base / "autolab-p/SKILL.md").read_bytes(), routes["/SKILL.md"][0])
        self.assertFalse((fake_home / ".claude").exists())
        lab_home = fake_home / ".local/share/autolab"
        # Auto pool init created pool.yaml with ZERO autolab.sqlite
        self.assertTrue((lab_home / "pool.yaml").is_file(), proc.stdout)
        self.assertFalse((lab_home / "autolab.sqlite").exists())
        tut_dir = lab_home / "tutorials"
        t3 = tut_dir / "starters/03-reach-safety-sim"
        # Default install bundles 3 templates (1 starter + 2 benchmarks) + 3 index READMEs
        installed_ids = sorted(p.parent.relative_to(tut_dir).as_posix() for p in tut_dir.glob("*/*/template.yaml"))
        self.assertEqual(
            installed_ids,
            ["benchmarks/01-swe-agent-harness", "benchmarks/05-astra-robodojo-isaac-bench", "starters/03-reach-safety-sim"],
        )
        for idx in ("README.md", "starters/README.md", "benchmarks/README.md"):
            self.assertTrue((tut_dir / idx).is_file(), idx)
        self.assertIn("autolab-p template install", proc.stdout)
        self.assertIn(f"mcp add autolab-p -- {bin_dir / 'autolab-p-mcp'} --caller owner", codex_log.read_text(encoding="utf-8").splitlines())
        self.assertIn(f"mcp add autolab-p -- {bin_dir / 'autolab-p-mcp'} --caller owner", gemini_log.read_text(encoding="utf-8").splitlines())

        # Non-fatal fallback test: failing gemini CLI must NOT abort install.sh and must honestly report FAILED
        (stub_bin / "gemini").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        (stub_bin / "gemini").chmod(0o755)
        proc_fb = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc_fb.returncode, 0, proc_fb.stdout + "\n" + proc_fb.stderr)
        self.assertIn("Warning: failed to register autolab-p MCP in Gemini CLI", proc_fb.stderr)
        self.assertIn("MCP registration FAILED", proc_fb.stdout)
        self.assertNotIn("'gemini' not found", proc_fb.stdout)

        write_yaml(lab_home / "pool.yaml", pool_doc("iso-pool", [local_node(self.tmp / "node", python=lab_home / "venv/bin/python")]))
        run_env, ap = {"HOME": str(fake_home), "PATH": f"{bin_dir}:/usr/bin:/bin"}, str(bin_dir / "autolab-p")

        def run_cli(*args):
            res = subprocess.run([ap, *args], env=run_env, capture_output=True, text=True, timeout=120)
            self.assertEqual(res.returncode, 0, f"cmd={args}\n{res.stdout}\n{res.stderr}")
            return json.loads(res.stdout)

        # Verify one-shot setup on bundled default SWE-bench harness right after install!
        setup_swe = run_cli("setup", "benchmarks/01-swe-agent-harness", "--problem-id", "swe-iso", "--run-baseline")
        self.assertEqual((setup_swe["verdict"], setup_swe["overview_saved"]), ("supported", True))
        # Verify bundled physical starter still runs E2E
        run_cli("env", "register", str(t3 / "environment/env.yaml"))
        run_cli(
            "register", str(t3 / "runtime/runtime.yaml"), str(t3 / "policy-unsafe/executor.yaml"),
            str(t3 / "policy-safe/executor.yaml"), str(t3 / "benchmark/benchmark.yaml"),
        )
        planned = run_cli("plan", str(t3 / "exp-safety-ab.yaml"), "--env", "planar-reach@1")
        done = run_cli("run", str(t3 / "exp-safety-ab.yaml"), "--granted-by", "owner", "--plan-digest", planned["plan_digest"])
        self.assertEqual(done["verdict"], "supported", done)
        insp = run_cli("inspect", done["exp_id"])
        self.assertEqual((insp["verdict"], insp["total_episodes"], set(insp["interventions"])), ("supported", 72, {"applied", "not_triggered"}))
        self.assertGreater(insp["total_violations"], 0)

    def test_upgrade_from_v022_autolab_wheel_to_v060_unified_wheel_has_zero_conflicts(self):
        wheels, vdir = self.tmp / "upg-wheels", self.tmp / "upg-venv"
        wheels.mkdir()
        yaml_whl = build_wheel(wheels, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        old_whl = build_wheel(
            wheels, {"autolab": ROOT / "autolab"}, "autolab", "0.2.2",
            entry_points="[console_scripts]\nautolab = autolab.cli:main\nautolab-mcp = autolab.mcp:main\n",
        )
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
        for cmd, marker in (("autolab", "register"), ("autolab-mcp", "autolab-mcp"), ("autolab-p", "setup"), ("autolab-p-mcp", "autolab-p-mcp")):
            res = subprocess.run([str(vdir / "bin" / cmd), "--help"], capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(marker, res.stdout)

    def test_install_sh_selective_tutorials_modes_and_fail_closed(self):
        wheels = self.tmp / "sel-wheels"
        wheels.mkdir()
        p_whl = build_unified_wheel(wheels)
        src_tuts = self.tmp / "src-tuts"
        shutil.copytree(ROOT / "tutorials", src_tuts)
        (src_tuts / "starters/04-mujoco-control/pools").mkdir()
        (src_tuts / "starters/04-mujoco-control/pools/local.yaml").write_text("secret\n", encoding="utf-8")
        fake_home, stub_bin, py_bin = self.tmp / "sel-home", self.tmp / "sel-stub", self.tmp / "sel-py"
        for d in (fake_home, stub_bin, py_bin):
            d.mkdir()
        (py_bin / "python3").symlink_to(sys.executable)
        base_env = {
            "HOME": str(fake_home), "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin", "AUTOLAB_P_SPEC": str(p_whl),
            "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"),
            "AUTOLAB_P_SKILL_SRC": str(ROOT / "skills/autolab-p/SKILL.md"),
            "AUTOLAB_TUTORIALS_SRC": str(src_tuts), "AUTOLAB_FORCE_VENV": "1",
            "AUTOLAB_SKIP_MCP": "1", "AUTOLAB_SKIP_POOL_INIT": "1",
            "AUTOLAB_PIP_ARGS": "--no-deps --no-index",
        }
        tdir = fake_home / ".local/share/autolab/tutorials"

        def run_sel(*cli_args, extra_env=None):
            return subprocess.run(
                ["bash", str(ROOT / "install.sh"), *cli_args],
                env={**base_env, **(extra_env or {})}, capture_output=True, text=True, timeout=180,
            )

        def ids():
            return sorted(p.parent.relative_to(tdir).as_posix() for p in tdir.glob("*/*/template.yaml")) if tdir.is_dir() else []

        # 1. default -> 3 defaults (1 starter + 2 benchmarks)
        p = run_sel()
        self.assertEqual(
            (p.returncode, ids()),
            (0, ["benchmarks/01-swe-agent-harness", "benchmarks/05-astra-robodojo-isaac-bench", "starters/03-reach-safety-sim"]),
            p.stderr,
        )
        # 2. --tutorials starters -> 5 starters
        p = run_sel("--tutorials", "starters")
        self.assertEqual((p.returncode, len(ids()), all(i.startswith("starters/") for i in ids())), (0, 5, True), p.stderr)
        # 3. --tutorials benchmarks -> 5 benchmarks
        p = run_sel("--tutorials", "benchmarks")
        self.assertEqual((p.returncode, len(ids()), all(i.startswith("benchmarks/") for i in ids())), (0, 5, True), p.stderr)
        # 4. --tutorials comma-separated IDs (overrides AUTOLAB_TUTORIALS env)
        p = run_sel("--tutorials", "starters/01-linear-ab,starters/04-mujoco-control", extra_env={"AUTOLAB_TUTORIALS": "all"})
        self.assertEqual((p.returncode, ids()), (0, ["starters/01-linear-ab", "starters/04-mujoco-control"]), p.stderr)
        self.assertFalse((tdir / "starters/04-mujoco-control/pools").exists())
        # 5. --tutorials all -> all 10 (and pools stripped)
        p = run_sel("--tutorials=all")
        self.assertEqual((p.returncode, len(ids())), (0, 10), p.stderr)
        self.assertFalse((tdir / "starters/04-mujoco-control/pools").exists())
        # 6. --tutorials none -> 0 installed into fresh home
        shutil.rmtree(tdir)
        p = run_sel("--tutorials", "none")
        self.assertEqual((p.returncode, ids()), (0, []), p.stderr)
        # 7. invalid / traversal / unknown IDs fail closed
        for bad in ("../escape", "/etc/passwd", "starters/does-not-exist", "badcat/01-x"):
            p = run_sel("--tutorials", bad)
            self.assertNotEqual(p.returncode, 0, bad)


if __name__ == "__main__":
    unittest.main()
