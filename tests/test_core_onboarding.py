"""First-time onboarding: home/pool.yaml hot reload, fail-fast --pool, pool init CLI/API, and install.sh."""

import json, os, shutil, subprocess, sys, unittest
from pathlib import Path
from unittest import mock
import yaml

from autolab import mcp, pipeline, spec
from autolab.spec import SpecError
from support import ROOT, LabCase, build_unified_wheel, build_wheel, local_node, mcp_call, pool_doc, write_yaml


class PoolHotReload(LabCase):
    def test_default_home_pool_hot_reloads_without_restart(self):
        home, pool_file = self.tmp / "home", self.tmp / "home/pool.yaml"
        srv = mcp.Server(pipeline.Lab(home, pool=None), "owner")
        err, pay = mcp_call(srv, "pool_status")
        self.assertEqual((err, pay["error"]), (True, "no_pool"))
        self.assertIn(str(pool_file), pay["message"])
        write_yaml(pool_file, pool_doc("initial-lab", [local_node(self.tmp / "node", python=sys.executable)]))
        err, pay = mcp_call(srv, "pool_status")
        self.assertEqual((err, pay["pool"], pay["nodes"][0]["node"]), (False, "initial-lab", "local"))
        write_yaml(pool_file, pool_doc("reloaded-lab-updated", [local_node(self.tmp / "node", python=sys.executable)]))
        st = pool_file.stat()
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertEqual(mcp_call(srv, "pool_status")[1]["pool"], "reloaded-lab-updated")
        pool_file.write_text("schema: [unclosed\n", encoding="utf-8")
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2 * 10**9))
        for _ in range(2):
            self.assertEqual(mcp_call(srv, "pool_status")[1]["error"], "spec_error")
        write_yaml(pool_file, pool_doc("recovered-lab", [local_node(self.tmp / "node", python=sys.executable)]))
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 3 * 10**9))
        self.assertEqual(mcp_call(srv, "pool_status")[1]["pool"], "recovered-lab")
        pool_file.unlink()
        self.assertEqual(mcp_call(srv, "pool_status")[1]["error"], "no_pool")

    def test_explicit_pool_path_fails_fast(self):
        home = self.tmp / "home-explicit"
        with self.assertRaises(FileNotFoundError): pipeline.Lab(home, self.tmp / "no-such-pool.yaml")
        bad = self.tmp / "bad-pool.yaml"
        bad.write_text("schema: autolab.pool.v1\n", encoding="utf-8")
        with self.assertRaises(SpecError): pipeline.Lab(home, bad)

    def test_pool_init_cpu_fallback_protection_force_and_cli(self):
        home = self.tmp / "init-home"
        # Dry-run & CPU fallback when nvidia-smi/docker are unavailable
        with mock.patch.object(shutil, "which", return_value=None):
            dry = pipeline.pool_init(home, dry_run=True)
            self.assertEqual((dry["written"], dry["gpus"], dry["runtimes"]), (False, [], ["host"]))
            self.assertFalse((home / "pool.yaml").exists() or (home / "autolab.sqlite").exists())
            created = pipeline.pool_init(home)
        self.assertTrue(created["written"] and (home / "pool.yaml").is_file() and not (home / "autolab.sqlite").exists())
        loaded = spec.load(home / "pool.yaml", "pool")
        self.assertEqual((loaded["name"], loaded["nodes"][0]["accelerators"]), ("local", ["cpu"]))
        # Existing pool.yaml protected fail-closed without --force
        with self.assertRaises(pipeline.PipelineError) as ctx:
            pipeline.pool_init(home)
        self.assertEqual(ctx.exception.reason, "pool_exists")
        # --force overwrites cleanly + CLI works for both autolab & autolab-p without touching sqlite
        with mock.patch.object(shutil, "which", return_value=None):
            over = pipeline.pool_init(home, name="box-1", force=True)
        self.assertEqual(over["pool"]["name"], "box-1")
        sub_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        for mod, out_name in (("autolab.cli", "cli-core.yaml"), ("autolab_p.cli", "cli-phys.yaml")):
            out_p = self.tmp / out_name
            proc = subprocess.run([sys.executable, "-B", "-m", mod, "--home", str(self.tmp / f"h-{out_name}"),
                                   "pool", "init", "--out", str(out_p)], env=sub_env, capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout)
            self.assertTrue(res["written"] and out_p.is_file() and not (self.tmp / f"h-{out_name}/autolab.sqlite").exists())
            spec.validate(spec.load(out_p, "pool"), "pool")


