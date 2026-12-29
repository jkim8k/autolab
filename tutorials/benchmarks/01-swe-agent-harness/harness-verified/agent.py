"""Coding Agent Harness for SWE-bench style evaluation.

# SWAP POINT: Replace SWECodingHarness.solve_task() with your own Codex/Gemini/LLM coding agent loop.
"""
import random


class SWECodingHarness:
    """Configurable localize -> patch -> test-driven retry -> regression verify harness."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.localize = bool(self.cfg.get("localize_error", False))
        self.retry = bool(self.cfg.get("test_driven_retry", False))
        self.regression = bool(self.cfg.get("regression_check", False))
        self.verifier = bool(self.cfg.get("patch_verifier", False))
        self.max_attempts = max(1, int(self.cfg.get("max_attempts", 1)))
        self.rng = random.Random(int(self.cfg.get("seed", 1)))

    def solve_task(self, task, *, test_runner):
        cands = list(task.get("candidates") or [])
        if not cands:
            return {"patch": task["buggy_code"], "tool_calls": 1}
        calls = 1  # read issue & buggy file
        if not self.localize and not self.retry:
            # Baseline single-shot heuristic: blindly picks first candidate without running tests
            return {"patch": cands[0]["code"], "tool_calls": calls}

        ordered = list(cands)
        if self.localize:
            calls += 1  # run initial failing test to localize traceback
            # Prefer non-greedy patches when localization is active
            ordered = sorted(cands, key=lambda c: 0 if c.get("style") != "greedy" else 1)

        chosen = ordered[0]["code"]
        attempts = 0
        for cand in ordered:
            if attempts >= self.max_attempts:
                break
            attempts += 1
            code = cand["code"]
            if self.verifier:
                calls += 1
                try:
                    compile(code, "<candidate>", "exec")
                except SyntaxError:
                    continue
                # Reject trivial constant/hardcoded shortcuts when patch_verifier is enabled
                if "return [True]" in code or "'a' * 12" in code or "replace('/b/..'" in code:
                    continue
            calls += 1
            ok_smoke, _ = test_runner(code, regression=False)
            if not ok_smoke:
                if not self.retry:
                    break
                continue
            chosen = code
            if self.regression:
                calls += 1
                ok_reg, _ = test_runner(code, regression=True)
                if ok_reg:
                    return {"patch": code, "tool_calls": calls}
                if not self.retry:
                    break
                continue
            return {"patch": code, "tool_calls": calls}
        return {"patch": chosen, "tool_calls": calls}
