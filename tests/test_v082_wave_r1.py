"""Wave R1 regression & adversarial tests: core trust kernel, review fail-closed gates, concurrency, metrics_index."""

import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from autolab import (
    digest,
    judge,
    ledger as ledger_module,
    mcp as core_mcp,
    metrics_index,
    node as node_module,
    ops,
    pipeline,
    review as review_module,
    rpc,
    runner,
    spec,
    store as store_module,
)
from support import EX, LabCase, write_yaml


def _side(val, **kw):
    return {
        "metrics": {"score": val},
        "dataset": "set1",
        "evaluator": "judge1",
        "outcomes": {"success": 1},
        "seed_count": 1,
        **kw,
    }


def _make_mini_exp(tmp, *, higher_is_better=True, criteria_metric="score", ex_code=None,
                   ex_pass_env=None, bm_pass_env=None, design="single", seeds=(1,),
                   max_seconds=30, total_seconds=None, max_runs=None):
    w = tmp / f"mini-{abs(hash((higher_is_better, criteria_metric, design, seeds, max_runs))) % 100000}"
    (w / "rt").mkdir(parents=True, exist_ok=True)
    (w / "ex").mkdir(exist_ok=True)
    (w / "bm/data").mkdir(parents=True, exist_ok=True)
    (w / "rt/req.lock").write_text("", encoding="utf-8")
    rt_p = write_yaml(w / "rt/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": f"rt-{w.name}", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "req.lock"}],
        "provides": ["python3"],
    })
    (w / "ex/run.py").write_text(
        ex_code or (
            "import json, os\nfrom pathlib import Path\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text('{\"ok\": true}', encoding='utf-8')\n"
        ),
        encoding="utf-8",
    )
    ex_doc = {
        "schema": "autolab.executor.v1", "name": f"ex-{w.name}", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    }
    if ex_pass_env:
        ex_doc["pass_env"] = list(ex_pass_env)
    ex_p = write_yaml(w / "ex/executor.yaml", ex_doc)
    (w / "bm/data/d.txt").write_text("ok\n", encoding="utf-8")
    dig = spec.data_digest([{"path": "data/d.txt", "sha256": hashlib.sha256(b"ok\n").hexdigest()}])
    (w / "bm/eval.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text(encoding='utf-8'))\n"
        "val = 50.0 if cfg.get('phase') == 'after' else 100.0\n"
        "(Path(os.environ['AUTOLAB_OUTPUT']) / 'metrics.json').write_text(json.dumps({\n"
        "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': val},\n"
        "  'secondary': {'aux_metric': val / 2.0}, 'n': 10, 'not_judged': 0,\n"
        "  'interval': {'kind': 't95', 'low': val - 1.0, 'high': val + 1.0}\n"
        "}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    bm_doc = {
        "schema": "autolab.benchmark.v1", "name": f"bm-{w.name}", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["data/d.txt"], "digest": dig},
        "evaluators": [{"name": "ev", "entry": "eval.py", "version": "1"}],
        "metrics": {"primary": {"name": "score", "higher_is_better": higher_is_better}, "secondary": ["aux_metric"]},
    }
    if bm_pass_env:
        bm_doc["pass_env"] = list(bm_pass_env)
    bm_p = write_yaml(w / "bm/benchmark.yaml", bm_doc)
    exp_doc = {
        "schema": "autolab.exp.v1", "name": f"exp-{w.name}", "version": "1", "evidence_tier": "smoke",
        "runtime": f"rt-{w.name}@1", "executor": f"ex-{w.name}@1", "benchmark": f"bm-{w.name}@1",
        "design": {"kind": design}, "seeds": list(seeds),
        "criteria": {"evaluator": "ev", "metric": criteria_metric},
        "compute": {"max_seconds_per_run": max_seconds},
    }
    if design == "before_after":
        exp_doc["criteria"]["compare"] = "after - before"
        exp_doc["criteria"]["supported_if"] = "<= -10.0" if not higher_is_better else ">= 10.0"
        exp_doc["criteria"]["not_supported_if"] = ">= 0.0" if not higher_is_better else "<= 0.0"
    limits = {}
    if total_seconds is not None:
        limits["total_seconds"] = total_seconds
    if max_runs is not None:
        limits["max_runs"] = max_runs
    if limits:
        exp_doc["limits"] = limits
    return [rt_p, ex_p, bm_p], exp_doc


