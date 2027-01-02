"""Shared fixtures: temporary homes/pools, examples, synthetic specs, wheel/HTTP/MCP/PhysLab helpers."""

import atexit, base64, hashlib, importlib.util, json, re, subprocess, sys, tempfile, threading, time, unittest, venv, zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
import yaml
from autolab import pipeline
from autolab.digest import digest_of

ROOT = Path(__file__).resolve().parents[1]
AUTOLAB_ROOT = Path(pipeline.__file__).resolve().parents[1]
EX = ROOT / "examples"
EXAMPLE_SPECS = [EX / "runtime/cpu-python.yaml", EX / "linear/executor/executor.yaml", EX / "linear/benchmark/benchmark.yaml",
                 EX / "linear/holdout/benchmark.yaml", EX / "threshold/executor/executor.yaml", EX / "threshold/benchmark/benchmark.yaml"]
IMAGE, IMAGE_ID = "example/box@sha256:" + "a" * 64, "sha256:" + "b" * 64
WORK = (b'import json, os, time\nfrom pathlib import Path\n'
        b'config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())\n'
        b'out = Path(os.environ["AUTOLAB_OUTPUT"])\n(out / "started").write_text("1")\n'
        b'time.sleep(config["params"]["seconds"])\n(out / "blob.bin").write_bytes(b"x" * config["params"]["size"])\n'
        b'for name in config["params"]["extra"].split(","):\n    if name: (out / name).write_text("extra")\n'
        b'raise SystemExit(config["params"]["exit"])\n')
SCORE = (b'import json, os\nfrom pathlib import Path\n'
         b'config = json.loads(Path(os.environ["AUTOLAB_CONFIG"]).read_text())\n'
         b'job = Path(os.environ["AUTOLAB_CONFIG"]).parent\n'
         b'value = 1.0 if config["inputs"] and (job / config["inputs"] / "blob.bin").is_file() else 0.0\n'
         b'text = json.dumps({"schema": "autolab.metrics.v1", "primary": {"name": "accuracy", "value": value}, "n": 1})\n'
         b'if config["evaluator"] == "nan": text = text.replace(str(value), "NaN")\n'
         b'Path(os.environ["AUTOLAB_OUTPUT"], "metrics.json").write_text(text)\n')
_JOB_PY_CACHE = {}

def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def dump(value): return json.dumps(value, indent=1, sort_keys=True, default=str)

def write_yaml(path, document):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path

