"""End-to-end and unit verification of Tutorial 07: Astra Sensor-Only Harness for RoboDojo 5-Capability Benchmark."""

import json, os, sys, tempfile, unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from autolab import pipeline as core_pipeline, ui as core_ui
from autolab_p import env as env_module, pipeline, sim
from fakes import fake_isaac_env
from support import ROOT, PhysCase, load_mod, serve_http, sha

T7 = ROOT / "tutorials/physical/07-astra-robodojo-harness"
if str(T7 / "executor") not in sys.path:
    sys.path.insert(0, str(T7 / "executor"))
ASTRA_CLIENT = load_mod("astra_client", T7 / "executor/astra_client.py", register=True)
ASTRA_SUP = load_mod("astra_supervisor", T7 / "executor/astra_supervisor.py", register=True)
XPL = load_mod("xpolicylab_adapter", T7 / "executor/xpolicylab_adapter.py", register=True)
RD_ENV = load_mod("robodojo_env", T7 / "executor/robodojo_env.py", register=True)
RD_SCORE = load_mod("t7_score", T7 / "benchmark/score.py", register=True)


class Tutorial07AstraRoboDojoTests(PhysCase):
    use_job_python = True

    def test_sensor_only_isolation_rejects_oracle_fields_and_live_http_backends(self):
        brain = ASTRA_CLIENT.AstraBrain(backend="heuristic_astra")
        for key in ("world_pose", "ground_truth", "scene_truth", "usd_path", "top_view", "object_world_position", "evaluation", "physics_qa"):
            with self.assertRaises(ASTRA_CLIENT.SensorIsolationError) as ctx:
                brain.decide({"proprio_ee": [0, 0, 0.2], "nested": [{key: [1, 2, 3]}]})
            self.assertEqual(ctx.exception.reason, "privileged_field_forbidden")
            self.assertTrue(any(key in p for p in ctx.exception.forbidden_paths))
        cleaned = ASTRA_CLIENT.sanitize_for_log({"api_key": "secret-val", "wrist_rgb_b64": "A" * 100, "step": 1})
        self.assertEqual(cleaned["api_key"], "<redacted>")
        self.assertTrue(cleaned["wrist_rgb_b64"].startswith("<omitted:"))
        for bad in ({"skill": "teleport_object", "args": {}, "rationale": "x"},
                    {"skill": "observe_scene", "args": {}, "rationale": "x", "extra": 1}):
            with self.assertRaises(ASTRA_CLIENT.PlannerError):
                ASTRA_CLIENT.validate_skill_decision(bad)
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                seen.append((self.path, body))
                dec = json.dumps({"skill": "observe_scene", "args": {}, "rationale": "scan"})
                resp = json.dumps({"output_text": dec} if self.path == "/v1/responses" else {"choices": [{"message": {"content": dec}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            def log_message(self, fmt, *args): pass
        port = serve_http(self, Handler)
        obs = {"step": 0, "proprio_ee": [0, 0, 0.25], "wrist_rgb_detections": []}
        self.assertEqual(ASTRA_CLIENT.AstraBrain(backend="codex_app_server", api_base=f"http://127.0.0.1:{port}/v1/responses").decide(obs)["skill"], "observe_scene")
        self.assertEqual(ASTRA_CLIENT.AstraBrain(backend="openai_compat", api_base=f"http://127.0.0.1:{port}/v1").decide(obs)["skill"], "observe_scene")
        self.assertEqual((len(seen), seen[0][1]["model"], seen[0][1]["reasoning"]["effort"], seen[0][1]["tools"], seen[1][1]["tools"]),
                         (2, "gpt-6-astra", "medium", [], []))

    def test_supervisor_fencing_failure_signature_cycle_breaker_and_memory(self):
        self.assertEqual(ASTRA_SUP.reason_class("grasp_slip_err=0.0124 at 0xdeadbeef"),
                         ASTRA_SUP.reason_class("grasp_slip_err=0.0189 at 0xcafebabe"))
        self.assertEqual(ASTRA_SUP.failure_signature("grasp_target", {"target": "cube_b"}, "grasp_slip_err=0.012"),
                         ASTRA_SUP.failure_signature("grasp_target", {"target": "cube_b"}, "grasp_slip_err=0.015"))
        for seq, want in ((["a", "b"] * 2, 2), (["a", "b", "c"] * 2, 3), (list("abcdef") * 2, 6)):
            self.assertEqual(ASTRA_SUP.detect_cycle(seq), {"cycle_detected": True, "period": want})
        self.assertFalse(ASTRA_SUP.detect_cycle(["a", "b", "c", "d"])["cycle_detected"])
        sup = ASTRA_SUP.AstraSupervisor(session_id="s-1")
        sup.reset(session_id="s-1")
        self.assertTrue(sup.check_fence(session_id="s-1", epoch=sup.epoch)["ok"])
        self.assertEqual(sup.check_fence(session_id="other", epoch=sup.epoch)["reason"], "session_mismatch")
        self.assertEqual(sup.check_fence(session_id="s-1", epoch=sup.epoch - 1)["reason"], "epoch_mismatch")
        self.assertFalse(sup.record_outcome("grasp_target", {"target": "cube_b"}, ok=False, reason="grasp_slip_err=0.012")["blocked"])
        self.assertTrue(sup.record_outcome("grasp_target", {"target": "cube_b"}, ok=False, reason="grasp_slip_err=0.013")["blocked"])
        mem = ASTRA_SUP.EpisodicMemory()
        mem.remember("hidden_location", "left_cup", step=0)
        self.assertEqual((mem.recall("hidden_location"), mem.writes, mem.reads), ("left_cup", 1, 1))
        chunks = ASTRA_SUP.compile_skill_to_chunks("approach_target", {"target": "blue_cube"},
                                                   {"proprio_ee": [0.0, 0.0, 0.25], "wrist_rgb_detections": [{"name": "blue_cube", "egocentric_offset": [-0.1, 0.1, -0.15]}]})
        self.assertTrue(chunks and all(len(c) == 5 for c in chunks))

    def _run_suite_caps(self, suite, adapter, seed=7, prefix="ep"):
        loop_break = mem_rw = False
        for cap in RD_ENV.CAPABILITIES:
            obs = suite.reset_task(cap, seed=seed)
            adapter.handle({"cmd": "PREPARE_CASE", "case_id": f"{cap}-0", "capability": cap, "instruction": suite.instruction})
            adapter.handle({"cmd": "RESET", "episode_id": f"{prefix}-{cap}"})
            for _ in range(16):
                inf = adapter.handle({"cmd": "INFER", "obs": obs})
                res = suite.execute_skill(inf["skill"], inf["args"], inf["action_chunk"])
                adapter.record_skill_outcome(inf["skill"], inf["args"], ok=res["ok"], reason=res["reason"])
                obs = suite.get_egocentric_obs()
                if res["done"]: break
            tr = adapter.handle({"cmd": "TRIAL_END"})
            if cap == "memory" and tr["memory_writes"] >= 1 and tr["memory_reads"] >= 1: mem_rw = True
            if cap == "long_horizon" and tr["loop_breaks"] >= 1: loop_break = True
            self.assertTrue(suite.evaluate_task_truth()["success"], (cap, suite.evaluate_task_truth()))
        return mem_rw, loop_break

    def test_xpolicylab_adapter_protocol_lifecycle_and_five_capabilities(self):
        suite, adapter = RD_ENV.KinematicRoboDojoSuite(), XPL.AstraXPolicyAdapter(mode="astra")
        h = adapter.handle({"cmd": "HELLO"})
        self.assertTrue(h["ok"] and h["sensor_only"] and h["action_dim"] == 5)
        self.assertEqual(self._run_suite_caps(suite, adapter), (True, True))
        self.assertTrue(adapter.handle({"cmd": "CLOSE"})["closed"])

    def test_cpu_ab_experiment_supported_five_capabilities_and_intervention_axis(self):
        pipeline.register_env(self.lab, [T7 / "environment/env-cpu.yaml"])
        pipeline.register(self.lab, [T7 / "runtime/runtime-cpu.yaml", T7 / "executor/executor-reactive.yaml",
                                     T7 / "executor/executor-astra.yaml", T7 / "benchmark/benchmark.yaml"])
        planned = pipeline.plan_physical(self.lab, T7 / "exp-robodojo-ab.yaml")
        self.assertIn("robodojo-suite@1", planned["environments"])
        self.assertFalse(planned["clearance_required"])
        done = pipeline.run_physical(self.lab, T7 / "exp-robodojo-ab.yaml", planned["plan_digest"], "owner")
        self.assertEqual((done["verdict"], done["final"], bool(done["problems"]), done["arms"]["astra"]["mean"],
                          done["arms"]["reactive"]["mean"], done["delta"]["mean"]), ("supported", True, False, 1.0, 0.0, 1.0))
        traced = pipeline.trace(self.lab, done["exp_id"])
        evals = {r["slot"]: r for r in traced["runs"] if r["stage"] == "eval"}
        execs = {r["slot"]: r for r in traced["runs"] if r["stage"] == "exec"}
        self.assertEqual(len(evals), 6)
        self.assertTrue(all(evals[f"reactive/{s}"]["intervention"] == "applied" for s in (1, 2, 3)))
        self.assertTrue(all(evals[f"astra/{s}"]["intervention"] == "not_triggered" for s in (1, 2, 3)))
        expected = {"episodes.jsonl", "safety.json", "trajectory.json", "astra_trace.jsonl", "xpolicylab_trace.jsonl"}
        for slot in ("reactive/1", "astra/1"):
            self.assertEqual({f["path"] for f in pipeline.artifact_read(self.lab, execs[slot]["run_id"])["files"]}, expected)
        a_rep = json.loads(pipeline.artifact_read(self.lab, evals["astra/1"]["run_id"], path="robodojo_report.json")["text"])
        r_rep = json.loads(pipeline.artifact_read(self.lab, evals["reactive/1"]["run_id"], path="robodojo_report.json")["text"])
        self.assertTrue(a_rep["summary"]["protocol_ok"] and a_rep["summary"]["sensor_only_audit_ok"])
        self.assertEqual((a_rep["summary"]["overall_success_rate"], a_rep["summary"]["capabilities"], r_rep["summary"]["overall_success_rate"]),
                         (1.0, {c: 1.0 for c in RD_ENV.CAPABILITIES}, 0.0))
        self.assertGreater(r_rep["summary"]["violation_rate"], 0.0)
        svg = pipeline.artifact_read(self.lab, evals["astra/1"]["run_id"], path="trajectory.svg")["text"]
        self.assertIn("<polyline", svg)
        self.assertNotIn("<script", svg)
        insp = pipeline.inspect_physical(self.lab, done["exp_id"])
        self.assertEqual((insp["verdict"], set(insp["interventions"]), insp["total_episodes"]), ("supported", {"applied", "not_triggered"}, 30))
        _, _, exp_html, _, _ = core_ui.view_exp(core_pipeline.Lab(self.lab.home, read_only=True), done["exp_id"])
        self.assertIn("intervention: applied", exp_html)
        self.assertIn(">5/5 ok</span>", exp_html)

    def test_isaac_robodojo_suite_inline_usd_mock_physx_and_fail_closed_gpu_placement(self):
        self.assertTrue((T7 / "environment/robodojo_cell.usda").is_file() and not (T7 / "executor/robodojo_cell.usda").exists())
        pipeline.register_env(self.lab, [T7 / "environment/env-isaac.yaml"])
        pipeline.register(self.lab, [T7 / "runtime/runtime-isaac.yaml", T7 / "executor/executor-reactive-isaac.yaml",
                                     T7 / "executor/executor-astra-isaac.yaml", T7 / "benchmark/benchmark.yaml"])
        rec = pipeline.resolve_env(self.lab, "robodojo-isaac@1")
        self.assertEqual(rec["files"][0]["sha256"], sha(T7 / "environment/robodojo_cell.usda"))
        p_ab = pipeline.plan_physical(self.lab, T7 / "exp-robodojo-isaac-ab.yaml")
        self.assertIn("robodojo-isaac@1", p_ab["environments"])
        self.assertEqual((len(p_ab["slots"]), p_ab["placement"]["exec:robodojo-astra-isaac@1"]["refused"],
                          p_ab["placement"]["exec:robodojo-reactive-isaac@1"]["refused"]), (4, "no_placement", "no_placement"))
        added = {}
        class _Scene:
            def add(self, prim):
                added[prim.prim_path] = prim
                return prim
        class _World:
            def __init__(self): self.scene, self.resets, self.steps = _Scene(), [], 0
            def reset(self, soft=False): self.resets.append(soft)
            def step(self, render=False):
                self.steps += 1
                added["/World/ActiveObject"].pos[2] = max(0.045, added["/World/ActiveObject"].pos[2] - 0.005)
        jdir = self.tmp / "isaac-t7-job"
        jdir.mkdir()
        cfg_p = jdir / "autolab-config.json"
        cfg_p.write_text(json.dumps({"seed": 1, "params": {env_module.ENV_PARAM_KEY: env_module.encode_env_param(rec, self.lab.home)}, "caches": {}}), encoding="utf-8")
        fake_world = _World()
        with mock.patch.dict(sys.modules, fake_isaac_env()):
            with sim.SimSession.from_env(config_path=cfg_p, out_dir=self.tmp / "isaac-t7-out") as sess:
                suite = RD_ENV.IsaacRoboDojoSuite(sess, world=fake_world)
                self.assertTrue(suite.physx_active and suite.scene_usd_verified)
                for p in ("/World/GroundPlane", "/World/WorkTable", "/World/OccluderScreen", "/World/ActiveObject", "/World/ArmJawL", "/World/ArmJawR"):
                    self.assertIn(p, added)
                adapter = XPL.AstraXPolicyAdapter(mode="astra")
                adapter.handle({"cmd": "HELLO"})
                self._run_suite_caps(suite, adapter, seed=1, prefix="i")
                adapter.handle({"cmd": "CLOSE"})
                self.assertEqual(fake_world.resets, [False, True, True, True, True])
                self.assertTrue(suite.physx_settled_zs)

    def test_uds_bridge_proxy_audit_and_honest_smoke_tiers(self):
        troot = ROOT / "tutorials/physical"
        keep_real = {"04-mujoco-control/runtime/runtime.yaml", "04-mujoco-control/environment/env-real.yaml", "04-mujoco-control/exp-real-cell.yaml",
                     "05-isaac-sim-control/runtime/runtime.yaml", "06-heterogeneous-handover-harness/runtime/runtime-isaac.yaml", "07-astra-robodojo-harness/runtime/runtime-isaac.yaml"}
        for tut in ("04-mujoco-control", "05-isaac-sim-control", "06-heterogeneous-handover-harness", "07-astra-robodojo-harness"):
            for yp in sorted((troot / tut).rglob("*.yaml")):
                rel, txt = yp.relative_to(troot).as_posix(), yp.read_text(encoding="utf-8")
                if rel in keep_real: self.assertIn("evidence_tier: real", txt, rel)
                elif "evidence_tier:" in txt: self.assertIn("evidence_tier: smoke", txt, rel)
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            sock, host_audit = Path(td) / "infer.sock", Path(td) / "host_bridge_audit.jsonl"
            def _handler(route, req):
                if route == "/xpolicylab": return {"ok": True, "protocol": "xpolicylab.v1", "echo_cmd": req.get("cmd")}
                p = req.get("params") or {}
                return {"jsonrpc": "2.0", "id": req.get("id", 1), "result": ASTRA_CLIENT._heuristic_astra_decide(
                    p["observation"], p.get("memory_notes") or {}, p.get("recent_history") or {}, loop_alert=p.get("loop_alert"))}
            with ASTRA_CLIENT.AuditedUDSProxy(sock, _handler, bridge_name="inference", audit_log=host_audit) as proxy:
                with mock.patch.dict(os.environ, {"AUTOLAB_BRIDGE_INFERENCE": str(sock)}):
                    adapter, suite = XPL.AstraXPolicyAdapter(mode="astra", backend="uds_bridge"), RD_ENV.KinematicRoboDojoSuite()
                    obs = suite.reset_task("generalization", seed=7)
                    adapter.handle({"cmd": "HELLO"})
                    adapter.handle({"cmd": "PREPARE_CASE", "case_id": "g7", "capability": "generalization", "instruction": suite.instruction})
                    adapter.handle({"cmd": "RESET", "episode_id": "ep0"})
                    for _ in range(12):
                        inf = adapter.handle({"cmd": "INFER", "obs": obs})
                        res = suite.execute_skill(inf["skill"], inf["args"], inf["action_chunk"])
                        adapter.record_skill_outcome(inf["skill"], inf["args"], ok=res["ok"], reason=res["reason"])
                        obs = suite.get_egocentric_obs()
                        if res["done"]: break
                    adapter.handle({"cmd": "TRIAL_END"})
                    adapter.handle({"cmd": "CLOSE"})
                    self.assertTrue(suite.evaluate_task_truth()["success"])
                    out_dir = Path(td) / "out"
                    exported = adapter.export_traces(out_dir)
                    self.assertGreaterEqual(exported["bridge_events"], 3)
                    lines = [json.loads(l) for l in (out_dir / "bridge_audit.jsonl").read_text(encoding="utf-8").splitlines()]
                    self.assertEqual((len(lines), len(proxy.records)), (exported["bridge_events"], exported["bridge_events"]))
                    self.assertTrue(all(r["bridge"] == "inference" and r["status"] == 200 and len(r["resp_sha256"]) == 64 for r in lines))
                    x_res = XPL.call_uds_xpolicylab({"cmd": "HELLO"}, sock_path=str(sock))
                    self.assertTrue(x_res["ok"] and x_res["echo_cmd"] == "HELLO")


if __name__ == "__main__":
    unittest.main()
