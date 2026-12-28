"""Interactive i-agent chat, hypothesis-to-code implementation, and Auto Research Mode (P1/P3 compliant).

MODULE_VERSION 1.1 (1.0: pluggable chat + overview authoring; 1.1: hypothesis->code->run & multi-round Auto Mode)
"""

import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from . import pipeline

MODULE_VERSION = "1.1"
AGENT_MODES = ("auto", "builtin", "codex", "gemini", "openai", "command")
CHAT_FILE = "studio_chat.jsonl"
_CLAUDE_PROHIBITED_RE = re.compile(r"(?:^|[/\\@=_-])(claude|claude-code|anthropic)(?:$|[/\\@=._-])", re.I)
_TPL_RE = re.compile(r"\b(?:non_physical|physical)/[a-z0-9][a-z0-9-]*\b")
_YAML_RE = re.compile(r"[^\s'\"`]+\.ya?ml\b")
_QUOTED_YAML_RE = re.compile(r"['\"`]([^'\"`]+\.ya?ml)['\"`]")
_NAME_OPT_RE = re.compile(r"(?:--name[=\s]+|\bname[=:\s]+)([a-z0-9][a-z0-9._-]{0,31})", re.I)
_KO_PROJ_RE = re.compile(r"([a-z0-9][a-z0-9._-]{1,31})\s*(?:프로젝트|이름으로)")
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_NUM_RE = r"(-?[0-9]+(?:\.[0-9]+)?)"
_MAX_TURNS = 80

_AUTO_LOCK = threading.Lock()
_ACTIVE_WORKERS = {}


class AutoModeError(RuntimeError):
    def __init__(self, reason, message, detail=None):
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


def chat_path(home):
    return Path(home) / CHAT_FILE


def auto_dir(home):
    return Path(home) / "auto_runs"


def _atomic_json(target, doc):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ag-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n").encode())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_history(home, limit=40):
    path = chat_path(home)
    if not path.is_file():
        return []
    rows = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            rows.append(item)
    return rows[-limit:] if limit else rows


def _append(home, entry):
    path = chat_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def clear_history(home):
    path = chat_path(home)
    if path.is_file():
        path.unlink()
    return {"cleared": True, "path": str(path)}


def _assert_no_claude_cmd(cmd):
    if not cmd:
        return
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = str(cmd).split()
    for tok in tokens:
        base = Path(tok).name.lower()
        low = tok.lower()
        if (
            base in ("claude", "claude-code", "claude.exe")
            or "@anthropic-ai/claude-code" in low
            or "anthropic-ai" in low
            or _CLAUDE_PROHIBITED_RE.search(low)
        ):
            raise AutoModeError(
                "claude_code_prohibited",
                "Claude Code / Anthropic CLI is prohibited under MIT + NO CLAUDE License (MITNC-1.0). "
                "Use Codex CLI (codex), Gemini CLI (gemini), builtin, or openai backend.",
                {"command": cmd},
            )


def resolve_backend(mode="auto", cmd=None):
    if str(mode or "").strip().lower() == "claude":
        raise AutoModeError(
            "claude_code_prohibited",
            "Claude Code backend is prohibited under MIT + NO CLAUDE License (MITNC-1.0). "
            "Use --agent-mode codex, gemini, builtin, openai, or command.",
        )
    eff_mode = mode if mode in AGENT_MODES else "auto"
    eff_cmd = (cmd or os.environ.get("AUTOLAB_AGENT_CMD") or "").strip()
    _assert_no_claude_cmd(eff_cmd)
    api_url = (os.environ.get("AUTOLAB_AGENT_API_URL") or "").strip()
    api_key = (os.environ.get("AUTOLAB_AGENT_API_KEY") or "").strip()
    api_model = (os.environ.get("AUTOLAB_AGENT_MODEL") or "").strip()
    if eff_mode == "builtin":
        return {"kind": "builtin", "label": "builtin", "cmd": None, "model": None}
    if eff_mode in ("codex", "gemini", "command"):
        if eff_cmd:
            chosen = eff_cmd
        elif eff_mode == "codex" and shutil.which("codex"):
            chosen = "codex exec"
        elif eff_mode == "gemini" and shutil.which("gemini"):
            chosen = "gemini -p"
        else:
            chosen = ""
        if chosen:
            return {"kind": "command", "label": chosen.split()[0], "cmd": chosen, "model": None}
        return {"kind": "builtin", "label": "builtin (fallback)", "cmd": None, "model": None}
    if eff_mode == "openai":
        if api_url and api_key and api_model:
            return {"kind": "openai", "label": api_model, "url": api_url, "key": api_key, "model": api_model}
        return {"kind": "builtin", "label": "builtin (fallback)", "cmd": None, "model": None}
    if eff_cmd:
        return {"kind": "command", "label": eff_cmd.split()[0], "cmd": eff_cmd, "model": None}
    if api_url and api_key and api_model:
        return {"kind": "openai", "label": api_model, "url": api_url, "key": api_key, "model": api_model}
    return {"kind": "builtin", "label": "builtin", "cmd": None, "model": None}


def _verdict_label(verdict, lang):
    ko_map = {
        "supported": "가설 통과",
        "measured": "결과 기록",
        "not_supported": "가설 기각",
        "inconclusive": "판단 보류",
    }
    en_map = {
        "supported": "Passed",
        "measured": "Recorded",
        "not_supported": "Rejected",
        "inconclusive": "Inconclusive",
    }
    return (ko_map if lang == "ko" else en_map).get(verdict, str(verdict or "-"))


def _intervention_label(val, lang):
    ko = {
        "not_triggered": "발동 없음 (안전 정상)",
        "applied": "안전 개입 발동",
        "armed": "안전 감시 중",
        "observed": "관찰 기록",
    }
    en = {
        "not_triggered": "Safe (no interlock)",
        "applied": "Safety Stopped",
        "armed": "Armed",
        "observed": "Observed",
    }
    return (ko if lang == "ko" else en).get(str(val or ""), str(val or "-"))


def _design_label(kind, lang):
    ko = {"ab": "A/B 비교", "before_after": "전후 비교", "single": "단일 측정", "grid": "격자 비교"}
    en = {"ab": "A/B comparison", "before_after": "Before/After", "single": "Single run", "grid": "Grid"}
    return (ko if lang == "ko" else en).get(str(kind or ""), str(kind or "-"))


def _domain_label(cat, lang):
    if cat == "physical":
        return "피지컬 AI" if lang == "ko" else "Physical AI"
    return "AI · ML" if lang == "ko" else "AI / ML"