def wait_for(predicate, seconds=30, step=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate(): return True
        time.sleep(step)
    return False

def load_mod(name, path, register=False):
    sp = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(sp)
    if register: sys.modules[name] = mod
    sp.loader.exec_module(mod)
    return mod

def local_node(root, name="local", python=None, **extra):
    node = {"name": name, "transport": "local", "accelerators": ["cpu"], "runtimes": ["host"], "root": str(root), **extra}
    if python: node["python"] = str(python)
    return node

def pool_doc(name, nodes, approval="owner"):
    return {"schema": "autolab.pool.v1", "name": name, "version": "1", "nodes": list(nodes), "approval": {"default": approval}}

def job_python():
    if "py" in _JOB_PY_CACHE: return _JOB_PY_CACHE["py"]
    chk = subprocess.run([sys.executable, "-I", "-B", "-c", "import yaml, autolab, autolab_p"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if chk.returncode == 0:
        _JOB_PY_CACHE["py"] = sys.executable
        return sys.executable
    tmp = tempfile.TemporaryDirectory(prefix="autolab-jobpy-")
    atexit.register(tmp.cleanup)
    vdir = Path(tmp.name) / "venv"
    venv.create(vdir, system_site_packages=True, with_pip=False, symlinks=True)
    sp = vdir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    sp.mkdir(parents=True, exist_ok=True)
    (sp / "autolab_dev.pth").write_text(f"{ROOT}\n{AUTOLAB_ROOT}\n{Path(yaml.__file__).resolve().parents[1]}\n", encoding="utf-8")
    _JOB_PY_CACHE.update(tmp=tmp, py=str(vdir / "bin/python"))
    return _JOB_PY_CACHE["py"]

def build_wheel(dest_dir, pkg_dirs, dist_name, version, *, entry_points=""):
    wname = dist_name.replace("-", "_")
    wpath, dinfo, entries = Path(dest_dir) / f"{wname}-{version}-py3-none-any.whl", f"{wname}-{version}.dist-info", []
    for pkg_name, pkg_dir in pkg_dirs.items():
        pkg_dir = Path(pkg_dir)
        for p in sorted(pkg_dir.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo", ".so"):
                entries.append((f"{pkg_name}/{p.relative_to(pkg_dir).as_posix()}", p.read_bytes()))
    entries += [(f"{dinfo}/METADATA", f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: {version}\n".encode()),
                (f"{dinfo}/WHEEL", b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")]
    if entry_points: entries.append((f"{dinfo}/entry_points.txt", entry_points.encode()))
    recs = []
    with zipfile.ZipFile(wpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc, data in entries:
            zf.writestr(arc, data)
            dg = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            recs.append(f"{arc},sha256={dg},{len(data)}")
        zf.writestr(f"{dinfo}/RECORD", ("\n".join([*recs, f"{dinfo}/RECORD,,"]) + "\n").encode())
    return wpath

def build_unified_wheel(dest_dir, version=None):
    ver = version or re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    ep = ("[console_scripts]\nautolab = autolab.cli:main\nautolab-mcp = autolab.mcp:main\n"
          "autolab-p = autolab_p.cli:main\nautolab-p-mcp = autolab_p.mcp:main\n"
          "autolab-chimera = autolab_chimera.cli:main\nautolab-chimera-mcp = autolab_chimera.mcp:main\n")
    pkgs = {"autolab": ROOT / "autolab", "autolab_p": ROOT / "autolab_p"}
    if (ROOT / "autolab_chimera").is_dir():
        pkgs["autolab_chimera"] = ROOT / "autolab_chimera"
    return build_wheel(dest_dir, pkgs, "autolab", ver, entry_points=ep)

def mcp_call(server, tool, arguments=None):
    res = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": tool, "arguments": arguments or {}}})["result"]
    return res["isError"], json.loads(res["content"][0]["text"])

def serve_http(case, handler_cls):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    httpd.daemon_threads = True
    thr = threading.Thread(target=httpd.serve_forever, daemon=True)
    thr.start()
    case.addCleanup(lambda: (httpd.shutdown(), httpd.server_close(), thr.join(5)))
    return httpd.server_address[1]

def synthetic(folder, *, runtime="cpu-python@1", seconds=0, size=16, extra="", exit_code=0, max_seconds=60,
              evaluator="plain", name="work-vs-base", output_cap=None):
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
        "evaluators": [{"name": "plain", "entry": "score.py", "version": "1"}, {"name": "nan", "entry": "score.py", "version": "1"}],
        "requires": {"runtime_provides": ["python3"]}, "metrics": {"primary": {"name": "accuracy", "higher_is_better": True}}})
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
        d = tempfile.TemporaryDirectory(prefix="autolab-simple-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
    def node(self, name="local", root=None, **extra): return local_node(root or (self.tmp / f"node-{name}"), name, **extra)
    def lab(self, nodes=None, home="home", approval="owner"):
        return pipeline.Lab(self.tmp / home, write_yaml(self.tmp / f"pool-{home}.yaml", pool_doc("test", nodes or [self.node()], approval)))
    def examples(self, lab): return pipeline.register(lab, EXAMPLE_SPECS)
    def run_exp(self, lab, exp, **options):
        return pipeline.run_experiment(lab, exp, None, "owner", **{**{"wait_interval": 0.1, "max_wait": 5}, **options})
    @staticmethod
    def rows(lab, exp_id): return lab.ledger.runs_of(exp_id)

class PhysCase(unittest.TestCase):
    use_job_python = False
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-phys-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.home = self.tmp / "home"
        self.pool, self.lab = self.make_phys_lab("home")
    def make_phys_lab(self, name="home", nodes=("local",), *, with_cache=True):
        from autolab_p import pipeline as p_pipe
        py = job_python() if self.use_job_python else sys.executable
        ns = [local_node(self.tmp / f"node-{name}-{n}", n, py, **({"cache_root": str(self.tmp / f"cache-{name}")} if with_cache else {})) for n in nodes]
        pool = write_yaml(self.tmp / f"pool-{name}.yaml", pool_doc(f"pool-{name}", ns))
        return pool, p_pipe.PhysLab(self.tmp / name, pool)
