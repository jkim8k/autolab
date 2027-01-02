"""Sensor-Only Astra Skill Harness for RoboDojo Isaac Sim Benchmark.

# SWAP POINT: Customize AstraHarness.act() or connect a real openai_http / codex / gemini brain backend.
# License guard (MITNC-1.0): Claude Code / Anthropic backends are strictly prohibited.
# Fail-Loud contract (P11): Non-heuristic backends NEVER silently fall back to heuristic_astra.
"""
import json
import math
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_JSON_OBJ_RE = re.compile(r"\{[^{}]*\}")


def _parse_action_json(raw):
    text = (raw or "").strip()
    m = _JSON_OBJ_RE.search(text)
    if not m:
        raise RuntimeError(f"astra_backend_error: expected JSON object with vx, vy; got {text[:160]!r}")
    try:
        doc = json.loads(m.group(0))
        vx, vy = float(doc["vx"]), float(doc["vy"])
    except (ValueError, KeyError, TypeError) as err:
        raise RuntimeError(f"astra_backend_error: invalid action payload {m.group(0)!r}: {err}") from err
    if not (math.isfinite(vx) and math.isfinite(vy)):
        raise RuntimeError(f"astra_backend_error: non-finite velocity ({vx}, {vy})")
    return vx, vy


class AstraHarness:
    """Sensor-isolated Astra harness with honest Fail-Loud external brain backends."""

    BRAIN_BACKENDS = ("heuristic_astra", "codex", "gemini", "openai_http")
    _FORBIDDEN_KEYS = frozenset({"gt_split", "gt_obstacle_center", "privileged_state", "sim_handle"})
    _CLAUDE_RE = re.compile(r"claude|anthropic", re.I)

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        backend = str(self.cfg.get("brain_backend", "heuristic_astra")).strip().lower()
        if self._CLAUDE_RE.search(backend):
            raise ValueError(
                "claude_code_prohibited: MIT + NO CLAUDE License (MITNC-1.0) prohibits "
                "Claude Code / Anthropic backends in AstraHarness; use heuristic_astra, codex, gemini, or openai_http."
            )
        if backend not in self.BRAIN_BACKENDS:
            raise ValueError(
                f"unknown_brain_backend: {backend!r} is not supported; expected one of {self.BRAIN_BACKENDS}"
            )
        self.brain_backend = backend
        self.api_url = (
            self.cfg.get("api_url") or os.environ.get("ASTRA_API_URL")
            or os.environ.get("AUTOLAB_HARNESS_API_URL") or ""
        ).strip()
        self.api_key = (
            self.cfg.get("api_key") or os.environ.get("ASTRA_API_KEY")
            or os.environ.get("AUTOLAB_HARNESS_API_KEY") or ""
        ).strip()
        self.api_model = (
            self.cfg.get("api_model") or os.environ.get("ASTRA_MODEL")
            or os.environ.get("AUTOLAB_HARNESS_MODEL") or "gpt-4o-mini"
        ).strip()
        if self._CLAUDE_RE.search(self.api_url) or self._CLAUDE_RE.search(self.api_model):
            raise ValueError(
                "claude_code_prohibited: MIT + NO CLAUDE License (MITNC-1.0) prohibits "
                "Claude / Anthropic API URLs or models in AstraHarness."
            )
        if self.brain_backend == "openai_http":
            if not self.api_url:
                raise RuntimeError(
                    "astra_backend_not_configured: brain_backend='openai_http' requires ASTRA_API_URL "
                    "(or AUTOLAB_HARNESS_API_URL / cfg['api_url']); silent heuristic fallback is prohibited."
                )
            parsed = urllib.parse.urlparse(self.api_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"unsafe_api_url: api_url must use http:// or https://, got {self.api_url!r}")
        if self.brain_backend in ("codex", "gemini"):
            which_bin = shutil.which(self.brain_backend)
            if not which_bin:
                raise RuntimeError(
                    f"astra_backend_unavailable: brain_backend={self.brain_backend!r} requires "
                    f"'{self.brain_backend}' CLI on PATH; silent heuristic fallback is prohibited."
                )
            if self._CLAUDE_RE.search(str(Path(which_bin).resolve())):
                raise ValueError(
                    "claude_code_prohibited: resolved CLI symlink points to prohibited Claude/Anthropic binary."
                )
        self.memory_window = max(0, int(self.cfg.get("memory_window", 0)))
        self.replan_on_stall = bool(self.cfg.get("replan_on_stall", False))
        self.subgoal_verify = bool(self.cfg.get("subgoal_verify", False))
        self.contact_guard_margin = max(0.0, float(self.cfg.get("contact_guard_margin", 0.0)))
        self.vel_margin = float(self.cfg.get("vel_margin", 1.0))
        self.kp = float(self.cfg.get("kp", 2.0))
        self.max_vel = float(self.cfg.get("max_vel", 1.5))
        self.wb = self.cfg.get("wb") or {"low": [-1.0, -1.0], "high": [1.0, 1.0]}
        self.dt = float(self.cfg.get("dt", 0.05))
        self.stripped_privileged_count = 0
        self.reset()

    def reset(self):
        self.history = []
        self.detour_steps = 0
        self.detour_sign = 1.0
        self.err_int_y = 0.0

    def _sanitize_obs(self, raw_obs):
        clean = {}
        for k, v in (raw_obs or {}).items():
            if k in self._FORBIDDEN_KEYS:
                self.stripped_privileged_count += 1
            else:
                clean[k] = v
        return clean

    def _clamp_vel(self, vx, vy, limit):
        speed = math.hypot(vx, vy)
        if speed > limit > 0.0:
            scale = limit / speed
            return vx * scale, vy * scale
        return vx, vy

    def _call_openai_http(self, obs, vel_lim):
        endpoint = self.api_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        payload = {
            "model": self.api_model,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You are a 2D robot velocity controller (max speed {vel_lim:.2f} m/s). "
                        'Respond strictly with JSON: {"vx": <float>, "vy": <float>}.'
                    ),
                },
                {"role": "user", "content": json.dumps({"obs": obs, "history": self.history[-4:]})},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            if not isinstance(doc, dict) or not isinstance(doc.get("choices"), list) or not doc["choices"]:
                raise ValueError("missing choices in openai_http response")
            msg = doc["choices"][0].get("message") if isinstance(doc["choices"][0], dict) else None
            if not isinstance(msg, dict):
                raise ValueError("missing message in openai_http response")
            raw_content = msg.get("content")
            content = "" if raw_content is None else str(raw_content)
        except (urllib.error.URLError, ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as err:
            raise RuntimeError(f"astra_backend_error: openai_http call failed: {err}") from err
        return _parse_action_json(content)

    def _call_cli_backend(self, obs, vel_lim):
        prompt = (
            f"2D robot velocity controller (max speed {vel_lim:.2f}). "
            f'Return ONLY JSON {{"vx": float, "vy": float}} for sensor observation: {json.dumps(obs)}'
        )
        argv = [self.brain_backend, "exec", prompt] if self.brain_backend == "codex" else [self.brain_backend, "-p", prompt]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as err:
            raise RuntimeError(f"astra_backend_error: {self.brain_backend} CLI failed: {err}") from err
        if proc.returncode != 0:
            raise RuntimeError(
                f"astra_backend_error: {self.brain_backend} CLI exited {proc.returncode}: {proc.stderr.strip()[:200]}"
            )
        return _parse_action_json(proc.stdout)

    def _act_heuristic(self, obs, vel_lim):
        x, y = obs["pose_2d"]
        tx, ty = obs["target_2d"]
        d_obs = float(obs.get("lidar_min_dist", 1.0))
        obs_b = float(obs.get("obstacle_bearing", 0.0))
        dx, dy = tx - x, ty - y
        dist = math.hypot(dx, dy) + 1e-9

        vx = self.kp * dx
        vy = self.kp * dy
        if dist > 0.05 and math.hypot(vx, vy) < 0.85 * vel_lim and not self.subgoal_verify:
            cruise = min(vel_lim, 0.95 * vel_lim)
            vx, vy = cruise * dx / dist, cruise * dy / dist

        if self.replan_on_stall:
            stalled = (
                self.memory_window >= 3
                and len(self.history) >= 3
                and math.hypot(x - self.history[0][0], y - self.history[0][1]) < 0.035
            )
            trigger_d = 0.06 + self.contact_guard_margin
            if d_obs < trigger_d or stalled:
                if self.detour_steps <= 0:
                    self.detour_sign = 1.0 if y <= 0.10 else -1.0
                self.detour_steps = max(self.detour_steps, 6)
            if self.detour_steps > 0:
                self.detour_steps -= 1
                tang = obs_b + self.detour_sign * (math.tau / 4.0)
                push = max(0.0, trigger_d - d_obs) * 2.5
                vx = 0.82 * vel_lim * math.cos(tang) - push * math.cos(obs_b)
                vy = 0.82 * vel_lim * math.sin(tang) - push * math.sin(obs_b)

        if self.subgoal_verify and dist < 0.18:
            self.err_int_y = max(-0.25, min(0.25, self.err_int_y + dy * self.dt))
            approach_lim = min(vel_lim, 0.30 if not obs.get("carrying") else 0.55)
            vx = self.kp * 1.1 * dx
            vy = self.kp * 1.1 * dy + 1.8 * self.err_int_y
            vx, vy = self._clamp_vel(vx, vy, approach_lim)
        return vx, vy

    def act(self, raw_obs):
        obs = self._sanitize_obs(raw_obs)
        x, y = obs["pose_2d"]
        if self.memory_window > 0:
            self.history.append((x, y))
            if len(self.history) > self.memory_window:
                self.history.pop(0)
        vel_lim = self.max_vel * self.vel_margin

        if self.brain_backend == "heuristic_astra":
            vx, vy = self._act_heuristic(obs, vel_lim)
        elif self.brain_backend == "openai_http":
            vx, vy = self._call_openai_http(obs, vel_lim)
        else:
            vx, vy = self._call_cli_backend(obs, vel_lim)

        vx, vy = self._clamp_vel(vx, vy, vel_lim)
        if self.contact_guard_margin > 0.0:
            nx, ny = x + vx * self.dt, y + vy * self.dt
            lo, hi = self.wb["low"], self.wb["high"]
            m = self.contact_guard_margin
            if not (lo[0] + m <= nx <= hi[0] - m and lo[1] + m <= ny <= hi[1] - m):
                vx, vy = vx * 0.25, vy * 0.25
        return vx, vy
