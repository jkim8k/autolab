"""M-R3 regression tests:
  M-R3a: `autolab capture runtime` produces machine-free runtime.yaml + requirements.lock from an existing venv.
  M-R3b: `autolab provision runtime --from-python` adopts a verified venv, sets environment.venv.adopted=True at
         launch, refuses mismatched venvs at provision time (pin_mismatch), and fails closed (pin_mismatch) at
         launch time if packages in the adopted venv are modified after adoption.
  M-R3c: `autolab capture cache` hashes a model directory while skipping hidden dot-files/dirs (.gitattributes,
         .cache/...) and refusing symlinks/secrets; `provision cache --skip-hidden` matches the digest while
         default `provision cache` (skip_hidden=False) continues refusing hidden files.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

from support import EX, ROOT, LabCase

from autolab import pipeline, spec


def _make_venv(venv_dir):
    proc = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return venv_dir / "bin" / "python"


def _add_fake_pkg(venv_dir, name, version="1.0.0"):
    site = next((venv_dir / "lib").glob("python*/site-packages"))
    dist = site / f"{name.replace('-', '_')}-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    (dist / "RECORD").write_text("", encoding="utf-8")
    return dist


class MR3CaptureAndAdopt(LabCase):
    def _cli(self, lab, *args):
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "autolab.cli", "--home", str(lab.home), "--pool",
             str(self.tmp / "pool-home.yaml"), *args],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT), env=env,
        )
        return proc.returncode, json.loads(proc.stdout or proc.stderr)

    def test_capture_runtime_adopt_from_python_run_and_reject_tamper(self):
        venv_a = self.tmp / "venv-a"
        py_a = _make_venv(venv_a)
        _add_fake_pkg(venv_a, "demo-pkg", "1.2.3")

        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        self.examples(lab)

        # 1. Capture existing venv via CLI -> valid machine-free runtime.yaml + requirements.lock
        out_dir = self.tmp / "captured-rt"
        code, captured = self._cli(
            lab, "capture", "runtime", "--name", "captured-cpu", "--version", "1",
            "--python", str(py_a), "--out", str(out_dir), "--accelerator", "cpu",
            "--provide", "demo", "--tier", "smoke",
        )
        self.assertEqual(code, 0, captured)
        rt_yaml = Path(captured["runtime_yaml"])
        self.assertTrue(rt_yaml.is_file() and Path(captured["lock"]).is_file())
        raw_text = rt_yaml.read_text(encoding="utf-8")
        self.assertNotIn(str(self.tmp), raw_text)                             # I5: zero machine paths in runtime.yaml
        self.assertIn("demo-pkg==1.2.3", Path(captured["lock"]).read_text(encoding="utf-8"))
        self.assertTrue(captured["freeze_digest"] and captured["lock_sha256"])

        # 2. Register captured runtime -> fail-closed placement before adoption
        pipeline.register(lab, [rt_yaml])
        before = pipeline.plan(lab, EX / "linear/exp-ab.yaml", modules={"runtime": "captured-cpu@1"})
        self.assertEqual(before["placement"]["eval"]["refused"], "no_placement")
        self.assertIn("venv_not_provisioned", json.dumps(before["placement"]))

        # 3. Mismatched venv (different package set) refused by --from-python with pin_mismatch
        venv_bad = self.tmp / "venv-bad"
        py_bad = _make_venv(venv_bad)
        _add_fake_pkg(venv_bad, "demo-pkg", "9.9.9")
        code, refused = self._cli(
            lab, "provision", "runtime", "captured-cpu@1", "--node", "local", "--from-python", str(py_bad),
        )
        self.assertEqual(code, 1)
        self.assertEqual(refused["error"], "pin_mismatch", refused)

        # 4. Matching venv adopted via CLI --from-python -> plan & run succeed with adopted=True
        code, prov = self._cli(
            lab, "provision", "runtime", "captured-cpu@1", "--node", "local", "--from-python", str(py_a),
        )
        self.assertEqual(code, 0, prov)
        self.assertTrue(prov["venv"]["adopted"])
        self.assertEqual(prov["venv"]["freeze_digest"], captured["freeze_digest"])

        opts = {"name": "adopted-run", "design": "single", "seeds": [1], "tier": "smoke"}
        mods = {"runtime": "captured-cpu@1", "executor": "fit-linear@1", "benchmark": "linear-check@1"}
        pl = pipeline.plan(lab, None, modules=mods, options=opts)
        self.assertIn("binding", pl["placement"]["eval"])
        con = pipeline.run_experiment(lab, None, pl["plan_digest"], "owner", modules=mods, options=opts)
        self.assertEqual(con["verdict"], "measured", con)
        runs = lab.ledger.runs_of(con["exp_id"])
        self.assertTrue(runs and all(r["environment"]["venv"]["adopted"] is True for r in runs))

        # 5. Tamper adopted venv after adoption (add an unexpected package) -> next launch fails closed pin_mismatch
        _add_fake_pkg(venv_a, "injected-pkg", "0.0.1")
        opts2 = {"name": "adopted-tampered", "design": "single", "params": {"steps": 100}, "seeds": [1], "tier": "smoke"}
        pl2 = pipeline.plan(lab, None, modules=mods, options=opts2)
        con2 = pipeline.run_experiment(lab, None, pl2["plan_digest"], "owner", modules=mods, options=opts2)
        self.assertEqual(con2["verdict"], "inconclusive", con2)
        tampered_rows = lab.ledger.runs_of(con2["exp_id"])
        self.assertTrue(tampered_rows and all(r["state"] == "refused" for r in tampered_rows), tampered_rows)
        self.assertTrue(any("pin_mismatch: adopted venv changed" in (r["refusal"] or "") for r in tampered_rows),
                        tampered_rows)

    def test_capture_cache_and_provision_skip_hidden_and_refuse_symlink_or_secret(self):
        model_dir = self.tmp / "model-dir"
        (model_dir / ".cache" / "huggingface").mkdir(parents=True)
        (model_dir / ".gitattributes").write_text("*.bin filter=lfs\n", encoding="utf-8")
        (model_dir / ".cache" / "huggingface" / "meta.tmp").write_text("scratch", encoding="utf-8")
        (model_dir / "config.json").write_text('{"hidden_size": 16}\n', encoding="utf-8")
        (model_dir / "weights.bin").write_bytes(b"MODEL_BYTES_0123456789")

        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        self.examples(lab)

        # 1. capture cache skips hidden files, hashes only real files, writes manifest
        manifest_path = self.tmp / "cache-manifest.json"
        code, cap = self._cli(
            lab, "capture", "cache", "--name", "tiny-model", "--ref", "org/tiny-model",
            "--from", str(model_dir), "--out", str(manifest_path),
        )
        self.assertEqual(code, 0, cap)
        self.assertEqual(cap["file_count"], 2)
        self.assertEqual(sorted(cap["skipped_hidden"]), [".cache/huggingface/meta.tmp", ".gitattributes"])
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["files"]), {"config.json", "weights.bin"})

        # 2. Wire captured cache_entry into a runtime.yaml and register it
        rt_dir = self.tmp / "cached-rt"
        rt_dir.mkdir()
        (rt_dir / "empty.lock").write_text("# stdlib only\n", encoding="utf-8")
        rt_doc = {
            "schema": "autolab.runtime.v1",
            "name": "cached-cap",
            "version": "1",
            "evidence_tier": "smoke",
            "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "empty.lock"}],
            "provides": ["python3"],
            "caches": [cap["cache_entry"]],
        }
        spec.validate(rt_doc, "runtime")
        rt_file = rt_dir / "runtime.yaml"
        rt_file.write_text(yaml.safe_dump(rt_doc, sort_keys=False), encoding="utf-8")
        pipeline.register(lab, [rt_file])

        # 3. Default provision cache (skip_hidden=False) still refuses hidden files (backward compatibility)
        code, err_hidden = self._cli(
            lab, "provision", "cache", "cached-cap@1", "tiny-model", "--node", "local", "--from", str(model_dir),
        )
        self.assertEqual(code, 1)
        self.assertEqual(err_hidden["error"], "unsafe_name", err_hidden)

        # 4. provision cache --skip-hidden succeeds and placement finds the provisioned cache
        code, ok_prov = self._cli(
            lab, "provision", "cache", "cached-cap@1", "tiny-model", "--node", "local",
            "--from", str(model_dir), "--skip-hidden",
        )
        self.assertEqual(code, 0, ok_prov)
        placed = pipeline.plan(lab, EX / "linear/exp-ab.yaml", modules={"runtime": "cached-cap@1"})
        self.assertIn("binding", placed["placement"]["eval"])

        # 5. Symlinks and secret-like filenames are STILL refused by capture cache & provision --skip-hidden
        bad_sym = self.tmp / "bad-sym"
        bad_sym.mkdir()
        (bad_sym / "config.json").write_text("{}", encoding="utf-8")
        (bad_sym / "link.bin").symlink_to(model_dir / "weights.bin")
        with self.assertRaises(pipeline.PipelineError) as caught_sym:
            pipeline.capture_cache("tiny-model", "org/tiny", bad_sym)
        self.assertEqual(caught_sym.exception.reason, "unsafe_name")

        bad_sec = self.tmp / "bad-sec"
        bad_sec.mkdir()
        (bad_sec / "config.json").write_text("{}", encoding="utf-8")
        (bad_sec / "id_rsa").write_text("not-a-key", encoding="utf-8")
        with self.assertRaises(pipeline.PipelineError) as caught_sec:
            pipeline.capture_cache("tiny-model", "org/tiny", bad_sec)
        self.assertEqual(caught_sec.exception.reason, "unsafe_name")


if __name__ == "__main__":
    unittest.main()
