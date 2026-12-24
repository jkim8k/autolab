"""Agent launch (docs/design.md, launch): module pins as parameters, a launch
target {node, gpu} that never falls back, --detach, CLI == MCP. CPU and test-double only (fake nvidia-smi)."""

import json
import os
import shutil
import subprocess
import sys
import time

import yaml

from unittest import mock

from autolab import cli, mcp, pipeline, pool as placement, runner, spec
from autolab.ledger import LedgerError
from fakes import fake_smi
from support import EX, ROOT, LabCase, dump, synthetic, write_yaml

G0 = "GPU-00000000-0000-0000-0000-000000000000"     # resident (never allowed)
G1 = "GPU-11111111-1111-1111-1111-111111111111"
G2 = "GPU-22222222-2222-2222-2222-222222222222"
G9 = "GPU-99999999-9999-9999-9999-999999999999"     # not on any node
CRITERIA = {"name": "launch", "supported_if": ">= 0.5", "not_supported_if": "< 0.0"}
PINS = {"runtime": "anyhost@1", "executor": "work@1", "benchmark": "check@1"}


def counts(lab):
    return {t: lab.ledger.rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in ("experiments", "runs", "events")}


class LaunchCase(LabCase):
    def gpu_lab(self, gpus=(G0, G1), allow=(G1,), memory=None, busy=(), second=False, quiet=None, home="home",
                seconds=0):
        nodes = [self.node("gpu-a", accelerators=["cpu", "nvidia"], allow_gpus=list(allow),
                           test_double={"nvidia_smi": fake_smi(self._dir("smi-a"), gpus, busy, memory)},
                           **({"require_quiet": quiet} if quiet else {}))]
        if second:
            nodes.append(self.node("gpu-b", accelerators=["cpu", "nvidia"], allow_gpus=[G2],
                                   test_double={"nvidia_smi": fake_smi(self._dir("smi-b"), [G2])}))
        lab = self.lab(nodes, home=home)
        self.fixture = self.fixture if hasattr(self, "fixture") else self._fixture(seconds)
        pipeline.register(lab, self.fixture["specs"])
        return lab

    def _dir(self, name):
        path = self.tmp / name
        path.mkdir(exist_ok=True)
        return path

    def _fixture(self, seconds):
        fixture = synthetic(self.tmp / "syn", seconds=seconds)
        folder = self.tmp / "syn"
        (folder / "runtime").mkdir(exist_ok=True)
        shutil.copy(EX / "runtime/requirements.lock", folder / "runtime/requirements.lock")
        runtime = write_yaml(folder / "runtime/runtime.yaml", {
            "schema": "autolab.runtime.v1", "name": "anyhost", "version": "1", "evidence_tier": "smoke",
            "variants": [{"match": {}, "kind": "venv", "lock": "requirements.lock"}], "provides": ["python3"]})
        executor = yaml.safe_load((folder / "executor/executor.yaml").read_text())
        executor.update(version="2", requires={"runtime_provides": ["python3"],
                                               "compute": {"kind": "gpu", "min_vram_gb": 8}})
        executor2 = write_yaml(folder / "executor/executor2.yaml", executor)
        benchmark = yaml.safe_load((folder / "bench/benchmark.yaml").read_text())
        benchmark["version"] = "2"
        benchmark2 = write_yaml(folder / "bench/benchmark2.yaml", benchmark)
        exp = yaml.safe_load(fixture["exp"].read_text())
        exp["runtime"] = "anyhost@1"
        return {"specs": [runtime, *fixture["specs"], executor2, benchmark2],
                "exp": write_yaml(folder / "exp-any.yaml", exp)}

    def run_target(self, lab, target, **options):
        return self.run_exp(lab, self.fixture["exp"], target=target, **options)


