"""Unit and adversarial tests for autolab_p.env and autolab_p.safety."""

import os, tempfile, time, unittest
from pathlib import Path
import yaml

from autolab_p import env, safety
from support import sha, write_yaml

def sim_env(name="reach-sim", version="1", **overrides):
    return {"schema": "autolab_p.environment.v1", "name": name, "version": version, "mode": "sim", "evidence_tier": "smoke",
            "simulator": {"engine": "planar-2d", "version": "1.0", "timestep_s": 0.02, "max_episode_steps": 50},
            "embodiment": {"kind": "planar_arm", "dof": 2, "sensors": ["joint_pos", "joint_vel"]},
            "safety": {"workspace_bounds": {"low": [-1.0, -1.0], "high": [1.0, 1.0]}, "max_joint_vel": 1.5,
                       "max_force_n": 20.0, "max_steps": 50, "watchdog_s": 0.1, "on_violation": "stop", "require_clearance": False},
            "params": {"friction": 0.1}, **overrides}


class EnvTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp, self.home = Path(d.name), Path(d.name) / "home"
        self.home.mkdir()

    def test_validate_and_reject_machine_identity_and_bad_bounds(self):
        self.assertEqual(env.validate_env(sim_env())["schema"], env.ENV_SCHEMA)
        for bad in ({**sim_env(), "host": "lab-box"}, sim_env(params={"gpu_uuid": "GPU-0000"}),
                    sim_env(params={"nested": {"serial_number": "SN-123"}}), sim_env(params={"local_path": "/tmp/foo"})):
            with self.assertRaises(env.EnvError) as ctx: env.validate_env(bad)
            self.assertEqual(ctx.exception.reason, "invalid_environment")
        for bounds in ({"low": [1.0, 0.0], "high": [1.0, 1.0]}, {"low": [0.0], "high": [1.0, 2.0]}):
            bad = sim_env()
            bad["safety"]["workspace_bounds"] = bounds
            with self.assertRaises(env.EnvError): env.validate_env(bad)

    def test_immutable_pin_registry_idempotency_conflict_and_tamper_detection(self):
        e1 = env.register_env(self.home, sim_env(version="1"))
        e1_dup = env.register_env(self.home, sim_env(version="1"))
        self.assertEqual((e1["already_registered"], e1["pin"], e1_dup["already_registered"], e1_dup["digest"]), (False, "reach-sim@1", True, e1["digest"]))
        with self.assertRaises(env.EnvError) as ctx: env.register_env(self.home, sim_env(version="1", params={"friction": 0.9}))
        self.assertEqual((ctx.exception.reason, env.resolve_env(self.home, "reach-sim@1")["digest"]), ("pin_conflict", e1["digest"]))
        e2 = env.register_env(self.home, sim_env(version="2", params={"friction": 0.9}))
        self.assertNotEqual(e1["digest"], e2["digest"])
        self.assertEqual([x["pin"] for x in env.list_envs(self.home)], ["reach-sim@1", "reach-sim@2"])
        enc = env.encode_env_param(e1)
        self.assertEqual(env.from_config({"params": {env.ENV_PARAM_KEY: enc}})["digest"], e1["digest"])
        with self.assertRaises(env.EnvError) as ctx: env.decode_env_param(enc.replace("0.1", "0.9"))
        self.assertEqual(ctx.exception.reason, "env_tampered")
        rp = self.home / "environments/reach-sim@1.json"
        os.chmod(rp, 0o644)
        rp.write_text(rp.read_text().replace("0.1", "0.2"), encoding="utf-8")
        with self.assertRaises(env.EnvError) as ctx: env.resolve_env(self.home, "reach-sim@1")
        self.assertEqual(ctx.exception.reason, "env_tampered")

    def test_asset_pinning_digest_verification_and_symlink_refusal(self):
        edir = self.tmp / "env-pkg"
        edir.mkdir()
        mesh = edir / "scene.xml"
        mesh.write_text("<scene/>", encoding="utf-8")
        h = sha(mesh)
        rec = env.register_env(self.home, write_yaml(edir / "environment.yaml", sim_env(
            name="asset-sim", assets=[{"name": "scene", "file": "scene.xml", "digest": f"sha256:{h}"}])))
        self.assertEqual((len(rec["files"]), rec["files"][0]["sha256"]), (1, h))
        blob = self.home / "environments/blobs" / h
        os.chmod(blob, 0o644)
        blob.write_bytes(b"<tampered/>")
        with self.assertRaises(env.EnvError) as ctx: env.resolve_env(self.home, "asset-sim@1")
        self.assertEqual(ctx.exception.reason, "env_tampered")
        (edir / "link.xml").symlink_to(mesh)
        with self.assertRaises(env.EnvError) as ctx:
            env.register_env(self.home, write_yaml(edir / "bad.yaml", sim_env(
                name="sym-sim", assets=[{"name": "scene", "file": "link.xml", "digest": f"sha256:{h}"}])))
        self.assertEqual(ctx.exception.reason, "missing_asset")


