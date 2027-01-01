"""M-R3 regression tests: capture runtime, provision --from-python adoption/tamper detection, capture/provision cache."""

import json, os, subprocess, sys, unittest
from pathlib import Path

from autolab import pipeline, spec
from support import EX, ROOT, LabCase, write_yaml

def _make_venv(venv_dir):
    proc = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return venv_dir / "bin/python"

def _add_fake_pkg(venv_dir, name, version="1.0.0"):
    dist = next((venv_dir / "lib").glob("python*/site-packages")) / f"{name.replace('-', '_')}-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    (dist / "RECORD").write_text("", encoding="utf-8")


class MR3CaptureAndAdopt(LabCase):
    def _cli(self, lab, *args):
        proc = subprocess.run([sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool",
                               str(self.tmp / "pool-home.yaml"), *args], capture_output=True, text=True, timeout=180,
                              cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT)})
        return proc.returncode, json.loads(proc.stdout or proc.stderr)

    def test_capture_runtime_adopt_from_python_run_and_reject_tamper(self):
        venv_a, venv_bad = self.tmp / "venv-a", self.tmp / "venv-bad"
        py_a, py_bad = _make_venv(venv_a), _make_venv(venv_bad)
        _add_fake_pkg(venv_a, "demo-pkg", "1.2.3")
        _add_fake_pkg(venv_bad, "demo-pkg", "9.9.9")
        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        self.examples(lab)
        code, cap = self._cli(lab, "capture", "runtime", "--name", "captured-cpu", "--version", "1", "--python", str(py_a),
                              "--out", str(self.tmp / "captured-rt"), "--accelerator", "cpu", "--provide", "demo", "--tier", "smoke")
        self.assertEqual(code, 0, cap)
        rt_yaml = Path(cap["runtime_yaml"])
        self.assertTrue(rt_yaml.is_file() and Path(cap["lock"]).is_file() and str(self.tmp) not in rt_yaml.read_text(encoding="utf-8"))
        self.assertTrue("demo-pkg==1.2.3" in Path(cap["lock"]).read_text(encoding="utf-8") and cap["freeze_digest"] and cap["lock_sha256"])
        pipeline.register(lab, [rt_yaml])
        before = pipeline.plan(lab, EX / "linear/exp-ab.yaml", modules={"runtime": "captured-cpu@1"})["placement"]
        self.assertEqual(before["eval"]["refused"], "no_placement")
        self.assertIn("venv_not_provisioned", json.dumps(before))
        code, ref = self._cli(lab, "provision", "runtime", "captured-cpu@1", "--node", "local", "--from-python", str(py_bad))
        self.assertEqual((code, ref["error"]), (1, "pin_mismatch"))
        code, prov = self._cli(lab, "provision", "runtime", "captured-cpu@1", "--node", "local", "--from-python", str(py_a))
        self.assertEqual(code, 0, prov)
        self.assertEqual((prov["venv"]["adopted"], prov["venv"]["freeze_digest"]), (True, cap["freeze_digest"]))
        mods = {"runtime": "captured-cpu@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"}
        opts = {"name": "adopted-run", "design": "single", "seeds": [1], "tier": "smoke"}
        pl = pipeline.plan(lab, None, modules=mods, options=opts)
        self.assertIn("binding", pl["placement"]["eval"])
        con = pipeline.run_experiment(lab, None, pl["plan_digest"], "owner", modules=mods, options=opts)
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertTrue(con["verdict"] == "measured" and runs and all(r["environment"]["venv"]["adopted"] is True for r in runs))
        _add_fake_pkg(venv_a, "injected-pkg", "0.0.1")
        opts2 = {"name": "adopted-tampered", "design": "single", "params": {"steps": 100}, "seeds": [1], "tier": "smoke"}
        con2 = pipeline.run_experiment(lab, None, pipeline.plan(lab, None, modules=mods, options=opts2)["plan_digest"], "owner", modules=mods, options=opts2)
        trows = lab.ledger.runs_of(con2["exp_id"])
        self.assertTrue(con2["verdict"] == "inconclusive" and trows and all(r["state"] == "refused" for r in trows))
        self.assertTrue(any("pin_mismatch: adopted venv changed" in (r["refusal"] or "") for r in trows))

    def test_capture_cache_and_provision_skip_hidden_and_refuse_symlink_or_secret(self):
        mdir = self.tmp / "model-dir"
        (mdir / ".cache/huggingface").mkdir(parents=True)
        (mdir / ".gitattributes").write_text("*.bin filter=lfs\n", encoding="utf-8")
        (mdir / ".cache/huggingface/meta.tmp").write_text("scratch", encoding="utf-8")
        (mdir / "config.json").write_text('{"hidden_size": 16}\n', encoding="utf-8")
        (mdir / "weights.bin").write_bytes(b"MODEL_BYTES_0123456789")
        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        self.examples(lab)
        mpath = self.tmp / "cache-manifest.json"
        code, cap = self._cli(lab, "capture", "cache", "--name", "tiny-model", "--ref", "org/tiny-model", "--from", str(mdir), "--out", str(mpath))
        self.assertEqual((code, cap["file_count"], sorted(cap["skipped_hidden"]), set(json.loads(mpath.read_text())["files"])),
                         (0, 2, [".cache/huggingface/meta.tmp", ".gitattributes"], {"config.json", "weights.bin"}))
        rt_dir = self.tmp / "cached-rt"
        rt_dir.mkdir()
        (rt_dir / "empty.lock").write_text("# stdlib only\n", encoding="utf-8")
        rt_doc = {"schema": "autolab.runtime.v1", "name": "cached-cap", "version": "1", "evidence_tier": "smoke",
                  "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "empty.lock"}], "provides": ["python3"], "caches": [cap["cache_entry"]]}
        spec.validate(rt_doc, "runtime")
        pipeline.register(lab, [write_yaml(rt_dir / "runtime.yaml", rt_doc)])
        self.assertEqual(self._cli(lab, "provision", "cache", "cached-cap@1", "tiny-model", "--node", "local", "--from", str(mdir))[1]["error"], "unsafe_name")
        self.assertEqual(self._cli(lab, "provision", "cache", "cached-cap@1", "tiny-model", "--node", "local", "--from", str(mdir), "--skip-hidden")[0], 0)
        self.assertIn("binding", pipeline.plan(lab, EX / "linear/exp-ab.yaml", modules={"runtime": "cached-cap@1"})["placement"]["eval"])
        for tag, setup in (("sym", lambda d: (d / "link.bin").symlink_to(mdir / "weights.bin")), ("sec", lambda d: (d / "id_rsa").write_text("x", encoding="utf-8"))):
            d = self.tmp / f"bad-{tag}"
            d.mkdir()
            (d / "config.json").write_text("{}", encoding="utf-8")
            setup(d)
            with self.assertRaises(pipeline.PipelineError) as caught: pipeline.capture_cache("tiny-model", "org/tiny", d)
            self.assertEqual(caught.exception.reason, "unsafe_name")

    def test_ci01_capture_and_adopt_ignore_pythonpath_egg_and_dist_info(self):
        """CI-01 regression: editable install (.egg-info/.dist-info) on PYTHONPATH must not leak into capture or break adoption."""
        venv_e = self.tmp / "venv-editable"
        py_e = _make_venv(venv_e)
        _add_fake_pkg(venv_e, "demo-pkg", "2.0.0")
        polluted = self.tmp / "editable-root"
        (polluted / "fake_editable.egg-info").mkdir(parents=True)
        (polluted / "fake_editable.egg-info/PKG-INFO").write_text(
            "Metadata-Version: 2.1\nName: fake-editable\nVersion: 0.9.9\n", encoding="utf-8",
        )
        (polluted / "fake_dist-8.8.8.dist-info").mkdir(parents=True)
        (polluted / "fake_dist-8.8.8.dist-info/METADATA").write_text(
            "Metadata-Version: 2.1\nName: fake-dist\nVersion: 8.8.8\n", encoding="utf-8",
        )
        (polluted / "fake_dist-8.8.8.dist-info/RECORD").write_text("", encoding="utf-8")
        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        self.examples(lab)
        env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{polluted}"}

        def _cli_polluted(*args):
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home),
                 "--pool", str(self.tmp / "pool-home.yaml"), *args],
                capture_output=True, text=True, timeout=180, cwd=str(ROOT), env=env,
            )
            return proc.returncode, json.loads(proc.stdout or proc.stderr)

        code, cap = _cli_polluted(
            "capture", "runtime", "--name", "captured-ed", "--version", "1",
            "--python", str(py_e), "--out", str(self.tmp / "cap-ed"), "--accelerator", "cpu", "--tier", "smoke",
        )
        self.assertEqual(code, 0, cap)
        lock_txt = Path(cap["lock"]).read_text(encoding="utf-8")
        self.assertIn("demo-pkg==2.0.0", lock_txt)
        self.assertNotIn("fake-editable", lock_txt)
        self.assertNotIn("fake-dist", lock_txt)
        pipeline.register(lab, [Path(cap["runtime_yaml"])])
        code, prov = _cli_polluted("provision", "runtime", "captured-ed@1", "--node", "local", "--from-python", str(py_e))
        self.assertEqual(code, 0, prov)
        self.assertEqual((prov["venv"]["adopted"], prov["venv"]["freeze_digest"]), (True, cap["freeze_digest"]))
        _add_fake_pkg(venv_e, "sneaky-pkg", "0.1.0")
        mods = {"runtime": "captured-ed@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"}
        opts = {"name": "ed-tamper", "design": "single", "seeds": [1], "tier": "smoke"}
        con = pipeline.run_experiment(
            lab, None, pipeline.plan(lab, None, modules=mods, options=opts)["plan_digest"],
            "owner", modules=mods, options=opts,
        )
        rows = lab.ledger.runs_of(con["exp_id"])
        self.assertTrue(rows and all(r["state"] == "refused" for r in rows))
        self.assertTrue(any("pin_mismatch: adopted venv changed" in (r["refusal"] or "") for r in rows))


if __name__ == "__main__":
    unittest.main()