class CEL1_OutsideAllowGpus(LaunchCase):
    def test_a_gpu_outside_allow_gpus_is_refused_with_no_side_effect(self):
        lab = self.gpu_lab()
        for target in ({"gpu": G0}, {"node": "gpu-a", "gpu": "0"}, {"node": "gpu-a", "gpu": 0}):
            with self.subTest(target=target):
                preview = pipeline.plan(lab, self.fixture["exp"], target=target)["placement"]
                self.assertTrue(all(p.get("refused") for p in preview.values()), dump(preview))
                self.assertIn("GPU not in allow_gpus", json.dumps(preview))
                before = counts(lab)
                with self.assertRaises(pipeline.PipelineError) as caught:
                    self.run_target(lab, target)
                self.assertEqual(caught.exception.reason, "no_placement")
                self.assertIn("GPU not in allow_gpus", str(caught.exception))
                self.assertEqual(counts(lab), before)
                self.assertFalse((self.tmp / "node-gpu-a/runs").exists() and
                                 any((self.tmp / "node-gpu-a/runs").iterdir()))

    def test_malformed_targets_are_refused_before_any_probe(self):
        lab = self.gpu_lab(second=True)
        cases = {"target_unknown": [{"gpu": True}, {"gpu": -1}, {"gpu": ""}, {"node": "nowhere"},
                                    {"gpu": G1, "extra": 1}],
                 "ambiguous_target": [{"gpu": "1"}, {"gpu": 0}]}
        for reason, targets in cases.items():
            for target in targets:
                with self.subTest(target=target):
                    before = counts(lab)
                    for call in (lambda: pipeline.plan(lab, self.fixture["exp"], target=target),
                                 lambda: self.run_target(lab, target)):
                        with self.assertRaises(pipeline.PipelineError) as caught:
                            call()
                        self.assertEqual(caught.exception.reason, reason)
                    self.assertEqual(counts(lab), before)


class CEL2_NoFallback(LaunchCase):
    def test_a_targeted_gpu_that_fails_is_never_replaced_by_a_free_one(self):
        lab = self.gpu_lab(gpus=(G0, G1, G2), allow=(G1, G2), memory={G1: 2048})
        gpu_exp = dict(PINS, executor="work@2")
        free = pipeline.plan(lab, self.fixture["exp"], modules=gpu_exp)["placement"]["exec:work@2"]
        self.assertEqual(free["binding"]["gpu_uuid"], G2)                # without a target the free GPU is chosen
        for target in ({"gpu": G1}, {"node": "gpu-a", "gpu": "1"}):
            with self.subTest(target=target):
                preview = pipeline.plan(lab, self.fixture["exp"], modules=gpu_exp, target=target)["placement"]
                refused = preview["exec:work@2"]
                self.assertEqual(refused["refused"], "no_placement")
                self.assertIn("2.0 GB VRAM < 8 GB", json.dumps(refused))
                self.assertNotIn(G2, json.dumps(preview))
                before = counts(lab)
                with self.assertRaises(pipeline.PipelineError):
                    self.run_target(lab, target, modules=gpu_exp)
                self.assertEqual(counts(lab), before)
        unknown = pipeline.plan(lab, self.fixture["exp"], modules=gpu_exp, target={"gpu": G9})["placement"]
        self.assertEqual({p["refused"] for p in unknown.values()}, {"target_unknown"})
        with self.assertRaises(pipeline.PipelineError) as caught:
            self.run_target(lab, {"gpu": G9}, modules=gpu_exp)
        self.assertEqual(caught.exception.reason, "target_unknown")

    def test_a_busy_targeted_gpu_is_refused_at_launch_not_moved(self):
        lab = self.gpu_lab(gpus=(G0, G1, G2), allow=(G1, G2), busy=(G1,), quiet={"gpu_processes": "none"})
        result = self.run_target(lab, {"gpu": G1})
        rows = self.rows(lab, result["exp_id"])
        self.assertTrue(rows and all(r["state"] == "refused" and "not_quiet" in r["refusal"] for r in rows),
                        dump(rows))                              # the node waits for the GPU, then refuses
        self.assertEqual({r["binding"]["gpu_uuid"] for r in rows}, {G1})
        self.assertEqual(result["verdict"], "inconclusive")

    def test_a_cpu_target_for_a_gpu_stage_is_a_mismatch(self):
        lab = self.gpu_lab()
        for call in (lambda: pipeline.plan(lab, self.fixture["exp"], modules=dict(PINS, executor="work@2"),
                                           target={"gpu": "cpu0"}),):
            preview = call()["placement"]
            self.assertEqual(preview["exec:work@2"]["refused"], "target_mismatch")
        before = counts(lab)
        with self.assertRaises(pipeline.PipelineError) as caught:
            self.run_target(lab, {"gpu": "cpu0"}, modules=dict(PINS, executor="work@2"))
        self.assertEqual(caught.exception.reason, "target_mismatch")
        self.assertEqual(counts(lab), before)


