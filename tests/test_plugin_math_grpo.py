"""tutorials/04-math-grpo: specs load and pin, placement is fail-closed until provisioned (no torch, no model needed).
The node probe is replaced by fixed answers; quiet is checked at launch on the node, not in placement."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autolab import node as node_rules, pipeline, runner, spec
from autolab.digest import digest_of
from support import ROOT

PLUGIN = ROOT / "tutorials" / "04-math-grpo"
SPECS = ["runtime/runtime.yaml", "executor/executor.yaml", "bench-smoke/benchmark.yaml", "bench-300/benchmark.yaml"]
GPU0 = "GPU-00000000-0000-0000-0000-00000000aaaa"            # synthetic; never placed
GPU1 = "GPU-00000000-0000-0000-0000-00000000bbbb"            # synthetic; the one allowed GPU
CACHE = {"name": "qwen2.5-0.5b-instruct",
         "digest": "sha256:6dbb5b55e9f5ccc742e90425f88381f95e9930d0aa31bca8d85ae29aa329907f"}


def answer(gpus=(), caches=(), venvs=()):
    devices = [{"uuid": u, "accelerator": "nvidia", "memory_mib": "24564", "driver": "550"} for u in gpus]
    devices.append({"uuid": "cpu0", "accelerator": "cpu", "memory_mib": None})
    return {"host": {"machine": "x86_64", "memory_mib": 64000}, "devices": devices, "cuda": "12.4",
            "venvs": list(venvs), "caches": list(caches), "images": {}}


def lock_sha(name):
    return hashlib.sha256((PLUGIN / "runtime/locks" / name).read_bytes()).hexdigest()


def example_pool(accelerators, allow_gpus=None):
    """pool.example.yaml with these accelerators (and allow_gpus): the public pool, no host paths."""
    pool = spec.load(PLUGIN / "pool.example.yaml", "pool")
    pool["nodes"][0]["accelerators"] = accelerators
    if allow_gpus:
        pool["nodes"][0]["allow_gpus"] = allow_gpus
    return pool


class MathGrpoPluginTests(unittest.TestCase):
    def preview(self, pool, probe_answer, exp="exp-smoke.yaml"):
        home = tempfile.TemporaryDirectory(prefix="autolab-plugin-")
        self.addCleanup(home.cleanup)
        lab = pipeline.Lab(Path(home.name), pool)
        pipeline.register(lab, [PLUGIN / s for s in SPECS])
        with mock.patch.object(runner, "probe", lambda node, images=(): probe_answer):
            return pipeline.plan(lab, PLUGIN / exp)["placement"]

    def test_smoke_plan_is_fail_closed_until_the_venv_and_cache_are_provisioned(self):
        cpu = example_pool(["cpu"])
        preview = self.preview(cpu, answer())
        self.assertEqual(preview["exec:grpo@1"]["refused"], "no_placement")
        self.assertIn("cache_missing: qwen2.5-0.5b-instruct", json.dumps(preview))
        self.assertIn("venv_not_provisioned", json.dumps(self.preview(cpu, answer(caches=[CACHE]))))
        ready = answer(caches=[CACHE], venvs=[{"lock_sha256": lock_sha("cpu-x86_64.lock"), "python_version": "3.12"}])
        placed = self.preview(cpu, ready)
        self.assertEqual(placed["exec:grpo@1"]["binding"]["device"], "cpu0")
        self.assertEqual(placed["eval"]["binding"]["venv"], lock_sha("cpu-x86_64.lock"))

    def test_the_cache_manifest_has_the_pinned_digest_and_node_safe_names(self):
        manifest = json.loads((PLUGIN / "runtime/caches/qwen2.5-0.5b-instruct.json").read_text())
        runtime = spec.load(PLUGIN / "runtime/runtime.yaml")
        self.assertEqual({c["name"]: c["digest"] for c in runtime["caches"]}[manifest["name"]], manifest["digest"])
        self.assertEqual("sha256:" + digest_of({p: i["sha256"] for p, i in manifest["files"].items()}),
                         manifest["digest"])
        for path in manifest["files"]:
            node_rules.check_name(path)                      # no .gitattributes; tokenizer.json passes

    def test_t12_needs_an_allowed_gpu_and_the_example_pool_asks_for_a_quiet_gpu(self):
        self.assertIn("no nvidia accelerator", json.dumps(self.preview(example_pool(["cpu"]), answer(),
                                                                       "exp-t12.yaml")))
        venvs = [{"lock_sha256": lock_sha("gpu-x86_64.lock"), "python_version": "3.12"}]
        gpu = example_pool(["nvidia"], [GPU1])
        only_gpu0 = self.preview(gpu, answer([GPU0], [CACHE], venvs), "exp-t12.yaml")
        self.assertIn("GPU not in allow_gpus", json.dumps(only_gpu0))
        placed = self.preview(gpu, answer([GPU0, GPU1], [CACHE], venvs), "exp-t12.yaml")
        binding = placed["exec:grpo@1"]["binding"]
        self.assertEqual((binding["gpu_uuid"], binding["venv"]), (GPU1, lock_sha("gpu-x86_64.lock")))
        self.assertEqual(gpu["nodes"][0]["require_quiet"]["gpu_processes"], "none")   # checked by node.py run


if __name__ == "__main__":
    unittest.main()