class TestWaveR1ReviewEvidraGates(LabCase):
    """EV-03, RV-01, Core #1, #2, #12, #13: fail-closed evidence gates & isolation anti-laundering."""

    def test_evidra_fail_closed_gates_appendix_b_and_edge_cases(self):
        a, b = _side(1.0), _side(2.0)
        mspec = [{"key": "score", "direction": "max", "primary": True}, {"key": "cost", "maximum": 5.0}]

        # EV-03: missing required constraint -> inconclusive + missing_constraints + can_propose_adopt=False
        r_miss = review_module.compare_runs(a, b, metric_specs=mspec)
        self.assertEqual(r_miss["verdict"], "inconclusive")
        self.assertFalse(r_miss["can_propose_adopt"])
        self.assertFalse(r_miss["constraints_ok"])
        self.assertEqual(len(r_miss["missing_constraints"]), 1)
        self.assertEqual(r_miss["missing_constraints"][0]["metric"], "cost")

        # EV-03: NaN candidate value on required constraint -> missing_constraints + inconclusive
        r_nan = review_module.compare_runs(
            a, _side(2.0, metrics={"score": 2.0, "cost": float("nan")}), metric_specs=mspec,
        )
        self.assertEqual(r_nan["verdict"], "inconclusive")
        self.assertFalse(r_nan["can_propose_adopt"])
        self.assertEqual(len(r_nan["missing_constraints"]), 1)

        # Hard violation control: cost=6 > 5 -> constraint_violated
        r_viol = review_module.compare_runs(
            a, _side(2.0, metrics={"score": 2.0, "cost": 6.0}), metric_specs=mspec,
        )
        self.assertEqual(r_viol["verdict"], "constraint_violated")
        self.assertFalse(r_viol["can_propose_adopt"])

        # Duplicate sample_ids -> sample_mismatch + inconclusive + can_propose_adopt=False
        r_dup = review_module.compare_runs(
            _side(1.0, sample_ids=["a", "b"]),
            _side(2.0, sample_ids=["a", "a", "b"]),
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_dup["sample_mismatch"])
        self.assertIn("duplicate_sample_ids", r_dup["comparability_issues"])
        self.assertEqual(r_dup["verdict"], "inconclusive")
        self.assertFalse(r_dup["can_propose_adopt"])

        # One-sided sample_ids -> sample_mismatch + inconclusive + can_propose_adopt=False
        r_one = review_module.compare_runs(
            _side(1.0, sample_ids=["a"]), b,
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_one["sample_mismatch"])
        self.assertIn("sample_ids_one_sided", r_one["comparability_issues"])
        self.assertEqual(r_one["verdict"], "inconclusive")
        self.assertFalse(r_one["can_propose_adopt"])

        # exploratory_intersection averages ONLY paired finite samples
        r_pair = review_module.compare_runs(
            _side(1.0, sample_ids=["s1", "s2", "s3"], sample_scores={"s1": 0.2, "s2": 0.8, "s3": 0.5}),
            _side(2.0, sample_ids=["s1", "s2", "s4"], sample_scores={"s1": 0.6, "s2": float("nan"), "s4": 1.0}),
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        exp_i = r_pair["exploratory_intersection"]
        self.assertEqual((exp_i["common_count"], exp_i["paired_count"]), (2, 1))
        self.assertAlmostEqual(exp_i["baseline_mean"], 0.2)
        self.assertAlmostEqual(exp_i["candidate_mean"], 0.6)
        self.assertAlmostEqual(exp_i["delta"], 0.4)

        # Zero valid denominator (outcomes={}) -> inconclusive + can_propose_adopt=False
        r_empty = review_module.compare_runs(
            _side(1.0, outcomes={}), _side(2.0, outcomes={}),
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_empty["zero_denominator"])
        self.assertEqual(r_empty["verdict"], "inconclusive")
        self.assertFalse(r_empty["can_propose_adopt"])

        # independent_seeds == 0 (all reused) -> reused_only=True, can_propose_adopt=False
        r_reused = review_module.compare_runs(
            a, _side(2.0, reused_from="R1"),
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        self.assertTrue(r_reused["reused_only"])
        self.assertEqual(r_reused["candidate"]["independent_seeds"], 0)
        self.assertFalse(r_reused["can_propose_adopt"])

        # Unspecified direction -> raw delta only, unscored_direction, NEVER improved
        r_nodir = review_module.compare_runs(
            _side(10.0, metrics={"latency_ms": 10.0}),
            _side(20.0, metrics={"latency_ms": 20.0}),
        )
        self.assertIsNone(r_nodir["primary"]["direction"])
        self.assertEqual(r_nodir["primary"]["delta"], 10.0)
        self.assertEqual(r_nodir["primary"]["outcome_label"], "unscored_direction")
        self.assertEqual(r_nodir["verdict"], "inconclusive")
        self.assertFalse(r_nodir["can_propose_adopt"])

        # One-sided evaluator/dataset/aggregation mismatch
        r_meta = review_module.compare_runs(
            {"metrics": {"score": 1.0}, "evaluator": "ev1", "outcomes": {"success": 1}},
            {"metrics": {"score": 2.0}, "outcomes": {"success": 1}},
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
        )
        self.assertFalse(r_meta["comparable"])
        self.assertEqual(r_meta["verdict"], "inconclusive")

        # Isolation anti-laundering: mixed host + container is NEVER container
        r_iso = review_module.compare_runs(
            _side(1.0, isolation="unverified_host"),
            _side(2.0, isolation="container"),
            metric_specs=[{"key": "score", "direction": "max", "primary": True}],
            isolation="container",
        )
        self.assertEqual((r_iso["isolation"], r_iso["isolation_unverified"]), ("unverified_host", True))

        # classify_slot fails closed when audit_ok omits run_id
        ev_r = {
            "run_id": "r-missing", "state": "ended", "exit_code": 0, "timed_out": 0,
            "collection": "collected", "official": "success", "task": "success",
            "metrics": {"primary": {"name": "score", "value": 1.0}}, "input_run": None,
        }
        self.assertEqual(review_module.classify_slot(ev_r, audit_ok={}), "infra_error")

    def test_review_experiment_duplicate_constraint_before_after_reused_isolation_and_tiers(self):
        planned = {
            "plan_digest": "p" * 64,
            "exp": {"benchmark": "bm@1", "design": {"kind": "before_after"}},
            "criteria": {"evaluator": "ev", "metric": "score", "compare": "after - before"},
            "slots": [{"arm": "before_after", "seed": 1, "composition_digest": "c1"}],
            "compositions": {"c1": {"executor": "ex@1"}},
        }
        reused_exec = {
            "run_id": "r-exec-old", "slot": "before_after/1", "stage": "exec", "evaluator": "", "phase": "",
            "attempt": 1, "state": "ended", "exit_code": 0, "timed_out": 0, "collection": "collected",
            "mode": "real", "environment": {"isolation": "unverified_host"}, "binding": {"runtime": "host"},
        }
        ev_before = {
            "run_id": "r-ev-b", "slot": "before_after/1", "stage": "eval", "evaluator": "ev", "phase": "before",
            "attempt": 1, "state": "ended", "exit_code": 0, "timed_out": 0, "collection": "collected",
            "official": "success", "task": "success", "input_run": None, "mode": "real",
            "environment": {"isolation": "container"}, "binding": {"runtime": "container"},
            "metrics": {"primary": {"name": "score", "value": 0.5}, "secondary": {"cost": 2.0}},
        }
        ev_after = {
            "run_id": "r-ev-a", "slot": "before_after/1", "stage": "eval", "evaluator": "ev", "phase": "after",
            "attempt": 1, "state": "ended", "exit_code": 0, "timed_out": 0, "collection": "collected",
            "official": "success", "task": "success", "input_run": "r-exec-old", "mode": "real",
            "environment": {"isolation": "container"}, "binding": {"runtime": "container"},
            "metrics": {"primary": {"name": "score", "value": 0.9}, "secondary": {"cost": 3.0}},
        }
        rows = [ev_before, ev_after]
        by_id = {r["run_id"]: r for r in (ev_before, ev_after, reused_exec)}
        audit_ok = {rid: True for rid in by_id}
        reused_evs = [{"kind": "exec_reused", "run_id": "r-exec-old", "detail": {"slot": "before_after/1"}}]
        # Duplicate constraint on secondary key 'cost' must NOT overwrite mspecs[0] ('score')!
        rev = review_module.review_experiment(
            planned, "exp-ba", rows, by_id, audit_ok,
            conclusion={"verdict": "inconclusive", "problems": ["weaker_evidence: smoke vs real"]},
            reused_events=reused_evs,
            higher_is_better=True,
            constraints=[
                {"key": "cost", "direction": "min", "maximum": 10.0},
                {"key": "cost", "maximum": 5.0},
            ],
        )
        self.assertEqual(rev["primary"]["key"], "score")
        self.assertTrue(rev["primary"]["primary"])
        cost_rows = [m for m in rev["metrics"] if m["key"] == "cost"]
        self.assertEqual(len(cost_rows), 1)
        # before arm MUST NOT be marked reused; only after arm is reused
        self.assertFalse(rev["baseline"]["reused"])
        self.assertTrue(rev["candidate"]["reused"])
        # Reused host exec prevents container isolation laundering
        self.assertEqual((rev["isolation"], rev["isolation_unverified"]), ("unverified_host", True))
        # weaker_evidence propagated to comparability_issues
        self.assertFalse(rev["comparable"])
        self.assertTrue(any("weaker_evidence" in x for x in rev["comparability_issues"]))

    def test_pipeline_review_resolves_benchmark_prefix_and_checks_primary_metric_match(self):
        lab = self.lab()
        specs_min, exp_min = _make_mini_exp(self.tmp, higher_is_better=False, criteria_metric="score", design="before_after")
        pipeline.register(lab, specs_min)
        pl = pipeline.plan(lab, exp_min)
        done = pipeline.run_experiment(lab, exp_min, pl["plan_digest"], "owner")
        rev = pipeline.review(lab, done["exp_id"])
        self.assertEqual(rev["primary"]["direction"], "min")
        self.assertEqual(rev["primary"]["outcome_label"], "improved")
        self.assertEqual(rev["verdict"], "improved")

        # Secondary metric in criteria must NOT blindly inherit primary's higher_is_better
        specs_sec, exp_sec = _make_mini_exp(self.tmp, higher_is_better=False, criteria_metric="aux_metric", design="before_after")
        exp_sec["name"] = "exp-sec-metric"
        pipeline.register(lab, specs_sec)
        pl2 = pipeline.plan(lab, exp_sec)
        done2 = pipeline.run_experiment(lab, exp_sec, pl2["plan_digest"], "owner")
        rev2 = pipeline.review(lab, done2["exp_id"])
        self.assertIsNone(rev2["primary"]["direction"])
        self.assertEqual(rev2["primary"]["outcome_label"], "unscored_direction")
        self.assertFalse(rev2["can_propose_adopt"])


class TestWaveR1CoreHardening(LabCase):
    """QA-01, CLI #1, Core #3-#11, #14-#20."""

    def test_empty_plan_digest_rejected_in_approved_and_mcp_rpc_minlength(self):
        lab = self.lab()
        self.examples(lab)
        with self.assertRaises(pipeline.PipelineError) as ctx:
            pipeline.run_experiment(lab, EX / "linear/exp-ab.yaml", "", "owner")
        self.assertEqual(ctx.exception.reason, "plan_digest_mismatch")

        self.assertFalse(rpc.type_ok("", {"type": "string", "minLength": 1}))
        self.assertTrue(rpc.type_ok("a", {"type": "string", "minLength": 1}))
        srv = core_mcp.Server(lab, "owner")
        reply = srv.handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "exp_run", "arguments": {"exp": str(EX / "linear/exp-ab.yaml"), "plan_digest": ""}},
        })
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"])["error"], "bad_arguments")

    def test_node_does_not_leak_lock_fd_to_untrusted_host_job(self):
        lab = self.lab()
        ex_code = (
            "import json, os\nfrom pathlib import Path\n"
            "leaked = []\n"
            "if Path('/proc/self/fd').is_dir():\n"
            "  for p in Path('/proc/self/fd').iterdir():\n"
            "    try:\n"
            "      tgt = os.readlink(p)\n"
            "      if '.lock' in tgt:\n"
            "        leaked.append(tgt)\n"
            "    except OSError:\n"
            "      pass\n"
            "assert not leaked, f'lock fd leaked: {leaked}'\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text(json.dumps({'leaked': leaked}), encoding='utf-8')\n"
        )
        specs_l, exp_l = _make_mini_exp(self.tmp, ex_code=ex_code)
        pipeline.register(lab, specs_l)
        pl = pipeline.plan(lab, exp_l)
        done = pipeline.run_experiment(lab, exp_l, pl["plan_digest"], "owner")
        self.assertEqual(done["verdict"], "measured")

    def test_start_detached_job_meta_no_typeerror_and_records_job_finished_on_prestart_failure(self):
        lab = self.lab()
        self.examples(lab)
        pl = pipeline.plan(lab, EX / "linear/exp-ab.yaml")
        # job_meta without request_id must NOT raise TypeError for duplicate exp_id
        started = ops.start_detached(
            lab, EX / "linear/exp-ab.yaml", pl["plan_digest"], "owner",
            job_meta={"tag": "wave-r1", "exp_id": "ignored-key"},
        )
        self.assertTrue(started["started"])
        lab.threads[started["exp_id"]].join(timeout=60)
        self.assertIsNotNone(lab.ledger.conclusion(started["exp_id"]))

        # Pre-claim validation (C-P1-8): bad plan_digest refuses BEFORE claim_request without burning request_id
        with self.assertRaises(pipeline.PipelineError) as ctx:
            ops.start_detached(
                lab, EX / "linear/exp-ab.yaml", "0" * 64, "owner",
                request_id="req-fail-prestart-1",
            )
        self.assertEqual(ctx.exception.reason, "plan_digest_mismatch")
        self.assertIsNone(pipeline.find_request(lab, "req-fail-prestart-1"))

        # Post-claim pre-start failure (bad target) records job_finished(state="failed") without FK error
        with self.assertRaises(pipeline.PipelineError) as ctx2:
            ops.start_detached(
                lab, EX / "linear/exp-ab.yaml", pl["plan_digest"], "owner",
                target={"node": "nonexistent-node"}, request_id="req-fail-prestart-2",
            )
        self.assertEqual(ctx2.exception.reason, "target_unknown")
        req_info = pipeline.find_request(lab, "req-fail-prestart-2")
        self.assertIsNotNone(req_info)
        self.assertTrue(req_info.get("finished"))
        self.assertEqual(req_info.get("state"), "failed")
        self.assertEqual(req_info.get("error"), "target_unknown")

        # Mid-run crash inside run_detached_main records job_finished(state="failed")
        rfd, wfd = os.pipe()
        req_file = self.tmp / "mid-crash-req.json"
        req_file.write_text(json.dumps({
            "home": str(lab.home), "artifacts": str(lab.store.root), "pool": lab._pool_static,
            "pool_path": str(lab._pool_path) if lab._pool_path else None, "pool_explicit": lab._pool_explicit,
            "exp": str(EX / "linear/exp-ab.yaml"), "plan_digest": pl["plan_digest"], "granted_by": "owner",
            "actor": "test", "job_id": "job-midcrash-1", "request_id": "req-midcrash-1",
        }), encoding="utf-8")

        def _boom_after_ready(l, exp, pd, gb, **kw):
            kw["on_ready"]({"exp_id": pl["exp_id"], "plan_digest": pd, "job_id": kw["job_id"]})
            raise RuntimeError("simulated mid-run crash")

        try:
            rc = ops.run_detached_main(
                pipeline.Lab, _boom_after_ready,
                ["--detached-request", str(req_file), "--ready-fd", str(wfd)],
            )
            ready_line = os.read(rfd, 65536).decode("utf-8")
        finally:
            os.close(rfd)
        self.assertEqual(rc, 1)
        self.assertTrue(json.loads(ready_line)["ok"])
        fin_evs = [
            ev for ev in lab.ledger.events_all(kind="job_finished")
            if ev["detail"].get("job_id") == "job-midcrash-1"
        ]
        self.assertEqual(len(fin_evs), 1)
        self.assertEqual(fin_evs[0]["detail"]["state"], "failed")

    def test_retry_infra_errors_deferred_conclusion_cancelled_resume_and_max_runs(self):
        lab = self.lab()
        marker = self.tmp / "fail-once.flag"
        ex_code = (
            "import os, sys\nfrom pathlib import Path\n"
            f"flag = Path({str(marker)!r})\n"
            "if not flag.exists():\n"
            "  flag.write_text('failed-once', encoding='utf-8')\n"
            "  sys.exit(2)\n"
            "(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text('{\"ok\": true}', encoding='utf-8')\n"
        )
        specs_r, exp_r = _make_mini_exp(self.tmp, ex_code=ex_code, max_runs=2)
        pipeline.register(lab, specs_r)
        pl = pipeline.plan(lab, exp_r)
        # retry_infra_errors=True retries inside run_stage and succeeds on attempt 2!
        done = pipeline.run_experiment(lab, exp_r, pl["plan_digest"], "owner", retry_infra_errors=True)
        self.assertEqual(done["verdict"], "measured")
        exec_runs = [r for r in lab.ledger.runs_of(done["exp_id"]) if r["stage"] == "exec"]
        self.assertEqual(len(exec_runs), 2)
        self.assertEqual([r["exit_code"] for r in exec_runs], [2, 0])

        # max_runs=1 blocks attempt 2 retry and seals final inconclusive conclusion (no permanent deadlock, R5-P1-1)
        marker2 = self.tmp / "fail-always.flag"
        ex_fail = (
            "import sys\nfrom pathlib import Path\n"
            f"Path({str(marker2)!r}).write_text('x', encoding='utf-8')\n"
            "sys.exit(2)\n"
        )
        specs_m, exp_m = _make_mini_exp(self.tmp, ex_code=ex_fail, max_runs=1)
        exp_m["name"] = "exp-maxruns-cap"
        pipeline.register(lab, specs_m)
        pl_m = pipeline.plan(lab, exp_m)
        out_m = pipeline.run_experiment(lab, exp_m, pl_m["plan_digest"], "owner", retry_infra_errors=True)
        self.assertTrue(out_m["recorded"])
        self.assertEqual(out_m["verdict"], "inconclusive")
        self.assertIsNotNone(lab.ledger.conclusion(out_m["exp_id"]))
        self.assertTrue(any(r.get("refusal") == "max_runs_exceeded" for r in lab.ledger.runs_of(out_m["exp_id"])))

        # _finish() isolates metrics_index failure via index_build_failed event without breaking sealed run
        specs_ix, exp_ix = _make_mini_exp(self.tmp)
        exp_ix["name"] = "exp-idx-iso"
        pipeline.register(lab, specs_ix)
        pl_ix = pipeline.plan(lab, exp_ix)
        with mock.patch.object(metrics_index, "get_run_index", side_effect=RuntimeError("boom-index")):
            done_ix = pipeline.run_experiment(lab, exp_ix, pl_ix["plan_digest"], "owner")
        self.assertEqual(done_ix["verdict"], "measured")
        idx_fail_evs = lab.ledger.events_all(exp_id=done_ix["exp_id"], kind="index_build_failed")
        self.assertGreaterEqual(len(idx_fail_evs), 1)

        # Cancelled slot is resumed cleanly on re-run
        specs_c, exp_c = _make_mini_exp(self.tmp)
        exp_c["name"] = "exp-cancel-resume"
        pipeline.register(lab, specs_c)
        pl_c = pipeline.plan(lab, exp_c)
        eid_c = pl_c["exp_id"]
        lab.ledger.lock_experiment(eid_c, pl_c["plan_digest"], spec.plan(lab.ledger, exp_c), "owner")
        slot_c = pl_c["slots"][0]
        row_c = {
            "slot": "run/1", "stage": "exec", "evaluator": "", "phase": "", "attempt": 1,
            "stage_key": "k-cancel", "composition_digest": slot_c["composition_digest"], "input_run": None,
        }
        lab.ledger.add_run("r-cancelled-1", eid_c, row_c, "cancelled", refusal="stopped")
        done_c = pipeline.run_experiment(lab, exp_c, pl_c["plan_digest"], "owner")
        self.assertEqual((done_c["verdict"], done_c["recorded"]), ("measured", True))
        self.assertEqual(len([r for r in lab.ledger.runs_of(eid_c) if r["stage"] == "exec"]), 2)

    def test_recover_lost_clamps_crash_downtime_budget_and_cancel_run_id_no_fk_error(self):
        lab = self.lab()
        specs_b, exp_b = _make_mini_exp(self.tmp, max_seconds=5, total_seconds=30)
        exp_b["name"] = "exp-crash-budget"
        pipeline.register(lab, specs_b)
        pl = pipeline.plan(lab, exp_b)
        eid = pl["exp_id"]
        lab.ledger.lock_experiment(eid, pl["plan_digest"], spec.plan(lab.ledger, exp_b), "owner")
        slot0 = pl["slots"][0]
        row0 = {
            "slot": "run/1", "stage": "exec", "evaluator": "", "phase": "", "attempt": 1,
            "stage_key": "k-crash", "composition_digest": slot0["composition_digest"], "input_run": None,
        }
        lab.ledger.add_run("r-crashed-old", eid, row0, "running", binding={"node": "local", "device": "cpu0"})
        # Simulate crash 3600s ago -> recover_lost MUST clamp ended_at to started_at + 5s (not 3600s!)
        with lab.ledger.tx() as db:
            db.execute("UPDATE runs SET started_at = ? WHERE run_id = ?", (time.time() - 3600.0, "r-crashed-old"))
        pipeline.recover_lost(lab)
        bud = pipeline.exp_budget(lab, eid)
        self.assertLessEqual(bud["used_seconds"], 5.1)
        self.assertFalse(bud["exhausted"])

        # pipeline.cancel(lab, run_id) on a non-running run_id must NOT fail with SQLite FK IntegrityError
        res_cancel = pipeline.cancel(lab, "r-crashed-old")
        self.assertEqual(res_cancel["target"], "r-crashed-old")

    def test_runner_selectors_monotonic_deadline_prevents_stdout_deadlock(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        t0 = time.monotonic()
        try:
            proc.stdin.close()
            ans = runner._answer(proc, timeout=0.35)
        finally:
            for p in (proc.stdin, proc.stdout, proc.stderr):
                if p and not p.closed:
                    p.close()
            proc.wait(timeout=5)
        self.assertIsNone(ans)
        self.assertLess(time.monotonic() - t0, 6.0)

        # fetch() deadline on stalled tar stream
        st = store_module.Store(self.tmp / "st")
        hang_node = {"name": "hang", "transport": "local", "python": sys.executable}
        with mock.patch.object(
            runner, "argv",
            return_value=[sys.executable, "-c", "import sys, time; sys.stdin.read(); time.sleep(10)"],
        ):
            t1 = time.monotonic()
            err = runner.fetch(hang_node, st, "r1", {"a.txt": {"sha256": "0" * 64, "size": 1}}, 1024, timeout=0.35)
        self.assertIsNotNone(err)
        self.assertIn("timed out", err)
        self.assertLess(time.monotonic() - t1, 6.0)

    def test_ro_lock_holder_cross_namespace_alive_and_atomic_ddl(self):
        lab = self.lab()
        lpath = lab.home / "locks" / "ro-exp.lock"
        lpath.parent.mkdir(parents=True, exist_ok=True)
        # Write a dead/other-namespace PID into lock file, hold LOCK_EX, and chmod 0o444 (read-only!)
        lpath.write_text(json.dumps({"pid": 99999999, "exp_id": "ro-exp"}), encoding="utf-8")
        with open(lpath, "r+", encoding="utf-8") as holder_f:
            fcntl.flock(holder_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.chmod(lpath, 0o444)
            try:
                info = lab.ledger.exp_lock_holder("ro-exp")
                self.assertIsNotNone(info)
                self.assertTrue(info["alive"])
                self.assertTrue(pipeline.is_exp_active(lab, "ro-exp"))
            finally:
                os.chmod(lpath, 0o644)
        self.assertIsNone(lab.ledger.exp_lock_holder("ro-exp"))

        # Concurrent Ledger initialization on a fresh home must never raise schema_version error
        fresh_home = self.tmp / "concurrent-ddl"
        errors = []
        def _open():
            try:
                ledger_module.Ledger(fresh_home)
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=_open) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=15)
        self.assertEqual(errors, [])

    def test_qa01_z95_label_item_interval_bounds_exec_aggregate_digest_and_verify_without_artifacts(self):
        # QA-01: df <= 29 -> t95-over-seeds; df >= 30 (31 seeds) -> z95-normal-approx
        s29 = judge.summarize({str(i): float(i) for i in range(1, 31)})
        self.assertEqual(s29["interval"]["kind"], "t95-over-seeds")
        s31 = judge.summarize({str(i): float(i) for i in range(1, 32)})
        self.assertEqual(s31["interval"]["kind"], "z95-normal-approx")

        # check_metrics rejects low > high
        decl = {"primary": {"name": "s", "higher_is_better": True}}
        with self.assertRaises(ValueError):
            judge.check_metrics({
                "schema": "autolab.metrics.v1", "primary": {"name": "s", "value": 0.5},
                "interval": {"kind": "t95", "low": 0.8, "high": 0.2},
            }, decl)

        # item_intervals omitted when criteria.metric != primary.name
        lab = self.lab()
        specs_i, exp_i = _make_mini_exp(self.tmp, criteria_metric="aux_metric")
        exp_i["name"] = "exp-iv-sec"
        pipeline.register(lab, specs_i)
        done_i = pipeline.run_experiment(lab, exp_i, pipeline.plan(lab, exp_i)["plan_digest"], "owner")
        self.assertEqual(done_i["item_intervals"], {})

        # Backup verify(with_artifacts=False) catches tampered outputs seal & corrupt DB safely
        bkp = self.tmp / "bkp-noart"
        lab.ledger.backup(bkp, lab.store, with_artifacts=False)
        self.assertTrue(ledger_module.verify(bkp)["ok"])

        # Tamper outputs JSON inside backup DB + update manifest ledger sha256 -> verify must STILL detect bad seal!
        db_p = bkp / "autolab.sqlite"
        con = sqlite3.connect(db_p)
        try:
            row_o = con.execute("SELECT run_id, outputs FROM runs WHERE outputs IS NOT NULL LIMIT 1").fetchone()
            bad_out = json.loads(row_o[1])
            bad_out["composition_digest"] = "tampered"
            con.execute("UPDATE runs SET outputs = ? WHERE run_id = ?", (json.dumps(bad_out), row_o[0]))
            con.commit()
        finally:
            con.close()
        man = json.loads((bkp / "manifest.json").read_text(encoding="utf-8"))
        man["ledger"] = {"sha256": store_module.file_sha256(db_p), "size": db_p.stat().st_size}
        man.pop("manifest_digest", None)
        man["manifest_digest"] = digest.digest_of(man)
        (bkp / "manifest.json").write_bytes(digest.canonical(man))
        ver_bad = ledger_module.verify(bkp)
        self.assertFalse(ver_bad["ok"])
        self.assertTrue(any("seal mismatch" in p for p in ver_bad["problems"]), ver_bad)

        # Corrupt SQLite bytes with re-signed manifest -> verify returns ok=False safely (never uncaught DatabaseError)
        db_p.write_bytes(b"not a valid sqlite database file at all")
        man["ledger"] = {"sha256": store_module.file_sha256(db_p), "size": db_p.stat().st_size}
        man.pop("manifest_digest", None)
        man["manifest_digest"] = digest.digest_of(man)
        (bkp / "manifest.json").write_bytes(digest.canonical(man))
        ver_corrupt = ledger_module.verify(bkp)
        self.assertFalse(ver_corrupt["ok"])

        # aggregate_digest includes upstream exec run metadata: tampering exec tier breaks conclusion()!
        exec_r = next(r for r in lab.ledger.runs_of(done_i["exp_id"]) if r["stage"] == "exec")
        with lab.ledger.tx() as db:
            db.execute("UPDATE runs SET tier = 'dryrun' WHERE run_id = ?", (exec_r["run_id"],))
        with self.assertRaises(ledger_module.LedgerError) as ctx_t:
            lab.ledger.conclusion(done_i["exp_id"])
        self.assertEqual(ctx_t.exception.reason, "conclusion_tampered")

    def test_regex_newline_bypass_atomic_dir_idempotent_and_eval_pass_env_isolation(self):
        # Trailing newline bypass rejected everywhere
        with self.assertRaises(spec.SpecError):
            spec.validate({
                "schema": "autolab.runtime.v1", "name": "ok-name\n", "version": "1",
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "req.lock"}],
                "provides": ["python3"],
            }, "runtime")
        with self.assertRaises(store_module.StoreError):
            store_module.Store(self.tmp / "s").path("a" * 64 + "\n")
        with self.assertRaises(node_module.Refused):
            node_module.check_name("safe.txt\n")

        # Idempotent _atomic_dir when target already exists
        parent = self.tmp / "atomic-parent"
        target = parent / "item"
        target.mkdir(parents=True)
        (target / "marker.txt").write_text("existing", encoding="utf-8")
        def _pop(d):
            d.mkdir(parents=True, exist_ok=True)
            (d / "marker.txt").write_text("new", encoding="utf-8")
            return "ok"
        res = node_module._atomic_dir(parent, "item", target, _pop)
        self.assertEqual(res, "ok")
        self.assertEqual((target / "marker.txt").read_text(encoding="utf-8"), "existing")

        # spec.job(): executor pass_env does NOT leak into eval stage; benchmark pass_env IS preserved
        lab = self.lab()
        specs_p, exp_p = _make_mini_exp(
            self.tmp, ex_pass_env=["EXEC_ONLY_VAR"], bm_pass_env=["BENCH_EVAL_VAR"],
        )
        exp_p["name"] = "exp-passenv-iso"
        pipeline.register(lab, specs_p)
        pl = spec.plan(lab.ledger, exp_p)
        stgs = spec.stages(pl, pl["slots"][0])
        node = lab.pool["nodes"][0]
        binding = {"runtime": "host", "image": None}
        j_exec = spec.job(lab.ledger, lab.store, stgs[0], binding, node, None)
        j_eval = spec.job(lab.ledger, lab.store, stgs[1], binding, node, None)
        self.assertEqual(j_exec.get("pass_env"), ["EXEC_ONLY_VAR"])
        self.assertEqual(j_eval.get("pass_env"), ["BENCH_EVAL_VAR"])