class CEL3_Digests(LaunchCase):
    def test_the_target_never_changes_the_plan_and_the_modules_always_do(self):
        lab = self.gpu_lab()
        base = pipeline.plan(lab, self.fixture["exp"])
        for target in ({"gpu": G1}, {"node": "gpu-a", "gpu": "1"}, {"gpu": "cpu0"}, {"node": "gpu-a"}):
            with self.subTest(target=target):
                aimed = pipeline.plan(lab, self.fixture["exp"], target=target)
                self.assertEqual(aimed["plan_digest"], base["plan_digest"])
                self.assertEqual([s["composition_digest"] for s in aimed["slots"]],
                                 [s["composition_digest"] for s in base["slots"]])
                self.assertNotIn(G1, json.dumps({k: aimed[k] for k in ("exp", "slots", "plan_digest")}))
        for modules in ({"executor": "work@2"}, {"benchmark": "check@2"}, {"arms": {"work": "work@2"}}):
            with self.subTest(modules=modules):
                self.assertNotEqual(pipeline.plan(lab, self.fixture["exp"], modules=modules)["plan_digest"],
                                    base["plan_digest"])

    def test_executor_replaces_the_default_and_arm_replaces_one_arm(self):
        lab = self.gpu_lab()
        document = spec.load(self.fixture["exp"], "exp")
        replaced = spec.compose(lab.ledger, document, {"executor": "work@2"})
        self.assertEqual(replaced["executor"], "work@2")
        self.assertIsNone(replaced["design"]["arms"]["base"]["executor"])         # an explicit arm value stays
        self.assertNotIn("executor", replaced["design"]["arms"]["work"])
        one = spec.compose(lab.ledger, document, {"arms": {"work": "work@2", "base": None}})
        self.assertEqual((one["executor"], one["design"]["arms"]["work"]["executor"]), ("work@1", "work@2"))
        renamed = spec.compose(lab.ledger, document, {}, {"name": "x"})
        self.assertEqual((renamed["name"], document["name"]), ("x", "work-vs-base"))
        for modules, options in (({"arms": {"nope": "work@2"}}, None), ({}, {"bogus": "x"}), ({"gpu": "1"}, None)):
            with self.assertRaises(spec.SpecError):
                spec.compose(lab.ledger, document, modules, options)

    def test_without_an_exp_file_the_five_are_required_and_the_document_reproduces(self):
        lab = self.gpu_lab()
        with self.assertRaises(spec.SpecError) as caught:
            pipeline.plan(lab, None, modules={"runtime": "anyhost@1"})
        for name in ("benchmark", "name", "supported_if", "not_supported_if", "executor"):
            self.assertIn(name, str(caught.exception))
        made = pipeline.plan(lab, None, modules=PINS, options=dict(CRITERIA, params={"size": 8}, seeds=[1, 2]))
        self.assertEqual(made["exp"]["criteria"]["compare"], "treat - base")
        self.assertEqual(made["exp"]["criteria"]["evaluator"], "plain")
        saved = write_yaml(self.tmp / "saved.yaml", made["exp"])
        self.assertEqual(pipeline.plan(lab, saved)["plan_digest"], made["plan_digest"])
        before_after = pipeline.plan(lab, None, modules=PINS, options=dict(CRITERIA, design="before_after"))
        self.assertEqual(before_after["exp"]["design"]["kind"], "before_after")
        with self.assertRaises(spec.SpecError):
            pipeline.plan(lab, None, modules=PINS, options=dict(CRITERIA, design="grid"))

    def test_require_modules_refuses_a_mismatch_before_a_write(self):
        lab = self.gpu_lab()
        before = counts(lab)
        for call in (lambda: pipeline.plan(lab, self.fixture["exp"], require_modules={"pipeline": "9.9"}),
                     lambda: self.run_exp(lab, self.fixture["exp"], require_modules={"pipeline": "9.9"})):
            with self.assertRaises(pipeline.PipelineError) as caught:
                call()
            self.assertEqual(caught.exception.reason, "module_version_mismatch")
        self.assertEqual(counts(lab), before)
        ok = pipeline.plan(lab, self.fixture["exp"], require_modules=dict(pipeline.MODULE_VERSIONS))
        self.assertEqual(ok["module_versions"]["pipeline"], pipeline.MODULE_VERSION)

    def test_specs_lists_the_registered_pins(self):
        lab = self.gpu_lab()
        pins = {(s["kind"], s["pin"]) for s in pipeline.specs(lab)}
        self.assertLessEqual({("runtime", "anyhost@1"), ("executor", "work@2"), ("benchmark", "check@2")}, pins)
        executors = pipeline.specs(lab, "executor")
        self.assertEqual({s["kind"] for s in executors}, {"executor"})
        self.assertIn("size", next(s for s in executors if s["pin"] == "work@1")["summary"]["params"])


