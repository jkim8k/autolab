"""First-time onboarding: default home/pool.yaml hot reload without MCP restart, fail-fast explicit --pool,
and one-line install.sh verification inside an isolated temporary HOME."""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from support import ROOT, LabCase, write_yaml

from autolab import mcp, pipeline
from autolab.spec import SpecError


def _pool_doc(name, node_root):
    return {
        "schema": "autolab.pool.v1",
        "name": name,
        "version": "1",
        "nodes": [{
            "name": "local",
            "transport": "local",
            "accelerators": ["cpu"],
            "runtimes": ["host"],
            "root": str(node_root),
            "python": sys.executable,
        }],
        "approval": {"default": "owner"},
    }


def _build_offline_wheel(dest_dir):
    """Build a standard py3-none-any wheel of autolab from ROOT using stdlib only (no network/setuptools)."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    wheel_path = Path(dest_dir) / f"autolab-{version}-py3-none-any.whl"
    dist_info = f"autolab-{version}.dist-info"
    entries = []
    for path in sorted((ROOT / "autolab").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            entries.append((path.relative_to(ROOT).as_posix(), path.read_bytes()))
    entries += [
        (f"{dist_info}/METADATA", f"Metadata-Version: 2.1\nName: autolab\nVersion: {version}\n".encode()),
        (f"{dist_info}/WHEEL", b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"),
        (f"{dist_info}/entry_points.txt",
         b"[console_scripts]\nautolab = autolab.cli:main\nautolab-mcp = autolab.mcp:main\n"),
    ]
    records = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in entries:
            zf.writestr(arcname, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            records.append(f"{arcname},sha256={digest},{len(data)}")
        records.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", ("\n".join(records) + "\n").encode())
    return wheel_path


class PoolHotReload(LabCase):
    def _call(self, server, tool, arguments=None):
        reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": tool, "arguments": arguments or {}}})
        result = reply["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def test_default_home_pool_hot_reloads_without_restart(self):
        home = self.tmp / "home"
        pool_file = home / "pool.yaml"
        lab = pipeline.Lab(home, pool=None)
        server = mcp.Server(lab, "owner")

        # 1. Missing home/pool.yaml -> no_pool naming home/pool.yaml
        failed, payload = self._call(server, "pool_status")
        self.assertTrue(failed)
        self.assertEqual(payload["error"], "no_pool")
        self.assertIn(str(pool_file), payload["message"])

        # 2. Create home/pool.yaml while server stays alive -> immediate hot load
        write_yaml(pool_file, _pool_doc("initial-lab", self.tmp / "node"))
        failed, payload = self._call(server, "pool_status")
        self.assertFalse(failed, payload)
        self.assertEqual(payload["pool"], "initial-lab")
        self.assertEqual(payload["nodes"][0]["node"], "local")

        # 3. Edit home/pool.yaml -> hot reload reflects new pool name without restart
        write_yaml(pool_file, _pool_doc("reloaded-lab-updated", self.tmp / "node"))
        st = pool_file.stat()
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        failed, payload = self._call(server, "pool_status")
        self.assertFalse(failed, payload)
        self.assertEqual(payload["pool"], "reloaded-lab-updated")

        # 4. Corrupt home/pool.yaml -> fail-closed SpecError on every call
        pool_file.write_text("schema: [unclosed\n", encoding="utf-8")
        st = pool_file.stat()
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2 * 10**9))
        for _ in range(2):
            failed, payload = self._call(server, "pool_status")
            self.assertTrue(failed)
            self.assertEqual(payload["error"], "spec_error")

        # 5. Fix home/pool.yaml -> recovers immediately without restart
        write_yaml(pool_file, _pool_doc("recovered-lab", self.tmp / "node"))
        st = pool_file.stat()
        os.utime(pool_file, ns=(st.st_atime_ns, st.st_mtime_ns + 3 * 10**9))
        failed, payload = self._call(server, "pool_status")
        self.assertFalse(failed, payload)
        self.assertEqual(payload["pool"], "recovered-lab")

        # 6. Remove home/pool.yaml -> returns no_pool again
        pool_file.unlink()
        failed, payload = self._call(server, "pool_status")
        self.assertTrue(failed)
        self.assertEqual(payload["error"], "no_pool")

    def test_explicit_pool_path_fails_fast(self):
        home = self.tmp / "home-explicit"
        with self.assertRaises(FileNotFoundError):
            pipeline.Lab(home, self.tmp / "no-such-pool.yaml")
        bad = self.tmp / "bad-pool.yaml"
        bad.write_text("schema: autolab.pool.v1\n", encoding="utf-8")
        with self.assertRaises(SpecError):
            pipeline.Lab(home, bad)


class InstallScript(LabCase):
    def test_install_sh_installs_binaries_skill_and_registers_claude_in_isolated_home(self):
        fake_home = self.tmp / "isolated-home"
        fake_home.mkdir()
        stub_bin = self.tmp / "stub-bin"
        stub_bin.mkdir()
        claude_log = self.tmp / "claude-calls.log"
        claude_stub = stub_bin / "claude"
        claude_stub.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(claude_log)!r}\n",
            encoding="utf-8",
        )
        claude_stub.chmod(0o755)
        py_bin = self.tmp / "py-bin"
        py_bin.mkdir()
        (py_bin / "python3").symlink_to(sys.executable)

        wheel = _build_offline_wheel(self.tmp)
        env = {
            "HOME": str(fake_home),
            "PATH": f"{stub_bin}:{py_bin}:/usr/bin:/bin",
            "AUTOLAB_SPEC": str(wheel),
            "AUTOLAB_SKILL_SRC": str(ROOT / "skills/autolab/SKILL.md"),
            "AUTOLAB_TUTORIALS_SRC": str(ROOT / "tutorials"),
            "AUTOLAB_FORCE_VENV": "1",
            "AUTOLAB_PIP_ARGS": "--no-deps --no-index",
        }
        proc = subprocess.run(
            ["bash", str(ROOT / "install.sh")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)

        autolab_bin = fake_home / ".local/bin/autolab"
        mcp_bin = fake_home / ".local/bin/autolab-mcp"
        skill_dest = fake_home / ".claude/skills/autolab/SKILL.md"
        tutorials_dest = fake_home / ".local/share/autolab/tutorials"
        self.assertTrue(autolab_bin.is_file() and os.access(autolab_bin, os.X_OK))
        self.assertTrue(mcp_bin.is_file() and os.access(mcp_bin, os.X_OK))
        self.assertTrue(skill_dest.is_file())
        self.assertEqual(skill_dest.read_bytes(), (ROOT / "skills/autolab/SKILL.md").read_bytes())
        self.assertTrue((tutorials_dest / "01-linear-ab/exp-ab.yaml").is_file())
        self.assertFalse((tutorials_dest / "04-math-grpo/pools").exists())

        for binary, marker in ((autolab_bin, "register"), (mcp_bin, "usage: autolab-mcp")):
            check = subprocess.run([str(binary), "--help"], env={"HOME": str(fake_home), "PATH": "/usr/bin:/bin"},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertIn(marker, check.stdout)

        calls = claude_log.read_text(encoding="utf-8").splitlines()
        self.assertIn(f"mcp add -s user autolab -- {mcp_bin} --caller owner", calls)


if __name__ == "__main__":
    import unittest
    unittest.main()