class InstallScript(LabCase):
    def test_install_sh_installs_binaries_skills_and_registers_codex_gemini_in_isolated_home(self):
        fake_home, stub_bin, py_bin = self.tmp / "isolated-home", self.tmp / "stub-bin", self.tmp / "py-bin"
        for d in (fake_home, stub_bin, py_bin): d.mkdir()
        codex_log, gemini_log = self.tmp / "codex-calls.log", self.tmp / "gemini-calls.log"
        for tool, log in (("codex", codex_log), ("gemini", gemini_log)):
            (stub_bin / tool).write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(log)!r}\n", encoding="utf-8")
            (stub_bin / tool).chmod(0o755)
        (py_bin / "python3").symlink_to(sys.executable)
        yaml_whl = build_wheel(self.tmp, {"yaml": Path(yaml.__file__).resolve().parent}, "PyYAML", getattr(yaml, "__version__", "6.0"))
        env = {"HOME": str(fake_home), "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin", "AUTOLAB_P_SPEC": str(build_unified_wheel(self.tmp)),
               "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"), "AUTOLAB_P_SKILL_SRC": str(ROOT / "skills/autolab-p/SKILL.md"),
               "AUTOLAB_TUTORIALS_SRC": str(ROOT / "tutorials"), "AUTOLAB_TUTORIALS": "all",
               "AUTOLAB_FORCE_VENV": "1", "AUTOLAB_PIP_ARGS": f"--no-deps --no-index --no-build-isolation {yaml_whl}"}
        proc = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        bins = {n: fake_home / f".local/bin/{n}" for n in ("autolab", "autolab-mcp", "autolab-p", "autolab-p-mcp")}
        for b in bins.values(): self.assertTrue(b.is_file() and os.access(b, os.X_OK), b)
        for base in (".codex/skills", ".gemini/skills"):
            self.assertEqual((fake_home / base / "autolab/SKILL.md").read_bytes(), (ROOT / "skills/autolab/SKILL.md").read_bytes())
            self.assertEqual((fake_home / base / "autolab-p/SKILL.md").read_bytes(), (ROOT / "skills/autolab-p/SKILL.md").read_bytes())
        self.assertFalse((fake_home / ".claude").exists())
        tdir = fake_home / ".local/share/autolab/tutorials"
        self.assertTrue((tdir / "starters/01-linear-ab/exp-ab.yaml").is_file() and (tdir / "benchmarks/01-swe-agent-harness/exp-swe-ab.yaml").is_file())
        self.assertFalse((tdir / "starters/04-mujoco-control/pools").exists())
        help_env = {"HOME": str(fake_home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(yaml.__file__).resolve().parents[1])}
        for name, marker in (("autolab", "register"), ("autolab-mcp", "usage: autolab-mcp"), ("autolab-p", "init"), ("autolab-p-mcp", "autolab-p-mcp")):
            chk = subprocess.run([str(bins[name]), "--help"], env=help_env, capture_output=True, text=True, timeout=30)
            self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertIn(marker, chk.stdout)
        self.assertIn(f"mcp add autolab-p -- {bins['autolab-p-mcp']} --caller owner", codex_log.read_text(encoding="utf-8").splitlines())
        self.assertIn(f"mcp add autolab-p -- {bins['autolab-p-mcp']} --caller owner", gemini_log.read_text(encoding="utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