class CEL4_Detach(LaunchCase):
    def cli(self, lab, *args, timeout=120):
        environment = dict(os.environ, PYTHONPATH=str(ROOT))
        done = subprocess.run([sys.executable, "-m", "autolab.cli", "--home", str(lab.home), "--pool",
                               str(self.tmp / "pool-home.yaml"), *args], capture_output=True, text=True,
                              timeout=timeout, env=environment, cwd=str(ROOT))
        return done.returncode, json.loads(done.stdout or done.stderr)

    def wait_done(self, lab, exp_id, pid, seconds=90):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if lab.ledger.conclusion(exp_id) is not None and not _alive(pid):
                return lab.ledger.conclusion(exp_id)
            time.sleep(0.2)
        self.fail("the detached run did not finish")

    def test_detach_returns_at_once_keeps_the_lock_and_refuses_a_second(self):
        lab = self.gpu_lab(seconds=3)
        code, first = self.cli(lab, "run", str(self.fixture["exp"]), "--granted-by", "owner", "--detach",
                               "--node", "gpu-a", "--gpu", "1")
        self.assertEqual(code, 0, first)
        self.assertTrue(first["started"] and first["pid"] and first["exp_id"], first)
        self.assertEqual(first["target"], {"node": "gpu-a", "gpu": "1"})
        with self.assertRaises(LedgerError) as busy:                      # the child holds the experiment lock
            lab.ledger.exp_lock(first["exp_id"]).release()
        self.assertEqual(busy.exception.reason, "exp_busy")
        code, second = self.cli(lab, "run", str(self.fixture["exp"]), "--granted-by", "owner", "--detach")
        self.assertEqual((code, second["error"]), (1, "exp_busy"), second)
        conclusion = self.wait_done(lab, first["exp_id"], first["pid"])
        self.assertEqual((conclusion["verdict"], conclusion["tier"]), ("inconclusive", "test_double"))
        self.assertEqual((conclusion["arms"]["base"]["mean"], conclusion["arms"]["work"]["mean"]), (0.0, 1.0))
        self.assertEqual(pipeline.status(lab, first["exp_id"])["conclusion"], "inconclusive")   # test-double GPU
        rows = self.rows(lab, first["exp_id"])
        self.assertEqual({r["binding"]["gpu_uuid"] for r in rows}, {G1})
        run_event = next(e for e in lab.ledger.events(first["exp_id"]) if e["kind"] == "run")
        self.assertEqual(run_event["detail"]["requested_target"], {"node": "gpu-a", "gpu": "1"})
        self.assertTrue(run_event["detail"]["surface"].startswith(f"cli {cli.MODULE_VERSION}"))

    def test_a_refusal_before_ready_reaches_the_parent_with_exit_1(self):
        lab = self.gpu_lab()
        before = counts(lab)
        for args, reason in ((["--plan-digest", "0" * 64], "plan_digest_mismatch"),
                             (["--gpu", G0], "no_placement"), (["--require-module", "pipeline=9.9"],
                                                               "module_version_mismatch")):
            with self.subTest(reason=reason):
                code, answer = self.cli(lab, "run", str(self.fixture["exp"]), "--granted-by", "owner", "--detach",
                                        *args)
                self.assertEqual((code, answer["error"]), (1, reason), answer)
                self.assertTrue(answer["log"])
        self.assertEqual(counts(lab), before)
        lab.ledger.exp_lock("free").release()                            # no child left holding it


