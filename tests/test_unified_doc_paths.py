"""Regression checks: doc/path alignment, 39-tool MCP superset, 50/50 10-template catalog, pin checks, CLI E2E."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
import yaml

from autolab import mcp as core_mcp
from autolab_p import mcp as phys_mcp
from support import AUTOLAB_ROOT, ROOT, job_python, local_node, pool_doc, write_yaml

SKIP_DIRS = {".git", "__pycache__", "build", "dist", ".venv"}
EXPECTED_TEMPLATES = {
    "starters": [
        "01-linear-ab",
        "02-sgd-ablation",
        "03-reach-safety-sim",
        "04-mujoco-control",
        "05-isaac-sim-control",
    ],
    "benchmarks": [
        "01-swe-agent-harness",
        "02-math-reasoning-harness",
        "03-tool-use-agent-bench",
        "04-rag-qa-harness",
        "05-astra-robodojo-isaac-bench",
    ],
}
DEFAULT_IDS = [
    "benchmarks/01-swe-agent-harness",
    "benchmarks/05-astra-robodojo-isaac-bench",
    "starters/03-reach-safety-sim",
]


class UnifiedDocAndSurfaceTests(unittest.TestCase):
    def test_zero_stale_tutorial_paths_and_urls_across_all_docs(self):
        unprefixed, stale_old, old_p_dir, wrong_urls = [], [], [], []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".sh", ".toml"}:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if SKIP_DIRS.intersection(path.relative_to(ROOT).parts) or rel.startswith("docs/promotion-"):
                continue
            text = path.read_text(encoding="utf-8")
            unprefixed.extend(
                f"{rel}: {h}"
                for h in re.findall(r"(?<!starters/)(?<!benchmarks/)tutorials/0[1-7]-[a-z0-9-]+", text)
            )
            if re.search(r"tutorials/(?:core|non_physical|physical)\b", text):
                stale_old.append(rel)
            if "autolab-p-tutorials" in text:
                old_p_dir.append(rel)
            if ("jkim8k/autolab" + "-p") in text:
                wrong_urls.append(rel)
        self.assertEqual((unprefixed, stale_old, old_p_dir, wrong_urls), ([], [], [], []))
        self.assertIn(
            "https://raw.githubusercontent.com/jkim8k/autolab/main/install.sh",
            (ROOT / "README.md").read_text(encoding="utf-8"),
        )
        self.assertIn("https://github.com/jkim8k/autolab.git", (ROOT / "install.sh").read_text(encoding="utf-8"))
        # MITNC-1.0 policy: zero AGPL-3.0-only, zero .claude/skills or claude mcp across public docs/installer/metadata
        for rel in (
            "README.md", "install.sh", "pyproject.toml", "CREDITS.md",
            "skills/autolab/SKILL.md", "skills/autolab-p/SKILL.md",
        ):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("AGPL-3.0-only", txt, rel)
            self.assertNotIn(".claude/skills", txt, rel)
            self.assertNotIn("claude mcp", txt, rel)

    def test_unified_primary_mcp_is_complete_41_tool_superset(self):
        core_tools, phys_tools = set(core_mcp.TOOLS), set(phys_mcp.TOOLS)
        self.assertEqual(len(phys_tools), 41)
        self.assertTrue(core_tools.issubset(phys_tools), sorted(core_tools - phys_tools))
        self.assertTrue(
            {
                "setup_problem", "pool_init", "template_list", "template_install", "template_copy",
                "env_sync_assets", "exp_set_overview", "exp_review", "message_trace",
                "problem_list", "problem_create", "problem_observe", "candidate_stage", "candidate_run",
                "decision_list", "decision_draft", "research_resume", "results_import", "project_check",
            }.issubset(phys_tools)
        )

    def test_modular_templates_50_50_manifests_and_swap_tables(self):
        troot = ROOT / "tutorials"
        for old in ("core", "non_physical", "physical"):
            self.assertFalse((troot / old).exists(), old)
        for idx in ("README.md", "starters/README.md", "benchmarks/README.md"):
            self.assertTrue((troot / idx).is_file(), idx)
        for cat, expected in EXPECTED_TEMPLATES.items():
            actual = sorted(p.name for p in (troot / cat).iterdir() if p.is_dir())
            self.assertEqual(actual, expected, cat)
            for name in expected:
                tdir = troot / cat / name
                manifest = yaml.safe_load((tdir / "template.yaml").read_text(encoding="utf-8"))
                self.assertEqual(
                    (manifest["schema"], manifest["id"], manifest["category"]),
                    ("autolab.template.v1", f"{cat}/{name}", cat),
                )
                self.assertIn(manifest["domain"], ("non_physical", "physical"))
                self.assertIn(manifest["evidence_tier"], ("smoke", "real"))
                self.assertIn(manifest["hardware"], ("cpu", "gpu", "mujoco", "isaac_sim"))
                self.assertTrue(manifest.get("benchmark_family") and manifest.get("anti_maxing"), (cat, name))
                self.assertTrue((tdir / manifest["entry_exp"]).is_file(), f"{cat}/{name}: entry_exp")
                reg = manifest["register"]
                for rel in [*(reg.get("environments") or []), *(reg.get("specs") or [])]:
                    self.assertTrue((tdir / rel).is_file(), f"{cat}/{name}: register {rel}")
                self.assertTrue(manifest.get("swap_points"), f"{cat}/{name}: swap_points")
                for sp in manifest["swap_points"]:
                    self.assertTrue((tdir / sp["path"]).is_file(), f"{cat}/{name}: swap_point {sp['path']}")
                    self.assertTrue(sp.get("symbol") and sp.get("purpose"), (cat, name, sp))
                readme = (tdir / "README.md").read_text(encoding="utf-8")
                for heading in (
                    "## Overview", "## Module Layout", "## Quick Run", "## Adapt to Your Own Project (Swap Table)"
                ):
                    self.assertIn(heading, readme, f"{cat}/{name}/README.md missing {heading}")

    def test_all_10_tutorials_exp_pins_and_episode_counts_consistent(self):
        troot = ROOT / "tutorials"
        for cat, names in EXPECTED_TEMPLATES.items():
            for name in names:
                tdir = troot / cat / name
                runtimes, executors, benchmarks, envs, exps = set(), set(), {}, {}, []
                for yp in sorted(tdir.rglob("*.yaml")):
                    doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
                    if not isinstance(doc, dict):
                        continue
                    sc, pin = doc.get("schema"), f"{doc.get('name')}@{doc.get('version')}"
                    if sc == "autolab.runtime.v1":
                        runtimes.add(pin)
                    elif sc == "autolab.executor.v1":
                        executors.add(pin)
                        for f in doc.get("files") or []:
                            self.assertTrue((yp.parent / f).is_file(), f"{tdir.name}: missing executor file {f}")
                    elif sc == "autolab.benchmark.v1":
                        min_eps = None
                        spec_f = yp.parent / "data/spec.json"
                        if spec_f.is_file():
                            min_eps = json.loads(spec_f.read_text(encoding="utf-8")).get("min_episodes")
                        benchmarks[pin] = {
                            "evaluators": {e["name"] for e in doc.get("evaluators") or []},
                            "min_episodes": min_eps,
                        }
                    elif sc == "autolab_p.environment.v1":
                        envs[pin] = doc.get("params") or {}
                    elif sc == "autolab.exp.v1":
                        exps.append((yp.name, doc))
                self.assertTrue(exps, f"{cat}/{name}: no exp*.yaml")
                for ename, exp in exps:
                    self.assertIn(exp["runtime"], runtimes, (name, ename, exp["runtime"]))
                    self.assertIn(exp["benchmark"], benchmarks, (name, ename, exp["benchmark"]))
                    binfo = benchmarks[exp["benchmark"]]
                    self.assertIn(exp["criteria"]["evaluator"], binfo["evaluators"], (name, ename))
                    if exp.get("executor"):
                        self.assertIn(exp["executor"], executors, (name, ename))
                    for arm in ((exp.get("design") or {}).get("arms") or {}).values():
                        if arm.get("executor"):
                            self.assertIn(arm["executor"], executors, (name, ename))
                    env_ref = exp.get("environment")
                    epins = list(env_ref.values()) if isinstance(env_ref, dict) else ([env_ref] if env_ref else [])
                    for epin in epins:
                        self.assertIn(epin, envs, (name, ename, epin))
                        if binfo["min_episodes"] is not None:
                            ep = envs[epin]
                            eff = (
                                int(ep["episodes_per_seed"])
                                if "episodes_per_seed" in ep
                                else len(ep.get("capabilities") or []) * int(ep.get("episodes_per_capability", 1))
                            )
                            self.assertGreaterEqual(eff, int(binfo["min_episodes"]), (name, ename, epin))

    def test_template_cli_list_copy_fail_closed_and_standalone_e2e(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-tpl-")
        self.addCleanup(d.cleanup)
        tmp = Path(d.name)
        pypath = [str(ROOT), str(AUTOLAB_ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath))}
        clean_home = tmp / "clean-home"

        def cli(home, *args, cwd=None, check=True):
            res = subprocess.run(
                [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), *args],
                env=env, cwd=cwd, capture_output=True, text=True, timeout=120,
            )
            if check:
                self.assertEqual(res.returncode, 0, f"cmd={args}\n{res.stdout}\n{res.stderr}")
            return res.returncode, json.loads(res.stdout if res.returncode == 0 else res.stderr)

        _, all_t = cli(clean_home, "template", "list")
        _, st_t = cli(clean_home, "template", "list", "--category", "starters")
        _, bm_t = cli(clean_home, "template", "list", "--category", "benchmarks")
        self.assertEqual((all_t["count"], st_t["count"], bm_t["count"]), (10, 5, 5))
        ext_np, ext_ph = tmp / "standalone-linear", tmp / "standalone-reach"
        _, cp_np = cli(clean_home, "template", "copy", "starters/01-linear-ab", str(ext_np))
        self.assertEqual((cp_np["template_id"], cp_np["entry_exp"]), ("starters/01-linear-ab", "exp-ab.yaml"))
        self.assertTrue(cp_np["swap_points"] and cp_np["next_commands"])
        rc, err = cli(clean_home, "template", "copy", "starters/01-linear-ab", str(ext_np), check=False)
        self.assertEqual((rc, err["error"]), (1, "dest_exists"))
        _, cp_np2 = cli(clean_home, "template", "copy", "starters/01-linear-ab", str(ext_np), "--force")
        self.assertEqual(cp_np2["dest"], str(ext_np))
        src_with_pool = tmp / "src-tuts"
        shutil.copytree(ROOT / "tutorials/starters/03-reach-safety-sim", src_with_pool / "starters/03-reach-safety-sim")
        (src_with_pool / "starters/03-reach-safety-sim/pools").mkdir()
        (src_with_pool / "starters/03-reach-safety-sim/pools/local.yaml").write_text("secret\n", encoding="utf-8")
        _, cp_ph = cli(
            clean_home, "template", "copy", "starters/03-reach-safety-sim", str(ext_ph),
            "--source", str(src_with_pool),
        )
        self.assertFalse((ext_ph / "pools").exists())
        self.assertEqual(cp_ph["register"]["environments"], ["environment/env.yaml"])
        self.assertFalse((clean_home / "autolab.sqlite").exists())
        run_home = tmp / "run-home"
        write_yaml(run_home / "pool.yaml", pool_doc("tpl-pool", [local_node(tmp / "node", python=job_python())]))
        cli(run_home, "register", *cp_np["register"]["specs"], cwd=ext_np)
        _, pl_np = cli(run_home, "plan", cp_np["entry_exp"], cwd=ext_np)
        _, done_np = cli(
            run_home, "run", cp_np["entry_exp"], "--granted-by", "owner", "--plan-digest", pl_np["plan_digest"], cwd=ext_np,
        )
        self.assertEqual(done_np["verdict"], "supported")
        cli(run_home, "env", "register", *cp_ph["register"]["environments"], cwd=ext_ph)
        cli(run_home, "register", *cp_ph["register"]["specs"], cwd=ext_ph)
        _, pl_ph = cli(run_home, "plan", cp_ph["entry_exp"], cwd=ext_ph)
        _, done_ph = cli(
            run_home, "run", cp_ph["entry_exp"], "--granted-by", "owner", "--plan-digest", pl_ph["plan_digest"], cwd=ext_ph,
        )
        self.assertEqual(done_ph["verdict"], "supported")
        _, insp = cli(run_home, "inspect", done_ph["exp_id"], cwd=ext_ph)
        self.assertEqual(set(insp["interventions"]), {"applied", "not_triggered"})

    def test_template_catalog_install_from_source_archive_tarslip_and_not_installed_copy(self):
        d = tempfile.TemporaryDirectory(prefix="autolab-tpl-inst-")
        self.addCleanup(d.cleanup)
        tmp = Path(d.name)
        pypath = [str(ROOT), str(AUTOLAB_ROOT), str(Path(yaml.__file__).resolve().parents[1])]
        if os.environ.get("PYTHONPATH"):
            pypath.append(os.environ["PYTHONPATH"])
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(dict.fromkeys(pypath))}
        home = tmp / "iso-home"

        def cli(*args, cwd=None, check=True):
            res = subprocess.run(
                [sys.executable, "-B", "-m", "autolab_p.cli", "--home", str(home), *args],
                env=env, cwd=cwd, capture_output=True, text=True, timeout=120,
            )
            if check:
                self.assertEqual(res.returncode, 0, f"cmd={args}\n{res.stdout}\n{res.stderr}")
            return res.returncode, json.loads(res.stdout if res.returncode == 0 else res.stderr)

        # 1. Install default (3 templates: 1 starter + 2 benchmarks) -> list shows 10 catalog items with 3 installed
        _, inst1 = cli("template", "install", "default", "--source", str(ROOT / "tutorials"))
        self.assertEqual((sorted(inst1["installed"]), inst1["skipped"]), (DEFAULT_IDS, []))
        _, listed = cli("template", "list")
        self.assertEqual((listed["count"], listed["installed_count"]), (10, 3))
        by_id = {t["id"]: t for t in listed["templates"]}
        for def_id in DEFAULT_IDS:
            self.assertTrue(by_id[def_id]["installed"] and by_id[def_id]["default"], def_id)
        self.assertFalse(by_id["starters/01-linear-ab"]["installed"])
        _, inst_only = cli("template", "list", "--installed-only")
        self.assertEqual(sorted(t["id"] for t in inst_only["templates"]), DEFAULT_IDS)

        # 2. Copying an uninstalled catalog template fails closed with actionable hint; unknown fails with unknown_template
        rc, err = cli("template", "copy", "starters/01-linear-ab", str(tmp / "nope"), check=False)
        self.assertEqual((rc, err["error"]), (1, "template_not_installed"))
        self.assertIn("autolab-p template install starters/01-linear-ab", err["message"])
        rc, err = cli("template", "copy", "starters/no-such-tpl", str(tmp / "nope2"), check=False)
        self.assertEqual((rc, err["error"]), (1, "unknown_template"))

        # 3. Install starters/01-linear-ab from a local .tar.gz archive (stripping decoy pools/)
        good_tar = tmp / "repo.tar.gz"
        with tarfile.open(good_tar, "w:gz") as tf:
            for p in sorted((ROOT / "tutorials").rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts:
                    tf.add(p, arcname=f"autolab-main/{p.relative_to(ROOT).as_posix()}")
            info = tarfile.TarInfo(name="autolab-main/tutorials/starters/01-linear-ab/pools/local.yaml")
            info.size = 7
            tf.addfile(info, io.BytesIO(b"secret\n"))
        _, inst2 = cli("template", "install", "starters/01-linear-ab", "--archive", str(good_tar))
        self.assertEqual((inst2["installed"], inst2["skipped"]), (["starters/01-linear-ab"], []))
        self.assertFalse((home / "tutorials/starters/01-linear-ab/pools").exists())
        _, inst_dup = cli("template", "install", "starters/01-linear-ab", "--archive", str(good_tar))
        self.assertEqual((inst_dup["installed"], inst_dup["skipped"]), ([], ["starters/01-linear-ab"]))

        # 4. Security fail-closed: TarSlip (..), symlink in tar, non-https archive URL
        for label, mk in (
            ("tarslip", lambda tf: tf.addfile(tarfile.TarInfo(name="autolab-main/tutorials/../../evil.txt"), io.BytesIO(b""))),
            ("symlink", lambda tf: (
                setattr(ti := tarfile.TarInfo(name="autolab-main/tutorials/starters/02-sgd-ablation/link"), "type", tarfile.SYMTYPE),
                setattr(ti, "linkname", "/etc/passwd"),
                tf.addfile(ti),
            )),
        ):
            bad_tar = tmp / f"{label}.tar.gz"
            with tarfile.open(bad_tar, "w:gz") as tf:
                mk(tf)
            rc, err = cli("template", "install", "starters/02-sgd-ablation", "--archive", str(bad_tar), check=False)
            self.assertEqual((rc, err["error"]), (1, "unsafe_archive"), (label, err))
        rc, err = cli("template", "install", "starters/02-sgd-ablation", "--archive", "http://127.0.0.1/bad.tar.gz", check=False)
        self.assertEqual((rc, err["error"]), (1, "unsafe_archive_url"))
        self.assertFalse((home / "autolab.sqlite").exists())

        # 5. Now template copy + standalone E2E execution of the on-demand installed template succeeds
        ext_np = tmp / "copied-after-install"
        _, cp = cli("template", "copy", "starters/01-linear-ab", str(ext_np))
        write_yaml(home / "pool.yaml", pool_doc("on-demand-pool", [local_node(tmp / "node", python=job_python())]))
        cli("register", *cp["register"]["specs"], cwd=ext_np)
        _, pl = cli("plan", cp["entry_exp"], cwd=ext_np)
        _, done = cli("run", cp["entry_exp"], "--granted-by", "owner", "--plan-digest", pl["plan_digest"], cwd=ext_np)
        self.assertEqual(done["verdict"], "supported")


if __name__ == "__main__":
    unittest.main()
