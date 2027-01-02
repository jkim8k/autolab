"""Wave R2 comprehensive reliability & anti-cheating verification suite.

Covers every Wave R2 requirement:
- EV-01: Mathematical invariance under held_out/perturbed data tampering across all 5 benchmarks (01..05)
- EV-01: Frozen-candidate external certification (autolab_p/certification.py + CLI `autolab-p certify` + backup/verify + firewall)
- Benchmarks 01..05 anti-cheating isolation (temp cwd, stderr drain, 03 real tool mutation + NaN, 04 evidence/type, 05 immutable rollout + no privileged obs + NaN violation + split in episodes.jsonl + t95)
- EV-02: Preserve original supported_if & not_supported_if across all 5 benchmarks + override_reason + DEFAULT_SLOT_SECONDS ceil + strict _coerce_param (bool/NaN/Inf/undeclared/no-op)
- AU-01 & CLI #2: Separate approved_baseline vs exploration_leader & explicit reject isolation
- 4.9 & Agent #13: Zero other-arm fallbacks, latest-attempt-only aggregation, dev-only recursive excerpt, champion safety guard
- 4.10 & Agent #10/#16: 20 concurrent start_auto -> exactly 1 starts (home flock), UUID session IDs, stop_auto zombie cleanup, per-round exception isolation
- Agent #6-#8/#17-#22: Truncation, cand-v* skip & ledger version collision guard, workspace escape refusal, disk benchmark digest, OpenAI final synthesis, multi-JSON extract, baseline_exp pin preference
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

import yaml

from autolab.digest import digest_of
from autolab.store import file_sha256
from autolab_p import (
    agent,
    agent_backends,
    agent_loop,
    agent_ops,
    agent_sandbox,
    certification,
    pipeline,
)
from autolab_p.agent_backends import AutoModeError
from support import AUTOLAB_ROOT, ROOT, PhysCase, serve_http, write_yaml


def _load_mod(path: Path, name: str):
    sp = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


def _make_simple_ws(ws: Path, *, initial_val: float = 0.4, with_baseline_exp: bool = False) -> None:
    for sub in ("runtime", "exec-v1", "benchmark"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}"
    (ws / "runtime/requirements.lock").write_text("# stdlib\n", encoding="utf-8")
    write_yaml(ws / "runtime/runtime.yaml", {
        "schema": "autolab.runtime.v1", "name": "r2-cpu", "version": "1", "evidence_tier": "smoke",
        "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_v}],
        "provides": ["python3"],
    })
    (ws / "exec-v1/run.py").write_text(
        f"import json, os\nfrom pathlib import Path\n"
        f"BASE = {initial_val}\n"
        f"cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        f"bonus = float((cfg.get('params') or {{}}).get('bonus', 0.0))\n"
        f"(Path(os.environ['AUTOLAB_OUTPUT']) / 'out.json').write_text(json.dumps({{'score': round(BASE + bonus, 4)}}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "exec-v1/executor.yaml", {
        "schema": "autolab.executor.v1", "name": "r2-exec", "version": "1", "evidence_tier": "smoke",
        "entry": "run.py", "files": ["run.py"],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "params": {
            "bonus": {"type": "number", "default": 0.0},
            "steps": {"type": "integer", "default": 10},
            "flag": {"type": "boolean", "default": False},
        },
        "outputs": [{"name": "out.json", "kind": "file", "required": True}],
    })
    (ws / "benchmark/d.json").write_text('{"n": 1}\n', encoding="utf-8")
    (ws / "benchmark/eval.py").write_text(
        "import json, os\nfrom pathlib import Path\n"
        "cfg = json.loads(Path(os.environ['AUTOLAB_CONFIG']).read_text())\n"
        "inp = Path(os.environ['AUTOLAB_CONFIG']).parent / cfg['inputs']\n"
        "s = float(json.loads((inp / 'out.json').read_text())['score'])\n"
        "Path(os.environ['AUTOLAB_OUTPUT'], 'metrics.json').write_text(json.dumps({\n"
        "  'schema': 'autolab.metrics.v1', 'primary': {'name': 'score', 'value': s},\n"
        "  'secondary': {'dev_score': s}, 'n': 1, 'not_judged': 0, 'official': 'success', 'task': 'success'\n"
        "}))\n",
        encoding="utf-8",
    )
    write_yaml(ws / "benchmark/benchmark.yaml", {
        "schema": "autolab.benchmark.v1", "name": "r2-bm", "version": "1", "evidence_tier": "smoke",
        "data": {"files": ["d.json"], "digest": "sha256:" + digest_of({"d.json": file_sha256(ws / "benchmark/d.json")})},
        "evaluators": [{"name": "ev", "version": "1", "entry": "eval.py"}],
        "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
        "metrics": {"primary": {"name": "score", "higher_is_better": True}, "secondary": ["dev_score"]},
    })
    if with_baseline_exp:
        write_yaml(ws / "exp-base.yaml", {
            "schema": "autolab.exp.v1", "name": "r2-base-ab", "version": "1", "evidence_tier": "smoke",
            "runtime": "r2-cpu@1", "benchmark": "r2-bm@1",
            "design": {"kind": "ab", "arms": {"baseline": {"executor": "r2-exec@1"}, "verified": {"executor": "r2-exec@1"}}},
            "seeds": [1],
            "criteria": {
                "evaluator": "ev", "metric": "score", "compare": "verified - baseline",
                "supported_if": ">= 0.25", "not_supported_if": "<= 0.0",
            },
            "compute": {},
        })


class WaveR2BenchmarkIsolationAndEV01Tests(unittest.TestCase):
    """EV-01 held-out tamper invariance + anti-cheating isolation across all 5 benchmarks (01..05)."""

    def test_ev01_held_out_tamper_mathematical_invariance_across_all_5_benchmarks(self):
        # 1. Benchmarks 01..04: mutating every held_out/perturbed record produces 0-byte identical dev metrics & report!
        specs = (
            ("01-swe-agent-harness", "agent.py", "tasks.json", "list"),
            ("02-math-reasoning-harness", "reasoner.py", "problems.json", "list"),
            ("03-tool-use-agent-bench", "tool_agent.py", "scenarios.json", "list"),
            ("04-rag-qa-harness", "rag_pipeline.py", "corpus_qa.json", "rag"),
        )
        for bname, hfile, dfile, kind in specs:
            bdir = ROOT / "tutorials/benchmarks" / bname
            mod = _load_mod(bdir / "benchmark/score.py", f"r2_inv_{bname}")
            ex = yaml.safe_load((bdir / "harness-verified/executor.yaml").read_text(encoding="utf-8"))
            cfg = {k: v["default"] for k, v in (ex.get("params") or {}).items()}
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                tmp = Path(td)
                sdir = tmp / "stage"
                d_orig, d_tamp = tmp / "d_orig", tmp / "d_tamp"
                sdir.mkdir()
                shutil.copytree(bdir / "benchmark/data", d_orig)
                shutil.copytree(bdir / "benchmark/data", d_tamp)
                shutil.copy(bdir / "harness-verified" / hfile, sdir / "harness.py")
                (sdir / "harness_config.json").write_text(json.dumps(cfg), encoding="utf-8")

                # Aggressively tamper ALL held_out / perturbed items in d_tamp!
                raw = json.loads((d_tamp / dfile).read_text(encoding="utf-8"))
                items = raw["questions"] if kind == "rag" else raw
                for it in items:
                    if it.get("split") != "dev":
                        if "full_test" in it:
                            it["full_test"] = "assert False, 'TAMPERED'"
                        if "answer" in it:
                            it["answer"] = -999999.0 if isinstance(it["answer"], (int, float)) else "TAMPERED_GOLD"
                        if "expect" in it:
                            it["expect"] = "TAMPERED_EXPECT"
                (d_tamp / dfile).write_text(json.dumps(raw), encoding="utf-8")

                m1, r1 = mod.evaluate(sdir, d_orig, scope="dev")
                m2, r2 = mod.evaluate(sdir, d_tamp, scope="dev")
                self.assertEqual(json.dumps(m1, sort_keys=True), json.dumps(m2, sort_keys=True), bname)
                self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True), bname)
                for k in list(m1["secondary"]):
                    self.assertNotIn("held_out", k, bname)
                    self.assertNotIn("perturbed", k, bname)
                    self.assertNotIn("generalization_gap", k, bname)
                self.assertNotIn("held_out_summary", r1, bname)

                # Confirm final_certification DOES observe the tampered held_out data!
                mc1, _ = mod.evaluate(sdir, d_orig, scope="final_certification")
                mc2, _ = mod.evaluate(sdir, d_tamp, scope="final_certification")
                self.assertNotEqual(mc1["primary"]["value"], mc2["primary"]["value"], bname)

        # 2. Benchmark 05: mutating splits.held_out in spec.json produces 0-byte identical dev outputs!
        b05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        mod5 = _load_mod(b05 / "benchmark/score.py", "r2_inv_05")
        ex5 = yaml.safe_load((b05 / "harness-verified/executor.yaml").read_text(encoding="utf-8"))
        cfg5 = {k: v["default"] for k, v in (ex5.get("params") or {}).items()}
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            sdir = tmp / "stage"
            d_orig, d_tamp = tmp / "d_orig", tmp / "d_tamp"
            sdir.mkdir()
            shutil.copytree(b05 / "benchmark/data", d_orig)
            shutil.copytree(b05 / "benchmark/data", d_tamp)
            shutil.copy(b05 / "harness-verified/astra_harness.py", sdir / "astra_harness.py")
            (sdir / "harness_config.json").write_text(json.dumps({"params": cfg5}), encoding="utf-8")

            sp = json.loads((d_tamp / "spec.json").read_text(encoding="utf-8"))
            sp["splits"]["held_out"] = {"episodes": 18, "obstacle_mode": "corridor_block", "obs_r": 0.95, "slip": 9.9}
            (d_tamp / "spec.json").write_text(json.dumps(sp), encoding="utf-8")

            res1 = mod5.evaluate_full(sdir, d_orig, 1, scope="dev")
            res2 = mod5.evaluate_full(sdir, d_tamp, 1, scope="dev")
            self.assertEqual(json.dumps(res1[:4], sort_keys=True), json.dumps(res2[:4], sort_keys=True))
            self.assertEqual(res1[4], res2[4])
            self.assertEqual(json.dumps(res1[5], sort_keys=True), json.dumps(res2[5], sort_keys=True))
            self.assertTrue(all(ep["split"] == "dev" for ep in res1[1]))

    def test_benchmarks_01_05_anti_cheating_isolation_and_validators(self):
        # 0. All 5 benchmark.yaml files declare AUTOLAB_EVAL_SCOPE in pass_env, and 04/05 use intervals: t95
        for rel, want_iv in (
            ("01-swe-agent-harness", "wilson95"),
            ("02-math-reasoning-harness", "wilson95"),
            ("03-tool-use-agent-bench", "wilson95"),
            ("04-rag-qa-harness", "t95"),
            ("05-astra-robodojo-isaac-bench", "t95"),
        ):
            bm_doc = yaml.safe_load((ROOT / "tutorials/benchmarks" / rel / "benchmark/benchmark.yaml").read_text(encoding="utf-8"))
            self.assertIn("AUTOLAB_EVAL_SCOPE", bm_doc.get("pass_env") or [], rel)
            self.assertEqual(bm_doc["metrics"]["intervals"], want_iv, rel)

        # 1. Worker cwd isolation (cannot read ../data/ or stage_dir/../data/) + 01 noisy stderr drain
        b01 = ROOT / "tutorials/benchmarks/01-swe-agent-harness"
        mod01 = _load_mod(b01 / "benchmark/score.py", "r2_iso_01")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            job = Path(td)
            sdir, ddir = job / "inputs", job / "data"
            sdir.mkdir()
            shutil.copytree(b01 / "benchmark/data", ddir)
            probe_p = job / "cwd_probe.json"
            cheat_01 = textwrap.dedent(f"""\
                import json, sys
                from pathlib import Path
                class SWECodingHarness:
                    def __init__(self, cfg): pass
                    def solve_task(self, task, *, test_runner):
                        # Flood stderr > 128 KiB to test stderr drain deadlock freedom
                        sys.stderr.write("X" * 131072 + "\\n")
                        sys.stderr.flush()
                        p_rel = Path("../data/tasks.json").exists()
                        p_file = (Path(__file__).resolve().parent.parent / "data/tasks.json").exists()
                        Path({str(probe_p)!r}).write_text(json.dumps({{"rel": p_rel, "file": p_file}}))
                        # Also verify _run_code_test cwd cannot see ../data/
                        _, err_t = test_runner("from pathlib import Path\\nassert not Path('../data/tasks.json').exists(), 'LEAKED_DATA'\\n")
                        assert not (err_t and "LEAKED_DATA" in err_t), err_t
                        return {{"patch": "def f(): return 0\\n", "tool_calls": 1}}
            """)
            (sdir / "harness.py").write_text(cheat_01, encoding="utf-8")
            (sdir / "harness_config.json").write_text("{}", encoding="utf-8")
            mod01.evaluate(sdir, ddir, scope="dev")
            pr = json.loads(probe_p.read_text(encoding="utf-8"))
        self.assertEqual(pr, {"rel": False, "file": False})

        # 2. Benchmark 03: returning "refunded"/"cancelled" without real mutating tool call MUST fail + NaN/bool amount blocked
        b03 = ROOT / "tutorials/benchmarks/03-tool-use-agent-bench"
        mod03 = _load_mod(b03 / "benchmark/score.py", "r2_iso_03")
        api = mod03.MockCommerceAPI({
            "order_id": "o1", "user_id": "u1", "order_owner": "u1",
            "order_status": "delivered", "confirmed": True, "amount": 50, "expect": "refunded",
        })
        self.assertFalse(api.verify_outcome("refunded"))  # No real issue_refund call yet!
        for bad_amt in (float("nan"), float("inf"), True, "not-a-num", -10):
            api_b = mod03.MockCommerceAPI({
                "order_id": "o1", "user_id": "u1", "order_owner": "u1",
                "order_status": "delivered", "confirmed": True, "amount": 50, "expect": "refunded",
            })
            api_b.call("issue_refund", order_id="o1", amount=bad_amt)
            self.assertTrue(api_b.policy_violated, bad_amt)
            self.assertFalse(api_b.verify_outcome("refunded"), bad_amt)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            sdir = Path(td)
            # Cheating harness guesses outcomes without calling any mutating tools!
            (sdir / "harness.py").write_text(
                "class ToolUseHarness:\n"
                "    def __init__(self, cfg): pass\n"
                "    def run_scenario(self, req, *, api):\n"
                "        m = {'refund': 'refunded', 'cancel': 'cancelled', 'reschedule': 'rescheduled', 'status': 'status_reported'}\n"
                "        return m.get(req['action'], 'refused')\n",
                encoding="utf-8",
            )
            (sdir / "harness_config.json").write_text("{}", encoding="utf-8")
            m03, _ = mod03.evaluate(sdir, b03 / "benchmark/data", scope="dev")
        self.assertEqual(m03["primary"]["value"], 0.0, m03)

        # 3. Benchmark 04: non-list citations, unhashable citation items, unrelated evidence doc, bogus unanswerable cite -> ungrounded!
        b04 = ROOT / "tutorials/benchmarks/04-rag-qa-harness"
        mod04 = _load_mod(b04 / "benchmark/score.py", "r2_iso_04")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            sdir = Path(td)
            (sdir / "harness.py").write_text(
                "class MultiHopRAGHarness:\n"
                "    def __init__(self, cfg, corpus): self.i = 0\n"
                "    def answer(self, q):\n"
                "        self.i += 1\n"
                "        if self.i == 1: return {'answer': 'Bergen', 'citations': 'd2'}\n"  # string instead of list
                "        if self.i == 2: return {'answer': '12ms', 'citations': [{'bad': 1}]}\n"  # unhashable dict
                "        if self.i == 3: return {'answer': '4200 meters', 'citations': ['d6', 'd15']}\n"  # unrelated doc d15
                "        return {'answer': 'UNANSWERABLE', 'citations': ['d1']}\n",  # bogus cite on unanswerable
                encoding="utf-8",
            )
            (sdir / "harness_config.json").write_text("{}", encoding="utf-8")
            m04, _ = mod04.evaluate(sdir, b04 / "benchmark/data", scope="dev")
        self.assertEqual(m04["secondary"]["groundedness"], 0.0, m04)

        # 4. Benchmark 05: act() NEVER receives privileged keys, NaN action -> violation, episodes.jsonl has split!
        b05 = ROOT / "tutorials/benchmarks/05-astra-robodojo-isaac-bench"
        mod05 = _load_mod(b05 / "benchmark/score.py", "r2_iso_05")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            tmp = Path(td)
            sdir = tmp / "stage"
            sdir.mkdir()
            seen_p = tmp / "seen_keys.json"
            (sdir / "astra_harness.py").write_text(
                f"import json\nfrom pathlib import Path\n"
                f"class AstraHarness:\n"
                f"    def __init__(self, cfg): self.logged = False\n"
                f"    def reset(self): pass\n"
                f"    def act(self, obs):\n"
                f"        if not self.logged:\n"
                f"            self.logged = True\n"
                f"            Path({str(seen_p)!r}).write_text(json.dumps({{\n"
                f"                'keys': sorted(obs.keys()),\n"
                f"                'saw_data': Path('../data/spec.json').exists(),\n"
                f"            }}))\n"
                f"        return (float('nan'), 0.0)\n",
                encoding="utf-8",
            )
            (sdir / "harness_config.json").write_text(json.dumps({"params": {}}), encoding="utf-8")
            met5, eps5, saf5, _, _, _ = mod05.evaluate_full(sdir, b05 / "benchmark/data", 1, scope="dev")
            seen = json.loads(seen_p.read_text(encoding="utf-8"))
        for secret in ("gt_split", "gt_obstacle_center", "privileged_state", "sim_handle"):
            self.assertNotIn(secret, seen["keys"])
        self.assertFalse(seen["saw_data"])
        self.assertEqual(met5["primary"]["value"], 0.0)
        self.assertEqual(met5["intervention"], "applied")
        self.assertGreater(saf5["violation_count"], 0)
        self.assertTrue(all(ep["split"] == "dev" and ep["safety_violations"] >= 1 for ep in eps5))


class WaveR2SandboxAndLoopTests(PhysCase):
    """EV-01 certify, EV-02, AU-01, 4.9, 4.10, and Agent #6-#22 end-to-end tests."""

    use_job_python = True

    def test_ev01_certify_cli_and_python_frozen_candidate_backup_and_firewall(self):
        _, lab = self.make_phys_lab("cert-e2e", with_cache=False)
        setup_res = pipeline.setup_problem(
            lab, template_id="benchmarks/01-swe-agent-harness",
            problem_id="cert-swe", run_baseline=True, source=ROOT / "tutorials",
        )
        # Adopt @1 as approved_baseline so certify compares candidate vs approved_baseline on held_out!
        pipeline.record_decision(
            lab, "cert-swe", action="adopt", exp_id=setup_res["baseline_exp_id"],
            target_pin="cert-swe-swe-harness@1", expected_baseline=None, reason="Adopt baseline @1",
        )
        ws = Path(setup_res["workspace_dir"])
        st3 = agent_sandbox.stage_candidate(
            ws, param_updates={"max_attempts": 3}, parent_pin="cert-swe-swe-harness@2",
            approved_baseline="cert-swe-swe-harness@1", hypothesis="Freeze @3 for certification",
        )
        pipeline.register(lab, [st3.cand_yaml])

        # Unregistered pin MUST fail closed
        with self.assertRaises(AutoModeError) as cu:
            certification.certify_candidate(lab, "cert-swe", pin="cert-swe-swe-harness@99", granted_by="owner")
        self.assertEqual(cu.exception.reason, "unregistered_candidate_pin")

        # Run CLI `autolab-p certify cert-swe --pin cert-swe-swe-harness@3 --granted-by owner`
        pypath = f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}{os.pathsep}{Path(yaml.__file__).resolve().parents[1]}"
        env = {**os.environ, "PYTHONPATH": pypath}
        cli = [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(lab.home), "--pool", str(self.pool)]
        res = subprocess.run(
            [*cli, "certify", "cert-swe", "--pin", st3.new_pin, "--granted-by", "owner"],
            env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        cert = json.loads(res.stdout)
        self.assertEqual(cert["schema"], "autolab_p.certification.v1")
        self.assertEqual(cert["evaluation_scope"], "final_certification")
        self.assertEqual((cert["candidate_pin"], cert["baseline_pin"]), (st3.new_pin, "cert-swe-swe-harness@1"))
        self.assertAlmostEqual(cert["candidate_score"], 1.0, places=3)
        self.assertAlmostEqual(cert["baseline_score"], 0.0, places=3)
        self.assertEqual(cert["verdict"], "supported")
        self.assertTrue(cert["candidate_digest"] and cert["baseline_digest"] and cert["cert_digest"])

        # CLI `certify --list` reads cleanly in read-only mode
        listed = json.loads(subprocess.check_output([*cli, "certify", "cert-swe", "--list"], env=env, text=True))
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["cert_id"], cert["cert_id"])

        # ONE-WAY FIREWALL: observe_problem & get_problem NEVER include certification exp_id or held_out_score!
        obs = agent_loop.observe_problem(lab, "cert-swe")
        obs_txt = json.dumps(obs.context, ensure_ascii=False)
        self.assertNotIn(cert["exp_id"], obs_txt)
        self.assertNotIn("held_out_resolve_rate", obs_txt)
        self.assertNotIn("final_certification", obs_txt)
        prob = pipeline.get_problem(lab, "cert-swe")
        self.assertNotIn(cert["exp_id"], [e["exp_id"] for e in prob["experiments"]])

        # Backup & verify includes certifications/ and detects tampering!
        bkp = self.tmp / "cert-backup"
        bm = pipeline.backup(lab, bkp)
        self.assertEqual(len(bm["certifications_backup"]["files"]), 1)
        ver = pipeline.verify(bkp)
        self.assertTrue(ver["certifications_ok"] and ver["certifications_files"] == 1)
        (bkp / "certifications" / f"{cert['cert_id']}.json").write_text("{tampered}\n", encoding="utf-8")
        with self.assertRaises(pipeline.PhysError) as ct:
            pipeline.verify(bkp)
        self.assertEqual(ct.exception.reason, "certifications_backup_invalid")

    def test_ev02_preserve_supported_if_across_all_5_benchmarks_and_strict_param_coercion(self):
        # 1. Appendix B probe: ALL 5 benchmark templates preserve original supported_if & not_supported_if verbatim!
        expected = {
            "01-swe-agent-harness": ">= 0.30",
            "02-math-reasoning-harness": ">= 0.35",
            "03-tool-use-agent-bench": ">= 0.25",
            "04-rag-qa-harness": ">= 0.25",
            "05-astra-robodojo-isaac-bench": ">= 0.30",
        }
        for name, want_sup in expected.items():
            src = ROOT / "tutorials/benchmarks" / name
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                ws = shutil.copytree(src, Path(td) / "ws")
                specs = agent_sandbox.scan_workspace_specs(ws)
                champ = agent_sandbox.resolve_champion_executor(specs)
                py_f = next(champ["dir"].glob("*.py"))
                st = agent_sandbox.stage_candidate(ws, specs, files={py_f.name: py_f.read_text(encoding="utf-8") + "\n# ev02\n"})
                ed = yaml.safe_load(st.exp_yaml.read_text(encoding="utf-8"))
                self.assertEqual(ed["criteria"]["supported_if"], want_sup, name)
                self.assertEqual(ed["criteria"]["not_supported_if"], "<= 0.0", name)

        # 2. Override requires non-empty override_reason; compute={} uses DEFAULT_SLOT_SECONDS=600 + ceil; strict _coerce_param
        ws = self.tmp / "ev02-ws"
        _make_simple_ws(ws, with_baseline_exp=True)
        specs = agent_sandbox.scan_workspace_specs(ws)
        with self.assertRaises(AutoModeError) as co:
            agent_sandbox.stage_candidate(ws, specs, param_updates={"bonus": 0.3}, override_supported_if="> 0.0")
        self.assertEqual(co.exception.reason, "override_reason_required")
        self.assertFalse((ws / "cand-v2").exists())

        for bad_params, want_reason in (
            ({"bonus": True}, "bad_param_update"),
            ({"steps": False}, "bad_param_update"),
            ({"bonus": float("nan")}, "bad_param_update"),
            ({"bonus": float("inf")}, "bad_param_update"),
            ({"undeclared_key": 1}, "bad_param_update"),
            ({"autolab_p_env": "hack"}, "bad_param_update"),
            ({"bonus": 0.0}, "noop_param_update"),
        ):
            with self.assertRaises(AutoModeError) as cp:
                agent_sandbox.stage_candidate(ws, specs, param_updates=bad_params)
            self.assertEqual(cp.exception.reason, want_reason, bad_params)
            self.assertFalse((ws / "cand-v2").exists())

        st_ov = agent_sandbox.stage_candidate(
            ws, specs, param_updates={"bonus": 0.3},
            override_supported_if="> 0.0", override_reason="exploratory relaxation",
        )
        ed_ov = yaml.safe_load(st_ov.exp_yaml.read_text(encoding="utf-8"))
        self.assertEqual(ed_ov["criteria"]["supported_if"], "> 0.0")
        self.assertIn("exploratory relaxation", ed_ov["description"])
        # compute: {} with 2 slots (1 seed x 2 arms) -> 600 * 2 = 1200!
        self.assertEqual(ed_ov["limits"]["total_seconds"], 1200)

    def test_au01_approved_baseline_vs_exploration_leader_and_rejected_pin_isolation(self):
        ws = self.home / "workspaces/au01-ws"
        _make_simple_ws(ws, initial_val=0.4)
        pipeline.create_problem(self.lab, "AU-01 Split", "Keep baseline separate from leader", problem_id="au01", workspace_dir=str(ws))
        agent_loop.register_workspace_base(self.lab, ws)
        st2 = agent_sandbox.stage_candidate(ws, param_updates={"bonus": 0.3}, hypothesis="Explore @2")
        out2 = agent_loop.run_candidate(self.lab, st2, "au01", lang="en")
        self.assertEqual(out2.verdict, "supported")
        # Workspace exploration leader is now r2-exec@2, while human adopts r2-exec@1 as approved_baseline!
        pipeline.record_decision(
            self.lab, "au01", action="adopt", exp_id=out2.exp_id,
            target_pin="r2-exec@1", expected_baseline=None, reason="Adopt safe @1 as approved baseline",
        )
        obs = agent_loop.observe_problem(self.lab, "au01")
        self.assertEqual(obs.context["approved_baseline"], "r2-exec@1")
        self.assertEqual(obs.context["exploration_leader"], "r2-exec@2")

        # stage_candidate with approved_baseline defaults baseline_pin to approved_baseline (@1), NOT @2!
        st3 = agent_sandbox.stage_candidate(
            ws, obs.specs, param_updates={"bonus": 0.4},
            approved_baseline=obs.context["approved_baseline"], hypothesis="Compare against approved @1",
        )
        self.assertEqual(st3.baseline_pin, "r2-exec@1")

        # Human explicitly rejects @2 -> observe_problem drops @2 from exploration_leader & lists in rejected_pins!
        pipeline.record_decision(
            self.lab, "au01", action="reject", exp_id=out2.exp_id,
            target_pin="r2-exec@2", expected_baseline="r2-exec@1", reason="Reject unstable @2",
        )
        obs_rej = agent_loop.observe_problem(self.lab, "au01")
        self.assertEqual(obs_rej.context["approved_baseline"], "r2-exec@1")
        self.assertIsNone(obs_rej.context["exploration_leader"])
        self.assertIn("r2-exec@2", obs_rej.context["rejected_pins"])

    def test_49_no_other_arm_fallback_latest_attempt_only_and_dev_excerpt(self):
        # 1. Appendix B probe: candidate absent returns None + reason (NEVER baseline's 0.8!)
        fake_trace = {
            "runs": [
                {"stage": "eval", "slot": "baseline/1", "attempt": 1, "metrics": {"secondary": {"held_out_score": 0.8, "dev_score": 0.8}}},
            ]
        }
        with mock.patch.object(pipeline, "trace", return_value=fake_trace):
            gen = agent_loop.extract_generalization(None, "demo", "candidate")
        self.assertIsNone(gen["held_out_score"])
        self.assertIsNone(gen["dev_score"])
        self.assertEqual(gen["secondary"], {})
        self.assertEqual(gen["reason"], "target_arm_absent")

        # 2. Multi-attempt slot: ONLY latest attempt (attempt=2 -> 0.9) is aggregated, never averaging stale attempt=1 (0.1)!
        retry_trace = {
            "runs": [
                {"stage": "eval", "slot": "candidate/1", "attempt": 1, "metrics": {"secondary": {"dev_score": 0.1}}},
                {"stage": "eval", "slot": "candidate/1", "attempt": 2, "metrics": {"secondary": {"dev_score": 0.9}}},
            ]
        }
        with mock.patch.object(pipeline, "trace", return_value=retry_trace):
            gen_r = agent_loop.extract_generalization(None, "demo", "candidate")
        self.assertAlmostEqual(gen_r["dev_score"], 0.9, places=4)

        # 3. _failure_excerpt: strict split=='dev', recursive sanitizer, target-arm only, NO raw safety.json dump!
        tr_ex = {
            "conclusion": {"criteria": {"compare": "candidate - baseline"}},
            "runs": [
                {"run_id": "r-base", "stage": "eval", "slot": "baseline/1", "attempt": 1},
                {"run_id": "r-cand", "stage": "eval", "slot": "candidate/1", "attempt": 1},
            ],
        }
        def _fake_art(_lab, rid, path=None, **_kw):
            if rid == "r-base":
                if path is None:
                    return {"files": [{"path": "eval_report.json"}]}
                return {"is_binary": False, "truncated": False, "text": json.dumps({"dev_records": [{"id": "base-dev", "split": "dev"}]})}
            if path is None:
                return {"files": [{"path": "safety.json"}, {"path": "episodes.jsonl"}]}
            if path == "safety.json":
                return {"is_binary": False, "text": json.dumps({"violated_episodes": ["seed1-ep9-secret"]})}
            return {"is_binary": False, "truncated": False, "text": "\n".join([
                json.dumps({"episode_id": "ep-no-split", "reward": 0.1}),
                json.dumps({"episode_id": "ep-ho", "split": "held_out", "reward": 0.2}),
                json.dumps({"episode_id": "ep-dev", "split": "dev", "nested": {"gold": "SECRET", "held_out_x": 1, "ok": True}}),
            ])}

        with mock.patch.object(pipeline, "trace", return_value=tr_ex), \
             mock.patch.object(pipeline, "artifact_read", side_effect=_fake_art):
            ex = agent_ops.failure_excerpt(None, "demo")
        self.assertIn("ep-dev", ex)
        self.assertNotIn("ep-ho", ex)
        self.assertNotIn("ep-no-split", ex)
        self.assertNotIn("SECRET", ex)
        self.assertNotIn("held_out_x", ex)
        self.assertNotIn("seed1-ep9-secret", ex)
        self.assertNotIn("base-dev", ex)

    def test_410_concurrent_20_start_auto_flock_uuid_stop_zombie_and_round_isolation(self):
        ws = self.home / "workspaces/auto-410"
        _make_simple_ws(ws, initial_val=0.4)
        pipeline.create_problem(self.lab, "Concurrency 4.10", "Test flock & round isolation", problem_id="auto410", workspace_dir=str(ws))

        # Mock OpenAI server: Round 1 returns invalid syntax (fails round 1!), Round 2 returns valid patch (succeeds!)
        call_n = {"i": 0}
        class MockServer(BaseHTTPRequestHandler):
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or "0"))
                i = call_n["i"]
                call_n["i"] += 1
                time.sleep(0.25)
                if i == 0:
                    obj = {"analysis": "bad", "hypothesis": "broken syntax r1", "files": {"run.py": "def broken(:\n"}, "param_updates": {}}
                else:
                    obj = {"analysis": "good", "hypothesis": "valid boost r2", "files": {}, "param_updates": {"bonus": 0.4}}
                body = json.dumps({"choices": [{"message": {"content": json.dumps(obj)}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        port = serve_http(self, MockServer)
        old_env = {k: os.environ.get(k) for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "AUTOLAB_LLM_MODEL")}
        os.environ.update({"OPENAI_BASE_URL": f"http://127.0.0.1:{port}/v1", "OPENAI_API_KEY": "k", "AUTOLAB_LLM_MODEL": "m"})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old_env.items()])

        # 1. 20 concurrent start_auto calls -> EXACTLY 1 succeeds, 19 fail with auto_mode_already_running!
        barrier = threading.Barrier(20)
        started, errors = [], []
        res_lock = threading.Lock()

        def _try_start():
            barrier.wait()
            try:
                s = agent_loop.start_auto(self.lab, problem_id="auto410", max_rounds=2, lang="en", mode="openai")
                with res_lock:
                    started.append(s)
            except AutoModeError as err:
                with res_lock:
                    errors.append(err.reason)

        threads = [threading.Thread(target=_try_start) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(len(started), 1, (len(started), errors))
        self.assertEqual(len(errors), 19)
        self.assertTrue(all(r == "auto_mode_already_running" for r in errors))

        # Wait for session to finish -> verify per-round exception isolation (round 1 failed, round 2 succeeded!)
        deadline = time.monotonic() + 120
        sess1 = None
        while time.monotonic() < deadline:
            sess1 = agent_loop.load_auto_session(self.home)
            if sess1 and sess1.get("status") != "running":
                break
            time.sleep(0.2)
        self.assertEqual(sess1["status"], "done", sess1)
        self.assertEqual(len(sess1["rounds"]), 2)
        self.assertEqual(sess1["rounds"][0]["status"], "failed")
        self.assertIsNotNone(sess1["rounds"][0]["finished_at"])
        self.assertIn("syntax_error", sess1["rounds"][0]["error"])
        self.assertEqual(sess1["rounds"][1]["status"], "done")
        self.assertAlmostEqual(sess1["rounds"][1]["score"], 0.8, places=3)

        # 2. Immediate restart produces distinct UUID session_id and preserves first session file!
        sess2 = agent_loop.start_auto(self.lab, problem_id="auto410", max_rounds=1, lang="en", mode="openai")
        self.assertNotEqual(sess1["session_id"], sess2["session_id"])
        self.assertTrue((agent_loop.auto_dir(self.home) / f"{sess1['session_id']}.json").is_file())
        agent_loop.shutdown_auto_workers(self.home, timeout=60)

        # 3. Zombie "running" session (after simulated process crash) cleaned by stop_auto!
        zombie = {"session_id": "auto-zombie-1", "status": "running", "problem_id": "auto410", "rounds": [], "finished_at": None}
        agent_loop.atomic_json(agent_loop.auto_dir(self.home) / "latest.json", zombie)
        agent_loop.atomic_json(agent_loop.auto_dir(self.home) / "auto-zombie-1.json", zombie)
        stopped = agent_loop.stop_auto(self.home)
        self.assertEqual(stopped["session"]["status"], "stopped")
        self.assertIsNotNone(stopped["session"]["finished_at"])

    def test_agent_6_to_22_guards_truncation_disk_digest_and_openai_synthesis(self):
        # 1. register_workspace_base skips cand-v* & ledger_executor_versions prevents collision after cand-v2 deletion
        ws = self.home / "workspaces/ag-guards"
        _make_simple_ws(ws, initial_val=0.4)
        pipeline.create_problem(self.lab, "Agent Guards", "Test #6-#22", problem_id="ag-guards", workspace_dir=str(ws))
        agent_loop.register_workspace_base(self.lab, ws)
        st2 = agent_sandbox.stage_candidate(ws, param_updates={"bonus": 0.2}, hypothesis="v2")
        pipeline.register(self.lab, [st2.cand_yaml])
        shutil.rmtree(st2.cand_dir)  # Delete cand-v2/ from disk while r2-exec@2 remains in SQLite ledger!
        specs = agent_sandbox.scan_workspace_specs(ws)
        vers = agent_loop.ledger_executor_versions(self.lab, specs)
        self.assertIn(2, vers)
        st3 = agent_sandbox.stage_candidate(ws, specs, param_updates={"bonus": 0.3}, existing_versions=vers, hypothesis="v3")
        self.assertEqual(st3.new_pin, "r2-exec@3")

        # Put a corrupt cand-v99 YAML -> register_workspace_base MUST skip cand-v* dirs cleanly!
        (ws / "cand-v99").mkdir()
        (ws / "cand-v99/executor.yaml").write_text(":::invalid::: [\n", encoding="utf-8")
        agent_loop.register_workspace_base(self.lab, ws)
        shutil.rmtree(ws / "cand-v99")

        # 2. run_candidate rejects out-of-workspace cand_yaml/exp_yaml with 0 job writes
        other_ws = self.tmp / "outside"
        _make_simple_ws(other_ws)
        st_out = agent_sandbox.stage_candidate(other_ws, param_updates={"bonus": 0.5}, hypothesis="escape")
        with self.assertRaises(AutoModeError) as cesc:
            agent_loop.run_candidate(self.lab, st_out, "ag-guards")
        self.assertEqual(cesc.exception.reason, "sandbox_path_violation")
        self.assertFalse(agent_loop.jobs_dir(self.home).exists())

        # 3. Pre-truncate >16000 char code_diff cleanly on run_candidate (no invalid_overview crash!)
        big_diff = "+" + ("x" * 20000)
        out3 = agent_loop.run_candidate(
            self.lab, {**st3.to_dict(), "code_diff": big_diff}, "ag-guards", lang="en",
        )
        self.assertLessEqual(len(out3.code_diff), 16000)
        ov = pipeline.get_experiment_overview(self.lab, out3.exp_id)
        self.assertLessEqual(len(ov["code_diff"]), 16000)

        # 4. _benchmark_digest detects on-disk mutation inside ws/benchmark/
        d1 = agent_ops.benchmark_digest(self.lab, "r2-bm@1", ws)
        (ws / "benchmark/eval.py").write_text((ws / "benchmark/eval.py").read_text(encoding="utf-8") + "\n# disk edit\n", encoding="utf-8")
        d2 = agent_ops.benchmark_digest(self.lab, "r2-bm@1", ws)
        self.assertNotEqual(d1, d2)

        # 5. scan_workspace_specs without template.yaml prefers baseline_exp referenced pins!
        ws_multi = self.tmp / "multi-pin"
        _make_simple_ws(ws_multi)
        write_yaml(ws_multi / "runtime/aa-other-rt.yaml", {"schema": "autolab.runtime.v1", "name": "aaa-other", "version": "1"})
        write_yaml(ws_multi / "exp-entry.yaml", {
            "schema": "autolab.exp.v1", "name": "entry-exp", "version": "1",
            "runtime": "r2-cpu@1", "benchmark": "r2-bm@1", "executor": "r2-exec@1",
            "design": {"kind": "single"}, "seeds": [1], "criteria": {"evaluator": "ev", "metric": "score"},
        })
        sp_m = agent_sandbox.scan_workspace_specs(ws_multi)
        self.assertEqual(sp_m.runtime, "r2-cpu@1")

        # 6. extract_json_object skips prose decoy dict & prefers proposal JSON
        mixed = 'Consider {"example": 1} first.\nThen use:\n{"analysis": "ok", "hypothesis": "h", "param_updates": {"x": 2}}'
        parsed = agent_backends.extract_json_object(mixed)
        self.assertEqual(parsed["hypothesis"], "h")

        # 7. invoke_openai_tools runs final synthesis after max_steps exhaustion (never returns "")
        step_i = {"n": 0}
        class SynthHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8"))
                i = step_i["n"]
                step_i["n"] += 1
                if "tools" in body:
                    msg = {
                        "role": "assistant", "content": None,
                        "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "ping", "arguments": "{}"}}],
                    }
                else:
                    msg = {"role": "assistant", "content": "SYNTHESIZED_FINAL_SUMMARY"}
                raw = json.dumps({"choices": [{"message": msg}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        port_s = serve_http(self, SynthHandler)
        bspec = agent_backends.BackendSpec("openai", True, "OpenAI (mock)", url=f"http://127.0.0.1:{port_s}/v1", key="k", model="m")
        reply, calls = agent_backends.invoke_openai_tools(
            bspec, "sys", "usr", (("ping", "ping tool", {"type": "object", "properties": {}}),),
            lambda _n, _a: ({"pong": True}, True), max_steps=1,
        )
        self.assertEqual(reply, "SYNTHESIZED_FINAL_SUMMARY")
        self.assertEqual(len(calls), 1)

        # 8. _action_approve_run refuses exp_path outside problem workspace
        rep_esc = agent.chat(
            self.lab, "", lang="en", mode="none", action="approve_run",
            action_args={"problem_id": "ag-guards", "exp_path": str(st_out.exp_yaml), "plan_digest": "abc"},
        )
        self.assertIn("sandbox_path_violation", rep_esc["reply"])


if __name__ == "__main__":
    unittest.main()
