"""v0.4.2 Agent-First tests: template --name pin namespacing, env sync-assets, and 25-tool pure-MCP E2E."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from autolab_p import env as env_mod
from autolab_p import mcp as phys_mcp
from autolab_p import pipeline as phys_pipeline
from autolab_p import templates as tpl_mod
from support import AUTOLAB_ROOT, ROOT, job_python, local_node, pool_doc, write_yaml


class AgentWorkflowTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-agent-")
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        pypath = [str(ROOT), str(AUTOLAB_ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        self.sub_env = {**os.environ, "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath))}

    def _cli(self, home, *args, cwd=None, check=True):
        res = subprocess.run(
            [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), *args],
            env=self.sub_env, cwd=cwd, capture_output=True, text=True, timeout=120,
        )
        if check:
            self.assertEqual(res.returncode, 0, f"cmd={args}\n{res.stdout}\n{res.stderr}")
        return res.returncode, json.loads(res.stdout if res.returncode == 0 else res.stderr)

    def test_template_copy_name_same_home_zero_pin_collision_e2e(self):
        home = self.tmp / "shared-home"
        write_yaml(home / "pool.yaml", pool_doc("shared-pool", [local_node(self.tmp / "node", python=job_python())]))

        # 1. Fail-closed validation of invalid project prefixes (zero writes)
        bad_dest = self.tmp / "bad-proj"
        for bad in ("", "../escape", "UPPER", "-dash", "a" * 33, "bad/name"):
            rc, err = self._cli(
                home, "template", "copy", "starters/03-reach-safety-sim", str(bad_dest),
                f"--name={bad}", "--source", str(ROOT / "tutorials"), check=False,
            )
            self.assertEqual((rc, err["error"]), (1, "invalid_project_name"), (bad, err))
            self.assertFalse(bad_dest.exists())

        # 2. Run original template in shared home
        orig = self.tmp / "orig-reach"
        _, cp_orig = self._cli(
            home, "template", "copy", "starters/03-reach-safety-sim", str(orig),
            "--source", str(ROOT / "tutorials"),
        )
        self.assertEqual(cp_orig["pin_renames"], {})
        self._cli(home, "env", "register", *cp_orig["register"]["environments"], cwd=orig)
        self._cli(home, "register", *cp_orig["register"]["specs"], cwd=orig)
        _, pl0 = self._cli(home, "plan", cp_orig["entry_exp"], cwd=orig)
        _, done0 = self._cli(
            home, "run", cp_orig["entry_exp"], "--granted-by", "owner", "--plan-digest", pl0["plan_digest"], cwd=orig,
        )
        self.assertEqual(done0["verdict"], "supported")

        # 3. Copy same template with --name my-arm, edit policy.py, and run in the EXACT SAME home (0 pin collisions!)
        mine = self.tmp / "my-arm"
        _, cp_mine = self._cli(
            home, "template", "copy", "starters/03-reach-safety-sim", str(mine),
            "--name", "my-arm", "--source", str(ROOT / "tutorials"),
        )
        ren = cp_mine["pin_renames"]
        self.assertEqual(ren["planar-reach@1"], "my-arm-planar-reach@1")
        self.assertEqual(ren["reach-policy@1"], "my-arm-reach-policy@1")
        self.assertEqual(ren["reach-policy@2"], "my-arm-reach-policy@2")
        self.assertEqual(ren["reach-eval@1"], "my-arm-reach-eval@1")
        self.assertEqual(ren["reach-sim-cpu@1"], "my-arm-reach-sim-cpu@1")
        exp_doc = yaml.safe_load((mine / cp_mine["entry_exp"]).read_text(encoding="utf-8"))
        self.assertEqual(exp_doc["name"], "my-arm-reach-safety-ab")
        self.assertEqual(exp_doc["environment"], "my-arm-planar-reach@1")
        self.assertEqual(exp_doc["design"]["arms"]["safe"]["executor"], "my-arm-reach-policy@2")

        # Modify policy-safe/policy.py so its digest differs from the original tutorial
        pol_file = mine / "policy-safe/policy.py"
        pol_file.write_text(pol_file.read_text(encoding="utf-8") + "\n# custom my-arm policy revision\n", encoding="utf-8")
        self._cli(home, "env", "register", *cp_mine["register"]["environments"], cwd=mine)
        self._cli(home, "register", *cp_mine["register"]["specs"], cwd=mine)
        _, pl1 = self._cli(home, "plan", cp_mine["entry_exp"], cwd=mine)
        _, done1 = self._cli(
            home, "run", cp_mine["entry_exp"], "--granted-by", "owner", "--plan-digest", pl1["plan_digest"], cwd=mine,
        )
        self.assertEqual(done1["verdict"], "supported")
        self.assertTrue(done1["exp_id"].startswith("my-arm-reach-safety-ab-"))

        # 4. Also verify 64-char truncation safety on long project prefix
        s2s = self.tmp / "s2s-long"
        long_prefix = "p" * 32
        res_s2s = tpl_mod.copy_template(
            "benchmarks/05-astra-robodojo-isaac-bench", s2s, name=long_prefix, source=ROOT / "tutorials",
        )
        self.assertTrue(all(len(v.split("@", 1)[0]) <= 64 for v in res_s2s["pin_renames"].values()))
        s2s_exp = yaml.safe_load((s2s / "exp-robodojo-ab.yaml").read_text(encoding="utf-8"))
        self.assertEqual(s2s_exp["environment"], res_s2s["pin_renames"]["robodojo-isaac-cell@1"])
        self.assertLessEqual(len(tpl_mod._scoped_name("p" * 32, "very-long-spec-name-" + "x" * 40)), 64)

    def test_env_sync_assets_recomputes_sha256_and_blocks_traversal(self):
        home = self.tmp / "sync-home"
        proj = self.tmp / "my-mj"
        self._cli(
            home, "template", "copy", "starters/04-mujoco-control", str(proj),
            "--name", "my-mj", "--source", str(ROOT / "tutorials"),
        )
        env_yaml = proj / "environment/env.yaml"
        scene_xml = proj / "environment/planar_reach.xml"
        scene_xml.write_text(scene_xml.read_text(encoding="utf-8") + "\n<!-- modified scene -->\n", encoding="utf-8")

        # Before sync: env register rejects stale digest (and still creates 0 autolab.sqlite!)
        rc, err = self._cli(home, "env", "register", str(env_yaml), check=False)
        self.assertEqual((rc, err["error"]), (1, "asset_digest_mismatch"))
        self.assertFalse((home / "autolab.sqlite").exists())

        # Run env sync-assets (creates zero autolab.sqlite!)
        _, synced = self._cli(home, "env", "sync-assets", str(env_yaml))
        self.assertTrue(synced["changed"])
        self.assertEqual(len(synced["updated"]), 1)
        self.assertTrue(synced["updated"][0]["changed"])
        self.assertFalse((home / "autolab.sqlite").exists())

        # Second run is idempotent (changed=False)
        _, synced2 = self._cli(home, "env", "sync-assets", str(env_yaml))
        self.assertFalse(synced2["changed"])

        # After sync: env register passes cleanly
        _, reg = self._cli(home, "env", "register", str(env_yaml))
        self.assertEqual(reg[0]["pin"], "my-mj-mujoco-reach@1")

        # Fail-closed security checks: traversal (..), missing file, symlink
        bad_dir = self.tmp / "bad-env"
        bad_dir.mkdir()
        (self.tmp / "outside.xml").write_text("<mujoco/>", encoding="utf-8")
        doc = yaml.safe_load(env_yaml.read_text(encoding="utf-8"))
        for label, rel, expected_err in (
            ("traversal", "../outside.xml", "unsafe_asset_path"),
            ("missing", "missing_scene.xml", "missing_asset"),
        ):
            dcopy = json.loads(json.dumps(doc))
            dcopy["assets"][0]["file"] = rel
            ey = bad_dir / f"{label}.yaml"
            ey.write_text(yaml.safe_dump(dcopy, sort_keys=False), encoding="utf-8")
            with self.assertRaises(env_mod.EnvError) as ctx:
                env_mod.sync_env_assets(ey)
            self.assertEqual(ctx.exception.reason, expected_err)
        sym = bad_dir / "link.xml"
        sym.symlink_to(self.tmp / "outside.xml")
        dcopy = json.loads(json.dumps(doc))
        dcopy["assets"][0]["file"] = "link.xml"
        ey = bad_dir / "sym.yaml"
        ey.write_text(yaml.safe_dump(dcopy, sort_keys=False), encoding="utf-8")
        with self.assertRaises(env_mod.EnvError) as ctx:
            env_mod.sync_env_assets(ey)
        self.assertEqual(ctx.exception.reason, "missing_asset")

    def test_pure_mcp_25_tools_agent_end_to_end_cycle(self):
        home = self.tmp / "mcp-agent-home"
        srv = phys_mcp.Server(phys_pipeline.PhysLab(home), "owner")

        def rpc_call(req_id, method, params=None):
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            out = io.StringIO()
            srv.serve(io.StringIO(json.dumps(msg) + "\n"), out)
            return json.loads(out.getvalue().strip())

        def tool(req_id, name, arguments=None):
            resp = rpc_call(req_id, "tools/call", {"name": name, "arguments": arguments or {}})
            self.assertIn("result", resp, resp)
            res = resp["result"]
            self.assertFalse(res["isError"], f"{name} failed: {res}")
            return json.loads(res["content"][0]["text"])

        # 1. Initialize & tools/list -> 0.10.0 + 41 tools
        init = rpc_call(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "i-agent", "version": "1"}})
        self.assertEqual(init["result"]["serverInfo"], {"name": "autolab-p", "version": "0.10.0"})
        listed_tools = {t["name"] for t in rpc_call(2, "tools/list")["result"]["tools"]}
        self.assertEqual(len(listed_tools), 41)
        self.assertTrue({
            "setup_problem", "pool_init", "template_list", "template_install", "template_copy",
            "env_sync_assets", "exp_set_overview", "exp_review", "message_trace",
            "problem_list", "problem_create", "problem_observe", "candidate_stage", "candidate_run",
            "decision_list", "decision_draft", "research_resume", "results_import", "project_check",
            "robodojo_check", "robodojo_parity",
        }.issubset(listed_tools))

        # 2. pool_init -> pool_status (zero restart hot-reload!)
        pinit = tool(3, "pool_init", {"name": "agent-local"})
        self.assertTrue(pinit["written"] and Path(pinit["path"]).is_file())
        jpy = job_python()
        if jpy != sys.executable:
            pdoc = yaml.safe_load(Path(pinit["path"]).read_text(encoding="utf-8"))
            pdoc["nodes"][0]["python"] = jpy
            Path(pinit["path"]).write_text(yaml.safe_dump(pdoc, sort_keys=False), encoding="utf-8")
        pstat = tool(4, "pool_status")
        self.assertEqual(pstat["pool"], "agent-local")

        # 3. template_list -> template_install -> template_copy(name="agent-arm")
        tlist0 = tool(5, "template_list")
        self.assertEqual(tlist0["count"], 10)
        tinst = tool(6, "template_install", {"targets": ["default"], "source": str(ROOT / "tutorials")})
        exp_defs = [
            "benchmarks/01-swe-agent-harness",
            "benchmarks/05-astra-robodojo-isaac-bench",
            "starters/03-reach-safety-sim",
        ]
        self.assertEqual(sorted(tinst["installed"]), exp_defs)
        tlist1 = tool(7, "template_list", {"installed_only": True})
        self.assertEqual(sorted(t["id"] for t in tlist1["templates"]), exp_defs)

        dest = self.tmp / "agent-arm"
        copied = tool(8, "template_copy", {
            "template_id": "starters/03-reach-safety-sim", "dest_dir": str(dest), "name": "agent-arm",
        })
        self.assertEqual(copied["pin_renames"]["planar-reach@1"], "agent-arm-planar-reach@1")

        # 4. Simulate agent editing policy.py, syncing env assets, registering, planning, launching detached, and inspecting
        pol = dest / "policy-safe/policy.py"
        pol.write_text(pol.read_text(encoding="utf-8") + "\n# edited by i-agent\n", encoding="utf-8")
        env_paths = [str(dest / p) for p in copied["register"]["environments"]]
        spec_paths = [str(dest / p) for p in copied["register"]["specs"]]
        sync = tool(9, "env_sync_assets", {"path": env_paths[0]})
        self.assertEqual(sync["pin"], "agent-arm-planar-reach@1")
        self.assertFalse(sync["changed"])

        tool(10, "env_register", {"paths": env_paths})
        tool(11, "spec_register", {"paths": spec_paths})
        exp_path = str(dest / copied["entry_exp"])
        planned = tool(12, "phys_plan", {"exp": exp_path})
        self.assertIn("agent-arm-planar-reach@1", planned["environments"])
        launched = tool(13, "phys_run", {"exp": exp_path, "plan_digest": planned["plan_digest"]})
        exp_id = launched["exp_id"]
        self.assertTrue(exp_id.startswith("agent-arm-reach-safety-ab-"))

        deadline = time.time() + 120
        st = tool(14, "exp_status", {"exp_id": exp_id, "wait_seconds": 30})
        while st["state"] == "running" and time.time() < deadline:
            st = tool(15, "exp_status", {"exp_id": exp_id, "wait_seconds": 10})
        self.assertEqual(st["state"], "done", st)
        insp = tool(16, "phys_inspect", {"target": exp_id})
        self.assertEqual(insp["verdict"], "supported")
        self.assertEqual(set(insp["interventions"]), {"applied", "not_triggered"})
        self.assertIn("agent-arm-planar-reach@1", insp["environments"])


if __name__ == "__main__":
    unittest.main()