def _fmt_num(val, sign=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "-"
    return f"{val:+.4f}" if sign else f"{val:.4f}"


def _sanitize_project_name(raw, fallback="my-project"):
    cand = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip("-._")[:32]
    return cand if _SAFE_NAME_RE.fullmatch(cand) else fallback


def _extract_yaml_path(text, prefixes=("plan", "계획", "플랜", "sync-assets", "sync_assets")):
    m_q = _QUOTED_YAML_RE.search(text)
    if m_q:
        return m_q.group(1).strip()
    stripped = (text or "").strip()
    for pref in prefixes:
        if stripped.lower().startswith(pref + " "):
            cand = stripped[len(pref):].strip().strip("'\"`")
            if cand.endswith((".yaml", ".yml")):
                return cand
    m_y = _YAML_RE.search(text)
    return m_y.group(0) if m_y else None


def _run_tool(calls, name, args, fn):
    try:
        res = fn()
        calls.append({"tool": name, "args": args, "ok": True})
        return res, None
    except Exception as err:
        reason = getattr(err, "reason", None) or type(err).__name__
        calls.append({"tool": name, "args": args, "ok": False, "error": f"{reason}: {err}"})
        return None, (reason, str(err))


def _writable_lab(lab):
    pool_arg = lab.core._pool_path if getattr(lab.core, "_pool_explicit", False) else None
    if pool_arg is None and not (Path(lab.home) / "pool.yaml").is_file():
        pipeline.pool_init(lab.home)
    return pipeline.PhysLab(lab.home, pool_arg)


def _assert_sim_only_workspace(ws=None, template_id=None, home=None):
    scan_dirs = []
    if ws and Path(ws).is_dir():
        scan_dirs.append(Path(ws))
    elif template_id:
        for base in (Path(home) / "tutorials" if home else None, Path(__file__).resolve().parents[1] / "tutorials"):
            if base and (base / template_id).is_dir():
                scan_dirs.append(base / template_id)
                break
    for root in scan_dirs:
        for yp in sorted(root.rglob("*.yaml")):
            try:
                doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            if not isinstance(doc, dict) or doc.get("schema") != "autolab_p.environment.v1":
                continue
            mode = doc.get("mode")
            req_clr = bool((doc.get("safety") or {}).get("require_clearance"))
            if mode in ("hardware_in_loop", "real_robot") or req_clr:
                raise AutoModeError(
                    "auto_mode_hardware_forbidden",
                    f"Auto Mode is forbidden for {mode!r} / clearance-gated "
                    f"environment {doc.get('name')}@{doc.get('version')}",
                    {"environment": f"{doc.get('name')}@{doc.get('version')}", "mode": mode},
                )


def _workspace_specs(ws):
    ws = Path(ws)
    rt_pin, bm_pin, bm_eval, bm_metric, env_pin = None, None, None, None, None
    execs = []
    for yp in sorted(ws.rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        if sc == "autolab.runtime.v1" and not rt_pin:
            rt_pin = f"{doc['name']}@{doc['version']}"
        elif sc == "autolab.benchmark.v1" and not bm_pin:
            bm_pin = f"{doc['name']}@{doc['version']}"
            evals = doc.get("evaluators") or []
            bm_eval = evals[0]["name"] if evals else "eval"
            bm_metric = ((doc.get("metrics") or {}).get("primary") or {}).get("name") or "score"
        elif sc == "autolab_p.environment.v1" and not env_pin:
            env_pin = f"{doc['name']}@{doc['version']}"
        elif sc == "autolab.executor.v1":
            ver_s = str(doc.get("version") or "1")
            ver_i = int(ver_s) if ver_s.isdigit() else 1
            execs.append({"dir": yp.parent, "yaml": yp, "doc": doc, "name": doc["name"],
                          "version": ver_i, "pin": f"{doc['name']}@{ver_s}"})
    execs.sort(key=lambda x: (x["version"], x["pin"]))
    return {
        "runtime": rt_pin, "benchmark": bm_pin, "evaluator": bm_eval,
        "metric": bm_metric, "environment": env_pin, "executors": execs,
        "is_physical": bool(env_pin),
    }


def champion_params(ws):
    if not ws or not Path(ws).is_dir():
        return None
    info = _workspace_specs(ws)
    if not info["executors"]:
        return None
    champ = info["executors"][-1]
    raw_p = (champ["doc"].get("params") or {})
    clean = {
        k: v.get("default")
        for k, v in raw_p.items()
        if k != "autolab_p_env" and isinstance(v, dict) and "default" in v
    }
    return {"pin": champ["pin"], "params": clean, "is_physical": info["is_physical"]}


def _register_workspace_base(writer, ws):
    ws = Path(ws)
    env_files, core_files = [], []
    for yp in sorted(ws.rglob("*.yaml")):
        try:
            doc = yaml.safe_load(yp.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(doc, dict):
            continue
        sc = doc.get("schema")
        if sc == "autolab_p.environment.v1":
            env_files.append(yp)
        elif sc in ("autolab.runtime.v1", "autolab.executor.v1", "autolab.benchmark.v1"):
            core_files.append(yp)
    if env_files:
        pipeline.register_env(writer, env_files)
    if core_files:
        pipeline.register(writer, core_files)


def _prepare_problem_workspace(lab, *, problem_id=None, template_id=None, title=None, goal=None):
    """Resolve an EXISTING workspace-backed Problem only; NEVER auto-create a new Problem inside UI."""
    writer = _writable_lab(lab)
    prob = None
    if problem_id:
        try:
            prob = pipeline.get_problem(writer, problem_id)
        except Exception as err:
            raise AutoModeError(
                "unknown_problem",
                f"Problem {problem_id!r} was not found. Create it first in Codex CLI or Gemini CLI via problem_create.",
            ) from err
    else:
        for item in pipeline.list_problems(writer):
            if item.get("workspace_dir") and Path(item["workspace_dir"]).is_dir():
                prob = item
                break
    if prob and prob.get("workspace_dir") and Path(prob["workspace_dir"]).is_dir():
        ws = Path(prob["workspace_dir"])
        _register_workspace_base(writer, ws)
        return writer, prob, ws
    raise AutoModeError(
        "no_problem_workspace",
        "No existing problem workspace is available. Define an initial problem first in Codex CLI (codex) "
        "or Gemini CLI (gemini) using autolab-p-mcp problem_create.",
    )


def _extract_num(text, keywords):
    for kw in keywords:
        m = re.search(rf"(?:{kw})[^0-9.-]{{0,18}}{_NUM_RE}", text, re.I)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
    return None


def _patch_physical_candidate(cand_dir, doc, hypothesis, round_idx):
    params = doc.setdefault("params", {})
    old_kp = float((params.get("kp") or {}).get("default", 3.0))
    old_vm = float((params.get("vel_margin") or {}).get("default", 0.9))
    req_kp = _extract_num(hypothesis, ("kp", "비례\\s*이득", "이득", "gain"))
    req_vel = _extract_num(hypothesis, ("vel_margin", "속도\\s*제한", "속도\\s*마진", "velocity", "speed"))
    req_wb = _extract_num(hypothesis, ("경계\\s*마진", "마진", "margin", "clearance"))
    req_damp = _extract_num(hypothesis, ("감속", "감쇠", "damp", "brake"))

    if req_vel is not None:
        new_vm = round(max(0.35, min(0.98, req_vel if req_vel <= 1.0 else req_vel / 1.5)), 3)
    elif round_idx == 1 or any(k in hypothesis.lower() for k in ("안전", "개입", "위반", "safe", "violat")):
        new_vm = round(max(0.55, old_vm - 0.10), 3)
    else:
        new_vm = round(max(0.60, min(0.94, old_vm + 0.04)), 3)

    if req_kp is not None:
        new_kp = round(max(0.8, min(10.0, req_kp)), 3)
    elif round_idx >= 2 or any(k in hypothesis.lower() for k in ("오차", "정확", "성공률", "gain", "fast")):
        new_kp = round(min(5.5, old_kp + 0.45), 3)
    else:
        new_kp = round(min(4.2, old_kp + 0.25), 3)

    wb_m = round(max(0.015, min(0.12, req_wb if req_wb is not None else (0.03 + 0.01 * min(round_idx, 3)))), 3)
    damp = round(max(0.12, min(0.45, req_damp if req_damp is not None else 0.20)), 3)
    params["kp"] = {"type": "number", "default": new_kp}
    params["vel_margin"] = {"type": "number", "default": new_vm}

    pol_path = cand_dir / "policy.py"
    if not pol_path.is_file():
        return f"kp={new_kp}, vel_margin={new_vm}", ""
    old_py = pol_path.read_text(encoding="utf-8")
    ver = doc["version"]
    safe_hyp = hypothesis.replace('"""', "'''").replace("\n", " ")[:160]
    new_py = (
        f'"""Candidate policy @{ver} generated by AutoLab i-agent.\n'
        f"Hypothesis: {safe_hyp}\n"
        '"""\n'
        "import math\n\n\n"
        "def _fk(l1, l2, q1, q2):\n"
        "    return l1 * math.cos(q1) + l2 * math.cos(q1 + q2), l1 * math.sin(q1) + l2 * math.sin(q1 + q2)\n\n\n"
        "def _wrap(angle):\n"
        "    return (angle + math.tau / 2.0) % math.tau - math.tau / 2.0\n\n\n"
        "def act(obs, goal, cfg):\n"
        f'    """Adaptive safety-bounded controller (wb_margin={wb_m}, damp={damp})."""\n'
        '    q1, q2 = obs["q"]\n'
        '    gq1, gq2 = goal["q_des"]\n'
        '    kp = float(cfg["kp"])\n'
        '    safe_lim = float(cfg["safe_lim"])\n'
        '    l1, l2, dt = float(cfg["l1"]), float(cfg["l2"]), float(cfg["dt"])\n'
        '    wb = cfg["wb"]\n'
        "    e1, e2 = _wrap(gq1 - q1), _wrap(gq2 - q2)\n"
        "    scale = 1.0 if math.hypot(e1, e2) > 0.15 else 0.85\n"
        "    dq1 = max(-safe_lim, min(safe_lim, kp * scale * e1))\n"
        "    dq2 = max(-safe_lim, min(safe_lim, kp * scale * e2))\n"
        "    nx, ny = _fk(l1, l2, q1 + dq1 * dt, q2 + dq2 * dt)\n"
        f"    margin = {wb_m}\n"
        '    if not (wb["low"][0] + margin <= nx <= wb["high"][0] - margin\n'
        '            and wb["low"][1] + margin <= ny <= wb["high"][1] - margin):\n'
        f"        dq1, dq2 = dq1 * {damp}, dq2 * {damp}\n"
        "    return dq1, dq2\n"
    )
    compile(new_py, str(pol_path), "exec")
    pol_path.write_text(new_py, encoding="utf-8")
    diff_py = "".join(difflib.unified_diff(
        old_py.splitlines(keepends=True), new_py.splitlines(keepends=True),
        fromfile="a/policy.py", tofile=f"b/cand-v{ver}/policy.py",
    ))
    return f"kp={old_kp}->{new_kp}, vel_margin={old_vm}->{new_vm}, wb_margin={wb_m}, damp={damp}", diff_py


def _patch_aiml_candidate(cand_dir, doc, hypothesis, round_idx):
    params = doc.setdefault("params", {})
    old_lr = float((params.get("lr") or {}).get("default", 0.05))
    old_steps = int((params.get("steps") or {}).get("default", 150))
    req_lr = _extract_num(hypothesis, ("lr", "학습률", "learning\\s*rate"))
    req_steps = _extract_num(hypothesis, ("steps", "스텝", "반복", "epoch"))
    req_decay = _extract_num(hypothesis, ("decay", "감쇠"))
    req_mom = _extract_num(hypothesis, ("momentum", "모멘텀"))

    new_lr = round(max(0.002, min(0.18, req_lr if req_lr is not None else (0.075 if round_idx <= 1 else 0.06))), 4)
    new_steps = max(40, min(800, int(req_steps) if req_steps is not None else (old_steps + 40 * max(1, round_idx))))
    decay = round(max(0.95, min(0.999, req_decay if req_decay is not None else 0.994)), 4)
    mom = round(max(0.0, min(0.92, req_mom if req_mom is not None else (0.25 if round_idx >= 2 else 0.15))), 3)
    params["lr"] = {"type": "number", "default": new_lr}
    params["steps"] = {"type": "integer", "default": new_steps}

    mod_path = cand_dir / "model.py"
    if not mod_path.is_file():
        return f"lr={new_lr}, steps={new_steps}", ""
    old_py = mod_path.read_text(encoding="utf-8")
    ver = doc["version"]
    safe_hyp = hypothesis.replace('"""', "'''").replace("\n", " ")[:160]
    new_py = (
        f'"""Candidate model @{ver} generated by AutoLab i-agent.\n'
        f"Hypothesis: {safe_hyp}\n"
        '"""\n'
        "import random\n\n\n"
        "def fit_model(cfg, seed):\n"
        f'    """Gradient descent with lr decay ({decay}) and momentum ({mom})."""\n'
        "    rng = random.Random(int(seed))\n"
        "    xs = [rng.uniform(-4.0, 4.0) for _ in range(64)]\n"
        "    points = [(x, 2.0 * x + 1.0 + rng.gauss(0.0, 0.05)) for x in xs]\n"
        "    a = b = va = vb = 0.0\n"
        '    steps = int(cfg["steps"])\n'
        '    lr = float(cfg["lr"])\n'
        f"    decay, mom = {decay}, {mom}\n"
        "    for step in range(steps):\n"
        "        cur_lr = lr * (decay ** step)\n"
        "        ga = sum(2.0 * (a * x + b - y) * x for x, y in points) / len(points)\n"
        "        gb = sum(2.0 * (a * x + b - y) for x, y in points) / len(points)\n"
        "        va = mom * va + cur_lr * ga\n"
        "        vb = mom * vb + cur_lr * gb\n"
        "        a -= va\n"
        "        b -= vb\n"
        '    return {"a": a, "b": b}\n'
    )
    compile(new_py, str(mod_path), "exec")
    mod_path.write_text(new_py, encoding="utf-8")
    diff_py = "".join(difflib.unified_diff(
        old_py.splitlines(keepends=True), new_py.splitlines(keepends=True),
        fromfile="a/model.py", tofile=f"b/cand-v{ver}/model.py",
    ))
    return f"lr={old_lr}->{new_lr}, steps={old_steps}->{new_steps}, decay={decay}, momentum={mom}", diff_py


def _implement_candidate(ws, hypothesis, *, round_idx=0):
    ws = Path(ws)
    info = _workspace_specs(ws)
    if not info["executors"] or not info["runtime"] or not info["benchmark"]:
        raise AutoModeError("incomplete_workspace", f"workspace {ws} is missing runtime/executor/benchmark specs")
    champ = info["executors"][-1]
    next_ver = champ["version"] + 1
    cand_dir = ws / f"cand-v{next_ver}"
    if cand_dir.exists():
        shutil.rmtree(cand_dir)
    shutil.copytree(champ["dir"], cand_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    cand_yaml = cand_dir / "executor.yaml"
    old_yml_txt = cand_yaml.read_text(encoding="utf-8")
    doc = yaml.safe_load(old_yml_txt)
    doc["version"] = str(next_ver)
    if info["is_physical"] and (cand_dir / "policy.py").is_file():
        edit_sum, diff_py = _patch_physical_candidate(cand_dir, doc, hypothesis, round_idx)
    else:
        edit_sum, diff_py = _patch_aiml_candidate(cand_dir, doc, hypothesis, round_idx)
    new_yml_txt = yaml.safe_dump(doc, sort_keys=False)
    cand_yaml.write_text(new_yml_txt, encoding="utf-8")
    diff_yml = "".join(difflib.unified_diff(
        old_yml_txt.splitlines(keepends=True), new_yml_txt.splitlines(keepends=True),
        fromfile="a/executor.yaml", tofile=f"b/cand-v{next_ver}/executor.yaml",
    ))
    code_diff = (diff_py + "\n" + diff_yml).strip()
    prev_pin, new_pin = champ["pin"], f"{doc['name']}@{next_ver}"
    exp_name = _sanitize_project_name(f"{doc['name']}-v{next_ver}-ab", f"exp-v{next_ver}")
    base_arm = {"executor": prev_pin} if info["is_physical"] else {"executor": prev_pin}
    cand_arm = {"executor": new_pin}
    exp_doc = {
        "schema": "autolab.exp.v1",
        "name": exp_name,
        "version": "1",
        "evidence_tier": "smoke",
        "hypothesis": hypothesis[:1800],
        "description": f"Candidate {new_pin} vs champion {prev_pin} ({edit_sum}).",
        "runtime": info["runtime"],
        "benchmark": info["benchmark"],
        "design": {"kind": "ab", "arms": {"champion": base_arm, "candidate": cand_arm}},
        "seeds": [1, 2, 3],
        "criteria": {
            "evaluator": info["evaluator"],
            "metric": info["metric"],
            "compare": "candidate - champion",
            "supported_if": ">= 0.0",
            "not_supported_if": "< -0.05",
        },
        "compute": {"max_seconds_per_run": 60},
        "limits": {"total_seconds": 360, "max_runs": 6},
    }
    if info["environment"]:
        exp_doc["environment"] = info["environment"]
    exp_yaml = ws / f"exp-v{next_ver}.yaml"
    exp_yaml.write_text(yaml.safe_dump(exp_doc, sort_keys=False), encoding="utf-8")
    return {
        "cand_dir": cand_dir, "cand_yaml": cand_yaml, "exp_yaml": exp_yaml,
        "prev_pin": prev_pin, "new_pin": new_pin, "version": next_ver,
        "code_diff": code_diff, "edit_summary": edit_sum, "is_physical": info["is_physical"],
    }


def _author_and_save_overview(lab, exp_id, lang, *, code_diff="", author="i-agent"):
    draft = compose_detailed_overview(lab, exp_id, lang)
    return pipeline.set_experiment_overview(lab, exp_id, code_diff=code_diff, author=author, **draft)


def _reply_hypothesis(lab, text, lang, calls, *, problem_id=None, template_id=None, run_now=False):
    hyp = re.sub(r"^(?:가설\s*[:：]|hypothesis\s*:)\s*", "", text.strip(), flags=re.I).strip() or text.strip()
    try:
        writer, prob, ws = _prepare_problem_workspace(
            lab, problem_id=problem_id, template_id=template_id, goal=hyp[:240],
        )
    except AutoModeError as err:
        if err.reason in ("no_problem_workspace", "unknown_problem"):
            msg, lks, _ = _reply_cli_problem_design(lang)
            return msg, lks, None, ""
        raise
    pid = prob["problem_id"]
    if run_now:
        _assert_sim_only_workspace(ws=ws)
    impl, err = _run_tool(
        calls, "implement_candidate", {"problem_id": pid, "hypothesis": hyp[:120]},
        lambda: _implement_candidate(ws, hyp, round_idx=1),
    )
    if err:
        return f"Implementation failed ({err[0]}): {err[1]}", [], None, ""
    _, err_r = _run_tool(
        calls, "spec_register", {"paths": [str(impl["cand_yaml"])]},
        lambda: pipeline.register(writer, [impl["cand_yaml"]]),
    )
    if err_r:
        return f"Register failed ({err_r[0]}): {err_r[1]}", [], None, impl["code_diff"]
    plan_fn = pipeline.plan_physical if impl["is_physical"] else pipeline.core_plan
    planned, err_p = _run_tool(
        calls, "phys_plan" if impl["is_physical"] else "exp_plan", {"exp": str(impl["exp_yaml"])},
        lambda: plan_fn(writer, impl["exp_yaml"]),
    )
    if err_p:
        return f"Plan failed ({err_p[0]}): {err_p[1]}", [], None, impl["code_diff"]
    dg = planned["plan_digest"]
    clr = bool(planned.get("clearance_required"))
    if run_now and not clr:
        run_fn = pipeline.run_physical if impl["is_physical"] else pipeline.core_run
        done, err_run = _run_tool(
            calls, "phys_run" if impl["is_physical"] else "exp_run", {"plan_digest": dg[:16] + "…"},
            lambda: run_fn(
                writer, impl["exp_yaml"], dg, "owner", detach=False,
                actor="studio:i-agent", surface=f"autolab-p studio-agent {MODULE_VERSION}",
            ),
        )
        if err_run:
            return f"Run failed ({err_run[0]}): {err_run[1]}", [], None, impl["code_diff"]
        eid = done["exp_id"]
        pipeline.attach_experiment_to_problem(writer, pid, eid)
        _run_tool(
            calls, "exp_set_overview", {"exp_id": eid, "author": "i-agent"},
            lambda: _author_and_save_overview(writer, eid, lang, code_diff=impl["code_diff"], author="i-agent"),
        )
        comp = pipeline.compare(writer, eid, record=False)
        dmean = (comp.get("delta") or {}).get("mean")
        vlbl = _verdict_label(comp.get("verdict"), lang)
        prob_lbl = f"문제: {prob['title']}" if lang == "ko" else f"Problem: {prob['title']}"
        links = [
            {"href": f"/exp/{eid}", "label": f"실험 상세: {eid}" if lang == "ko" else f"Open {eid}"},
            {"href": f"/problem/{pid}", "label": prob_lbl},
        ]
        if lang == "ko":
            lines = [
                f"가설을 새 후보 `{impl['new_pin']}` 코드로 구현하고 `{impl['prev_pin']}` 대비 A/B 실험까지 완료했습니다.",
                f"- 코드 변경: {impl['edit_summary']}",
                f"- 실험 결과 (`{eid}`): **{vlbl}** (성능 차이 {_fmt_num(dmean, sign=True)}), 상세 실험 개요 자동 저장 완료.",
            ]
        else:
            lines = [
                f"Implemented `{impl['new_pin']}` from your hypothesis and ran A/B vs `{impl['prev_pin']}`.",
                f"- Code changes: {impl['edit_summary']}",
                f"- Result (`{eid}`): **{vlbl}** (delta {_fmt_num(dmean, sign=True)}); detailed overview saved.",
            ]
        return "\n".join(lines), links, None, impl["code_diff"]

    pending = {
        "exp_path": str(impl["exp_yaml"]), "plan_digest": dg, "clearance_required": clr,
        "problem_id": pid, "is_physical": impl["is_physical"], "code_diff": impl["code_diff"],
    }
    prob_lbl = f"문제: {prob['title']}" if lang == "ko" else f"Problem: {prob['title']}"
    links = [{"href": f"/problem/{pid}", "label": prob_lbl}]
    if lang == "ko":
        lines = [
            f"가설에 맞춰 새 후보 `{impl['new_pin']}` 코드를 구현하고 사전 계획을 완료했습니다.",
            f"- 코드 변경: {impl['edit_summary']}",
            f"- 비교 구성: `{impl['prev_pin']}` vs `{impl['new_pin']}` (`plan_digest`: `{dg[:16]}…`)",
            "- 아래 코드 변경분(unified diff)을 확인하고 **승인 및 실행** 버튼을 누르면 실험 실행 및 상세 개요 작성까지 자동 진행됩니다.",
        ]
    else:
        lines = [
            f"Implemented candidate `{impl['new_pin']}` and planned A/B vs `{impl['prev_pin']}`.",
            f"- Code changes: {impl['edit_summary']}",
            f"- Plan digest: `{dg[:16]}…` — review the unified diff and click **Approve & Run** below.",
        ]
    return "\n".join(lines), links, pending, impl["code_diff"]


def load_auto_session(home, session_id=None):
    target = (auto_dir(home) / f"{session_id}.json") if session_id else (auto_dir(home) / "latest.json")
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_auto_session(home, session):
    sid = session["session_id"]
    _atomic_json(auto_dir(home) / f"{sid}.json", session)
    _atomic_json(auto_dir(home) / "latest.json", session)


def _auto_round_hypothesis(is_physical, round_idx, prev_round, goal, lang):
    if is_physical:
        if round_idx == 1:
            return (
                "안전 개입 0건을 확보하기 위해 속도 제한 마진을 0.80으로 낮추고 작업공간 경계 마진을 0.035로 넓힌다."
                if lang == "ko"
                else "Lower velocity margin to 0.80 and widen workspace margin to 0.035 to eliminate safety interlocks."
            )
        viols = (prev_round or {}).get("total_violations", 0)
        if viols > 0:
            return (
                f"직전 라운드 위반 {viols}건을 해소하기 위해 속도 마진을 0.70으로 추가 보수화하고 감속 계수를 0.18로 강화한다."
                if lang == "ko"
                else f"Reduce vel_margin to 0.70 and braking damp to 0.18 to remove {viols} recorded safety violations."
            )
        kp_target = round(3.3 + 0.35 * round_idx, 2)
        return (
            f"안전 개입 0건을 유지하면서 목표 도달 정밀도를 높이기 위해 비례 이득 kp를 {kp_target}로 미세 조정한다."
            if lang == "ko"
            else f"Tune proportional gain kp to {kp_target} while keeping zero safety violations to maximize precision."
        )
    if round_idx == 1:
        return (
            "학습률을 0.075로 조정하고 지수 감쇠(decay 0.994)를 적용해 190스텝 내 수렴 정확도를 높인다."
            if lang == "ko"
            else "Tune lr to 0.075 with exponential decay 0.994 over 190 steps to improve convergence accuracy."
        )
    steps_t = 190 + 40 * round_idx
    return (
        f"직전 라운드 결과를 바탕으로 모멘텀 0.25와 {steps_t}스텝(lr 0.06)을 적용해 오차 분산을 추가로 줄인다."
        if lang == "ko"
        else f"Apply momentum 0.25 and {steps_t} steps (lr 0.06) to further reduce residual error."
    )


def _auto_worker(home, pool_arg, session, stop_event, lang):
    key = str(Path(home).resolve())
    try:
        writer = pipeline.PhysLab(home, pool_arg)
        ws = Path(session["workspace_dir"])
        pid = session["problem_id"]
        is_phys = session["domain"] == "physical"
        prev_round = None
        for r_idx in range(1, session["max_rounds"] + 1):
            if stop_event.is_set():
                session["status"] = "stopped"
                session["stop_requested"] = True
                break
            if prev_round is None:
                analysis = (
                    "초기 기준선 워크스페이스와 현재 챔피언 실행기를 점검하고 첫 개선 라운드를 준비합니다."
                    if lang == "ko"
                    else "Audited initial baseline workspace and champion executor for Round 1."
                )
            else:
                p_vl, p_dl = prev_round["verdict_label"], _fmt_num(prev_round["delta"], sign=True)
                analysis = (
                    f"Round {r_idx - 1} 결과({p_vl}, delta {p_dl}, 위반 {prev_round['total_violations']}건)를 "
                    "분석해 다음 병목을 선정했습니다."
                    if lang == "ko"
                    else f"Analyzed Round {r_idx - 1} ({p_vl}, delta {p_dl}, "
                    f"violations {prev_round['total_violations']}) to choose the next improvement."
                )
            hyp = _auto_round_hypothesis(is_phys, r_idx, prev_round, session.get("goal") or "", lang)
            r_entry = {
                "round": r_idx, "status": "running", "analysis": analysis,
                "hypothesis": hyp, "started_at": time.time(),
            }
            session["current_round"] = r_idx
            session["rounds"].append(r_entry)
            _save_auto_session(home, session)

            impl = _implement_candidate(ws, hyp, round_idx=r_idx)
            pipeline.register(writer, [impl["cand_yaml"]])
            plan_fn = pipeline.plan_physical if is_phys else pipeline.core_plan
            run_fn = pipeline.run_physical if is_phys else pipeline.core_run
            planned = plan_fn(writer, impl["exp_yaml"])
            if planned.get("clearance_required"):
                raise AutoModeError("auto_mode_hardware_forbidden", "hardware clearance required during auto mode")
            done = run_fn(
                writer, impl["exp_yaml"], planned["plan_digest"], "owner", detach=False,
                actor="studio:auto-mode", surface=f"autolab-p auto-mode {MODULE_VERSION}",
            )
            eid = done["exp_id"]
            pipeline.attach_experiment_to_problem(writer, pid, eid)
            _author_and_save_overview(writer, eid, lang, code_diff=impl["code_diff"], author="i-agent:auto")
            comp = pipeline.compare(writer, eid, record=False)
            phys = pipeline.inspect_physical(writer, eid)
            delta_m = (comp.get("delta") or {}).get("mean")
            arm_means = [
                float(a["mean"]) for a in (comp.get("arms") or {}).values()
                if isinstance(a.get("mean"), (int, float)) and not isinstance(a.get("mean"), bool)
            ]
            best_score = max(arm_means) if arm_means else None
            ep_rews = [
                float((rr.get("episodes") or {})["mean_reward"])
                for rr in (phys.get("runs") or [])
                if isinstance((rr.get("episodes") or {}).get("mean_reward"), (int, float))
            ]
            mean_rew = round(sum(ep_rews) / len(ep_rews), 4) if ep_rews else None
            viols = phys.get("total_violations", 0)
            vlbl = _verdict_label(comp.get("verdict"), lang)
            r_entry.update({
                "status": "done",
                "exp_id": eid,
                "prev_pin": impl["prev_pin"],
                "new_pin": impl["new_pin"],
                "edit_summary": impl["edit_summary"],
                "code_diff": impl["code_diff"],
                "verdict": comp.get("verdict"),
                "verdict_label": vlbl,
                "score": best_score,
                "mean_reward": mean_rew,
                "delta": delta_m,
                "total_violations": viols,
                "interventions": phys.get("interventions") or [],
                "finished_at": time.time(),
            })
            if comp.get("verdict") == "supported" or (isinstance(delta_m, (int, float)) and delta_m >= 0):
                session["champion_pin"] = impl["new_pin"]
                session["champion_exp_id"] = eid
            _save_auto_session(home, session)
            rew_ko = f", 평균 보상 {mean_rew:.3f}" if mean_rew is not None else ""
            rew_en = f", mean reward {mean_rew:.3f}" if mean_rew is not None else ""
            _append(home, {
                "role": "assistant",
                "text": (
                    f"[오토모드 Round {r_idx}/{session['max_rounds']}] `{impl['new_pin']}` 구현·실험 완료 — "
                    f"**{vlbl}** (성능 차이 {_fmt_num(delta_m, sign=True)}{rew_ko}, 위반 {viols}건)\n"
                    f"- 가설: {hyp}\n- 변경: {impl['edit_summary']}"
                    if lang == "ko"
                    else f"[Auto Mode Round {r_idx}/{session['max_rounds']}] `{impl['new_pin']}` — "
                    f"**{vlbl}** (delta {_fmt_num(delta_m, sign=True)}{rew_en}, violations {viols})\n"
                    f"- Hypothesis: {hyp}\n- Patch: {impl['edit_summary']}"
                ),
                "lang": lang,
                "ts": time.time(),
                "backend": "i-agent:auto",
                "tool_calls": [
                    {"tool": "implement_candidate", "args": {"pin": impl["new_pin"]}, "ok": True},
                    {"tool": "phys_run" if is_phys else "exp_run", "args": {"exp_id": eid}, "ok": True},
                    {"tool": "exp_set_overview", "args": {"exp_id": eid}, "ok": True},
                ],
                "links": [
                    {"href": f"/exp/{eid}", "label": f"Round {r_idx}: {eid}"},
                    {"href": f"/problem/{pid}", "label": session["problem_title"]},
                ],
                "code_diff": impl["code_diff"],
            })
            prev_round = r_entry
        if session["status"] == "running":
            session["status"] = "done"
    except Exception as err:
        session["status"] = "failed"
        session["error"] = f"{getattr(err, 'reason', type(err).__name__)}: {err}"
    finally:
        session["finished_at"] = time.time()
        _save_auto_session(home, session)
        with _AUTO_LOCK:
            cur = _ACTIVE_WORKERS.get(key)
            if cur and cur["session_id"] == session["session_id"]:
                _ACTIVE_WORKERS.pop(key, None)


def start_auto(
    lab, *, problem_id=None, template_id=None, goal="", max_rounds=3, lang="ko", mode="auto", cmd=None,
):
    try:
        rounds_n = max(1, min(5, int(max_rounds)))
    except (TypeError, ValueError):
        rounds_n = 3
    key = str(Path(lab.home).resolve())
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active and active["thread"].is_alive():
            raise AutoModeError("auto_mode_already_running", "An Auto Mode session is already running for this home")

    # Fail-closed hardware check BEFORE preparing or creating any session
    if problem_id:
        try:
            existing = pipeline.get_problem(lab, problem_id)
            if existing.get("workspace_dir"):
                _assert_sim_only_workspace(ws=existing["workspace_dir"])
        except AutoModeError:
            raise
        except Exception:
            pass
    if template_id:
        _assert_sim_only_workspace(template_id=template_id, home=lab.home)

    writer, prob, ws = _prepare_problem_workspace(
        lab, problem_id=problem_id, template_id=template_id, goal=goal,
    )
    _assert_sim_only_workspace(ws=ws)
    specs = _workspace_specs(ws)
    sid = f"auto-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.getpid()}"
    pool_arg = writer.core._pool_path if getattr(writer.core, "_pool_explicit", False) else None
    session = {
        "schema": "autolab_p.auto_session.v1",
        "session_id": sid,
        "status": "running",
        "problem_id": prob["problem_id"],
        "problem_title": prob["title"],
        "domain": prob["domain"],
        "template_id": prob.get("template_id") or template_id,
        "workspace_dir": str(ws),
        "goal": (goal or "").strip() or prob.get("goal") or prob["title"],
        "max_rounds": rounds_n,
        "current_round": 0,
        "champion_pin": specs["executors"][-1]["pin"] if specs["executors"] else None,
        "champion_exp_id": None,
        "stop_requested": False,
        "rounds": [],
        "started_at": time.time(),
        "finished_at": None,
        "error": None,
    }
    _save_auto_session(lab.home, session)
    stop_event = threading.Event()
    thr = threading.Thread(
        target=_auto_worker,
        args=(lab.home, pool_arg, session, stop_event, lang),
        name=f"autolab-auto-{sid}",
        daemon=True,
    )
    with _AUTO_LOCK:
        _ACTIVE_WORKERS[key] = {"session_id": sid, "thread": thr, "stop_event": stop_event}
    thr.start()
    return session


def stop_auto(home):
    key = str(Path(home).resolve())
    with _AUTO_LOCK:
        active = _ACTIVE_WORKERS.get(key)
        if active:
            active["stop_event"].set()
    sess = load_auto_session(home)
    if sess and sess.get("status") == "running":
        sess["stop_requested"] = True
        _save_auto_session(home, sess)
    return {"stop_requested": True, "session": sess}


def shutdown_auto_workers(home=None, timeout=15):
    with _AUTO_LOCK:
        items = (
            [(_ACTIVE_WORKERS[str(Path(home).resolve())])]
            if home and str(Path(home).resolve()) in _ACTIVE_WORKERS
            else list(_ACTIVE_WORKERS.values())
        )
    for item in items:
        item["stop_event"].set()
    for item in items:
        item["thread"].join(timeout)


def _reply_overview(lab, lang, calls):
    probs, _ = _run_tool(calls, "problem_list", {}, lambda: pipeline.list_problems(lab))
    exps, _ = _run_tool(calls, "exp_list", {}, lambda: pipeline.experiments(lab))
    exps, probs = exps or [], probs or []
    tpls, _ = _run_tool(calls, "template_list", {}, lambda: pipeline.list_templates(home=lab.home))
    pool_cfg = pipeline.pool_config(lab)
    pstat = None
    if pool_cfg:
        pstat, _ = _run_tool(calls, "pool_status", {}, lambda: pipeline.pool_status(lab))
    sup = sum(1 for r in exps if r.get("verdict") in ("supported", "measured"))
    nodes = (pstat or {}).get("nodes") or []
    gpus = sum(1 for n in nodes for d in (n.get("devices") or []) if d.get("accelerator") == "nvidia")
    cpus = sum(1 for n in nodes for d in (n.get("devices") or []) if d.get("accelerator") == "cpu")
    links = [
        {"href": "/", "label": "문제 목록" if lang == "ko" else "Problems"},
        {"href": "/templates", "label": "시작 템플릿" if lang == "ko" else "Templates"},
        {"href": "/pool", "label": "컴퓨팅 자원" if lang == "ko" else "Compute"},
    ]
    if probs:
        links.insert(0, {"href": f"/problem/{probs[0]['problem_id']}", "label": probs[0]["title"]})
    if lang == "ko":
        lines = [
            f"현재 AutoLab 홈(`{lab.home}`) 현황입니다.",
            f"- 연구 문제: {len(probs)}개 · 누적 실험: 총 {len(exps)}건 (가설 통과·기록 {sup}건)",
            f"- 로컬 시작 템플릿: {(tpls or {}).get('installed_count', 0)}/{(tpls or {}).get('count', 11)}개 설치됨",
        ]
        if pstat:
            lines.append(f"- 컴퓨팅 자원 `{pstat.get('pool')}`: 머신 {len(nodes)}대 (GPU {gpus} · CPU {cpus})")
        if exps:
            lines.append(f"- 최신 실험: `{exps[0]['exp_id']}` ({_verdict_label(exps[0].get('verdict'), lang)})")
    else:
        lines = [
            f"Workspace summary for `{lab.home}`:",
            f"- Problems: {len(probs)} · Experiments: {len(exps)} total ({sup} passed/recorded)",
            f"- Local templates: {(tpls or {}).get('installed_count', 0)}/{(tpls or {}).get('count', 11)} installed",
        ]
        if pstat:
            lines.append(f"- Compute `{pstat.get('pool')}`: {len(nodes)} machine(s) ({gpus} GPU · {cpus} CPU)")
        if exps:
            lines.append(f"- Latest experiment: `{exps[0]['exp_id']}` ({_verdict_label(exps[0].get('verdict'), lang)})")
    return "\n".join(lines), links, None


def _reply_inspect(lab, text, lang, calls):
    exps, _ = _run_tool(calls, "exp_list", {}, lambda: pipeline.experiments(lab))
    exps = exps or []
    if not exps:
        msg = (
            "아직 기록된 실험이 없습니다. 새 문제를 만들거나 가설을 입력해 첫 실험을 시작해 보세요."
            if lang == "ko"
            else "No experiments recorded yet. Create a problem or enter a hypothesis to start."
        )
        return msg, [{"href": "/templates", "label": "새 문제 시작" if lang == "ko" else "Templates"}], None
    target = next((r["exp_id"] for r in exps if r["exp_id"] in text), exps[0]["exp_id"])
    comp, err = _run_tool(calls, "exp_compare", {"exp_id": target}, lambda: pipeline.compare(lab, target, record=False))
    if err:
        return f"Compare failed ({err[0]}): {err[1]}", [], None
    phys, _ = _run_tool(calls, "phys_inspect", {"target": target}, lambda: pipeline.inspect_physical(lab, target))
    crit = comp.get("criteria") or {}
    delta = comp.get("delta") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    verdict = _verdict_label(comp.get("verdict"), lang)
    envs = sorted((phys or {}).get("environments") or {})
    ints = (phys or {}).get("interventions") or []
    viols = (phys or {}).get("total_violations", 0)
    eps = (phys or {}).get("total_episodes", 0)
    links = [{"href": f"/exp/{target}", "label": f"실험 상세: {target}" if lang == "ko" else f"Open {target}"}]
    tier_lbl = {"smoke": "빠른 테스트", "real": "실전 평가"}.get(comp.get("tier"), str(comp.get("tier") or "-"))
    if lang == "ko":
        lines = [f"실험 `{target}` 분석 결과입니다.", f"- 판정: **{verdict}** (평가 단계: {tier_lbl})"]
        if crit.get("compare"):
            lines.append(
                f"- 지표 `{crit.get('metric')}` ({crit.get('compare')}): {_fmt_num(delta.get('mean'), sign=True)} "
                f"(95% CI [{_fmt_num(iv.get('low'))}, {_fmt_num(iv.get('high'))}], n={delta.get('n')})"
            )
        if envs or eps or viols:
            int_txt = ", ".join(_intervention_label(x, "ko") for x in ints) or "-"
            lines.append(
                f"- 시뮬레이션·안전: {', '.join(envs) or '-'} · 에피소드 {eps}건 · "
                f"안전 점검 {int_txt} · 위반 {viols}건"
            )
    else:
        lines = [f"Analysis for `{target}`:", f"- Verdict: **{verdict}** (level: `{comp.get('tier')}`)"]
        if crit.get("compare"):
            lines.append(
                f"- Metric `{crit.get('metric')}` ({crit.get('compare')}): {_fmt_num(delta.get('mean'), sign=True)} "
                f"(95% CI [{_fmt_num(iv.get('low'))}, {_fmt_num(iv.get('high'))}], n={delta.get('n')})"
            )
        if envs or eps or viols:
            int_txt = ", ".join(_intervention_label(x, "en") for x in ints) or "-"
            lines.append(
                f"- Simulation & safety: {', '.join(envs) or '-'} · {eps} episodes · "
                f"safety {int_txt} · {viols} violations"
            )
    return "\n".join(lines), links, None


def _reply_templates(lab, lang, calls):
    data, err = _run_tool(calls, "template_list", {}, lambda: pipeline.list_templates(home=lab.home))
    if err:
        return f"Error ({err[0]}): {err[1]}", [], None
    items = data.get("templates") or []
    aiml = [t for t in items if t.get("category") == "non_physical"]
    phys = [t for t in items if t.get("category") == "physical"]
    lbl_ai, lbl_ph = _domain_label("non_physical", lang), _domain_label("physical", lang)
    mark = (lambda t: ("설치됨" if t.get("installed") else "설치 가능") if lang == "ko"
            else ("installed" if t.get("installed") else "available"))
    lines = [
        (f"총 {len(items)}종 시작 템플릿 (로컬 설치됨 {data.get('installed_count', 0)}개):"
         if lang == "ko" else f"{len(items)} starter templates ({data.get('installed_count', 0)} installed locally):"),
        f"- {lbl_ai} ({len(aiml)}): " + ", ".join(f"`{t['id']}` ({mark(t)})" for t in aiml),
        f"- {lbl_ph} ({len(phys)}): " + ", ".join(f"`{t['id']}` ({mark(t)})" for t in phys),
    ]
    return "\n".join(lines), [{"href": "/templates", "label": "새 문제 시작" if lang == "ko" else "Templates"}], None


def _reply_copy_template(lab, text, lang, calls):
    low = text.lower()
    m_tid = _TPL_RE.search(text)
    if m_tid:
        tid = m_tid.group(0)
        rest = text[:m_tid.start()] + " " + text[m_tid.end():]
    else:
        rest = text
        if any(k in low for k in ("mujoco", "무조코")):
            tid = "physical/04-mujoco-control"
        elif any(k in low for k in ("isaac", "아이작")):
            tid = "physical/05-isaac-sim-control"
        elif any(k in low for k in ("ai", "ml", "linear", "sgd", "llm")):
            tid = "non_physical/01-linear-ab"
        else:
            tid = "physical/01-reach-safety-sim"
    m_opt = _NAME_OPT_RE.search(rest)
    m_ko = _KO_PROJ_RE.search(rest)
    default_name = "my-aiml" if tid.startswith("non_physical/") else "my-robot"
    proj_name = _sanitize_project_name((m_opt or m_ko).group(1) if (m_opt or m_ko) else "", default_name)
    dest = lab.home / "projects" / proj_name
    res, err = _run_tool(
        calls, "template_copy", {"template_id": tid, "dest_dir": str(dest), "name": proj_name},
        lambda: pipeline.copy_template(tid, dest, name=proj_name, force=True, home=lab.home),
    )
    if err:
        return (f"복제 실패 (`{err[0]}`): {err[1]}" if lang == "ko" else f"Copy failed (`{err[0]}`): {err[1]}"), [], None
    ren_n = len(res.get("pin_renames") or {})
    msg = (
        f"`{tid}` 템플릿을 `{dest}`에 복제했습니다 (`--name {proj_name}`, 구성요소 {ren_n}건 자동 네임스페이싱 완료)."
        if lang == "ko"
        else f"Copied `{tid}` to `{dest}` (`--name {proj_name}`, {ren_n} pin renames applied)."
    )
    return msg, [{"href": "/templates", "label": "새 문제 시작" if lang == "ko" else "Templates"}], None


def _reply_install_template(lab, text, lang, calls):
    found = _TPL_RE.findall(text)
    targets = found or (["all"] if "all" in text.lower() or "전체" in text else ["default"])
    res, err = _run_tool(
        calls, "template_install", {"targets": targets},
        lambda: pipeline.install_templates(targets, home=lab.home),
    )
    if err:
        return (f"설치 실패 (`{err[0]}`): {err[1]}" if lang == "ko" else f"Install failed ({err[0]}): {err[1]}"), [], None
    msg = (
        f"템플릿 설치 완료: {', '.join(res.get('installed') or res.get('skipped') or [])}."
        if lang == "ko"
        else f"Installed templates: {', '.join(res.get('installed') or res.get('skipped') or [])}."
    )
    return msg, [{"href": "/templates", "label": "새 문제 시작" if lang == "ko" else "Templates"}], None


def _reply_pool(lab, text, lang, calls):
    low = text.lower()
    if any(k in low for k in ("init", "초기화", "생성")):
        res, err = _run_tool(calls, "pool_init", {}, lambda: pipeline.pool_init(lab.home, force="force" in low))
        if err:
            return f"pool_init failed ({err[0]}): {err[1]}", [], None
        msg = (
            f"컴퓨팅 자원을 `{res['path']}`에 설정했습니다 (CPU {res['cpus']} · GPU {len(res['gpus'])})."
            if lang == "ko"
            else f"Configured local compute at `{res['path']}` ({res['cpus']} CPUs · {len(res['gpus'])} GPUs)."
        )
        return msg, [{"href": "/pool", "label": "컴퓨팅 자원" if lang == "ko" else "Compute"}], None
    if not pipeline.pool_config(lab):
        msg = (
            "컴퓨팅 자원이 아직 설정되지 않았습니다. '컴퓨팅 자원 초기화'를 입력해 자동 감지하세요."
            if lang == "ko" else "No compute configured yet. Say 'init pool' to auto-detect."
        )
        return msg, [{"href": "/pool", "label": "컴퓨팅 자원" if lang == "ko" else "Compute"}], None
    ps, err = _run_tool(calls, "pool_status", {}, lambda: pipeline.pool_status(lab))
    if err:
        return f"pool_status failed ({err[0]}): {err[1]}", [], None
    nodes = ps.get("nodes") or []
    devs = [d for n in nodes for d in (n.get("devices") or [])]
    gpus = sum(d.get("accelerator") == "nvidia" for d in devs)
    cpus = sum(d.get("accelerator") == "cpu" for d in devs)
    msg = (
        f"컴퓨팅 자원 `{ps.get('pool')}`: 머신 {len(nodes)}대 · GPU {gpus}개 · CPU {cpus}개"
        if lang == "ko" else f"Compute pool `{ps.get('pool')}`: {len(nodes)} machine(s) · {gpus} GPU · {cpus} CPU"
    )
    return msg, [{"href": "/pool", "label": "컴퓨팅 자원" if lang == "ko" else "Compute"}], None


def _reply_sync_assets(text, lang, calls):
    path = _extract_yaml_path(text, ("sync-assets", "sync_assets"))
    if not path:
        return ("동기화할 `env.yaml` 경로를 함께 알려주세요." if lang == "ko" else "Provide an `env.yaml` path."), [], None
    res, err = _run_tool(calls, "env_sync_assets", {"path": path}, lambda: pipeline.sync_env_assets(path))
    if err:
        return f"sync_assets failed ({err[0]}): {err[1]}", [], None
    msg = (
        f"`{res['pin']}` 에셋 SHA-256 동기화 완료 (변경됨: {res['changed']})."
        if lang == "ko" else f"Synced `{res['pin']}` assets (changed={res['changed']})."
    )
    return msg, [{"href": "/specs", "label": "구성요소" if lang == "ko" else "Components"}], None


def _reply_plan(lab, text, lang, calls):
    exp_path = _extract_yaml_path(text, ("plan", "계획", "플랜"))
    if not exp_path:
        return ("계획할 `exp*.yaml` 경로를 함께 알려주세요." if lang == "ko" else "Provide an experiment YAML path."), [], None
    res, err = _run_tool(calls, "phys_plan", {"exp": exp_path}, lambda: pipeline.plan_physical(lab, exp_path))
    if err:
        return (f"실험 계획 실패 (`{err[0]}`): {err[1]}" if lang == "ko" else f"Plan failed ({err[0]}): {err[1]}"), [], None
    dg = res.get("plan_digest") or ""
    clr = bool(res.get("clearance_required"))
    pending = {"exp_path": exp_path, "plan_digest": dg, "clearance_required": clr}
    msg = (
        f"`{exp_path}` 사전 계획 완료 (`plan_digest`: `{dg[:16]}…`, 슬롯 {len(res.get('slots') or [])}개)."
        if lang == "ko"
        else f"Planned `{exp_path}` (`plan_digest`: `{dg[:16]}…`, {len(res.get('slots') or [])} slot(s))."
    )
    return msg, [], pending


def _reply_approve_run(lab, action_args, lang, calls):
    args = action_args or {}
    exp_path, dg = args.get("exp_path") or "", args.get("plan_digest") or ""
    if not exp_path or not dg:
        return ("실행할 계획 정보가 부족합니다." if lang == "ko" else "Missing exp_path or plan_digest."), [], None
    writer = _writable_lab(lab)
    is_phys = str(args.get("is_physical", "1")).lower() not in ("0", "false", "no")
    run_fn = pipeline.run_physical if is_phys else pipeline.core_run
    res, err = _run_tool(
        calls, "phys_run" if is_phys else "exp_run", {"exp": exp_path, "plan_digest": dg[:16] + "…"},
        lambda: run_fn(
            writer, exp_path, dg, "owner", detach=False,
            actor="studio:i-agent", surface=f"autolab-p studio-agent {MODULE_VERSION}",
        ),
    )
    if err:
        return (f"실행 거부 (`{err[0]}`): {err[1]}" if lang == "ko" else f"Run refused ({err[0]}): {err[1]}"), [], None
    eid = res.get("exp_id") or ""
    if args.get("problem_id"):
        try:
            pipeline.attach_experiment_to_problem(writer, args["problem_id"], eid)
        except Exception:
            pass
    _run_tool(
        calls, "exp_set_overview", {"exp_id": eid, "author": "i-agent"},
        lambda: _author_and_save_overview(writer, eid, lang, code_diff=args.get("code_diff") or "", author="i-agent"),
    )
    msg = (
        f"승인된 실험 `{eid}` 실행 및 상세 개요 저장을 완료했습니다."
        if lang == "ko" else f"Completed approved experiment `{eid}` and saved detailed overview."
    )
    return msg, [{"href": f"/exp/{eid}", "label": eid}], None


def compose_detailed_overview(lab, exp_id, lang="ko"):
    traced = pipeline.trace(lab, exp_id)
    comp = pipeline.compare(lab, exp_id, record=False)
    phys = pipeline.inspect_physical(lab, exp_id)
    specs = traced.get("specs") or {}
    design = traced.get("design") or {}
    dkind = design.get("kind") or "ab"
    crit = comp.get("criteria") or {}
    delta = comp.get("delta") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    arms_j = comp.get("arms") or {}
    verdict = _verdict_label(comp.get("verdict"), lang)
    hyp = (traced.get("hypothesis") or "").strip()
    desc = (traced.get("description") or "").strip()
    envs = sorted((phys.get("environments") or {}).keys())
    ints = phys.get("interventions") or []
    viols = phys.get("total_violations", 0)
    eps = phys.get("total_episodes", 0)
    env_bits = []
    for pin in envs:
        try:
            sp = pipeline.resolve_env(lab, pin)["spec"]
            saf = sp["safety"]
            env_bits.append(
                f"{pin} ({sp['simulator']['engine']}/{sp['embodiment']['kind']}, "
                f"on_violation={saf['on_violation']})"
            )
        except Exception:
            env_bits.append(pin)
    arm_lines = []
    for aname, acfg in ((design.get("arms") or {}).items()):
        ex = (acfg or {}).get("executor") or specs.get("executor") or "-"
        arm_lines.append(f"{aname}: {ex}")
    if not arm_lines:
        arm_lines.append(f"{dkind}: {specs.get('executor') or '-'}")
    arm_scores = [f"{a}={_fmt_num(v.get('mean'))} (n={len(v.get('values') or {})})" for a, v in arms_j.items()]

    if lang == "ko":
        if crit.get("compare"):
            summary = (
                f"{specs.get('benchmark') or '-'} 평가 기준 `{crit.get('metric')}`에서 "
                f"`{crit.get('compare')}` 비교 결과 {_fmt_num(delta.get('mean'), sign=True)}로 **{verdict}** 판정을 받았습니다."
            )
        else:
            sa = next(iter(arms_j.values()), {})
            summary = (
                f"{specs.get('benchmark') or '-'} `{crit.get('metric')}` "
                f"단일 측정 평균 {_fmt_num(sa.get('mean'))} ({verdict})."
            )
        bg = " ".join(p for p in (
            f"가설: {hyp}" if hyp else "",
            f"상세 설명: {desc}" if desc else "",
            f"실행 환경 `{specs.get('runtime') or '-'}`, 평가 기준 `{specs.get('benchmark') or '-'}`.",
            ("시뮬레이터·안전 경계: " + "; ".join(env_bits)) if env_bits else "",
        ) if p)
        cmp_s = f"비교 방식 {_design_label(dkind, 'ko')} — " + " vs ".join(arm_lines)
        if crit.get("compare"):
            cmp_s += f" (통과 `{crit.get('supported_if') or '-'}`, 기각 `{crit.get('not_supported_if') or '-'}`)."
        find_s = f"판정: {verdict}. 비교군별 평균: {', '.join(arm_scores) or '-'}."
        if crit.get("compare"):
            ci_s = f"[{_fmt_num(iv.get('low'))}, {_fmt_num(iv.get('high'))}]"
            find_s += f" 차이 {_fmt_num(delta.get('mean'), sign=True)} (95% CI {ci_s})."
        if envs or eps or viols:
            int_ko = ", ".join(_intervention_label(x, "ko") for x in ints) or "-"
            find_s += f" 에피소드 {eps}건, 안전 점검 [{int_ko}], 위반 {viols}건 기록."
        next_s = (
            "안전 경계 위반이 기록된 비교군의 속도·경계 마진을 보강한 `@v+1` 후보로 재실험하세요."
            if viols > 0 else "새 가설을 입력하거나 오토모드를 시작해 다음 후보 버전 `@v+1`을 자동으로 검증하세요."
        )
    else:
        if crit.get("compare"):
            summary = (
                f"On `{specs.get('benchmark') or '-'}` (`{crit.get('metric')}`), "
                f"`{crit.get('compare')}` achieved {_fmt_num(delta.get('mean'), sign=True)} ({verdict})."
            )
        else:
            sa = next(iter(arms_j.values()), {})
            summary = (
                f"Single measurement on `{specs.get('benchmark') or '-'}` "
                f"(`{crit.get('metric')}`): {_fmt_num(sa.get('mean'))} ({verdict})."
            )
        bg = " ".join(p for p in (
            f"Hypothesis: {hyp}" if hyp else "",
            f"Description: {desc}" if desc else "",
            f"Runtime `{specs.get('runtime') or '-'}`, benchmark `{specs.get('benchmark') or '-'}`.",
            ("Simulator & safety: " + "; ".join(env_bits)) if env_bits else "",
        ) if p)
        cmp_s = f"Design {_design_label(dkind, 'en')} — " + " vs ".join(arm_lines)
        find_s = f"Verdict: {verdict}. Arms: {', '.join(arm_scores) or '-'}."
        if crit.get("compare"):
            ci_s = f"[{_fmt_num(iv.get('low'))}, {_fmt_num(iv.get('high'))}]"
            find_s += f" Delta {_fmt_num(delta.get('mean'), sign=True)} (95% CI {ci_s})."
        if envs or eps or viols:
            int_en = ", ".join(_intervention_label(x, "en") for x in ints) or "-"
            find_s += f" {eps} episodes, safety [{int_en}], {viols} violations."
        next_s = (
            "Tighten safety margins in a `@v+1` candidate to eliminate recorded violations."
            if viols > 0 else "Enter a follow-up hypothesis or start Auto Mode to iterate to `@v+1`."
        )
    return {"summary": summary, "background": bg, "comparison": cmp_s, "findings": find_s, "next_steps": next_s}


def _reply_author_overview(lab, text, lang, calls, exp_id=None):
    exps, _ = _run_tool(calls, "exp_list", {}, lambda: pipeline.experiments(lab))
    exps = exps or []
    if not exps:
        return ("아직 개요를 작성할 실험이 없습니다." if lang == "ko" else "No experiments available yet."), [], None
    target = exp_id or next((r["exp_id"] for r in exps if r["exp_id"] in text), exps[0]["exp_id"])
    draft, err = _run_tool(
        calls, "exp_trace", {"target": target}, lambda: compose_detailed_overview(lab, target, lang),
    )
    if err:
        return f"Overview generation failed ({err[0]}): {err[1]}", [], None
    saved, err2 = _run_tool(
        calls, "exp_set_overview", {"exp_id": target, "author": "i-agent"},
        lambda: pipeline.set_experiment_overview(lab, target, author="i-agent", **draft),
    )
    if err2:
        return f"Save overview failed ({err2[0]}): {err2[1]}", [], None
    lbl = f"실험 개요 확인: {target}" if lang == "ko" else f"View overview: {target}"
    msg = (
        f"실험 `{target}`의 상세 개요를 작성해 저장했습니다.\n- 핵심 요약: {saved['summary']}\n- 다음 제안: {saved['next_steps']}"
        if lang == "ko"
        else f"Saved detailed overview for `{target}`.\n- Summary: {saved['summary']}\n- Next: {saved['next_steps']}"
    )
    return msg, [{"href": f"/exp/{target}#overview", "label": lbl}], None


def _reply_cli_problem_design(lang):
    links = [
        {"href": "/templates", "label": "시작 템플릿" if lang == "ko" else "Starter Templates"},
        {"href": "/", "label": "문제 목록" if lang == "ko" else "Problems"},
    ]
    if lang == "ko":
        lines = [
            "최초 연구 문제 정의와 초기 실험 스펙 설계는 Studio UI가 아닌 "
            "**Codex CLI (`codex`)** 또는 **Gemini CLI (`gemini`)** 에서 진행하도록 권장합니다.",
            "- MCP 연결: `codex mcp add autolab-p -- autolab-p-mcp --caller owner` 또는 "
            "`gemini mcp add autolab-p autolab-p-mcp --caller owner`",
            "- CLI 에이전트에서 `problem_create` + `template_copy` 도구로 문제를 만들고 기준선 실험을 등록한 뒤, "
            "이 Studio UI에서 후속 가설 실험과 오토모드를 계속 진행하세요.",
            "- (MITNC-1.0 라이선스에 따라 Claude Code는 지원·허용되지 않습니다.)",
        ]
    else:
        lines = [
            "Initial problem definition and experiment spec design are handled in "
            "**Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** rather than Studio UI.",
            "- Connect MCP: `codex mcp add autolab-p -- autolab-p-mcp --caller owner` or "
            "`gemini mcp add autolab-p autolab-p-mcp --caller owner`",
            "- Ask your CLI agent to call `problem_create` and `template_copy`, "
            "then return to Studio UI for follow-up hypotheses and Auto Mode.",
            "- (Claude Code is prohibited under the MIT + NO CLAUDE License / MITNC-1.0.)",
        ]
    return "\n".join(lines), links, None


def _reply_help(lab, lang, calls):
    probs, _ = _run_tool(calls, "problem_list", {}, lambda: pipeline.list_problems(lab))
    n_p = len(probs or [])
    if lang == "ko":
        lines = [
            f"안녕하세요! AutoLab Studio `i-agent`입니다 (현재 등록된 연구 문제 {n_p}개).",
            "- 기존 문제 후속 가설: \"가설: 속도 제한을 1.2로 낮추고 비례 이득을 3.5로 높이면 안전 개입 0건으로 성공률이 오른다\"",
            "- 자율 오토모드: 상단 오토모드 카드에서 기존 문제와 라운드 수(1~5)를 선택해 자율 반복 연구 실행",
            "- 분석·개요: \"전체 현황 요약해줘\", \"최근 실험 결과 분석해줘\", \"최근 실험 개요 자세히 써줘\"",
            "- 새 문제 최초 정의·설계: **Codex CLI (`codex`)** 또는 **Gemini CLI (`gemini`)** "
            "+ `autolab-p-mcp` (`problem_create`) 사용",
        ]
    else:
        lines = [
            f"Hello! I am AutoLab Studio `i-agent` ({n_p} active problem(s)).",
            "- Follow-up Hypothesis -> Code -> Run: 'Hypothesis: lower vel_margin to 0.8 and raise kp to 3.5'",
            "- Auto Mode: select an existing problem and launch autonomous rounds above",
            "- Inspect & Summarize: 'summarize status', 'analyze latest experiment', 'write overview'",
            "- Initial Problem Design: use **Codex CLI (`codex`)** or **Gemini CLI (`gemini`)** "
            "with `autolab-p-mcp` (`problem_create`)",
        ]
    return "\n".join(lines), [{"href": "/", "label": "문제 목록" if lang == "ko" else "Problems"}], None


def _is_new_problem_intent(text):
    low = (text or "").lower()
    if _TPL_RE.search(text or ""):
        return False
    return any(k in low for k in (
        "새 문제", "문제 정의", "문제 설계", "문제 만들", "문제를 만들", "문제를 정의",
        "new problem", "create problem", "define a problem", "design a problem",
    ))


def _is_hypothesis_intent(text):
    low = (text or "").lower()
    return any(k in low for k in (
        "가설:", "가설 :", "hypothesis:", "구현해서 실험", "코드 수정", "바꿔서 실험",
        "높이면", "낮추면", "줄이면", "키우면", "vel_margin", "learning rate",
    ))


def _run_builtin(lab, text, lang="en", *, action=None, action_args=None):
    calls, args = [], action_args or {}
    if action == "approve_run":
        r, lks, pend = _reply_approve_run(lab, args, lang, calls)
        return r, calls, lks, pend, ""
    if action == "author_overview":
        r, lks, pend = _reply_author_overview(lab, text, lang, calls, exp_id=args.get("exp_id"))
        return r, calls, lks, pend, ""
    if action == "implement_hypothesis" or args.get("run_now") or _is_hypothesis_intent(text):
        r, lks, pend, diff = _reply_hypothesis(
            lab, text, lang, calls,
            problem_id=args.get("problem_id") or None,
            template_id=args.get("template_id") or None,
            run_now=bool(args.get("run_now")),
        )
        return r, calls, lks, pend, diff
    low = text.lower()
    if _is_new_problem_intent(text):
        r, lks, pend = _reply_cli_problem_design(lang)
    elif any(k in low for k in ("sync-assets", "sync_assets", "에셋 동기화")):
        r, lks, pend = _reply_sync_assets(text, lang, calls)
    elif any(k in low for k in ("개요", "설명 작성", "자세히 써", "describe", "write overview")):
        r, lks, pend = _reply_author_overview(lab, text, lang, calls)
    elif any(k in low for k in ("plan ", "계획", "플랜")) and _extract_yaml_path(text):
        r, lks, pend = _reply_plan(lab, text, lang, calls)
    elif any(k in low for k in ("copy", "복제", "복사", "만들어", "시작", "start ", "create ")) and any(
        k in low for k in ("template", "템플릿", "프로젝트", "스타터", "project", "starter", "non_physical/", "physical/")
    ):
        r, lks, pend = _reply_copy_template(lab, text, lang, calls)
    elif any(k in low for k in ("install", "설치")) and (_TPL_RE.search(text) or "템플릿" in text or "template" in low):
        r, lks, pend = _reply_install_template(lab, text, lang, calls)
    elif any(k in low for k in ("template", "템플릿", "튜토리얼")):
        r, lks, pend = _reply_templates(lab, lang, calls)
    elif any(k in low for k in ("pool", "compute", "컴퓨팅", "연산 풀", "풀 ", "gpu", "노드", "장비", "머신")):
        r, lks, pend = _reply_pool(lab, text, lang, calls)
    elif any(k in low for k in ("inspect", "분석", "상세", "결과", "analyze", "최근 실험", "latest")) or any(
        r["exp_id"] in text for r in pipeline.experiments(lab)
    ):
        r, lks, pend = _reply_inspect(lab, text, lang, calls)
    elif any(k in low for k in ("현황", "요약", "상태", "목록", "overview", "status", "summary", "list", "실험")):
        r, lks, pend = _reply_overview(lab, lang, calls)
    else:
        r, lks, pend = _reply_help(lab, lang, calls)
    return r, calls, lks, pend, ""


def _workspace_context(lab):
    probs = pipeline.list_problems(lab)[:5]
    p_rows = [{"problem_id": p["problem_id"], "title": p["title"], "experiments": p["experiment_count"]} for p in probs]
    return json.dumps({
        "home": str(lab.home),
        "problems": p_rows,
        "pool_configured": bool(pipeline.pool_config(lab)),
    }, ensure_ascii=False)


def _run_command(backend, lab, text, lang):
    prompt = f"[AutoLab Studio lang={lang}] Context: {_workspace_context(lab)}\nUser: {text}"
    argv = [*shlex.split(backend["cmd"]), prompt]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        out = (proc.stdout or proc.stderr or "").strip()
        calls = [{"tool": f"cmd:{backend['label']}", "args": {"lang": lang}, "ok": proc.returncode == 0}]
        return out or "(empty agent response)", calls, [], None, ""
    except Exception as err:
        ec = [{"tool": f"cmd:{backend['label']}", "args": {}, "ok": False, "error": str(err)}]
        return f"External agent error: {err}", ec, [], None, ""


def _run_openai(backend, lab, text, lang):
    url = backend["url"].rstrip("/") + "/chat/completions"
    sys_msg = (
        f"You are AutoLab Studio i-agent. Reply concisely in {'Korean' if lang == 'ko' else 'English'}. "
        f"Current workspace: {_workspace_context(lab)}"
    )
    payload = json.dumps({
        "model": backend["model"],
        "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": text}],
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {backend['key']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        msg = doc["choices"][0]["message"]["content"].strip()
        return msg, [{"tool": f"openai:{backend['model']}", "args": {"lang": lang}, "ok": True}], [], None, ""
    except (urllib.error.URLError, ValueError, KeyError, IndexError) as err:
        ec = [{"tool": "openai", "args": {}, "ok": False, "error": str(err)}]
        return f"LLM backend error: {err}", ec, [], None, ""


def chat(lab, message, *, lang="en", mode="auto", cmd=None, action=None, action_args=None):
    text = (message or "").strip()[:2000]
    if action == "clear":
        clear_history(lab.home)
        return {"cleared": True, "backend": resolve_backend(mode, cmd)["label"], "history": []}
    if action == "start_auto":
        args = action_args or {}
        sess = start_auto(
            lab,
            problem_id=args.get("problem_id") or None,
            template_id=args.get("template_id") or None,
            goal=args.get("goal") or text,
            max_rounds=args.get("max_rounds", 3),
            lang=lang,
            mode=mode,
            cmd=cmd,
        )
        return {"auto_session": sess, "backend": "i-agent:auto"}
    if action == "stop_auto":
        return stop_auto(lab.home)
    if not text and action not in ("approve_run", "author_overview"):
        raise ValueError("empty message")
    backend = resolve_backend(mode, cmd)
    user_text = text or (
        f"Write detailed overview for {(action_args or {}).get('exp_id', '')}".strip()
        if action == "author_overview"
        else f"Approve & Run {(action_args or {}).get('exp_path', '')}".strip()
    )
    _append(lab.home, {"role": "user", "text": user_text, "lang": lang, "ts": time.time()})
    direct_actions = ("approve_run", "author_overview", "implement_hypothesis")
    use_builtin = (
        action in direct_actions
        or (action_args or {}).get("run_now")
        or _is_hypothesis_intent(user_text)
        or backend["kind"] == "builtin"
    )
    if use_builtin:
        reply, calls, links, pending, code_diff = _run_builtin(
            lab, user_text, lang, action=action, action_args=action_args,
        )
    elif backend["kind"] == "command":
        reply, calls, links, pending, code_diff = _run_command(backend, lab, user_text, lang)
    else:
        reply, calls, links, pending, code_diff = _run_openai(backend, lab, user_text, lang)
    entry = {
        "role": "assistant", "text": reply, "lang": lang, "ts": time.time(),
        "backend": backend["label"], "tool_calls": calls, "links": links,
        "pending_run": pending, **({"code_diff": code_diff} if code_diff else {}),
    }
    _append(lab.home, entry)
    return {
        "reply": reply, "backend": backend["label"], "tool_calls": calls,
        "links": links, "pending_run": pending, "code_diff": code_diff,
        "history_count": len(load_history(lab.home, limit=_MAX_TURNS)),
    }