class TestWaveR1MetricsIndexHardening(unittest.TestCase):
    """Metrics index SHA-256 discard, safe NaN/non-numeric parsing, dev-only episodes, latest-attempt, before_after phase."""

    def test_sha256_discard_safe_parsing_dev_only_latest_attempt_and_before_after_phase(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            st = store_module.Store(tmp / "store")

            # 1. Tampered episodes.jsonl & room.jsonl -> data discarded completely!
            ep_good = json.dumps({"episode_id": "d1", "split": "dev", "success": False, "reward": 0.5}) + "\n"
            ep_sha = st.put_bytes(ep_good.encode("utf-8"))
            rm_sha = st.put_bytes(b'{"msg":1}\n{"msg":2}\n')
            # Corrupt blobs in place with identical byte length so store.has(sha, size) passes but SHA-256 fails!
            os.chmod(st.path(ep_sha), 0o644)
            st.path(ep_sha).write_bytes(b"X" * len(ep_good.encode("utf-8")))
            os.chmod(st.path(rm_sha), 0o644)
            st.path(rm_sha).write_bytes(b"Y" * len(b'{"msg":1}\n{"msg":2}\n'))
            row_t = {
                "run_id": "run-tampered", "exp_id": "e1", "slot": "run/1", "stage": "eval",
                "evaluator": "ev", "phase": "", "attempt": 1, "state": "ended", "evidence_digest": "ed1",
                "outputs": {"files": [
                    {"path": "episodes.jsonl", "sha256": ep_sha, "size": len(ep_good.encode("utf-8"))},
                    {"path": "room.jsonl", "sha256": rm_sha, "size": len(b'{"msg":1}\n{"msg":2}\n')},
                ]},
            }
            ix_t = metrics_index.build_run_index(st, row_t)
            self.assertTrue(ix_t["incomplete_aggregation"])
            self.assertIsNone(ix_t["episodes"])
            self.assertIsNone(ix_t["room_messages"])
            self.assertEqual((ix_t["total_evaluated"], ix_t["total_failures"], ix_t["failures"]), (0, 0, []))

            # 2. Safe numeric/NaN parsing + dev-only split filtering on episodes.jsonl
            lines = "\n".join([
                json.dumps({"episode_id": "dev-bad", "split": "dev", "success": False, "safety_violations": "not-an-int", "collision_steps": -2, "reward": float("nan")}),
                json.dumps({"episode_id": "ho-secret", "split": "held_out", "success": False, "safety_violations": 3, "reward": 0.0}),
                json.dumps({"episode_id": "pert-secret", "split": "perturbed", "success": False, "reward": 0.0}),
                json.dumps({"episode_id": "dev-ok", "split": "dev", "success": True, "reward": 1.0}),
            ]) + "\n"
            ep2_sha = st.put_bytes(lines.encode("utf-8"))
            row_s = {
                "run_id": "run-split", "exp_id": "e1", "slot": "run/1", "stage": "eval",
                "evaluator": "ev", "phase": "", "attempt": 1, "state": "ended", "evidence_digest": "ed2",
                "outputs": {"files": [{"path": "episodes.jsonl", "sha256": ep2_sha, "size": len(lines.encode("utf-8"))}]},
            }
            ix_s = metrics_index.build_run_index(st, row_s)
            self.assertEqual(set(ix_s["cases"]), {"dev-bad", "dev-ok"})
            self.assertEqual([f["id"] for f in ix_s["failures"]], ["dev-bad"])
            self.assertNotIn("ho-secret", json.dumps(ix_s))
            self.assertNotIn("pert-secret", json.dumps(ix_s))

            # 3. Latest-attempt-only aggregation + before_after phase filtering
            ix_old = {
                "run_id": "r-b1", "slot": "before_after/1", "stage": "eval", "evaluator": "ev",
                "phase": "before", "attempt": 1, "total_evaluated": 2, "total_failures": 2,
                "failures": [{"id": "c1", "detail": "old"}, {"id": "c2", "detail": "old"}],
                "cases": {"c1": {"passed": False, "detail": "old"}, "c2": {"passed": False, "detail": "old"}},
                "media": [], "artifacts": [], "incomplete_aggregation": False, "incomplete_reasons": [],
            }
            ix_new_before = {
                "run_id": "r-b2", "slot": "before_after/1", "stage": "eval", "evaluator": "ev",
                "phase": "before", "attempt": 2, "total_evaluated": 2, "total_failures": 0,
                "failures": [],
                "cases": {"c1": {"passed": True, "detail": ""}, "c2": {"passed": True, "detail": ""}},
                "media": [], "artifacts": [], "incomplete_aggregation": False, "incomplete_reasons": [],
            }
            ix_after = {
                "run_id": "r-a1", "slot": "before_after/1", "stage": "eval", "evaluator": "ev",
                "phase": "after", "attempt": 1, "total_evaluated": 2, "total_failures": 1,
                "failures": [{"id": "c2", "detail": "regressed"}],
                "cases": {"c1": {"passed": True, "detail": ""}, "c2": {"passed": False, "detail": "regressed"}},
                "media": [], "artifacts": [], "incomplete_aggregation": False, "incomplete_reasons": [],
            }
            pg = metrics_index.paginate_failures([ix_old, ix_new_before, ix_after])
            self.assertEqual((pg["total_evaluated"], pg["total_failures"]), (4, 1))
            self.assertEqual([f["id"] for f in pg["failures"]], ["c2"])

            c_before = metrics_index.extract_case_outcomes([ix_old, ix_new_before, ix_after], arm="before")
            c_after = metrics_index.extract_case_outcomes([ix_old, ix_new_before, ix_after], arm="after")
            self.assertEqual({k: v["passed"] for k, v in c_before.items()}, {"c1": True, "c2": True})
            self.assertEqual({k: v["passed"] for k, v in c_after.items()}, {"c1": True, "c2": False})


if __name__ == "__main__":
    unittest.main()