class CEL5_CliEqualsMcp(LaunchCase):
    def test_modules_and_target_give_the_same_ledger_on_both_surfaces(self):
        one, two = self.gpu_lab(home="home-cli"), self.gpu_lab(home="home-mcp")
        launch = ["--runtime", "anyhost@1", "--executor", "work@1", "--benchmark", "check@1", "--name", "launch",
                  "--supported-if", ">= 0.5", "--not-supported-if", "< 0.0", "--node", "gpu-a", "--gpu", "1"]
        code = cli.main(["--home", str(one.home), "--pool", str(self.tmp / "pool-home-cli.yaml"), "run", *launch,
                         "--granted-by", "owner", "--wait-interval", "0.1", "--max-wait", "5"])
        self.assertEqual(code, 0)
        server = mcp.Server(two, "owner")
        arguments = {"modules": PINS, "options": CRITERIA, "target": {"node": "gpu-a", "gpu": "1"}}
        planned = server.call("exp_plan", arguments)
        started = server.call("exp_run", {**arguments, "plan_digest": planned["plan_digest"]})
        self.assertTrue(started["started"])
        two.threads[started["exp_id"]].join(60)
        self.assertEqual(set(mcp.TOOLS), {"pool_status", "spec_list", "spec_register", "exp_list", "exp_plan",
                                          "exp_run", "exp_status", "exp_cancel", "exp_compare", "exp_trace",
                                          "run_log", "run_artifact"})
        self.assertTrue(server.call("spec_list", {"kind": "runtime"}))
        with self.assertRaises(mcp.ToolError):
            server.call("exp_run", arguments)                            # plan_digest stays required
        ids = [r["exp_id"] for r in one.ledger.rows("SELECT exp_id FROM experiments")]
        self.assertEqual(ids, [started["exp_id"]])

        def view(lab):
            rows = sorted(((r["slot"], r["stage"], r["evaluator"], r["phase"], r["state"], r["official"],
                            r["binding"]["node"], r["binding"]["gpu_uuid"], r["stage_key"])
                           for r in lab.ledger.runs_of(started["exp_id"])))
            run = next(e for e in lab.ledger.events(started["exp_id"]) if e["kind"] == "run")["detail"]
            return rows, run["requested_target"], run["modules"], lab.ledger.conclusion(started["exp_id"])["verdict"]
        self.assertEqual(view(one), view(two))
        self.assertEqual(view(one)[3], "inconclusive")                     # fake nvidia-smi: tier test_double
        self.assertEqual({row[7] for row in view(one)[0]}, {G1})


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().split()[2] != "Z"
    except OSError:
        return False