class SafetyTests(unittest.TestCase):
    def test_envelope_checks_clamping_and_five_intervention_states(self):
        envelope = safety.SafetyEnvelope.from_env(sim_env())
        self.assertEqual(safety.SafetyMonitor(envelope).intervention, "armed")
        m_clean = safety.SafetyMonitor(envelope)
        self.assertFalse(m_clean.check("ep0", 1, position=[0.2, -0.3], joint_vel=[0.5, -1.0], force_n=5.0, dt_s=0.02)["violated"])
        self.assertEqual(m_clean.intervention, "not_triggered")
        m_bad = safety.SafetyMonitor(envelope)
        v1 = m_bad.check("ep0", 1, position=[1.5, 0.0], joint_vel=[2.5, 0.0], force_n=25.0, dt_s=0.5)
        self.assertEqual((v1["violated"], v1["action"], {x["kind"] for x in v1["violations"]}, m_bad.intervention, m_bad.to_dict()["violated_episodes"]),
                         (True, "stop", {"workspace_bounds", "max_joint_vel", "max_force_n", "watchdog_s"}, "applied", ["ep0"]))
        m_obs = safety.SafetyMonitor(envelope)
        m_obs.check("ep0", 1, position=[0.0, 0.0])
        m_obs.record_observed("ep0", 2, "human_override", "operator paused")
        self.assertEqual(m_obs.intervention, "observed")
        m_bad.release("operator_cleared")
        self.assertEqual((m_bad.intervention, m_bad.to_dict()["release_reason"]), ("released", "operator_cleared"))
        self.assertEqual((envelope.clamp_velocity([3.0, -2.0]), envelope.clamp_position([2.0, -2.0])), ([1.5, -1.5], [1.0, -1.0]))

    def test_require_clearance_fail_closed(self):
        self.assertIsNone(safety.require_clearance(sim_env(), None))
        for sp in (sim_env(safety={**sim_env()["safety"], "require_clearance": True}), sim_env(name="hil-arm", mode="hardware_in_loop"), sim_env(name="real-arm", mode="real_robot")):
            for bad in (None, {}, {"approved_by": "owner"}, {"approved_by": " ", "reason": "ok"}):
                with self.assertRaises(safety.SafetyError) as ctx: safety.require_clearance(sp, bad)
                self.assertEqual(ctx.exception.reason, "hardware_clearance_required")
            with self.assertRaises(safety.SafetyError) as ctx:
                safety.require_clearance(sp, {"approved_by": "owner", "reason": "ok", "expires_at": time.time() - 5})
            self.assertEqual(ctx.exception.reason, "hardware_clearance_expired")
            ok = safety.require_clearance(sp, {"approved_by": "owner", "reason": "bench test", "ticket": "HW-1", "expires_at": time.time() + 300})
            self.assertEqual((ok["approved_by"], ok["ticket"]), ("owner", "HW-1"))


if __name__ == "__main__":
    unittest.main()
