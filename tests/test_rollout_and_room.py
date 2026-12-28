"""Unit tests for autolab_p.rollout (episodes, metrics, SVG) and autolab_p.room (idempotency, visibility, approval)."""

import json, tempfile, unittest
from pathlib import Path
from autolab_p import rollout, room, safety


class RolloutTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_recorder_and_evaluator_produce_valid_metrics_and_zero_js_svg(self):
        bounds = {"low": [-1.0, -1.0], "high": [1.0, 1.0]}
        mon = safety.SafetyMonitor(safety.SafetyEnvelope(workspace_bounds=bounds, max_joint_vel=1.0, on_violation="stop"))
        rec = rollout.RolloutRecorder(self.tmp / "exec_out", env_pin="planar@1", env_digest="a" * 64, safety_monitor=mon)
        mon.check("ep0", 1, position=[0.1, 0.2], joint_vel=[0.4, 0.4])
        rec.record_episode("ep0", success=True, reward=1.0, steps=10, trajectory=[[0.0, 0.0], [0.5, 0.5], [0.8, 0.8]], safety_violations=0)
        self.assertTrue(mon.check("ep1", 2, position=[1.2, 0.0], joint_vel=[2.0, 0.0])["violated"])
        rec.record_episode("ep1", success=False, reward=-0.5, steps=2, trajectory=[[0.0, 0.0], [1.2, 0.0]], safety_violations=1)
        written = rec.write()
        self.assertEqual((written["episode_count"], written["intervention"]), (2, "applied"))
        ev = rollout.write_evaluation(self.tmp / "eval_out", written["episodes"], written["safety"],
                                      trajectories=json.loads(Path(written["trajectory"]).read_text(encoding="utf-8")), workspace_bounds=bounds)
        m = ev["metrics"]
        self.assertEqual((m["schema"], m["primary"], m["secondary"]["violation_rate"], m["n"], m["not_judged"],
                          m["official"], m["task"], m["intervention"], m["interval"]["kind"]),
                         ("autolab.metrics.v1", {"name": "success_rate", "value": 0.5}, 0.5, 2, 0, "success", "success", "applied", "wilson95"))
        self.assertAlmostEqual(m["secondary"]["mean_reward"], 0.25)
        self.assertTrue((self.tmp / "eval_out/metrics.json").is_file())
        svg = (self.tmp / "eval_out/trajectory.svg").read_text(encoding="utf-8")
        self.assertTrue("<svg " in svg and "<polyline " in svg)
        self.assertNotRegex(svg, r"(?i)<script|\sstyle\s*=|\son[a-z]+\s*=|javascript:")

    def test_empty_rollout_yields_not_judged_and_svg_escapes_title(self):
        ev = rollout.evaluate_rollout([], {"intervention": "armed"}, trajectories=[])
        self.assertEqual((ev["metrics"]["official"], ev["metrics"]["intervention"]), ("not_judged", "armed"))
        svg = rollout.render_trajectory_svg([], title='<script>alert("x")</script>')
        self.assertTrue("<script" not in svg and "&lt;script&gt;" in svg)


class RoomTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_dynamic_participants_idempotency_conflict_visibility_and_seal(self):
        with self.assertRaises(room.RoomError): room.Room("run-1", [])
        r = room.Room("run-42", ["operator", "agent_a", "agent_b"])
        with self.assertRaises(room.RoomError) as ctx: r.post("stranger", "hi")
        self.assertEqual(ctx.exception.reason, "unknown_participant")
        with self.assertRaises(room.RoomError) as ctx: r.post("operator", "hi", audience=["stranger"])
        self.assertEqual(ctx.exception.reason, "unknown_audience")
        m1, m1_dup = r.post("operator", {"cmd": "ready"}, client_key="k1"), r.post("operator", {"cmd": "ready"}, client_key="k1")
        self.assertEqual((m1["seq"], m1["idempotent"], m1_dup["seq"], m1_dup["idempotent"], len(r.messages())), (1, False, 1, True, 1))
        with self.assertRaises(room.RoomError) as ctx: r.post("operator", {"cmd": "altered"}, client_key="k1")
        self.assertEqual((ctx.exception.reason, len(r.messages())), ("client_key_conflict", 1))
        self.assertEqual(r.post("agent_a", "handing object", audience=["agent_b"], client_key="k2")["seq"], 2)
        self.assertEqual(([m["seq"] for m in r.messages("agent_a")], [m["seq"] for m in r.messages("agent_b")],
                          [m["seq"] for m in r.messages("operator")], [m["seq"] for m in r.messages()]), ([1, 2], [1, 2], [1], [1, 2]))
        out = r.export_jsonl(self.tmp / "room.jsonl")
        lines = [json.loads(l) for l in Path(out["path"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual((out["count"], [l["seq"] for l in lines], lines[0]["run_id"]), (2, [1, 2], "run-42"))

    def test_authorize_run_callback_approval_denial_and_missing(self):
        with self.assertRaises(room.RoomError) as ctx: room.Room("run-noauth", ["human", "bot"]).authorize_run("bot", "move_arm")
        self.assertEqual(ctx.exception.reason, "no_authorizer")
        decisions = iter([{"approved": True, "approved_by": "human", "reason": "workspace clear"},
                          {"approved": False, "approved_by": "human", "reason": "obstacle detected"}])
        r = room.Room("run-auth", ["human", "bot"], authorizer=lambda rid, req, act, det: next(decisions))
        ok = r.authorize_run("bot", "grasp", details={"force_n": 4.0})
        self.assertEqual((ok["approved"], ok["approved_by"]), (True, "human"))
        with self.assertRaises(room.RoomError) as ctx: r.authorize_run("bot", "fast_swing")
        self.assertEqual((ctx.exception.reason, [m["body"]["approved"] for m in r.messages(kind="authorization")]),
                         ("authorization_denied", [True, False]))


if __name__ == "__main__":
    unittest.main()