class PaAuditCand6(LaunchCase):
    """Review of simple-cand.6: four counterexamples."""

    def test_A1_a_malformed_command_line_is_refused_before_any_fork(self):
        lab = self.gpu_lab()
        for bad in (["--params", "bad_no_equals"], ["--seeds", "abc"]):
            with self.subTest(bad=bad):
                code, answer = CEL4_Detach.cli(self, lab, "run", str(self.fixture["exp"]), "--granted-by", "owner",
                                               "--detach", *bad)
                self.assertEqual((code, answer["error"]), (1, "ValueError"), answer)
                self.assertNotEqual(answer["error"], "detach_failed")
        logs = lab.home / "logs"
        self.assertFalse(logs.exists() and any(logs.iterdir()))           # no child, no log
        read_end, write_end = os.pipe()                                   # the detached child path reports errors too
        req = self.tmp / "bad-detached-req.json"
        req.write_text(json.dumps({
            "home": str(lab.home), "artifacts": str(lab.store.root),
            "pool": None, "pool_path": str(self.tmp / "pool-home.yaml"), "pool_explicit": True,
            "exp": str(self.fixture["exp"]), "plan_digest": "0" * 64, "granted_by": "owner",
        }), encoding="utf-8")
        code = pipeline._detached_main(["--detached-request", str(req), "--ready-fd", str(write_end)])
        with os.fdopen(read_end) as reader:
            line = json.loads(reader.readline())
        self.assertEqual((code, line["ok"], line["error"]), (1, False, "plan_digest_mismatch"))

    def test_A2_a_targeted_run_never_probes_another_node(self):
        nodes = [{"name": "dead-ssh", "transport": "ssh", "ssh_alias": "dead-ssh", "accelerators": ["cpu"],
                  "runtimes": ["host"], "root": "/nonexistent/autolab-nowhere"}, self.node("local-cpu")]
        lab = self.lab(nodes)
        self.fixture = self._fixture(0)
        pipeline.register(lab, self.fixture["specs"])
        probed, real = [], runner.probe

        def counting(node, images=()):
            probed.append(node["name"])
            if node["name"] == "dead-ssh":
                raise RuntimeError("unreachable")
            return real(node, images)
        with mock.patch.object(runner, "probe", counting):
            code = cli.main(["--home", str(lab.home), "--pool", str(self.tmp / "pool-home.yaml"), "run",
                             str(self.fixture["exp"]), "--granted-by", "owner", "--node", "local-cpu", "--gpu",
                             "cpu0", "--wait-interval", "0.1", "--max-wait", "5"])
        self.assertEqual(code, 0)
        self.assertEqual(probed.count("dead-ssh"), 0, probed)
        self.assertGreater(probed.count("local-cpu"), 0)

    def test_A3_unicode_digits_and_an_empty_target(self):
        lab = self.gpu_lab()
        preview = pipeline.plan(lab, self.fixture["exp"], target={"node": "gpu-a", "gpu": "²"})["placement"]
        self.assertEqual({p["refused"] for p in preview.values()}, {"target_unknown"})
        before = counts(lab)
        with self.assertRaises(pipeline.PipelineError) as caught:
            self.run_target(lab, {"node": "gpu-a", "gpu": "²"})
        self.assertEqual(caught.exception.reason, "target_unknown")
        self.assertEqual(counts(lab), before)
        self.assertIsNone(placement.target_of(lab.pool, {"node": None, "gpu": None}))
        result = self.run_target(lab, {"node": None, "gpu": None})
        run = next(e for e in lab.ledger.events(result["exp_id"]) if e["kind"] == "run")
        self.assertIsNone(run["detail"]["requested_target"])

    def test_A4_non_object_modules_and_options_are_spec_errors(self):
        lab = self.gpu_lab()
        for modules, options in ((["bad"], None), (None, "x"), ({"arms": ["work"]}, None), ("work@1", None)):
            with self.subTest(modules=modules, options=options):
                with self.assertRaises(spec.SpecError):
                    spec.compose(lab.ledger, None, modules, options)


class B3UnifiedMemory(LaunchCase):
    """b3 pre-run: a GB10 (DGX Spark) reports memory.total as [N/A] (unified memory). Planning must not crash:
    the VRAM is unknown, so a need with min_vram_gb > 0 is refused and a need without one is placed."""

    def test_an_unknown_vram_is_refused_for_a_vram_need_and_placed_otherwise(self):
        lab = self.gpu_lab(gpus=(G1,), allow=(G1,), memory={G1: "[N/A]"})
        placed = pipeline.plan(lab, self.fixture["exp"], target={"gpu": G1})["placement"]
        self.assertTrue(placed and all(p["binding"]["gpu_uuid"] == G1 for p in placed.values()), dump(placed))
        vram = pipeline.plan(lab, self.fixture["exp"], modules=dict(PINS, executor="work@2"),
                             target={"gpu": G1})["placement"]["exec:work@2"]
        self.assertEqual(vram["refused"], "no_placement")
        self.assertIn("unknown VRAM < 8 GB", json.dumps(vram))
