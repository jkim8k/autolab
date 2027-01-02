"""The 20 past defects (docs/design.md, counterexamples), each rebuilt as a test of the simple structure."""

import gc, hashlib, io, json, math, os, shutil, sqlite3, subprocess, sys, tarfile, tempfile, unittest, warnings
from pathlib import Path
from unittest import mock
import yaml

from autolab import digest as digest_mod, judge, mcp, node as node_rules, pipeline, runner, spec
from autolab.ledger import LedgerError
from fakes import fake_docker, fake_systemctl
from support import EX, IMAGE, IMAGE_ID, ROOT, LabCase, box_runtime, cached_runtime, dump, synthetic, wait_for, write_yaml

sys.path.insert(0, str(ROOT / "tools"))
import check_invariants  # noqa: E402

def copy_examples(tmp):
    target = Path(tmp) / "ex"
    shutil.copytree(EX, target)
    return target


class M0(LabCase):
    def test_M0_1_every_named_file_passes_one_path_check(self):
        lab, ex = self.lab(), copy_examples(self.tmp)
        lock = ex / "runtime/requirements.lock"
        lock.unlink()
        lock.symlink_to(EX / "runtime/requirements.lock")
        with self.assertRaises(spec.SpecError):
            pipeline.register(lab, [ex / "runtime/cpu-python.yaml"])
        bench = yaml.safe_load((ex / "linear/benchmark/benchmark.yaml").read_text())
        bench["evaluators"][0]["files"] = ["missing.py"]
        with self.assertRaises(spec.SpecError):
            pipeline.register(lab, [write_yaml(ex / "linear/benchmark/b2.yaml", bench)])
        ex_doc = yaml.safe_load((ex / "linear/executor/executor.yaml").read_text())
        ex_doc["files"] = ["fit.py", "../benchmark/score.py"]
        with self.assertRaises(spec.SpecError):
            pipeline.register(lab, [write_yaml(ex / "linear/executor/e2.yaml", ex_doc)])

    def test_M0_2_backup_holds_every_address_and_verify_catches_a_change(self):
        lab = self.lab()
        self.examples(lab)
        self.run_exp(lab, EX / "linear/exp-ab.yaml")
        manifest = pipeline.backup(lab, self.tmp / "backup")
        listed = {e["sha256"] for e in manifest["artifacts"]}
        for row in lab.ledger.rows("SELECT outputs FROM runs WHERE outputs IS NOT NULL"):
            self.assertLessEqual({f["sha256"] for f in row["outputs"]["files"]}, listed)
        for row in lab.ledger.rows("SELECT files FROM specs"):
            self.assertLessEqual({f["sha256"] for f in json.loads(row["files"])}, listed)
        self.assertTrue(pipeline.backup_verify(self.tmp / "backup")["ok"])
        next((self.tmp / "backup/artifacts/sha256").iterdir()).write_bytes(b"changed")
        self.assertFalse(pipeline.backup_verify(self.tmp / "backup")["ok"])

    def test_M0_3_nan_is_never_a_value(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "nan", evaluator="nan")
        pipeline.register(lab, fx["specs"])
        res = self.run_exp(lab, fx["exp"])
        self.assertEqual(res["verdict"], "inconclusive")
        nan = [r for r in self.rows(lab, res["exp_id"]) if r["evaluator"] == "nan"]
        self.assertTrue(all(r["official"] == "not_judged" and "metrics_rejected" in r["refusal"] for r in nan))
        doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text())
        doc["compute"]["max_seconds_per_run"] = math.nan
        with self.assertRaises(spec.SpecError):
            spec.validate(doc, "exp")
        (self.tmp / "nan.json").write_text(json.dumps(doc))
        with self.assertRaises(spec.SpecError):
            spec.load(self.tmp / "nan.json")

    def test_M0_4_design_params_reach_before_after_and_grid_slots(self):
        lab = self.lab()
        self.examples(lab)
        ba = spec.plan(lab.ledger, spec.load(EX / "threshold/exp-before-after.yaml"))
        self.assertEqual({c["params"]["rounds"] for c in ba["compositions"].values()}, {30})
        self.assertEqual({tuple(c["phases"]) for c in ba["compositions"].values()}, {("before", "after")})
        grid = spec.plan(lab.ledger, spec.load(EX / "threshold/exp-grid.yaml"))
        self.assertEqual(sorted({(s["arm"], grid["compositions"][s["composition_digest"]]["params"]["rounds"]) for s in grid["slots"]}), [("g1", 1), ("g2", 30)])

    def test_M0_5_arm_seconds_and_their_sum_are_limited(self):
        lab = self.lab()
        self.examples(lab)
        doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text())
        doc["limits"]["total_seconds"] = 100
        with self.assertRaises(spec.SpecError) as caught:
            spec.plan(lab.ledger, doc)
        self.assertIn("total_seconds", str(caught.exception))
        doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text())
        doc["design"]["arms"]["base"]["max_seconds_per_run"] = 120
        with self.assertRaises(spec.SpecError):
            spec.plan(lab.ledger, doc)

    def test_M0_6_duplicate_seeds_are_refused(self):
        lab = self.lab()
        self.examples(lab)
        doc = yaml.safe_load((EX / "linear/exp-ab.yaml").read_text())
        doc["seeds"] = [1, 1]
        with self.assertRaises(spec.SpecError):
            spec.plan(lab.ledger, doc)

    def test_M0_7_the_checker_holds_the_layer_order(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-inv-")
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        shutil.copytree(ROOT / "autolab", root / "autolab", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "tools/invariants", root / "tools/invariants")
        shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
        self.assertTrue(check_invariants.check(root)["ok"])
        with open(root / "autolab/ledger.py", "a") as h: h.write("\nfrom . import pipeline\n")
        self.assertEqual([k for k, v in check_invariants.check(root)["invariants"].items() if not v["ok"]], ["I3_import_direction"])


class M1(LabCase):
    def test_M1_1_a_refused_slot_makes_the_comparison_inconclusive(self):
        lab = self.lab()
        self.examples(lab)
        res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        exp, rows = lab.ledger.experiment(res["exp_id"]), self.rows(lab, res["exp_id"])
        target = next(r for r in rows if r["slot"] == "fit/1" and r["evaluator"] == "strict")
        target.update(state="refused", official="not_judged", metrics=None, refusal="no_placement: test")
        by_id = {r["run_id"]: r for r in rows}
        body = judge.compare(exp["plan"], res["exp_id"], rows, by_id, {r: True for r in by_id})
        self.assertEqual(body["verdict"], "inconclusive")
        self.assertIn("not_judged_slots", body["problems"][0])
        rows.remove(target)
        self.assertFalse(judge.compare(exp["plan"], res["exp_id"], rows, by_id, {r: True for r in by_id})["final"])

    def test_M1_2_a_changed_conclusion_or_run_verdict_is_detected(self):
        lab = self.lab()
        self.examples(lab)
        res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        db = sqlite3.connect(lab.ledger.path)
        body = db.execute("SELECT body FROM conclusions").fetchone()[0]
        db.execute("UPDATE conclusions SET body = ?", (body.replace('"supported"', '"not_supported"', 1),))
        db.commit()
        self.assertTrue(pipeline.status(lab, res["exp_id"])["conclusion"].startswith("tampered"))
        db.execute("UPDATE conclusions SET body = ?", (body,))
        db.execute("UPDATE runs SET official = 'failure' WHERE run_id = ?", (res["run_ids"][0],))
        db.commit()
        db.close()
        with self.assertRaises(LedgerError) as caught:
            lab.ledger.conclusion(res["exp_id"])
        self.assertEqual(caught.exception.reason, "conclusion_tampered")
        pipeline.backup(lab, self.tmp / "b")
        self.assertIn("conclusion", " ".join(pipeline.backup_verify(self.tmp / "b")["problems"]))

    def test_M1_3_mcp_refuses_wrong_types_and_nan_and_keeps_serving(self):
        lab = self.lab()
        server = mcp.Server(lab, "owner")
        reply = server._tool("exp_compare", {"exp_id": "x", "record_conclusion": "false"})
        self.assertTrue(reply["isError"] and "bad_arguments" in reply["content"][0]["text"])
        out = io.StringIO()
        lines = ['{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"exp_status","arguments":{"exp_id":"x","wait_seconds":NaN}}}',
                 '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"exp_status","arguments":{"exp_id":5}}}',
                 '{"jsonrpc":"2.0","id":3,"method":"ping"}']
        server.serve(io.StringIO("\n".join(lines) + "\n"), out)
        ans = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual((ans[0]["error"]["code"], ans[1]["result"]["isError"], ans[2]["result"]), (-32700, True, {}))
        self.assertEqual([e["detail"]["tool"] for e in lab.ledger.events() if e["kind"] == "call"], ["exp_compare", "exp_status"])

    def test_M1_4_cancel_during_a_failed_cleanup_leaves_the_run_residual_and_the_device_blocked(self):
        docker = fake_docker(self.tmp, images={IMAGE: {"Id": IMAGE_ID, "RepoDigests": [IMAGE], "Architecture": "amd64"}})
        lab = self.lab([self.node(runtimes=["container"], test_double={"docker": docker})])
        fx = synthetic(self.tmp / "m14", runtime="box@1", seconds=20)
        pipeline.register(lab, [box_runtime(self.tmp), *fx["specs"]])
        started = pipeline.start_background(lab, fx["exp"], None, "owner", actor="test", wait_interval=0.1)
        self.assertTrue(wait_for(lambda: any(r["stage"] == "exec" for r in lab.ledger.running()), 30))
        self.assertTrue(wait_for(lambda: any((self.tmp / "docker-state").glob("*.json")), 30))
        djson = self.tmp / "docker.json"
        def _set_rm_fails(flag):
            tmp_f = self.tmp / "docker.json.tmp"
            tmp_f.write_text(json.dumps({**json.loads(djson.read_text()), "rm_fails": flag}))
            os.replace(tmp_f, djson)
        _set_rm_fails(True)
        cancelled = pipeline.cancel(lab, started["exp_id"])
        self.assertTrue(cancelled["cleaned"][0]["remaining"], dump(cancelled))
        lab.threads[started["exp_id"]].join(90)
        exec_row = next(r for r in self.rows(lab, started["exp_id"]) if r["stage"] == "exec")
        self.assertEqual((exec_row["state"], exec_row["official"], pipeline.status(lab, started["exp_id"])["state"]), ("residual", "not_judged", "stopped"))
        res = self.run_exp(lab, synthetic(self.tmp / "m14b", runtime="box@1", name="after-residual")["exp"])
        refused = [r for r in self.rows(lab, res["exp_id"]) if r["state"] == "refused"]
        self.assertTrue(refused and all(r["refusal"].startswith("residual_present") for r in refused))
        _set_rm_fails(False)
        self.assertEqual(runner.clean(lab.pool["nodes"][0], exec_row["run_id"], "cpu0"), [])

    def test_M1_5_each_stage_is_placed_on_its_own_needs(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "m15")
        ex_doc, bm_doc = yaml.safe_load(fx["specs"][0].read_text()), yaml.safe_load(fx["specs"][1].read_text())
        ex_doc["requires"]["compute"], bm_doc["requires"]["compute"] = {"kind": "gpu", "min_vram_gb": 8}, {"kind": "cpu"}
        pipeline.register(lab, [write_yaml(fx["specs"][0], ex_doc), write_yaml(fx["specs"][1], bm_doc)])
        self.assertEqual(spec.plan(lab.ledger, spec.load(fx["exp"]))["needs"], {"exec:work@1": {"kind": "gpu", "min_vram_gb": 8}, "eval": {"kind": "cpu"}})
        prev = pipeline.plan(lab, fx["exp"])["placement"]
        self.assertEqual((prev["exec:work@1"]["refused"], prev["eval"]["binding"]["device"]), ("no_placement", "cpu0"))

    def test_M1_6_a_changed_node_root_reuses_by_the_controller_store_and_resends_inputs(self):
        lab = self.lab()
        self.examples(lab)
        self.run_exp(lab, EX / "linear/exp-ab.yaml")
        moved = self.lab([self.node(root=str(self.tmp / "node-moved"))], home="home")
        res = self.run_exp(moved, EX / "linear/exp-holdout.yaml")
        self.assertEqual(res["verdict"], "supported")
        for run_id in {r["input_run"] for r in self.rows(moved, res["exp_id"]) if r["input_run"]}:
            for item in moved.ledger.run(run_id)["outputs"]["files"]:
                self.assertTrue((self.tmp / "node-moved/store/sha256" / item["sha256"]).is_file())


class M2a(LabCase):
    def test_CE1_the_node_output_limit_is_the_one_value_in_the_binding(self):
        lab = self.lab()
        self.examples(lab)
        big = synthetic(self.tmp / "ce1", size=5 * 1024 * 1024)
        pipeline.register(lab, big["specs"])
        self.assertEqual(self.run_exp(lab, big["exp"])["verdict"], "supported")
        capped = self.lab([self.node(max_output_bytes=1024 * 1024)], home="capped")
        self.examples(capped)
        pipeline.register(capped, big["specs"])
        res = self.run_exp(capped, big["exp"])
        exec_row = next(r for r in self.rows(capped, res["exp_id"]) if r["stage"] == "exec")
        self.assertEqual((exec_row["collection"], res["verdict"]), ("partial", "inconclusive"))
        self.assertIn("outputs_too_large", exec_row["refusal"])

    def test_CE2_an_interrupted_put_leaves_nothing_and_the_next_put_works(self):
        lab = self.lab()
        node, data = lab.pool["nodes"][0], b"y" * 100000
        h = lab.store.put_bytes(data)
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w|") as archive:
            info = tarfile.TarInfo(h)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        proc = subprocess.run(runner.argv(node), input=json.dumps({**runner.base(node), "op": "put"}).encode() + b"\n" + stream.getvalue()[:5000], capture_output=True)
        self.assertFalse(json.loads(proc.stdout.splitlines()[-1])["ok"])
        self.assertEqual(list((Path(node["root"]) / "store/tmp").iterdir()), [])
        self.assertEqual(runner.push(node, lab.store, [{"sha256": h, "size": len(data)}]), [h])
        self.assertTrue((Path(node["root"]) / "store/sha256" / h).is_file())

    def test_CE3_quiet_is_checked_on_the_node_right_before_launch(self):
        systemctl, state = fake_systemctl(self.tmp, "lab-ops.service")
        lab = self.lab([self.node(require_quiet={"units": ["lab-ops*"]}, test_double={"systemctl": systemctl})])
        self.examples(lab)
        self.assertIn("binding", pipeline.plan(lab, EX / "linear/exp-ab.yaml")["placement"]["eval"])
        started = pipeline.start_background(lab, EX / "linear/exp-ab.yaml", None, "owner", actor="test", wait_interval=0.1, max_wait=60)
        self.assertTrue(wait_for(lambda: any(e["kind"] == "waiting" for e in lab.ledger.events())))
        self.assertEqual(self.rows(lab, started["exp_id"]), [])
        self.assertIn("lab-ops.service", next(e for e in lab.ledger.events() if e["kind"] == "waiting")["detail"]["reason"])
        state.write_text("")
        lab.threads[started["exp_id"]].join(60)
        rows = self.rows(lab, started["exp_id"])
        self.assertTrue(rows and all(r["state"] == "ended" and r["tier"] == "test_double" for r in rows))
        state.write_text("fail")
        failing = self.lab([self.node(require_quiet={"units": ["lab-ops*"]}, test_double={"systemctl": systemctl})], home="failing")
        self.examples(failing)
        res = self.run_exp(failing, EX / "linear/exp-ab.yaml")
        self.assertTrue(all(r["refusal"].startswith("quiet_check_failed") for r in self.rows(failing, res["exp_id"])))

    def _cached(self):
        rt, src = cached_runtime(self.tmp, {"weights.bin": b"w" * 1000, "conf/config.json": b"{}"})
        lab, fx = self.lab([self.node(cache_root=str(self.tmp / "cache"))]), synthetic(self.tmp / "ce4", runtime="cached@1")
        pipeline.register(lab, [rt, *fx["specs"]])
        return lab, fx, src

    def test_CE4_a_forged_cache_record_or_a_symlinked_file_is_a_pin_mismatch_at_launch(self):
        lab, fx, src = self._cached()
        self.assertEqual(pipeline.plan(lab, fx["exp"])["placement"]["eval"]["refused"], "no_placement")
        pipeline.provision_cache(lab, "cached@1", "model", "local", src)
        self.assertEqual(self.run_exp(lab, fx["exp"])["verdict"], "supported")
        folder = next((self.tmp / "cache/caches").glob("model@*"))
        weights = folder / "weights.bin"
        weights.unlink()
        weights.symlink_to(src / "weights.bin")
        res = self.run_exp(lab, synthetic(self.tmp / "ce4b", runtime="cached@1", name="symlinked", size=17)["exp"])
        self.assertTrue(all("pin_mismatch" in r["refusal"] for r in self.rows(lab, res["exp_id"])))
        weights.unlink()
        shutil.copyfile(src / "weights.bin", weights)
        rec = folder / "autolab-cache.json"
        self.assertEqual(rec.stat().st_mode & 0o777, 0o444)
        rec.chmod(0o644)
        doc = json.loads(rec.read_text())
        doc["files"]["weights.bin"]["sha256"] = "0" * 64
        rec.write_text(json.dumps(doc))
        res2 = self.run_exp(lab, synthetic(self.tmp / "ce4c", runtime="cached@1", name="forged", size=18)["exp"])
        self.assertTrue(all("pin_mismatch" in r["refusal"] for r in self.rows(lab, res2["exp_id"])))

    def test_CE5_cache_files_are_streamed_and_a_venv_of_another_python_conflicts(self):
        lab, _, src = self._cached()
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")):
            self.assertTrue(pipeline.provision_cache(lab, "cached@1", "model", "local", src)["ok"])
        lock = b"# none\nexample==1.0 --hash=sha256:" + b"0" * 64 + b"\n"
        h = hashlib.sha256(lock).hexdigest()
        vdir = self.tmp / "cache/venvs" / h
        vdir.mkdir(parents=True)
        (vdir / "autolab-venv.json").write_text(json.dumps({"lock_sha256": h, "python_version": "3.9"}))
        self.assertIn("venv_conflict", runner.provision_venv(lab.pool["nodes"][0], lock, h, "3.10", 60)["refused"])


class B1(LabCase):
    def test_B1_1_unsafe_cache_names_are_reported_before_the_digest_check(self):
        rt, src = cached_runtime(self.tmp, {"weights.bin": b"w"})
        (src / ".gitattributes").write_text("*.bin filter=lfs\n")
        lab = self.lab([self.node(cache_root=str(self.tmp / "cache"))])
        pipeline.register(lab, [rt])
        with self.assertRaises(pipeline.PipelineError) as caught:
            pipeline.provision_cache(lab, "cached@1", "model", "local", src)
        self.assertEqual((caught.exception.reason, caught.exception.detail["names"]), ("unsafe_name", [".gitattributes"]))

    def test_B1_2_token_is_a_word_and_a_tokenizer_passes_as_an_input(self):
        for name in ("tokenizer.json", "tokenizer_config.json", "added_tokens.json", "special_tokens_map.json",
                     "model.safetensors", "config.json", "generation_config.json", "vocab.json", "merges.txt"):
            node_rules.check_name(name)
        for name in (".env", "id_rsa", "server.pem", "x.key", "cert.p12", "a.pfx", "credentials.json",
                     "my-secret.txt", "token", "hf_token", "access-token.json", ".netrc"):
            with self.subTest(name), self.assertRaises(node_rules.Refused):
                node_rules.check_name(name)
        lab = self.lab()
        node = lab.pool["nodes"][0]
        files = {n: {"sha256": lab.store.put_bytes(d), "size": len(d)} for n, d in (("e.py", b"print(1)"), ("inputs/checkpoint/tokenizer.json", b"{}"))}
        runner.push(node, lab.store, files.values())
        self.assertTrue(runner.call(node, "prepare", run="b12", files=files, entry="e.py", limits={"max_input_bytes": 1 << 20, "max_output_bytes": 1 << 20})["ok"])


class PaAuditCand1(LabCase):
    def test_reads_do_not_wait_for_a_writer(self):
        lab = self.lab()
        self.examples(lab)
        w = sqlite3.connect(lab.ledger.path, timeout=0.5)
        w.execute("BEGIN IMMEDIATE")
        try:
            self.assertEqual(lab.ledger.rows("SELECT * FROM experiments"), [])
            self.assertTrue(lab.ledger.spec("runtime:cpu-python@1"))
        finally:
            w.execute("ROLLBACK")
            w.close()

    def test_an_end_without_a_started_line_is_a_new_final_row(self):
        lab = self.lab()
        self.examples(lab)
        ended = {"state": "residual", "refusal": "no answer from the node; remaining ['clean failed']", "started": False}
        with mock.patch.object(runner, "run_stage", lambda *a, **k: ended):
            res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        rows = self.rows(lab, res["exp_id"])
        self.assertTrue(rows and all(r["state"] == "residual" and r["launch"] == "crashed" and r["official"] == "not_judged" for r in rows))
        self.assertEqual(res["verdict"], "inconclusive")

    def test_a_handed_in_exp_lock_is_released_when_the_run_fails_early(self):
        lab = self.lab()
        self.examples(lab)
        lock = lab.ledger.exp_lock("handed-in")
        with self.assertRaises(pipeline.PipelineError) as caught:
            pipeline.run_experiment(lab, EX / "linear/exp-ab.yaml", "0" * 64, "owner", lock=lock)
        self.assertEqual(caught.exception.reason, "plan_digest_mismatch")
        lab.ledger.exp_lock("handed-in").release()

    def test_mcp_calls_record_the_arguments_digest_only(self):
        lab = self.lab()
        args = {"exp_id": "secret-looking-name", "wait_seconds": 0}
        mcp.Server(lab, "owner")._tool("exp_status", args)
        call = next(e for e in lab.ledger.events() if e["kind"] == "call")
        self.assertNotIn("arguments", call["detail"])
        self.assertEqual(call["detail"]["arguments_digest"], digest_mod.digest_of(args))
        self.assertNotIn("secret-looking-name", json.dumps(lab.ledger.rows("SELECT * FROM events")))

    def test_executor_files_may_not_use_reserved_job_names(self):
        lab, ex = self.lab(), copy_examples(self.tmp)
        (ex / "linear/executor/autolab-config.json").write_text("{}")
        doc = yaml.safe_load((ex / "linear/executor/executor.yaml").read_text())
        doc["files"] = ["fit.py", "autolab-config.json"]
        with self.assertRaises(spec.SpecError):
            pipeline.register(lab, [write_yaml(ex / "linear/executor/e3.yaml", doc)])


class PaAuditCand2(LabCase):
    def test_a_failed_exec_ends_a_before_after_experiment_inconclusive(self):
        lab = self.lab()
        self.examples(lab)
        fx = synthetic(self.tmp / "ba", exit_code=3)
        pipeline.register(lab, fx["specs"])
        doc = yaml.safe_load(fx["exp"].read_text())
        doc.update(name="work-before-after", design={"kind": "before_after", "params": {"exit": 3}})
        doc["criteria"]["compare"] = "after - before"
        res = self.run_exp(lab, write_yaml(self.tmp / "ba/exp-ba.yaml", doc))
        self.assertEqual((res["verdict"], res["final"], res["recorded"]), ("inconclusive", True, True))
        for phase in ("before", "after"):
            self.assertTrue(res["arms"][phase]["not_judged"]["1"].startswith("exec_failed"))
        self.assertFalse([r for r in self.rows(lab, res["exp_id"]) if r["stage"] == "eval"])


class S4Attempt1(LabCase):
    def test_the_quiet_check_reaches_the_user_bus(self):
        script = self.tmp / "systemctl"
        script.write_text("#!/bin/sh\n[ -n \"$XDG_RUNTIME_DIR\" ] || { echo 'Failed to connect to bus' >&2; exit 1; }\n")
        script.chmod(0o755)
        rt = f"/run/user/{os.getuid()}"
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": rt if os.path.isdir(rt) else str(self.tmp)}):
            self.assertEqual(node_rules.quiet_units({"systemctl": str(script)}, ["lab-ops*"]), [])
        env = {k: v for k, v in os.environ.items() if k not in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
        with mock.patch.dict(os.environ, env, clear=True):
            if os.path.isdir(rt):
                self.assertEqual(node_rules.quiet_units({"systemctl": str(script)}, ["lab-ops*"]), [])

    @unittest.skipUnless(shutil.which("systemctl") and os.path.isdir(f"/run/user/{os.getuid()}"), "no user systemd")
    def test_the_real_systemctl_answers(self):
        self.assertIsInstance(node_rules.quiet_units({}, ["autolab-no-such-unit*"]), list)

    def test_a_refused_eval_reports_its_refusal_not_an_audit_failure(self):
        lab = self.lab()
        self.examples(lab)
        with mock.patch.object(runner, "run_stage", lambda *a, **k: {"state": "refused", "refusal": "quiet_check_failed: systemctl exit 1", "started": False}):
            res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
        reasons = [r for arm in res["arms"].values() for r in arm["not_judged"].values()]
        self.assertTrue(reasons and all("quiet_check_failed" in r for r in reasons))
        self.assertNotIn("integrity_failed", json.dumps(res))


class NodeCallsClosePipes(LabCase):
    def test_a_whole_experiment_leaves_no_resource_warning(self):
        caught, hook = [], sys.unraisablehook
        sys.unraisablehook = lambda r: caught.append(repr(r.exc_value))
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", ResourceWarning)
                lab = self.lab()
                self.examples(lab)
                res = self.run_exp(lab, EX / "linear/exp-ab.yaml")
                pipeline.status(lab, res["exp_id"])
                del lab
                gc.collect()
        finally:
            sys.unraisablehook = hook
        self.assertEqual((res["verdict"], [c for c in caught if "ResourceWarning" in c]), ("supported", []))


if __name__ == "__main__":
    unittest.main()
