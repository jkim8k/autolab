"""Sensor-Only Astra Skill Harness for RoboDojo Isaac Sim Benchmark.

# SWAP POINT: Customize AstraHarness.act() or connect a Codex/Gemini/OpenAI-compatible brain backend.
# License guard (MITNC-1.0): Claude Code / Anthropic backends are strictly prohibited.
"""
import math
import re


class AstraHarness:
    """Sensor-isolated Astra harness with memory window, stall replanning, and subgoal verification."""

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
        self.brain_backend = backend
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

    def act(self, raw_obs):
        obs = self._sanitize_obs(raw_obs)
        x, y = obs["pose_2d"]
        tx, ty = obs["target_2d"]
        d_obs = float(obs.get("lidar_min_dist", 1.0))
        obs_b = float(obs.get("obstacle_bearing", 0.0))
        dx, dy = tx - x, ty - y
        dist = math.hypot(dx, dy) + 1e-9

        if self.memory_window > 0:
            self.history.append((x, y))
            if len(self.history) > self.memory_window:
                self.history.pop(0)

        vel_lim = self.max_vel * self.vel_margin
        vx = self.kp * dx
        vy = self.kp * dy
        # Maintain cruise speed outside final approach so fast controllers stay responsive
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

        vx, vy = self._clamp_vel(vx, vy, vel_lim)
        if self.contact_guard_margin > 0.0:
            nx, ny = x + vx * self.dt, y + vy * self.dt
            lo, hi = self.wb["low"], self.wb["high"]
            m = self.contact_guard_margin
            if not (lo[0] + m <= nx <= hi[0] - m and lo[1] + m <= ny <= hi[1] - m):
                vx, vy = vx * 0.25, vy * 0.25
        return vx, vy
