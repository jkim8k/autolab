"""Wave P1 targeted regression suite covering all 38 PART A audit findings (P0 2 + Core 23 + Physical/Tutorials 13)."""

from __future__ import annotations

import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from autolab import (
    envelope as core_envelope,
    ledger as core_ledger,
    mcp as core_mcp,
    metrics_index,
    node as core_node,
    ops as core_ops,
    pipeline as core_pipeline,
    pool as core_pool,
    runner as core_runner,
    spec as core_spec,
    store as core_store,
)
from autolab_p import (
    agent,
    agent_backends,
    agent_loop,
    agent_sandbox,
    certification,
    env as env_module,
    mcp as phys_mcp,
    migration,
    pipeline,
    problems,
    project_import,
    safety,
    templates,
    verifier,
)
from autolab_p.agent_backends import AutoModeError, BackendSpec
from support import ROOT, job_python, local_node, pool_doc, write_yaml
from test_v082_wave_r5 import _make_scope_workspace


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WaveP1AuditTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="autolab-wp1-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.node_dir = self.tmp / "node"
        self.pool_p = write_yaml(
            self.home / "pool.yaml",
            pool_doc("wp1-pool", [local_node(self.node_dir, python=job_python())]),
        )

    def lab(self) -> pipeline.PhysLab:
        return pipeline.PhysLab(self.home, self.pool_p)

    # ── P0-1: Benchmark 01 score.py SystemExit(0) + stdout spoof + os._exit(0) ──
    def test_p1_p0_1_swe_score_blocks_system_exit_and_stdout_spoof(self):
        score_mod = _load_module(
            "swe_score_wp1", ROOT / "tutorials/benchmarks/01-swe-agent-harness/benchmark/score.py",
        )
        ok_sys, err_sys = score_mod._run_code_test(
            'print(\'{"ok": true, "error": null}\'); raise SystemExit(0)',
            "assert False, 'must never pass'",
        )
        self.assertFalse(ok_sys)
        self.assertIn("SystemExit", str(err_sys))

        ok_exit, err_exit = score_mod._run_code_test(
            'import os; print(\'{"ok": true, "error": null}\'); os._exit(0)',
            "assert False, 'must never pass'",
        )
        self.assertFalse(ok_exit)
        self.assertTrue(
            "MissingVerdict" in str(err_exit) or "blocked import: os" in str(err_exit),
            err_exit,
        )

        ok_good, err_good = score_mod._run_code_test("def add(a, b): return a + b", "assert add(2, 3) == 5")
        self.assertTrue(ok_good)
        self.assertIsNone(err_good)

    # ── P0-2: MCP message_trace & results_import EV-01 certification firewall ──
    def test_p1_p0_2_mcp_message_trace_and_results_import_cert_firewall(self):
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="p0cert")
        pipeline.register(lab, specs)
        prob = pipeline.create_problem(lab, "Cert P0", "Test", problem_id="p-p0cert", workspace_dir=ws)
        pid = prob["problem_id"]
        pl = pipeline.core_plan(lab, exp_p)
        d0 = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
        pipeline.attach_experiment_to_problem(lab, pid, d0["exp_id"])
        st = agent_sandbox.stage_candidate(ws, param_updates={"gain": 2.0}, hypothesis="v2")
        out = agent_loop.run_candidate(lab, st, pid, lang="en")
        cert = certification.certify_candidate(lab, pid, pin=out.new_pin, baseline_pin="p0cert-exec@1")
        cert_msg_id = cert["msg_id"]
        cert_id = cert["cert_id"]

        # Human verify_message_chain still sees the certification envelope
        human_tr = pipeline.verify_message_chain(lab.home, pid)
        self.assertTrue(any(m.get("kind") == "certification" for m in human_tr["messages"]))

        # Agent MCP message_trace strips certification envelopes & blocks direct cert lookups
        srv = phys_mcp.Server(lab, "agent")
        res_tr = srv._tool("message_trace", {"target": pid})
        self.assertFalse(res_tr["isError"])
        tr_doc = json.loads(res_tr["content"][0]["text"])
        self.assertFalse(any(m.get("kind") == "certification" for m in tr_doc["messages"]))

        for bad_target in (cert_msg_id, cert_id, cert["exp_id"]):
            r_bad = srv._tool("message_trace", {"target": bad_target})
            self.assertTrue(r_bad["isError"], bad_target)
            self.assertIn("private_split_forbidden", r_bad["content"][0]["text"])

        # results_import rejects <home>/certifications and <home>/artifacts (direct & symlink)
        cert_file = next((lab.home / "certifications").glob("*.json"))
        art_file = next((lab.home / "artifacts" / "sha256").iterdir())
        good_json = self.tmp / "base.json"
        good_json.write_text(json.dumps({"acc": 0.5}), encoding="utf-8")
        sym_cert = self.tmp / "sneaky.json"
        sym_cert.symlink_to(cert_file)
        for bad_path in (cert_file, sym_cert, art_file):
            r_imp = srv._tool(
                "results_import",
                {"problem_id": "p-imp-block", "baseline_path": str(good_json), "candidate_path": str(bad_path)},
            )
            self.assertTrue(r_imp["isError"], bad_path)
            self.assertIn("private_split_forbidden", r_imp["content"][0]["text"])
            with self.assertRaises(project_import.ProjectError) as cm:
                project_import.import_results(
                    lab, problem_id="p-imp-block", baseline_path=good_json, candidate_path=bad_path,
                )
            self.assertEqual(cm.exception.reason, "private_split_forbidden")

    # ── Core P1: spec, store, node, ledger, runner ──
    def test_core_p1_spec_store_node_ledger_runner(self):
        # C-P1-1: wildcard register blocks .env, *.key, id_rsa, unsafe names, depth > 8
        st = core_store.Store(self.tmp / "cas")
        for label, bad_rel in (
            ("dotenv", ".env"),
            ("keyfile", "secret.key"),
            ("sshkey", "id_rsa"),
            ("deep", "/".join([f"d{i}" for i in range(9)]) + "/x.py"),
        ):
            d = self.tmp / f"ex-{label}"
            (d / bad_rel).parent.mkdir(parents=True, exist_ok=True)
            (d / bad_rel).write_text("x=1\n", encoding="utf-8")
            (d / "run.py").write_text("print(1)\n", encoding="utf-8")
            ep = write_yaml(d / "executor.yaml", {
                "schema": "autolab.executor.v1", "name": f"ex-{label}", "version": "1",
                "entry": "run.py", "files": ["**/*"],
                "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
                "outputs": [{"name": "out.json", "kind": "file", "required": True}],
            })
            with self.assertRaises(core_spec.SpecError, msg=label):
                core_spec.register(st, ep)

        # C-P1-2: Store & node reject symlinks and atomically heal corrupt blobs
        good = b"hello-cas-integrity"
        sha = st.put_bytes(good)
        blob = st.path(sha)
        os.chmod(blob, 0o644)
        blob.write_bytes(b"X" * len(good))  # same size, corrupted!
        self.assertFalse(st.verify(sha, len(good)))
        st.put_bytes(good)  # must atomically replace corrupt blob
        self.assertTrue(st.verify(sha, len(good)))
        self.assertEqual(st.read_bytes(sha), good)
        # Symlink target rejected
        sym_sha = "a" * 64
        sym_target = self.tmp / "outside.bin"
        sym_target.write_bytes(b"abc")
        st.path(sym_sha).symlink_to(sym_target)
        self.assertFalse(st.has(sym_sha))
        with self.assertRaises(core_store.StoreError):
            st.read_bytes(sym_sha)
        # node.publish heals corrupt same-size blob & op_have skips symlink
        nroot = self.tmp / "nstore"
        req_n = {"root": str(nroot)}
        t1 = self.tmp / "pub1.bin"
        t1.write_bytes(good)
        core_node.publish(req_n, t1, sha, len(good))
        nb = core_node.store_path(req_n, sha)
        os.chmod(nb, 0o644)
        nb.write_bytes(b"Y" * len(good))
        t2 = self.tmp / "pub2.bin"
        t2.write_bytes(good)
        core_node.publish(req_n, t2, sha, len(good))
        self.assertEqual(nb.read_bytes(), good)
        self.assertFalse(t2.exists())
        core_node.store_path(req_n, sym_sha).symlink_to(sym_target)
        self.assertEqual(core_node.op_have({**req_n, "items": [[sym_sha, 3]]})["present"], [])

        # C-P1-3: duplicate node.name rejected in pool spec
        dup_pool = pool_doc("dup", [local_node(self.tmp / "n1"), local_node(self.tmp / "n2")])
        with self.assertRaises(core_spec.SpecError):
            core_spec.validate(dup_pool, "pool")

        # C-P1-5: ledger.verify handles NaN / corrupt manifest / StoreError cleanly; store.audit handles bad types
        bdir = self.tmp / "bad-backup"
        bdir.mkdir()
        (bdir / "manifest.json").write_text('{"schema": "autolab.backup.v1", "x": NaN}', encoding="utf-8")
        v_nan = core_ledger.verify(bdir)
        self.assertFalse(v_nan["ok"])
        (bdir / "manifest.json").write_text('["not-a-dict"]', encoding="utf-8")
        self.assertFalse(core_ledger.verify(bdir)["ok"])
        self.assertFalse(core_store.audit(st, {"evidence_digest": "x", "files": [{"sha256": "bad!", "size": 1}]}))

        # C-P1-9: known_hosts quoting and control-char rejection
        ssh_node = {"name": "s1", "transport": "ssh", "known_hosts": "/tmp/my hosts/kh"}
        argv = core_runner.argv(ssh_node)
        self.assertIn('UserKnownHostsFile="/tmp/my hosts/kh"', argv)
        bad_pool = pool_doc("bad-kh", [{"name": "s1", "transport": "ssh", "known_hosts": '/tmp/bad"host\n'}])
        with self.assertRaises(core_spec.SpecError):
            core_spec.validate(bad_pool, "pool")

    # ── Core P1: CLI, ops, rpc, mcp, metrics_index, pipeline, review ──
    def test_core_p1_cli_ops_rpc_mcp_metrics_pipeline_review(self):
        # C-P1-6: autolab plan / backup / pool on empty home create 0 sqlite
        empty_home = self.tmp / "empty-cli"
        empty_home.mkdir()
        sub_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        for cmd in (["plan", "--name", "x"], ["backup", str(self.tmp / "bk")], ["pool"]):
            p = subprocess.run(
                [sys.executable, "-B", "-m", "autolab.cli", "--home", str(empty_home), *cmd],
                env=sub_env, capture_output=True, text=True,
            )
            self.assertNotEqual(p.returncode, 0, cmd)
            self.assertFalse((empty_home / "autolab.sqlite").exists(), cmd)

        # C-P1-7: provision_runtime --variant bounds & GPU+CPU node CPU venv match
        lab = self.lab()
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="prov")
        pipeline.register(lab, specs)
        gpu_cpu_pool = write_yaml(self.tmp / "gpucpu.yaml", pool_doc("gc", [{
            "name": "local", "transport": "local", "accelerators": ["nvidia", "cpu"],
            "runtimes": ["host"], "root": str(self.tmp / "gcn"), "cache_root": str(self.tmp / "gcc"),
            "python": job_python(),
        }]))
        clab = core_pipeline.Lab(self.home, gpu_cpu_pool)
        with self.assertRaises(core_pipeline.PipelineError) as cm_v:
            core_pipeline.provision_runtime(clab, "prov-cpu@1", "local", variant=99)
        self.assertEqual(cm_v.exception.reason, "bad_variant")
        # CPU venv matches on ["nvidia", "cpu"] node (lock has no packages -> returns note cleanly)
        prov_res = core_pipeline.provision_runtime(clab, "prov-cpu@1", "local")
        self.assertEqual(prov_res["variant"], 0)

        # C-P1-8: start_detached bad plan_digest/approver/extra_env does NOT burn request_id
        req_id = "req-unburned-wp1"
        with self.assertRaises(core_pipeline.PipelineError) as cm_pd:
            core_ops.start_detached(
                lab.core, exp_p, "wrong-digest", "owner", request_id=req_id,
            )
        self.assertEqual(cm_pd.exception.reason, "plan_digest_mismatch")
        self.assertIsNone(lab.core.ledger.find_request(req_id))
        with self.assertRaises(core_pipeline.PipelineError) as cm_ap:
            core_ops.start_detached(
                lab.core, exp_p, "x", "wrong-approver", request_id=req_id,
            )
        self.assertEqual(cm_ap.exception.reason, "not_approved")
        self.assertIsNone(lab.core.ledger.find_request(req_id))

        # C-P1-10: metrics_index NaN cache rebuild, dev-only eval_report, trajectory episodes type guard
        st = core_store.Store(self.tmp / "idx-cas")
        ev_rep = json.dumps({"dev_records": [
            {"id": "d1", "split": "dev", "passed": True},
            {"id": "t1", "split": "trap", "passed": False},
            {"id": "c1", "split": "final_certification", "passed": False},
        ]}).encode()
        ev_sha = st.put_bytes(ev_rep)
        tr_bad = json.dumps({"env_pin": "e@1", "episodes": "not-a-list"}).encode()
        tr_sha = st.put_bytes(tr_bad)
        rrow = {
            "run_id": "run-idx-1", "exp_id": "e1", "slot": "a/1", "stage": "eval",
            "evaluator": "ev", "phase": "", "attempt": 1, "state": "ended",
            "evidence_digest": "d" * 64,
            "outputs": {"files": [
                {"path": "eval_report.json", "sha256": ev_sha, "size": len(ev_rep)},
                {"path": "trajectory.json", "sha256": tr_sha, "size": len(tr_bad)},
            ]},
        }
        idx_doc = metrics_index.build_run_index(st, rrow)
        self.assertEqual(idx_doc["total_evaluated"], 1)
        self.assertEqual(idx_doc["total_failures"], 0)
        self.assertTrue(idx_doc["incomplete_aggregation"])
        self.assertEqual(idx_doc["trajectory"]["episode_count"], 0)
        # NaN cache file rejected & symlink rejected
        cp = self.tmp / "nan-cache.json"
        cp.write_text('{"schema": "autolab.run_index.v1", "val": NaN}', encoding="utf-8")
        doc_c, why_c = metrics_index._load_valid_cache(cp, rrow)
        self.assertIsNone(doc_c)
        self.assertIn("cache_unreadable", why_c)
        sym_cp = self.tmp / "sym-cache.json"
        sym_cp.symlink_to(cp)
        doc_s, why_s = metrics_index._load_valid_cache(sym_cp, rrow)
        self.assertIsNone(doc_s)
        self.assertEqual(why_s, "cache_missing")

        # C-P1-11: RPC rejects falsy arguments & RO MCP skips audit write cleanly
        ro_core = core_pipeline.Lab(self.home, self.pool_p, read_only=True, allow_missing=True)
        srv = core_mcp.Server(ro_core, "tester")
        for bad_args in ([], 0, False, ""):
            resp = srv.handle({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "exp_list", "arguments": bad_args},
            })
            self.assertEqual(resp["error"]["code"], -32602, bad_args)
        ok_resp = srv.handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "exp_list"},
        })
        self.assertIn("result", ok_resp)
        self.assertFalse(ok_resp["result"]["isError"])

        # C-P1-4, C-P1-12, C-P1-13: lost retry cap, before_after permanent exec failure, cancel resilience
        ba_exp = write_yaml(ws / "exp-ba.yaml", {
            "schema": "autolab.exp.v1", "name": "ba-fail", "version": "1", "evidence_tier": "smoke",
            "runtime": "prov-cpu@1", "executor": "prov-exec@1", "benchmark": "prov-bm@1",
            "design": {"kind": "before_after", "params": {"gain": 1.0}}, "seeds": [1],
            "criteria": {"evaluator": "ev", "metric": "score", "compare": "after - before", "supported_if": "> 0"},
        })
        pl_ba = core_spec.plan(lab.core.ledger, core_spec.load(ba_exp, "exp"))
        eid_ba = core_spec.exp_id_of(pl_ba)
        lab.core.ledger.lock_experiment(eid_ba, pl_ba["plan_digest"], pl_ba, "owner")
        slot0 = pl_ba["slots"][0]
        sname0 = f"{slot0['arm']}/{slot0['seed']}"
        # Simulate permanent exec failure (attempt=3 >= max_att=3)
        for att in (1, 2, 3):
            rid = f"{eid_ba}-ex-{att}"
            row_m = {
                "slot": sname0, "stage": "exec", "evaluator": "", "phase": "", "attempt": att,
                "stage_key": "k", "composition_digest": slot0["composition_digest"], "input_run": None,
            }
            lab.core.ledger.add_run(rid, eid_ba, row_m, "running")
            lab.core.ledger.end_run(
                rid, state="ended", exit_code=1, timed_out=0, outputs=None, evidence_digest=None,
                metrics=None, refusal="boom", launch="started", collection="pending",
                task="failure", official="not_judged", intervention="not_triggered",
            )
        self.assertEqual(core_pipeline.eligible_resume_slots(lab.core, eid_ba, retry_infra_errors=True), 0)
        rev_ba = core_pipeline.review(lab.core, eid_ba)
        self.assertEqual(rev_ba["baseline"]["outcomes"]["pending"], 0)
        self.assertEqual(rev_ba["baseline"]["outcomes"]["infra_error"], 1)

        # C-P1-13: cancel survives missing node + records cancel event; single run_id cancel -> cancelled
        rid_orphan = f"{eid_ba}-run-orphan"
        lab.core.ledger.add_run(
            rid_orphan, eid_ba,
            {"slot": sname0, "stage": "exec", "evaluator": "", "phase": "", "attempt": 4,
             "stage_key": "k", "composition_digest": slot0["composition_digest"], "input_run": None},
            "running", binding={"node": "vanished-node", "device": "cpu0"},
        )
        c_res = core_pipeline.cancel(lab.core, rid_orphan)
        self.assertIn("error", c_res["cleaned"][0])
        self.assertTrue(core_pipeline._run_cancelled(lab.core, rid_orphan))
        fin = core_pipeline._finish(
            {"lab": lab.core, "exp_id": eid_ba},
            {"stage": "exec", "body": {"executor": {"pin": "prov-exec@1"}}},
            rid_orphan,
            {"state": "ended", "exit_code": -9, "timed_out": False, "collection": "pending", "outputs": {}},
            None,
        )
        self.assertEqual(fin["state"], "cancelled")

        # C-P1-4: run_stage caps consecutive lost retries at MAX_ATTEMPTS
        pl_lost = core_spec.plan(lab.core.ledger, core_spec.load(exp_p, "exp"))
        eid_lost = core_spec.exp_id_of(pl_lost)
        lab.core.ledger.lock_experiment(eid_lost, pl_lost["plan_digest"], pl_lost, "owner")
        lost_calls = [0]

        def _always_lost(ctx, slot, stage, row, input_row):
            lost_calls[0] += 1
            return {**row, "run_id": f"r-lost-{lost_calls[0]}", "state": "lost"}

        ctx_lost = {
            "lab": lab.core, "exp_id": eid_lost, "planned": pl_lost, "runtime": None,
            "target": None, "wait_interval": 1, "max_wait": 1, "retry_infra_errors": True,
            "extra_env": None, "allow_exec_reuse": False,
        }
        sl0 = pl_lost["slots"][0]
        st0 = core_spec.stages(pl_lost, sl0)[0]
        with mock.patch.object(core_pipeline, "_attempt", side_effect=_always_lost):
            res_l = core_pipeline.run_stage(ctx_lost, sl0, st0, None)
        self.assertEqual(res_l["state"], "lost")
        self.assertEqual(lost_calls[0], core_pipeline.MAX_ATTEMPTS)

    # ── Core P2: all 10 P2 fixes ──
    def test_core_p2_all_ten_fixes(self):
        lab = self.lab()
        # C-P2-1: finite positive wait/timeout validation
        for bad in (float("nan"), float("inf"), -1, 0):
            with self.assertRaises(core_pipeline.PipelineError):
                core_ops._check_timeout(bad, "bad_t", "t")
        with self.assertRaises(core_pipeline.PipelineError):
            core_pipeline.status(lab.core, "x", wait_seconds=float("nan"))

        # C-P2-2: extension pre-check, no SpecError double-wrap, YAML date, arms pattern, max_seconds
        bad_ext = self.tmp / "nonexistent.txt"
        with self.assertRaises(core_spec.SpecError) as cm_ext:
            core_spec.load(bad_ext)
        self.assertIn(".yaml", str(cm_ext.exception))
        self.assertNotIn("not readable", str(cm_ext.exception))
        date_yaml = self.tmp / "date.yaml"
        date_yaml.write_text("schema: autolab.pool.v1\nname: p\nversion: 2027-01-01\nnodes: []\n", encoding="utf-8")
        with self.assertRaises(core_spec.SpecError) as cm_dt:
            core_spec.load(date_yaml)
        self.assertIn("non-JSON", str(cm_dt.exception))
        bad_arm_exp = {
            "schema": "autolab.exp.v1", "name": "e1", "version": "1",
            "runtime": "r@1", "benchmark": "b@1",
            "design": {"kind": "ab", "arms": {"BAD ARM!": {"executor": None}}},
            "seeds": [1], "criteria": {"evaluator": "ev", "metric": "m"},
        }
        with self.assertRaises(core_spec.SpecError):
            core_spec.validate(bad_arm_exp, "exp")
        with self.assertRaises(core_spec.SpecError):
            core_spec.compose(lab.core.ledger, bad_arm_exp, options={"max_seconds": "bad"})

        # C-P2-3: node.environment validates venv SHA & cache names/digests; adopted venv version=None repeat ok
        with self.assertRaises(core_node.Refused):
            core_node.environment({"venv": "../escape", "cache_root": str(self.tmp)}, self.tmp)
        with self.assertRaises(core_node.Refused):
            core_node.environment({"caches": {"../bad": "not-sha"}, "cache_root": str(self.tmp)}, self.tmp)
        croot = self.tmp / "ad-cache"
        lock_bytes = b"# empty\n"
        import hashlib
        lsha = hashlib.sha256(lock_bytes).hexdigest()
        vdir = croot / "venvs" / lsha
        vdir.mkdir(parents=True)
        (vdir / "autolab-venv.json").write_text(json.dumps({
            "lock_sha256": lsha, "python": sys.executable, "python_version": "3.99",
            "freeze_digest": "f" * 64, "adopted": True,
        }), encoding="utf-8")
        import base64
        rep = core_node.op_provision_venv({
            "cache_root": str(croot), "lock": base64.b64encode(lock_bytes).decode(),
            "lock_sha256": lsha, "python_version": None,
        })
        self.assertTrue(rep["repeated"])

        # C-P2-4: pool._cuda_ok malformed strings -> False
        self.assertFalse(core_pool._cuda_ok(">=12.0", "12..1"))
        self.assertFalse(core_pool._cuda_ok(">=12.0", "N/A"))
        self.assertTrue(core_pool._cuda_ok(">=12.0", "12.4"))

        # C-P2-5: runner._answer drains >100 KiB stderr without deadlocking
        spam_script = (
            "import json, sys\n"
            "sys.stderr.write('E' * 131072 + 'TAIL_MARKER')\n"
            "sys.stderr.flush()\n"
            "sys.stdout.write(json.dumps({'ok': True, 'val': 42}) + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", spam_script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            proc.stdin.close()
            ans = core_runner._answer(proc, timeout=10)
            self.assertEqual(ans, {"ok": True, "val": 42})
            self.assertIn(b"TAIL_MARKER", core_runner._err_tail(proc))
        finally:
            for p in (proc.stdin, proc.stdout, proc.stderr):
                if p and not p.closed:
                    p.close()
            proc.wait(timeout=5)

        # C-P2-6: envelope symlink refusal & invalid UTF-8 -> EnvelopeError
        ehome = self.tmp / "env-home"
        mdir = ehome / "messages"
        mdir.mkdir(parents=True)
        bad_utf8 = mdir / "trc-badutf8.jsonl"
        bad_utf8.write_bytes(b"\xff\xfe\xfd\n")
        with self.assertRaises(core_envelope.EnvelopeError) as cm_u:
            core_envelope.list_messages(ehome, "badutf8")
        self.assertEqual(cm_u.exception.reason, "corrupt_message_log")
        sym_log = mdir / "trc-symlog.jsonl"
        sym_log.symlink_to(bad_utf8)
        with self.assertRaises(core_envelope.EnvelopeError):
            core_envelope.list_messages(ehome, "symlog")
        with self.assertRaises(core_envelope.EnvelopeError):
            core_envelope.emit_message(ehome, trace_id="symlog", producer="t", kind="plan", subject_id="s1")

        # C-P2-7: ledger ExpLock NUL check & backup cleans up on artifact error
        with self.assertRaises(core_ledger.LedgerError):
            core_ledger.ExpLock(self.home, "bad\x00id")
        self.assertIsNone(lab.core.ledger.exp_lock_holder("bad\x00id"))
        ws, specs, exp_p = _make_scope_workspace(self.tmp, name="bkclean")
        pipeline.register(lab, specs)
        pl = pipeline.core_plan(lab, exp_p)
        done = pipeline.core_run(lab, exp_p, pl["plan_digest"], "owner", detach=False)
        # Corrupt one artifact in store so backup(with_artifacts=True) fails and removes out dir
        any_blob = next((self.home / "artifacts" / "sha256").iterdir())
        orig_bytes = any_blob.read_bytes()
        os.chmod(any_blob, 0o644)
        any_blob.write_bytes(b"corrupt")
        bk_out = self.tmp / "failed-bk"
        try:
            with self.assertRaises(core_ledger.LedgerError):
                lab.core.ledger.backup(bk_out, lab.core.store, with_artifacts=True)
            self.assertFalse(bk_out.exists())
        finally:
            any_blob.write_bytes(orig_bytes)
            os.chmod(any_blob, 0o444)

        # C-P2-8: hash_cache_dir skip_hidden ignores hidden symlinks & rejects depth > MAX_DEPTH
        csrc = self.tmp / "csrc"
        (csrc / ".hidden").mkdir(parents=True)
        (csrc / ".hidden" / "link").symlink_to(csrc)
        (csrc / "model.bin").write_bytes(b"weights")
        files_c, _, _, skipped_c = core_ops.hash_cache_dir(csrc, skip_hidden=True)
        self.assertIn("model.bin", files_c)
        self.assertIn(".hidden/link", skipped_c)
        deep_f = csrc.joinpath(*[f"d{i}" for i in range(9)], "w.bin")
        deep_f.parent.mkdir(parents=True)
        deep_f.write_bytes(b"x")
        with self.assertRaises(core_ops.PipelineError):
            core_ops.hash_cache_dir(csrc, skip_hidden=True)

        # C-P2-9: single design review reports single_arm_no_baseline (not zero_valid_denominator)
        s_exp = write_yaml(ws / "exp-single.yaml", {
            "schema": "autolab.exp.v1", "name": "single-r", "version": "1", "evidence_tier": "smoke",
            "runtime": "bkclean-cpu@1", "executor": "bkclean-exec@1", "benchmark": "bkclean-bm@1",
            "design": {"kind": "single"}, "seeds": [1],
            "criteria": {"evaluator": "ev", "metric": "score"},
        })
        pl_s = core_pipeline.plan(lab.core, s_exp)
        d_s = core_pipeline.run_experiment(lab.core, s_exp, pl_s["plan_digest"], "owner")
        rev_s = core_pipeline.review(lab.core, d_s["exp_id"])
        self.assertIn("single_arm_no_baseline", rev_s["reasons"])
        self.assertNotIn("zero_valid_denominator", rev_s["reasons"])

        # C-P2-10: artifact_read max_bytes=2 on 3-byte UTF-8 file advances next_offset
        rid_u = core_pipeline.trace(lab.core, done["exp_id"])["runs"][0]["run_id"]
        utf8_bytes = "한글".encode("utf-8")
        u_sha = lab.core.store.put_bytes(utf8_bytes)
        r_row = lab.core.ledger.run(rid_u)
        out_files = list((r_row["outputs"] or {}).get("files") or [])
        out_files.append({"path": "kr.txt", "sha256": u_sha, "size": len(utf8_bytes)})
        new_out = {**r_row["outputs"], "files": out_files}
        with mock.patch.object(lab.core.ledger, "run", return_value={**r_row, "outputs": new_out}):
            art_res = core_pipeline.artifact_read(lab.core, rid_u, path="kr.txt", max_bytes=2, offset=0)
        self.assertGreater(art_res["next_offset"], 0)
        self.assertTrue(art_res["is_binary"])

    # ── Physical & Tutorials P1 (7) + P2 (6) = 13 fixes ──
    def test_physical_and_tutorials_p1_and_p2(self):
        lab = self.lab()
        # P1-P1-1: 2nd setup on 32-char slug succeeds without 32-char crash
        long_title = "a" * 32
        p1 = problems.create_problem(
            self.home, long_title, "g1", template_id="starters/01-linear-ab", source=ROOT / "tutorials",
        )
        p2 = problems.create_problem(
            self.home, long_title, "g2", template_id="starters/01-linear-ab", source=ROOT / "tutorials",
        )
        self.assertTrue(p2["problem_id"].endswith("-2"))
        self.assertTrue(Path(p2["workspace_dir"]).is_dir())
        self.assertLessEqual(len(templates._scoped_name("x" * 55, "y" * 55)), 64)
        _ = p1

        # P1-P1-2: RunOutcome has promoted field (default False)
        self.assertIn("promoted", agent_loop.RunOutcome.__dataclass_fields__)

        # P1-P1-3: agent_backends & astra_harness Claude URL/model/symlink, file:// block, null content
        with mock.patch.dict(os.environ, {
            "AUTOLAB_AGENT_API_URL": "https://api.anthropic.com/v1",
            "AUTOLAB_AGENT_API_KEY": "k", "AUTOLAB_AGENT_MODEL": "gpt-4o",
        }):
            with self.assertRaises(AutoModeError) as cm_u:
                agent_backends.resolve_backend("openai")
            self.assertEqual(cm_u.exception.reason, "claude_code_prohibited")
        with mock.patch.dict(os.environ, {
            "AUTOLAB_AGENT_API_URL": "https://example.invalid/v1",
            "AUTOLAB_AGENT_API_KEY": "k", "AUTOLAB_AGENT_MODEL": "claude-3-5-sonnet",
        }):
            with self.assertRaises(AutoModeError) as cm_m:
                agent_backends.resolve_backend("openai")
            self.assertEqual(cm_m.exception.reason, "claude_code_prohibited")
        with mock.patch.dict(os.environ, {
            "AUTOLAB_AGENT_API_URL": "file:///etc/passwd",
            "AUTOLAB_AGENT_API_KEY": "k", "AUTOLAB_AGENT_MODEL": "gpt-4o",
        }):
            with self.assertRaises(AutoModeError) as cm_f:
                agent_backends.resolve_backend("openai")
            self.assertEqual(cm_f.exception.reason, "unsafe_backend_url")
        # Symlinked CLI pointing to claude blocked
        fake_claude = self.tmp / "claude"
        fake_claude.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        fake_claude.chmod(0o755)
        sneaky_link = self.tmp / "my-helper"
        sneaky_link.symlink_to(fake_claude)
        with self.assertRaises(AutoModeError) as cm_s:
            agent_backends.assert_no_claude_cmd(str(sneaky_link))
        self.assertEqual(cm_s.exception.reason, "claude_code_prohibited")
        # content: null -> "" (not "None") & non-dict choices -> AutoModeError("ai_backend_error")
        be = BackendSpec("openai", True, "mock", url="http://127.0.0.1:1/v1", key="k", model="gpt-4o")
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": None}}]},
        ).encode()
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            self.assertEqual(agent_backends.invoke_text(be, "s", "u"), "")
        fake_resp.__enter__.return_value.read.return_value = json.dumps({"choices": [None]}).encode()
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            with self.assertRaises(AutoModeError) as cm_e:
                agent_backends.invoke_text(be, "s", "u")
            self.assertEqual(cm_e.exception.reason, "ai_backend_error")
        # astra_harness Claude URL/model & file:// checks
        astra_mod = _load_module(
            "astra_wp1", ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/harness-verified/astra_harness.py",
        )
        with self.assertRaises(ValueError):
            astra_mod.AstraHarness({"brain_backend": "openai_http", "api_url": "https://api.anthropic.com/v1"})
        with self.assertRaises(ValueError):
            astra_mod.AstraHarness({"brain_backend": "openai_http", "api_url": "file:///etc/passwd"})

        # P1-P1-4 & P1-P2-3: multi-executor dir removes stale sibling YAML & preserves -v<N>-ab suffix
        ws_m, _, _ = _make_scope_workspace(self.tmp, name="longexecutorname1234567")
        ex_dir = ws_m / "exec-v1"
        write_yaml(ex_dir / "executor-isaac.yaml", {
            "schema": "autolab.executor.v1", "name": "sibling-exec", "version": "1",
            "entry": "run.py", "files": ["run.py"],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "outputs": [{"name": "out.json", "kind": "file", "required": True}],
        })
        staged = agent_sandbox.stage_candidate(ws_m, param_updates={"gain": 2.0}, hypothesis="clean sib")
        self.assertFalse((staged.cand_dir / "executor-isaac.yaml").exists())
        self.assertTrue((staged.cand_dir / "executor.yaml").is_file())
        exp_doc = yaml.safe_load(staged.exp_yaml.read_text(encoding="utf-8"))
        self.assertTrue(exp_doc["name"].endswith("-v2-ab"), exp_doc["name"])
        self.assertLessEqual(len(exp_doc["name"]), 32)

        # P1-P1-5: migration space-prefixed destination (lab -> lab 2) does not false-positive
        src_h = self.tmp / "lab"
        dst_h = self.tmp / "lab 2"
        (dst_h / "problems").mkdir(parents=True)
        (dst_h / "problems" / "p1.json").write_text(
            json.dumps({"workspace_dir": str(src_h / "workspaces" / "p1")}), encoding="utf-8",
        )
        n_rw = migration._rewrite_restored_home_paths(src_h, dst_h)
        self.assertEqual(n_rw, 1)
        self.assertEqual(
            json.loads((dst_h / "problems" / "p1.json").read_text())["workspace_dir"],
            str(dst_h / "workspaces" / "p1"),
        )

        # P1-P1-6: _action_approve_run requires problem_id
        msg, _, _, _ = agent._action_approve_run(lab, "en", [], {"exp_path": "/tmp/x.yaml", "plan_digest": "abc"})
        self.assertIn("missing_problem_id", msg)

        # P1-P1-7: _AUTO_LOCK is reentrant RLock & stop_auto serializes with _save_auto_session
        with agent_loop._AUTO_LOCK:
            agent_loop._save_auto_session(self.home, {"session_id": "s-lock", "status": "stopped"})
        self.assertEqual(agent_loop.load_auto_session(self.home)["status"], "stopped")

        # P1-P2-1: 05 template.yaml honest label & runtime.yaml no arch: x86_64
        t05 = yaml.safe_load(
            (ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/template.yaml").read_text(encoding="utf-8")
        )
        self.assertIn("Self-contained 2D example (smoke)", t05["benchmark_family"])
        r05 = yaml.safe_load(
            (ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench/runtime/runtime.yaml").read_text(encoding="utf-8")
        )
        self.assertNotIn("arch", r05["variants"][0]["match"])

        # P1-P2-2: templates shlex.quote, backslash rejection, outside-tutorials symlink skipped, bad tar -> SimError
        dest_sp = self.tmp / "my space dir"
        cp_res = templates.copy_template("starters/01-linear-ab", dest_sp, source=ROOT / "tutorials")
        self.assertIn("'"+str(dest_sp)+"'", cp_res["next_commands"][0])
        bad_tar = self.tmp / "corrupt.tar.gz"
        bad_tar.write_bytes(b"not a tar")
        with self.assertRaises(templates.SimError) as cm_t:
            templates._safe_extract_tutorials(bad_tar, self.tmp / "out-t")
        self.assertEqual(cm_t.exception.reason, "invalid_archive")
        bs_tar = self.tmp / "bs.tar.gz"
        with tarfile.open(bs_tar, "w:gz") as tf:
            ti = tarfile.TarInfo("repo/tutorials\\evil.txt")
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        with self.assertRaises(templates.SimError) as cm_bs:
            templates._safe_extract_tutorials(bs_tar, self.tmp / "out-bs")
        self.assertEqual(cm_bs.exception.reason, "unsafe_archive")
        sym_out_tar = self.tmp / "sym-outside.tar.gz"
        with tarfile.open(sym_out_tar, "w:gz") as tf:
            ti_s = tarfile.TarInfo("repo/docs/outside-link")
            ti_s.type = tarfile.SYMTYPE
            ti_s.linkname = "README.md"
            tf.addfile(ti_s)
            ti_f = tarfile.TarInfo("repo/tutorials/starters/01-linear-ab/template.yaml")
            ti_f.size = 4
            tf.addfile(ti_f, io.BytesIO(b"id:1"))
        ex_out = templates._safe_extract_tutorials(sym_out_tar, self.tmp / "out-sym")
        self.assertTrue((ex_out / "starters/01-linear-ab/template.yaml").is_file())

        # P1-P2-4: autolab-p env register works RW on fresh home & autolab-p pool requires subcmd
        env_home = self.tmp / "env-cli-home"
        env_home.mkdir()
        env_y = ROOT / "tutorials/starters/03-reach-safety-sim/environment/env.yaml"
        sub_env = {**os.environ, "PYTHONPATH": str(ROOT)}
        p_reg = subprocess.run(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(env_home), "env", "register", str(env_y)],
            env=sub_env, capture_output=True, text=True,
        )
        self.assertEqual(p_reg.returncode, 0, p_reg.stderr)
        p_pool = subprocess.run(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(env_home), "pool"],
            env=sub_env, capture_output=True, text=True,
        )
        self.assertNotEqual(p_pool.returncode, 0)

        # P1-P2-5: verifier catches import aliases & bytes cheat literals
        for code in (
            "import sys as s\ns._getframe(0)\n",
            "import inspect as i\ni.stack()\n",
            "p = b'../data/tasks.json'\n",
        ):
            res_ag = verifier.check_anti_gaming({"cand.py": code}, strict=False)
            self.assertFalse(res_ag["ok"], code)

        # P1-P2-6: safety NaN/inf clearance & JSON-safe violation observed, env YAML date/NaN & malformed files
        env_spec_hw = {
            "name": "arm", "version": "1", "mode": "real_robot",
            "safety": {"on_violation": "e_stop", "require_clearance": True},
        }
        for bad_exp in (float("nan"), float("inf")):
            with self.assertRaises(safety.SafetyError):
                safety.require_clearance(env_spec_hw, {"approved_by": "op", "reason": "ok", "expires_at": bad_exp})
        sev = safety.SafetyEnvelope(max_joint_vel=1.0, max_force_n=5.0)
        viols = sev.check_step(joint_vel=[float("inf")], force_n=float("nan"))
        self.assertEqual(len(viols), 2)
        json.dumps(viols, allow_nan=False)  # must not raise ValueError for Inf/NaN
        with self.assertRaises(env_module.EnvError):
            env_module.validate_env({
                "schema": "autolab_p.environment.v1", "name": "e1", "version": "1", "mode": "simulation",
                "simulator": {"engine": "custom", "version": "1.0", "timestep_s": 0.01, "max_episode_steps": 10},
                "embodiment": {"kind": "arm", "dof": 2},
                "safety": {"on_violation": "e_stop"},
                "params": {"when": datetime.date(2027, 1, 1)},
            })
        with self.assertRaises(env_module.EnvError):
            env_module.decode_env_param('{"digest": "x", "spec": {"v": NaN}, "files": []}')
        with self.assertRaises(env_module.EnvError):
            env_module.decode_env_param('{"digest": "x", "spec": {}, "files": ["bad-entry"]}')
        self.assertEqual(agent_backends.extract_json_object('{"a": 1}'), {"a": 1})


if __name__ == "__main__":
    unittest.main()
