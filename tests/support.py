"""Shared fixtures: a temporary home and pool, the examples, and generated synthetic specs (work, check, box,
cached) for the boundary and regression tests. Synthetic data only."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from autolab import pipeline
from autolab.digest import digest_of

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
EXAMPLE_SPECS = [EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml",
                 EX / "linear/benchmark/benchmark.yaml", EX / "linear/holdout/benchmark.yaml",
                 EX / "threshold/executor/executor.yaml", EX / "threshold/benchmark/benchmark.yaml"]
IMAGE = "example/box@sha256:" + "a" * 64
IMAGE_ID = "sha256:" + "b" * 64

WORK = b"""import json, os, time
from pathlib import Path
config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
out = Path(os.environ["AUTOLAB_OUTPUT"])
(out / "started").write_text("1")
time.sleep(config["params"]["seconds"])
(out / "blob.bin").write_bytes(b"x" * config["params"]["size"])
for name in config["params"]["extra"].split(","):
    if name:
        (out / name).write_text("extra")
raise SystemExit(config["params"]["exit"])
"""
SCORE = b"""import json, os
from pathlib import Path
config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())
job = Path(os.environ["AUTOLAB_CONFIG"]).parent
value = 1.0 if config["inputs"] and (job / config["inputs"] / "blob.bin").is_file() else 0.0
text = json.dumps({"schema": "autolab.metrics.v1", "primary": {"name": "accuracy", "value": value}, "n": 1})
if config["evaluator"] == "nan":
    text = text.replace(str(value), "NaN")
Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(text)
"""


def write_yaml(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False))
    return path


def synthetic(folder, *, runtime="cpu-python@1", seconds=0, size=16, extra="", exit_code=0, max_seconds=60,
              evaluator="plain", name="work-vs-base", output_cap=None):
    """Executor work@1 (sleeps, writes blob.bin of size bytes), benchmark check@1 (accuracy 1 when blob.bin is an
    input) and an ab experiment base vs work. Returns {specs: [...], exp: path}."""
    folder = Path(folder)
    (folder / "executor").mkdir(parents=True, exist_ok=True)
    (folder / "executor/work.py").write_bytes(WORK)
    executor = write_yaml(folder / "executor/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "work", "version": "1", "evidence_tier": "smoke",
        "entry": "work.py", "files": ["work.py"], "requires": {"runtime_provides": ["python3"]},
        "params": {"seconds": {"type": "number", "default": 0}, "size": {"type": "integer", "default": 16},
                   "extra": {"type": "string", "default": ""}, "exit": {"type": "integer", "default": 0}},
        "outputs": [{"name": "blob.bin", "kind": "file", "required": True}]})
    (folder / "bench/data").mkdir(parents=True, exist_ok=True)
    (folder / "bench/score.py").write_bytes(SCORE)
    data = b'{"rows": 1}'
    (folder / "bench/data/data.json").write_bytes(data)
    digest = "sha256:" + digest_of({"data/data.json": hashlib.sha256(data).hexdigest()})
    benchmark = write_yaml(folder / "bench/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "check", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["data/data.json"], "digest": digest},
        "evaluators": [{"name": "plain", "entry": "score.py", "version": "1"},
                       {"name": "nan", "entry": "score.py", "version": "1"}],
        "requires": {"runtime_provides": ["python3"]},
        "metrics": {"primary": {"name": "accuracy", "higher_is_better": True}}})
    exp = write_yaml(folder / f"{name}.yaml", {
        "schema": "autolab.exp.v1", "name": name, "version": "1", "evidence_tier": "smoke",
        "hypothesis": "synthetic", "runtime": runtime, "executor": "work@1", "benchmark": "check@1",
        "design": {"kind": "ab", "arms": {"base": {"executor": None}, "work": {"params": {
            "seconds": seconds, "size": size, "extra": extra, "exit": exit_code}}}},
        "seeds": [1], "criteria": {"evaluator": evaluator, "metric": "accuracy", "compare": "work - base",
                                   "supported_if": ">= 0.5", "not_supported_if": "< 0.0"},
        "compute": {"max_seconds_per_run": max_seconds}})
    return {"specs": [executor, benchmark], "exp": exp}


def box_runtime(folder):
    return write_yaml(Path(folder) / "box/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "box", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "container", "image": IMAGE, "gpu_access": "none"}],
        "provides": ["python3"]})


def cached_runtime(folder, files):
    """Runtime cached@1 with one cache 'model' over files {relative path: bytes} (written to <folder>/model-src)."""
    source = Path(folder) / "model-src"
    for rel, data in files.items():
        (source / rel).parent.mkdir(parents=True, exist_ok=True)
        (source / rel).write_bytes(data)
    digest = "sha256:" + digest_of({rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()})
    (Path(folder) / "cached").mkdir(parents=True, exist_ok=True)
    (Path(folder) / "cached/empty.lock").write_text("# no packages\n")
    path = write_yaml(Path(folder) / "cached/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "cached", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "empty.lock"}],
        "provides": ["python3"], "caches": [{"name": "model", "ref": "synthetic", "digest": digest}]})
    return path, source


class LabCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="autolab-simple-")
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)

    def node(self, name="local", **extra):
        return {"name": name, "transport": "local", "accelerators": ["cpu"], "runtimes": ["host"],
                "root": str(self.tmp / f"node-{name}"), **extra}

    def lab(self, nodes=None, home="home", approval="owner"):
        pool = {"schema": "autolab.pool.v1", "name": "test", "version": "1", "nodes": nodes or [self.node()],
                "approval": {"default": approval}}
        path = write_yaml(self.tmp / f"pool-{home}.yaml", pool)
        return pipeline.Lab(self.tmp / home, path)

    def examples(self, lab):
        return pipeline.register(lab, EXAMPLE_SPECS)

    def run_exp(self, lab, exp, **options):
        options.setdefault("wait_interval", 0.1)
        options.setdefault("max_wait", 5)
        return pipeline.run_experiment(lab, exp, None, "owner", **options)

    @staticmethod
    def rows(lab, exp_id):
        return lab.ledger.runs_of(exp_id)


def dump(value):
    return json.dumps(value, indent=1, sort_keys=True, default=str)
