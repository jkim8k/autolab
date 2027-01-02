"""One-command 100% offline CPU Hybrid Retrieval & Verification Chimera Demo (`autolab-chimera demo`).

INPUT : (home, tournament_id, strategy, seeds, pool)
OUTPUT: Full 4-stage Chimera lineage (2 sources x 2 slots x 4 combos -> fair dev competition & ablation)
MODULE_VERSION 1.0
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from autolab import pipeline as core_pipeline
from autolab.digest import digest_of
from autolab.store import file_sha256

from . import collect, compete, components, recombine, store

MODULE_VERSION = "1.0"
DEMO_SCHEMA = "autolab_chimera.demo.v1"

_RETRIEVER_BASE_PY = '''"""Baseline lexical retriever (MIT demo source)."""


def retrieve(item):
    return {**item, "ret_bonus": 0.0, "latency_ms": 10.0}
'''

_RETRIEVER_HYBRID_PY = '''"""Hybrid lexical+dense retriever (MIT demo source)."""


def retrieve(item):
    return {**item, "ret_bonus": 0.18, "latency_ms": 13.0}
'''

_VERIFIER_LEN_PY = '''"""Length-only verifier (Apache-2.0 demo source)."""


def verify(state):
    acc = round(state["base"] + state["ret_bonus"], 6)
    return {"accuracy": acc, "latency_ms": round(state["latency_ms"] + 4.0, 4)}
'''

_VERIFIER_STRICT_PY = '''"""Strict grounding verifier (Apache-2.0 demo source)."""


def verify(state):
    acc = round(state["base"] + state["ret_bonus"] + 0.22, 6)
    return {"accuracy": acc, "latency_ms": round(state["latency_ms"] + 7.0, 4)}
'''

_DEMO_HARNESS_PY = '''"""Hybrid Retrieval + Verification Chimera Demo harness."""

import json
import os
import pathlib

import chimera_runtime


def main():
    cfg = json.loads(pathlib.Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    out = pathlib.Path(os.environ["AUTOLAB_OUTPUT"])
    out.mkdir(parents=True, exist_ok=True)
    slots = chimera_runtime.load_slots()
    seed = int(cfg.get("seed", 1))
    rec = slots["retriever"]({"seed": seed, "base": 0.52})
    res = slots["verifier"](rec)
    (out / "pred.json").write_text(json.dumps(res), encoding="utf-8")


if __name__ == "__main__":
    main()
'''

_DEMO_SCORE_PY = '''"""Self-contained dev-only Chimera demo benchmark evaluator."""

import json
import os
import pathlib


def main():
    cfg = json.loads(pathlib.Path(os.environ["AUTOLAB_CONFIG"]).read_text(encoding="utf-8"))
    out = pathlib.Path(os.environ["AUTOLAB_OUTPUT"])
    out.mkdir(parents=True, exist_ok=True)
    pred_p = pathlib.Path(os.environ["AUTOLAB_CONFIG"]).parent / "inputs/pred.json"
    pred = json.loads(pred_p.read_text(encoding="utf-8"))
    scope = os.environ.get("AUTOLAB_EVAL_SCOPE", "dev")
    if scope != "dev":
        raise RuntimeError(f"demo scorer expects dev scope, got {scope!r}")
    seed = int(cfg.get("seed", 1))
    acc = round(float(pred["accuracy"]) + 0.001 * (seed - 1), 6)
    lat = round(float(pred.get("latency_ms", 10.0)), 4)
    metrics = {
        "schema": "autolab.metrics.v1",
        "primary": {"name": "accuracy", "value": acc},
        "secondary": {"latency_ms": lat},
        "n": 4,
        "not_judged": 0,
        "official": "success",
        "task": "success",
    }
    (out / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")


if __name__ == "__main__":
    main()
'''


def _ensure_cpu_pool(home: Path, pool: Path | str | dict[str, Any] | None) -> Path | str | dict[str, Any]:
    if pool is not None:
        return pool
    pool_p = home / "pool.yaml"
    if pool_p.is_file():
        return pool_p
    home.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "autolab.pool.v1",
        "name": "chimera-local-cpu",
        "version": "1",
        "nodes": [{
            "name": "local",
            "transport": "local",
            "accelerators": ["cpu"],
            "runtimes": ["host"],
            "root": str((home / "node").resolve()),
            "python": sys.executable,
        }],
        "approval": {"default": "owner"},
    }
    pool_p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return pool_p


def _ensure_demo_specs(lab: core_pipeline.Lab, stage: Path) -> tuple[str, str]:
    rt_dir = stage / "rt"
    bm_dir = stage / "bm"
    (bm_dir / "data").mkdir(parents=True, exist_ok=True)
    rt_dir.mkdir(parents=True, exist_ok=True)
    (rt_dir / "requirements.lock").write_text("# pure stdlib\n", encoding="utf-8")
    rt_yaml = rt_dir / "runtime.yaml"
    rt_yaml.write_text(
        yaml.safe_dump({
            "schema": "autolab.runtime.v1",
            "name": "chimera-demo-rt",
            "version": "1",
            "evidence_tier": "smoke",
            "variants": [{
                "match": {"accelerator": "cpu"},
                "kind": "venv",
                "lock": "requirements.lock",
                "python": "3.10",
            }],
            "provides": ["python3"],
        }, sort_keys=False),
        encoding="utf-8",
    )
    items_p = bm_dir / "data/items.json"
    items_p.write_text(json.dumps([{"id": f"q{i}", "split": "dev"} for i in range(1, 5)]), encoding="utf-8")
    data_dg = "sha256:" + digest_of({"data/items.json": file_sha256(items_p)})
    (bm_dir / "score.py").write_text(_DEMO_SCORE_PY, encoding="utf-8")
    bm_yaml = bm_dir / "benchmark.yaml"
    bm_yaml.write_text(
        yaml.safe_dump({
            "schema": "autolab.benchmark.v1",
            "name": "chimera-demo-bm",
            "version": "1",
            "evidence_tier": "smoke",
            "data": {"files": ["data/items.json"], "digest": data_dg},
            "evaluators": [{"name": "ev", "entry": "score.py", "version": "1"}],
            "pass_env": ["AUTOLAB_EVAL_SCOPE"],
            "requires": {"runtime_provides": ["python3"], "compute": {"kind": "cpu"}},
            "metrics": {"primary": {"name": "accuracy", "higher_is_better": True}, "secondary": ["latency_ms"]},
        }, sort_keys=False),
        encoding="utf-8",
    )
    core_pipeline.register(lab, [rt_yaml, bm_yaml])
    return "chimera-demo-rt@1", "chimera-demo-bm@1"


def _get_or_collect(home: Path, **kw: Any) -> dict[str, Any]:
    sid = kw["source_id"]
    if collect.source_record_path(home, sid).exists():
        return collect.get_source(home, sid, verify_files=True)
    return collect.collect_source(home, **kw)


def _get_or_decompose(home: Path, **kw: Any) -> dict[str, Any]:
    pin = f"{kw['slot']}:{kw['name']}@{kw['version']}"
    if components.component_record_path(home, kw["slot"], kw["name"], int(kw["version"])).exists():
        return components.get_component(home, pin, verify_files=True)
    return components.decompose_component(home, **kw)


def _get_or_recombine(home: Path, **kw: Any) -> dict[str, Any]:
    cid = kw["combo_id"]
    if recombine.combination_record_path(home, cid).exists():
        return recombine.get_combination(home, cid, verify_files=True)
    return recombine.recombine_components(home, **kw)


def run_demo(
    home: Path | str,
    *,
    tournament_id: str = "chimera-demo",
    strategy: str = "grid",
    seeds: list[int] | tuple[int, ...] = (1, 2),
    pool: Path | str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run (or idempotently return) the self-contained offline 2x2 Hybrid Chimera Demo."""
    tid = store.validate_id(tournament_id, field="tournament_id")
    store.assert_not_claude(tid, field="tournament_id")
    if strategy not in compete.STRATEGIES:
        raise store.ChimeraError("invalid_strategy", f"strategy must be one of {compete.STRATEGIES}, got {strategy!r}")
    if not isinstance(seeds, (list, tuple)) or not seeds:
        raise store.ChimeraError("invalid_seeds", "seeds must be a non-empty list of non-negative integers")
    seed_list: list[int] = []
    for s in seeds:
        if isinstance(s, bool) or not isinstance(s, int) or s < 0:
            raise store.ChimeraError("invalid_seeds", f"each seed must be a non-negative integer, got {s!r}")
        seed_list.append(s)
    if len(set(seed_list)) != len(seed_list):
        raise store.ChimeraError("invalid_seeds", f"duplicate seeds are forbidden: {seed_list}")
    home_p = Path(home)
    if compete.tournament_record_path(home_p, tid).exists():
        existing = compete.get_tournament(home_p, tid)
        return {
            "schema": DEMO_SCHEMA,
            "already_exists": True,
            "tournament_id": tid,
            "strategy": existing["strategy"],
            "evaluation_scope": existing["evaluation_scope"],
            "winner": existing.get("winner"),
            "leaderboard": existing.get("leaderboard") or [],
            "marginal_ablation_delta": existing.get("marginal_ablation_delta") or [],
            "next_certify_command": existing.get("next_certify_command"),
            "trace_id": existing.get("trace_id"),
        }

    eff_pool = _ensure_cpu_pool(home_p, pool)
    lab = core_pipeline.Lab(home_p, pool=eff_pool)
    with tempfile.TemporaryDirectory(prefix="autolab-chimera-demo-") as td:
        stage = Path(td)
        rt_pin, bm_pin = _ensure_demo_specs(lab, stage)
        s_ret = stage / "src_lexical"
        s_ver = stage / "src_verifier"
        s_ret.mkdir()
        s_ver.mkdir()
        (s_ret / "retriever_base.py").write_text(_RETRIEVER_BASE_PY, encoding="utf-8")
        (s_ret / "retriever_hybrid.py").write_text(_RETRIEVER_HYBRID_PY, encoding="utf-8")
        (s_ver / "verifier_len.py").write_text(_VERIFIER_LEN_PY, encoding="utf-8")
        (s_ver / "verifier_strict.py").write_text(_VERIFIER_STRICT_PY, encoding="utf-8")
        harness = stage / "demo_harness.py"
        harness.write_text(_DEMO_HARNESS_PY, encoding="utf-8")

        src1 = _get_or_collect(
            home_p,
            source_id="src-lexical-mit",
            name="Lexical & Hybrid Retrievers",
            origin="https://example.invalid/autolab-chimera-demo/lexical-mit",
            ref="demo-v1",
            license_spdx="MIT",
            files=[s_ret / "retriever_base.py", s_ret / "retriever_hybrid.py"],
        )
        src2 = _get_or_collect(
            home_p,
            source_id="src-verifier-apache",
            name="Grounding Verifiers",
            origin="https://example.invalid/autolab-chimera-demo/verifier-apache",
            ref="demo-v1",
            license_spdx="Apache-2.0",
            files=[s_ver / "verifier_len.py", s_ver / "verifier_strict.py"],
        )
        c_rb = _get_or_decompose(
            home_p, slot="retriever", name="bm25_base", version=1, source_id=src1["source_id"],
            entrypoint="retriever_base.py:retrieve", files=[s_ret / "retriever_base.py"],
            contract={"inputs": ["item"], "outputs": ["dict"], "required_params": ["item"], "forbidden_imports": []},
        )
        c_rh = _get_or_decompose(
            home_p, slot="retriever", name="bm25_hybrid", version=1, source_id=src1["source_id"],
            entrypoint="retriever_hybrid.py:retrieve", files=[s_ret / "retriever_hybrid.py"],
            contract={"inputs": ["item"], "outputs": ["dict"], "required_params": ["item"], "forbidden_imports": []},
        )
        c_vl = _get_or_decompose(
            home_p, slot="verifier", name="len_check", version=1, source_id=src2["source_id"],
            entrypoint="verifier_len.py:verify", files=[s_ver / "verifier_len.py"],
            contract={"inputs": ["state"], "outputs": ["dict"], "required_params": ["state"], "forbidden_imports": []},
        )
        c_vs = _get_or_decompose(
            home_p, slot="verifier", name="strict_grounding", version=1, source_id=src2["source_id"],
            entrypoint="verifier_strict.py:verify", files=[s_ver / "verifier_strict.py"],
            contract={"inputs": ["state"], "outputs": ["dict"], "required_params": ["state"], "forbidden_imports": []},
        )
        combo_defs = (
            ("combo-base-len", [c_rb["pin"], c_vl["pin"]]),
            ("combo-base-strict", [c_rb["pin"], c_vs["pin"]]),
            ("combo-hybrid-len", [c_rh["pin"], c_vl["pin"]]),
            ("combo-hybrid-strict", [c_rh["pin"], c_vs["pin"]]),
        )
        combo_ids = []
        for cid, pins in combo_defs:
            _get_or_recombine(home_p, combo_id=cid, component_pins=pins, harness_path=harness)
            combo_ids.append(cid)

        tour = compete.run_competition(
            home_p,
            tournament_id=tid,
            benchmark_pin=bm_pin,
            runtime_pin=rt_pin,
            baseline="combo-base-len",
            combinations=combo_ids,
            seeds=list(seeds),
            strategy=strategy,
            granted_by="owner",
            pool=eff_pool,
        )
    return {
        "schema": DEMO_SCHEMA,
        "already_exists": False,
        "tournament_id": tid,
        "strategy": tour["strategy"],
        "evaluation_scope": tour["evaluation_scope"],
        "sources": [src1["source_id"], src2["source_id"]],
        "components": [c_rb["pin"], c_rh["pin"], c_vl["pin"], c_vs["pin"]],
        "combinations": combo_ids,
        "winner": tour.get("winner"),
        "leaderboard": tour.get("leaderboard") or [],
        "marginal_ablation_delta": tour.get("marginal_ablation_delta") or [],
        "next_certify_command": tour.get("next_certify_command"),
        "trace_id": tour.get("trace_id"),
    }
