"""Coding Agent Harness for SWE-bench style evaluation (zero answer-hint leakage).

# SWAP POINT: Set AUTOLAB_HARNESS_API_URL (+ AUTOLAB_HARNESS_API_KEY / AUTOLAB_HARNESS_MODEL)
# to synthesize real LLM patches, or replace SWECodingHarness.solve_task() with your own coding loop.
"""
import ast
import json
import os
import re
import urllib.error
import urllib.request

_CODE_FENCE_RE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.S)


def _passes_ast_sanity(code):
    """Generic syntax + non-empty definition check (no task-specific hardcoding)."""
    try:
        tree = ast.parse(code, filename="<candidate>")
    except SyntaxError:
        return False
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in tree.body)


def _synthesize_llm_patch(task, api_url, api_key, model):
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "system",
                "content": "Fix the Python bug cleanly. Return only the fixed Python code inside a ```python fence.",
            },
            {
                "role": "user",
                "content": f"Issue: {task['issue']}\n\nBuggy code:\n```python\n{task['buggy_code']}\n```",
            },
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        content = str(doc["choices"][0]["message"]["content"] or "").strip()
    except (urllib.error.URLError, ValueError, KeyError, IndexError, OSError) as err:
        raise RuntimeError(f"harness_llm_error: AUTOLAB_HARNESS_API_URL patch synthesis failed: {err}") from err
    m = _CODE_FENCE_RE.search(content)
    code = (m.group(1) if m else content).strip()
    if not code:
        raise RuntimeError("harness_llm_error: LLM returned empty patch")
    return code


class SWECodingHarness:
    """Pure test-execution localize -> compile/AST verify -> test-driven retry -> regression harness."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.localize = bool(self.cfg.get("localize_error", False))
        self.retry = bool(self.cfg.get("test_driven_retry", False))
        self.regression = bool(self.cfg.get("regression_check", False))
        self.verifier = bool(self.cfg.get("patch_verifier", False))
        self.max_attempts = max(1, int(self.cfg.get("max_attempts", 1)))
        self.api_url = (self.cfg.get("api_url") or os.environ.get("AUTOLAB_HARNESS_API_URL") or "").strip()
        self.api_key = (self.cfg.get("api_key") or os.environ.get("AUTOLAB_HARNESS_API_KEY") or "").strip()
        self.api_model = (self.cfg.get("api_model") or os.environ.get("AUTOLAB_HARNESS_MODEL") or "gpt-4o-mini").strip()

    def solve_task(self, task, *, test_runner):
        if self.api_url:
            patch = _synthesize_llm_patch(task, self.api_url, self.api_key, self.api_model)
            calls = 2
            if self.verifier and not _passes_ast_sanity(patch):
                raise RuntimeError("harness_llm_error: synthesized patch failed syntax/AST verification")
            ok_smoke, _ = test_runner(patch, regression=False)
            if ok_smoke and self.regression:
                calls += 1
                test_runner(patch, regression=True)
            return {"patch": patch, "tool_calls": calls}

        cands = list(task.get("candidates") or [])
        if not cands:
            return {"patch": task["buggy_code"], "tool_calls": 1}
        calls = 1  # read issue & buggy file
        if not self.localize and not self.retry:
            return {"patch": cands[0]["code"], "tool_calls": calls}
        if self.localize:
            calls += 1  # run initial failing test to inspect traceback
            test_runner(task["buggy_code"], regression=False)

        chosen = cands[0]["code"]
        attempts = 0
        for cand in cands:
            if attempts >= self.max_attempts:
                break
            attempts += 1
            code = cand["code"]
            if self.verifier:
                calls += 1
                if not _passes_ast_sanity(code):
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
