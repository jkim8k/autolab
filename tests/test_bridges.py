"""Tests for operator-approved local Unix domain socket bridges (spec 1.3, pool 1.3, runner 1.4, node 1.4)."""

import json, socket, tempfile, threading, unittest
from pathlib import Path

from autolab import node as node_mod, pipeline, spec
from autolab.store import file_sha256
from support import ROOT, local_node, pool_doc, write_yaml

def _start_echo(sock_path):
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)
    srv.settimeout(0.2)
    stop, calls = threading.Event(), []
    def _serve():
        while not stop.is_set():
            try: conn, _ = srv.accept()
            except socket.timeout: continue
            except OSError: break
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk: break
                    data += chunk
                if data:
                    req = json.loads(data.decode("utf-8"))
                    calls.append(req)
                    conn.sendall((json.dumps({"ok": True, "echo": req.get("ping"), "score": 0.875}) + "\n").encode("utf-8"))
    thr = threading.Thread(target=_serve, daemon=True)
    thr.start()
    return calls, lambda: (stop.set(), srv.close(), thr.join(timeout=2.0))


class BridgeTests(unittest.TestCase):
    def _make_specs(self, base, *, bridges=("inference",)):
        ed, bd = base / "exec", base / "bench"
        ed.mkdir(parents=True)
        (bd / "data").mkdir(parents=True)
        (ed / "run.py").write_text(
            "import json, os, socket\nfrom pathlib import Path\n"
            "with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:\n"
            "    s.connect(os.environ['AUTOLAB_BRIDGE_INFERENCE'])\n    s.sendall(b'{\"ping\":\"hello\"}\\n')\n    raw = b''\n"
            "    while not raw.endswith(b'\\n'):\n        c = s.recv(4096)\n        if not c: break\n        raw += c\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'bridge_reply.json').write_text(json.dumps(json.loads(raw.decode('utf-8'))), encoding='utf-8')\n", encoding="utf-8")
        ex = write_yaml(ed / "executor.yaml", {"schema": "autolab.executor.v1", "name": "bridge-client", "version": "1",
            "evidence_tier": "smoke", "entry": "run.py", "files": ["run.py"], "requires": {"compute": {"kind": "cpu"}, "bridges": list(bridges)},
            "outputs": [{"name": "bridge_reply.json", "kind": "file", "required": True}]})
        (bd / "data/case.json").write_text('{"id": 1}\n', encoding="utf-8")
        (bd / "eval.py").write_text(
            "import json, os\nfrom pathlib import Path\nassert 'AUTOLAB_BRIDGE_INFERENCE' not in os.environ\n"
            "r = json.loads(Path('inputs/bridge_reply.json').read_text(encoding='utf-8'))\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'metrics.json').write_text(json.dumps({'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': float(r['score'])}, 'n': 1}), encoding='utf-8')\n", encoding="utf-8")
        bm = write_yaml(bd / "benchmark.yaml", {"schema": "autolab.benchmark.v1", "name": "bridge-bench", "version": "1", "evidence_tier": "smoke",
            "data": {"files": ["data/case.json"], "digest": spec.data_digest([{"path": "data/case.json", "sha256": file_sha256(bd / "data/case.json")}])},
            "evaluators": [{"name": "check", "entry": "eval.py", "version": "1"}], "metrics": {"primary": {"name": "score", "higher_is_better": True}},
            "requires": {"compute": {"kind": "cpu"}}})
        return ex, bm

    def test_schema_validation_for_bridges(self):
        spec.validate(pool_doc("local-test", [local_node("/tmp/node-root", allow_bridges={"inference": {"socket": "/tmp/infer.sock"}})]), "pool")
        for bad in (pool_doc("local-test", [local_node("/tmp/node-root", allow_bridges={"BAD/NAME": {"socket": "/tmp/infer.sock"}})]),
                    pool_doc("local-test", [local_node("/tmp/node-root", allow_bridges={"inference": {"socket": "relative.sock"}})])):
            with self.assertRaises(spec.SpecError): spec.validate(bad, "pool")
        with self.assertRaises(spec.SpecError):
            spec.validate({"schema": "autolab.executor.v1", "name": "e", "version": "1", "entry": "a.py", "files": ["a.py"], "requires": {"bridges": ["/abs/path.sock"]}}, "executor")

    def test_missing_bridge_refuses_placement_and_non_socket_refuses_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ex, bm = self._make_specs(root / "specs")
            mods = {"runtime": "cpu-python@1", "executor": "bridge-client@1", "benchmark": "bridge-bench@1"}
            lab = pipeline.Lab(root / "home-no", pool_doc("local-test", [local_node(root / "node-no")]))
            pipeline.register(lab, [ROOT / "examples/runtime/cpu-python.yaml", ex, bm])
            ep = pipeline.plan(lab, modules=mods, options={"name": "b-miss", "design": "single", "seeds": [0], "tier": "smoke"})["placement"]["exec:bridge-client@1"]
            self.assertEqual(ep["refused"], "no_placement")
            self.assertTrue(any("missing_bridge" in r["reason"] for r in ep["reasons"]))
            reg_file = root / "not_a_socket.sock"
            reg_file.write_text("plain file", encoding="utf-8")
            lab2 = pipeline.Lab(root / "home-bad", pool_doc("local-test", [local_node(root / "node-bad", allow_bridges={"inference": {"socket": str(reg_file)}})]))
            pipeline.register(lab2, [ROOT / "examples/runtime/cpu-python.yaml", ex, bm])
            opts = {"name": "b-file", "design": "single", "seeds": [0], "tier": "smoke"}
            p2 = pipeline.plan(lab2, modules=mods, options=opts)
            self.assertEqual(p2["placement"]["exec:bridge-client@1"]["binding"]["bridges"], ["inference"])
            res = pipeline.run_experiment(lab2, None, p2["plan_digest"], "owner", modules=mods, options=opts)
            self.assertEqual(res["verdict"], "inconclusive")
            self.assertTrue(any("bridge_unavailable" in (r.get("refusal") or "") for r in lab2.ledger.runs_of(p2["exp_id"])))

    def test_host_uds_roundtrip_and_container_argv_keeps_network_none(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            root, sock = Path(td), Path(td) / "infer.sock"
            calls, close_srv = _start_echo(sock)
            try:
                ex, bm = self._make_specs(root / "specs")
                lab = pipeline.Lab(root / "home", pool_doc("local-test", [local_node(root / "node", allow_bridges={"inference": {"socket": str(sock)}})]))
                pipeline.register(lab, [ROOT / "examples/runtime/cpu-python.yaml", ex, bm])
                mods, opts = {"runtime": "cpu-python@1", "executor": "bridge-client@1", "benchmark": "bridge-bench@1"}, {"name": "b-ok", "design": "single", "seeds": [0], "tier": "smoke"}
                pl = pipeline.plan(lab, modules=mods, options=opts)
                con = pipeline.run_experiment(lab, None, pl["plan_digest"], "owner", modules=mods, options=opts)
                self.assertEqual((con["verdict"], len(calls), calls[0]["ping"]), ("measured", 1, "hello"))
                self.assertAlmostEqual(con["arms"]["run"]["mean"], 0.875)
                runs = lab.ledger.runs_of(pl["exp_id"])
                self.assertEqual(next(r for r in runs if r["stage"] == "exec")["environment"].get("bridges"), ["inference"])
                self.assertNotIn("bridges", next(r for r in runs if r["stage"] == "eval")["environment"] or {})
                argv, _ = node_mod.command(
                    {"runtime": "container", "docker": "docker", "run": "r1", "device": "cpu0", "max_seconds": 30,
                     "entry": "run.py", "image_id": "sha256:" + "0" * 64, "gpu_access": "none"},
                    root / "run", "/usr/bin/python3", {}, {"inference": str(sock)},
                    {"AUTOLAB_CONFIG": "autolab-config.json", "AUTOLAB_SEED": "0"})
                self.assertEqual(argv[argv.index("--network") + 1], "none")
                for tok in ("--cap-drop", "no-new-privileges", f"{sock}:/autolab/bridges/inference.sock", "AUTOLAB_BRIDGE_INFERENCE=/autolab/bridges/inference.sock"):
                    self.assertIn(tok, argv)
            finally:
                close_srv()


if __name__ == "__main__":
    unittest.main()
