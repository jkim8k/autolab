"""Tests for autolab_p.sim bridges, probing, onboarding, scaffolding, CLI, MCP (28 tools), and T05 Articulation."""

import hashlib, json, os, subprocess, sys, unittest
from pathlib import Path
from unittest import mock

from autolab_p import env as env_module, mcp, pipeline, scaffold as scaffold_module, sim
from fakes import FakeTensor, fake_isaac_env, make_fake_mujoco
from support import AUTOLAB_ROOT, ROOT, PhysCase, load_mod, mcp_call, write_yaml


class SimBridgeTests(PhysCase):
    def _register_sim_env(self, *, name="mj-reach", on_violation="stop", dr=None, with_scene=True):
        edir = self.tmp / f"env-{name}"
        edir.mkdir(parents=True, exist_ok=True)
        doc = {
            "schema": "autolab_p.environment.v1", "name": name, "version": "1", "mode": "sim", "evidence_tier": "smoke",
            "simulator": {"engine": "mujoco", "timestep_s": 0.005, "max_episode_steps": 40, **({"domain_randomization": dr} if dr else {})},
            "embodiment": {"kind": "planar_arm", "dof": 2},
            "safety": {"workspace_bounds": {"low": [-1.0, -1.0, -0.5], "high": [1.0, 1.0, 1.5]},
                       "max_joint_vel": 1.5, "max_force_n": 25.0, "on_violation": on_violation},
            "params": {"episodes_per_seed": 3, "goal_tolerance": 0.05},
        }
        if with_scene:
            xml_p = edir / "planar_reach.xml"
            xml_p.write_text(sim.DEFAULT_PLANAR_MJCF, encoding="utf-8")
            doc["assets"] = [{"name": "scene", "file": "planar_reach.xml", "digest": f"sha256:{hashlib.sha256(xml_p.read_bytes()).hexdigest()}"}]
        return env_module.register_env(self.home, write_yaml(edir / "env.yaml", doc)), edir

    def _cfg(self, rec, job_dir, *, seed=7, extra=None, caches=None, inline=False):
        job_dir.mkdir(parents=True, exist_ok=True)
        encoded = env_module.encode_env_param(rec, self.home if inline else None)
        p = job_dir / "autolab-config.json"
        p.write_text(json.dumps({"seed": seed, "params": {env_module.ENV_PARAM_KEY: encoded, **(extra or {})}, "caches": caches or {}}), encoding="utf-8")
        return p

    def test_sim_session_asset_resolve_tamper_refusal_and_score_stage(self):
        rec, _ = self._register_sim_env(name="asset-check")
        job_dir, out_dir = self.tmp / "job1", self.tmp / "out1"
        cfg_path = self._cfg(rec, job_dir)
        s_miss = sim.SimSession.from_env(config_path=cfg_path, out_dir=out_dir)
        for asset, reason in (("scene", "missing_asset"), ("nonexistent", "unknown_asset")):
            with self.assertRaises(sim.SimError) as ctx:
                s_miss.resolve_asset(asset)
            self.assertEqual(ctx.exception.reason, reason)
        (job_dir / "planar_reach.xml").write_text("<mujoco/>", encoding="utf-8")
        with self.assertRaises(sim.SimError) as ctx:
            s_miss.resolve_asset("scene")
        self.assertEqual(ctx.exception.reason, "asset_tampered")
        (job_dir / "planar_reach.xml").unlink()
        cache_dir = self.tmp / "cache-assets"
        cache_dir.mkdir()
        (cache_dir / "planar_reach.xml").write_text(sim.DEFAULT_PLANAR_MJCF, encoding="utf-8")
        with mock.patch.dict(os.environ, {"AUTOLAB_CACHE_SCENES": str(cache_dir)}):
            self.assertEqual(s_miss.resolve_asset("scene"), (cache_dir / "planar_reach.xml").resolve())
        fail_out = self.tmp / "fail-out"
        with self.assertRaises(RuntimeError):
            with sim.SimSession.from_env(config_path=cfg_path, out_dir=fail_out):
                raise RuntimeError("boom")
        self.assertFalse((fail_out / "episodes.jsonl").exists())
        with sim.SimSession.from_env(config_path=cfg_path, out_dir=out_dir) as sess:
            for ep in sess.episodes(3):
                ep.step(position=[0.1, 0.2, 0.2], joint_vel=[0.5, 0.5], force_n=2.0, reward=1.0, done=True, success=True)
        eval_job, eval_out = self.tmp / "eval-job", self.tmp / "eval-out"
        (eval_job / "inputs").mkdir(parents=True)
        (eval_job / "data").mkdir()
        for name in ("episodes.jsonl", "safety.json", "trajectory.json"):
            (eval_job / "inputs" / name).write_bytes((out_dir / name).read_bytes())
        (eval_job / "data/spec.json").write_text(json.dumps({"min_episodes": 2}), encoding="utf-8")
        eval_cfg = eval_job / "autolab-config.json"
        eval_cfg.write_text(json.dumps({"inputs": "inputs", "metrics": {"primary": {"name": "success_rate"}, "secondary": ["violation_rate"]}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"AUTOLAB_CONFIG": str(eval_cfg), "AUTOLAB_OUTPUT": str(eval_out)}):
            scored = sim.score_stage()
        self.assertEqual(scored["metrics"]["primary"]["value"], 1.0)
        self.assertEqual(set(scored["metrics"]["secondary"]), {"violation_rate"})
        self.assertEqual((scored["metrics"]["intervention"], scored["metrics"]["official"]), ("not_triggered", "success"))
        svg = (eval_out / "trajectory.svg").read_text(encoding="utf-8")
        self.assertIn("<polyline", svg)
        self.assertIn("stroke-dasharray", svg)
        self.assertNotIn("<script", svg)
        scored_short = sim.score_stage(in_dir=out_dir, out_dir=self.tmp / "short-out", min_episodes=10)
        self.assertEqual((scored_short["metrics"]["official"], scored_short["metrics"]["not_judged"]), ("not_judged", 7))

    def test_mujoco_adapter_timestep_dr_clamp_stop_and_headless_gl(self):
        fake_mj = make_fake_mujoco()
        for env_map, expected in (({}, "osmesa"), ({"CUDA_VISIBLE_DEVICES": "0"}, "egl")):
            with mock.patch.dict(os.environ, env_map, clear=True):
                sim._configure_headless_gl()
                self.assertEqual(os.environ["MUJOCO_GL"], expected)
        dr = {"gravity_scale": [0.9, 1.1], "friction_scale": [0.8, 1.2], "mass_scale": {"low": 0.9, "high": 1.1}, "damping_scale": 1.25}
        rec_stop, _ = self._register_sim_env(name="mj-stop", on_violation="stop", dr=dr)
        job_a, out_a = self.tmp / "mj-job-a", self.tmp / "mj-out-a"
        cfg_a = self._cfg(rec_stop, job_a, seed=11)
        (job_a / "planar_reach.xml").write_text(sim.DEFAULT_PLANAR_MJCF, encoding="utf-8")
        with sim.SimSession.from_env(config_path=cfg_a, out_dir=out_a) as sess:
            mj = sim.MuJoCoAdapter.from_xml(sess.resolve_asset("scene"), sim=sess, mujoco_module=fake_mj)
            self.assertAlmostEqual(mj.model.opt.timestep, 0.005)
            f1, g1 = mj.apply_domain_randomization(dr, seed=42), list(mj.model.opt.gravity)
            self.assertEqual((mj.apply_domain_randomization(dr, seed=42), list(mj.model.opt.gravity)), (f1, g1))
            self.assertAlmostEqual(mj.model.dof_damping[0], 0.125)
            self.assertEqual(mj.extract_state(ee_site="ee")["force_n"], 1.0)
            res = mj.run_rollout(sess, policy=lambda s, e: [0.5, 0.5], reward_fn=lambda s, e: 0.25,
                                 success_fn=lambda s, e: s["position"][0] >= 0.3, ee_site="ee", n_episodes=3)
        self.assertEqual((res["episodes"], res["intervention"]), (3, "not_triggered"))
        self.assertTrue(all(json.loads(l)["success"] for l in (out_a / "episodes.jsonl").read_text().splitlines()))
        out_stop = self.tmp / "mj-out-stop"
        with sim.SimSession.from_env(config_path=cfg_a, out_dir=out_stop) as sess:
            mj = sim.MuJoCoAdapter.from_xml(sim.DEFAULT_PLANAR_MJCF, sim=sess, mujoco_module=fake_mj)
            res_stop = mj.run_rollout(sess, policy=lambda s, e: [4.0, 0.0], success_fn=lambda s, e: True, ee_site="ee", n_episodes=2)
        self.assertEqual((res_stop["intervention"], res_stop["violations"]), ("applied", 2))
        self.assertTrue(all(not e["success"] and e["steps"] == 1 for e in map(json.loads, (out_stop / "episodes.jsonl").read_text().splitlines())))
        rec_clamp, _ = self._register_sim_env(name="mj-clamp", on_violation="clamp", with_scene=False)
        out_clamp = self.tmp / "mj-out-clamp"
        with sim.SimSession.from_env(config_path=self._cfg(rec_clamp, self.tmp / "mj-job-c", seed=3), out_dir=out_clamp) as sess:
            mj = sim.MuJoCoAdapter.from_xml(sim.DEFAULT_PLANAR_MJCF, sim=sess, mujoco_module=fake_mj)
            res_clamp = mj.run_rollout(sess, policy=lambda s, e: [4.0, 0.0], success_fn=lambda s, e: s["position"][0] >= 0.2, ee_site="ee", n_episodes=2)
        self.assertEqual(res_clamp["intervention"], "applied")
        self.assertTrue(all(e["success"] and e["safety_violations"] >= 1 for e in map(json.loads, (out_clamp / "episodes.jsonl").read_text().splitlines())))

    def test_isaac_sim_adapter_45_and_40_fallback_world_and_vectorized_gym(self):
        closed = []
        with mock.patch.dict(sys.modules, fake_isaac_env(closed)):
            with sim.IsaacSimAdapter.launch(headless=True) as app:
                self.assertTrue(app.cfg["headless"])
                self.assertEqual(os.environ.get("ACCEPT_EULA"), "Y")
        self.assertEqual(len(closed), 1)
        with mock.patch.dict(sys.modules, fake_isaac_env(closed, omni=True)):
            with self.assertRaises(RuntimeError):
                with sim.IsaacSimAdapter.launch(headless=True, kit_config={"width": 640}):
                    raise RuntimeError("sim crash")
            self.assertEqual(len(closed), 2)
            rec, _ = self._register_sim_env(name="isaac-world", on_violation="stop", with_scene=False)
            cfg_w = self._cfg(rec, self.tmp / "isaac-w-job")
            with sim.SimSession.from_env(config_path=cfg_w, out_dir=self.tmp / "isaac-w-out") as sess:
                world = sim.IsaacSimAdapter.create_world(sess)
                self.assertAlmostEqual(world.physics_dt, 0.005)
                step_fn = lambda w, ep: {"position": [ep.steps * 0.1 + 0.1, 0.0, 0.2], "joint_vel": [0.4, 0.4],
                                         "reward": 0.5, "done": ep.steps >= 2, "success": ep.steps >= 2}
                res_w = sim.IsaacSimAdapter.run_world_rollout(sess, world, step_fn=step_fn, n_episodes=2)
            self.assertEqual((res_w["episodes"], res_w["intervention"], world.resets, world.reset_soft_flags), (2, "not_triggered", 2, [False, True]))
            order = []
            class _OrderedApp:
                def __init__(self, cfg): pass
                def close(self): order.append("app_close")
            out_fast = self.tmp / "isaac-fast-out"
            sess_fast = sim.SimSession.from_env(config_path=cfg_w, out_dir=out_fast)
            orig_close = sess_fast.close
            sess_fast.close = lambda: (order.append("sim_close"), orig_close())[1]
            with sim.IsaacSimAdapter.launch(headless=True, sim_app_cls=_OrderedApp, sim=sess_fast):
                for ep in sess_fast.episodes(1):
                    ep.step(position=[0.1, 0.0, 0.2], joint_vel=[0.2, 0.2], reward=1.0, done=True, success=True)
            self.assertEqual(order, ["sim_close", "app_close"])
            self.assertTrue((out_fast / "episodes.jsonl").is_file())
        class _FakeVecEnv:
            num_envs = 4
            def __init__(self): self.ticks, self.reset_calls = [0] * 4, []
            def reset(self, seed=None):
                self.ticks = [0] * 4
                return FakeTensor([[0.0, 0.0]] * 4), {}
            def reset_idx(self, ids):
                self.reset_calls.append(list(ids))
                for i in ids: self.ticks[i] = 0
            def step(self, actions):
                pos, vels, rews, terms, truncs, succs = [], [], [], [], [], []
                for i in range(4):
                    self.ticks[i] += 1
                    vel = [3.5, 0.0] if (i == 0 and self.ticks[i] == 1 and not self.reset_calls) else [0.5, 0.5]
                    done = self.ticks[i] >= 2
                    pos.append([0.1 * self.ticks[i], 0.05 * i, 0.2])
                    vels.append(vel)
                    rews.append(1.0 if done else 0.1)
                    terms.append(done)
                    truncs.append(False)
                    succs.append(done)
                    if done: self.ticks[i] = 0
                return (FakeTensor(pos), FakeTensor(rews), FakeTensor(terms), FakeTensor(truncs),
                        {"position": FakeTensor(pos), "joint_vel": FakeTensor(vels), "success": FakeTensor(succs)})
        rec_v, _ = self._register_sim_env(name="isaac-vec", on_violation="stop", with_scene=False)
        vec_env = _FakeVecEnv()
        with sim.SimSession.from_env(config_path=self._cfg(rec_v, self.tmp / "isaac-v-job"), out_dir=self.tmp / "isaac-v-out") as sess:
            res_v = sim.IsaacSimAdapter.run_gym_rollout(sess, vec_env, policy=lambda obs: FakeTensor([[0.5, 0.5]] * 4), n_episodes=6)
        self.assertEqual((res_v["episodes"], res_v["num_envs"], res_v["intervention"], vec_env.reset_calls), (6, 4, "applied", [[0]]))

    def test_scaffold_init_all_three_engines_and_scene_sha256_register_plan(self):
        rdir = self.tmp / "rt-all"
        rdir.mkdir()
        (rdir / "requirements.lock").write_text("# test\n", encoding="utf-8")
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
        for eng, prov in (("mujoco", ["python3", "mujoco"]), ("isaacsim", ["python3", "isaacsim"]), ("isaaclab", ["python3", "isaacsim", "isaaclab"])):
            pipeline.register(self.lab, [write_yaml(rdir / f"{eng}.yaml", {
                "schema": "autolab.runtime.v1", "name": f"{eng}-py", "version": "1", "evidence_tier": "real",
                "variants": [{"match": {"accelerator": "cpu"}, "kind": "venv", "lock": "requirements.lock", "python": py_ver}], "provides": prov})])
        usd = self.tmp / "custom_cell.usd"
        usd.write_text("#usda 1.0\n", encoding="utf-8")
        usd_sha = hashlib.sha256(usd.read_bytes()).hexdigest()
        for eng, scene_arg in (("mujoco", None), ("isaacsim", usd), ("isaaclab", None)):
            proj = self.tmp / f"proj-{eng}"
            info = pipeline.init_project(eng, proj, name=f"demo-{eng}", scene=scene_arg)
            self.assertEqual(info["engine"], eng)
            if eng == "isaacsim":
                self.assertEqual(info["scene_sha256"], usd_sha)
                self.assertTrue((proj / "environment/custom_cell.usd").is_file() and not (proj / "executor/custom_cell.usd").exists())
            if eng == "mujoco":
                self.assertTrue((proj / "environment/planar_reach.xml").is_file() and not (proj / "executor/planar_reach.xml").exists())
            pipeline.register_env(self.lab, [proj / "environment/env.yaml"])
            pipeline.register(self.lab, [proj / "executor/executor.yaml", proj / "benchmark/benchmark.yaml"])
            planned = pipeline.plan_physical(self.lab, proj / "exp.yaml")
            self.assertIn(f"demo-{eng}-env@1", planned["environments"])
            self.assertEqual(len(planned["slots"]), 3)
        with self.assertRaises(sim.SimError) as ctx:
            pipeline.init_project("mujoco", self.tmp / "proj-mujoco")
        self.assertEqual(ctx.exception.reason, "out_dir_not_empty")

    def test_sim_probe_editable_warning_and_onboard_venv_and_container(self):
        fake_py = self.tmp / "fake_isaac_python.sh"
        fake_py.write_text(
            "#!/usr/bin/env bash\nif [ \"$1\" = \"-c\" ]; then\n"
            "  echo '{\"python_version\":\"3.11\",\"arch\":\"x86_64\",\"executable\":\"/opt/isaac/python\",\"packages\":{\"isaacsim\":\"4.5.0\",\"isaaclab\":\"2.1.0\"}}'\n"
            "elif [ \"$1\" = \"-m\" ] && [ \"$2\" = \"pip\" ]; then\n  printf 'isaacsim==4.5.0\\n-e /opt/isaaclab/source/isaaclab\\n'\nfi\n", encoding="utf-8")
        fake_py.chmod(0o755)
        probed = pipeline.probe_sim(python_path=str(fake_py))
        self.assertEqual((probed["engine"], probed["ready_for_venv_capture"], len(probed["editable_or_unpinned"])), ("isaaclab", False, 1))
        self.assertTrue(any("-e" in w for w in probed["warnings"]))
        with self.assertRaises(pipeline.PhysError) as ctx:
            pipeline.onboard_sim(self.lab, engine="isaacsim", name="isaac-img", out_dir=self.tmp / "bad-rt", image="registry.example.com/isaac-sim:4.5.0")
        self.assertEqual(ctx.exception.reason, "unpinned_image")
        cont = pipeline.onboard_sim(self.lab, engine="isaacsim", name="isaac-img", out_dir=self.tmp / "cont-rt",
                                    image="registry.example.com/isaac-sim@sha256:" + "a" * 64, register=True)
        self.assertEqual((cont["mode"], cont["pin"], cont["spec"]["variants"][0]["gpu_access"], len(cont["spec"]["variants"]),
                          cont["spec"]["variants"][1]["match"]["accelerator"], cont["spec"]["variants"][1]["gpu_access"],
                          cont["registered"][0]["pin"]), ("container", "isaac-img@1", "gpus", 2, "cpu", "none", "runtime:isaac-img@1"))
        clean_venv = self.tmp / "clean-mj-venv"
        subprocess.run([sys.executable, "-m", "venv", str(clean_venv)], check=True, capture_output=True, text=True, timeout=120)
        onb = pipeline.onboard_sim(self.lab, engine="mujoco", name="mj-local", out_dir=self.tmp / "venv-rt",
                                   python_path=str(clean_venv / "bin/python"), accelerator="cpu", tier="smoke",
                                   register=True, provision_node="local")
        self.assertEqual((onb["mode"], onb["pin"], onb["registered"][0]["pin"], onb["provisioned"]["ok"],
                          onb["provisioned"]["variant"], onb["provisioned"]["venv"]["adopted"]),
                         ("venv", "mj-local@1", "runtime:mj-local@1", True, 0, True))

    def test_cli_init_probe_no_sqlite_and_mcp_sim_tools(self):
        sub_env, clean_home = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{AUTOLAB_ROOT}"}, self.tmp / "no-db-home"
        init_out = subprocess.check_output([sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(clean_home),
                                            "init", "mujoco", str(self.tmp / "cli-proj"), "--name", "cli-mj"], env=sub_env, text=True)
        self.assertEqual(json.loads(init_out)["engine"], "mujoco")
        probe_out = subprocess.check_output([sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(clean_home),
                                             "sim", "probe", "--image", "registry.example.com/isaac-sim:4.5.0"], env=sub_env, text=True)
        self.assertFalse(json.loads(probe_out)["pinned"])
        self.assertFalse((clean_home / "autolab.sqlite").exists())
        self.assertIs(scaffold_module.scaffold_project, sim.scaffold_project)
        srv = mcp.Server(self.lab, "owner")
        self.assertEqual(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"],
                         {"name": "autolab-p", "version": "0.10.1"})
        tnames = {t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]}
        self.assertEqual(len(tnames), 43)
        self.assertTrue({"setup_problem", "sim_probe", "sim_init", "sim_onboard", "exp_plan", "exp_run",
                         "exp_set_overview", "problem_list", "problem_create", "problem_observe",
                         "candidate_stage", "candidate_run", "decision_list", "decision_draft",
                         "research_resume", "results_import", "project_check", "pool_init", "template_list",
                         "template_install", "template_copy", "env_sync_assets"}.issubset(tnames))
        err, res = mcp_call(srv, "sim_init", {"engine": "isaaclab", "out_dir": str(self.tmp / "mcp-lab"), "name": "mcp-lab"})
        self.assertFalse(err, res)
        self.assertEqual(res["engine"], "isaaclab")
        err, res = mcp_call(srv, "sim_onboard", {"engine": "isaaclab", "name": "mcp-isaac", "out_dir": str(self.tmp / "mcp-rt"),
                                                 "image": "registry.example.com/isaac-lab@sha256:" + "b" * 64, "register": True})
        self.assertFalse(err, res)
        self.assertEqual(res["pin"], "mcp-isaac@1")

    def test_inline_text_asset_bundling_materialization_and_tamper_refusal(self):
        rec, _ = self._register_sim_env(name="inline-mj", with_scene=True)
        encoded = env_module.encode_env_param(rec, self.home)
        decoded = env_module.decode_env_param(encoded)
        self.assertEqual((decoded.get("inline_assets") or {})["scene"]["text"], sim.DEFAULT_PLANAR_MJCF)
        for mutate in (lambda d: d["inline_assets"]["scene"].__setitem__("text", "<mujoco/>"),
                       lambda d: d["inline_assets"]["scene"].__setitem__("sha256", "0" * 64),
                       lambda d: d["inline_assets"].__setitem__("rogue", {"path": "x.xml", "sha256": "0" * 64, "text": "x"})):
            bad = json.loads(encoded)
            mutate(bad)
            with self.assertRaises(env_module.EnvError) as ctx:
                env_module.decode_env_param(json.dumps(bad))
            self.assertEqual(ctx.exception.reason, "env_tampered")
        cfg_p, out_dir = self._cfg(rec, self.tmp / "empty-job", seed=1, inline=True), self.tmp / "inline-out"
        with sim.SimSession.from_env(config_path=cfg_p, out_dir=out_dir) as sess:
            resolved, tmpdir = sess.resolve_asset("scene"), sess._asset_tmpdir
            self.assertTrue(resolved.is_file() and resolved.read_text(encoding="utf-8") == sim.DEFAULT_PLANAR_MJCF)
            self.assertNotIn(out_dir.resolve(), resolved.parents)
            for ep in sess.episodes(1):
                ep.step(position=[0.1, 0.1, 0.2], joint_vel=[0.2, 0.2], reward=1.0, done=True, success=True)
        self.assertFalse(tmpdir.exists())
        self.assertEqual({p.name for p in out_dir.iterdir()}, {"episodes.jsonl", "safety.json", "trajectory.json"})
        bdir = self.tmp / "env-bin"
        bdir.mkdir()
        (bdir / "mesh.bin").write_bytes(b"\x89\xff\x00\xfeBINARY")
        bsha = hashlib.sha256((bdir / "mesh.bin").read_bytes()).hexdigest()
        brec = env_module.register_env(self.home, write_yaml(bdir / "env.yaml", {
            "schema": "autolab_p.environment.v1", "name": "bin-env", "version": "1", "mode": "sim", "evidence_tier": "smoke",
            "simulator": {"engine": "mujoco", "timestep_s": 0.01}, "embodiment": {"kind": "arm", "dof": 2},
            "safety": {"on_violation": "stop"}, "assets": [{"name": "mesh", "file": "mesh.bin", "digest": f"sha256:{bsha}"}]}))
        self.assertNotIn("inline_assets", env_module.decode_env_param(env_module.encode_env_param(brec, self.home)))

    def test_t05_articulation_executor_plan_and_mock_2dof_control(self):
        t5 = ROOT / "tutorials/starters/05-isaac-sim-control"
        pipeline.register_env(self.lab, [t5 / "environment/env-articulation.yaml"])
        pipeline.register(self.lab, [t5 / "runtime/runtime.yaml", t5 / "executor/executor-articulation.yaml", t5 / "benchmark/benchmark.yaml"])
        planned = pipeline.plan_physical(self.lab, t5 / "exp-isaac-articulation-ab.yaml")
        self.assertIn("isaac-arm-2dof@1", planned["environments"])
        self.assertEqual((planned["evidence_tier"], planned["placement"]["exec:isaac-articulation-policy@1"]["refused"]), ("smoke", "no_placement"))
        art_mod = load_mod("run_articulation", t5 / "executor/run_articulation.py")
        class _Arr(list):
            def __sub__(self, o): return _Arr([a - b for a, b in zip(self, o)])
            def __add__(self, o): return _Arr([a + b for a, b in zip(self, o)])
            def __mul__(self, s): return _Arr([a * s for a in self])
            __rmul__ = __mul__
        class _Np2:
            float32 = float
            array = staticmethod(lambda vals, dtype=None: _Arr([float(v) for v in vals]))
            zeros = staticmethod(lambda n, dtype=None: _Arr([0.0] * int(n)))
            clip = staticmethod(lambda arr, lo, hi: _Arr([max(lo, min(hi, float(v))) for v in arr]))
        class _FakeAction:
            def __init__(self, joint_positions=None): self.joint_positions = list(joint_positions or [0.0, 0.0])
        class _FakeArt:
            num_dof, dof_names = 2, ["Joint1", "Joint2"]
            def __init__(self): self.q, self.qd, self.target = [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]
            def set_joint_positions(self, q): self.q = [float(v) for v in q]
            def set_joint_velocities(self, qd): self.qd = [float(v) for v in qd]
            def apply_action(self, act): self.target = [float(v) for v in act.joint_positions]
            def get_joint_positions(self): return list(self.q)
            def get_joint_velocities(self): return list(self.qd)
        class _FakeWorld:
            def __init__(self, art): self.art = art
            def step(self, render=False):
                for i in range(2):
                    self.art.qd[i] = (self.art.target[i] - self.art.q[i]) / (1.0 / 30.0)
                    self.art.q[i] += self.art.qd[i] / 60.0
        rec = pipeline.resolve_env(self.lab, "isaac-arm-2dof@1")
        for label, kp, vcap, want_ok in (("safe", 3.0, 1.2, True), ("unsafe", 40.0, 30.0, False)):
            cfg = self._cfg(rec, self.tmp / f"art-{label}-job", seed=1, extra={"kp": kp, "vel_cap": vcap}, inline=True)
            out_dir, art = self.tmp / f"art-{label}-out", _FakeArt()
            with mock.patch.dict(sys.modules, {"numpy": _Np2}):
                with sim.SimSession.from_env(config_path=cfg, out_dir=out_dir) as sess:
                    art_mod.run_articulation(sess, world=_FakeWorld(art), art=art, action_cls=_FakeAction)
            safety_doc = json.loads((out_dir / "safety.json").read_text(encoding="utf-8"))
            eps = [json.loads(l) for l in (out_dir / "episodes.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(eps), 8)
            self.assertEqual(safety_doc["intervention"], "not_triggered" if want_ok else "applied")
            self.assertEqual(all(e["success"] for e in eps) if want_ok else any(e["success"] for e in eps), want_ok)


if __name__ == "__main__":
    unittest.main()
