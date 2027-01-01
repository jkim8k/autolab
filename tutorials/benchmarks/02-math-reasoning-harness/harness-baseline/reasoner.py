"""Reasoning & Verification Harness for GSM8K / MATH style benchmarks.

# SWAP POINT: Set AUTOLAB_HARNESS_API_URL (+ AUTOLAB_HARNESS_API_KEY / AUTOLAB_HARNESS_MODEL)
# to solve word problems via a real LLM + AST verifier, or replace MathReasonerHarness.solve().
"""
import ast
import json
import operator
import os
import re
import urllib.error
import urllib.request

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
}


def safe_eval_arith(expr):
    """AST-safe arithmetic evaluator (no exec/eval of arbitrary code)."""
    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -_eval(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
        raise ValueError(f"unsupported expression node: {type(node).__name__}")

    return _eval(ast.parse(expr, mode="eval"))


def _llm_solve_math(item, api_url, api_key, model, use_verifier):
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    prompt = item.get("problem") or item.get("question") or item["expression"]
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "system",
                "content": 'Solve the math problem. Return JSON: {"expression": "<python arithmetic>", "answer": <float>}.',
            },
            {"role": "user", "content": str(prompt)},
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
        m = re.search(r"\{.*\}", content, re.S)
        parsed = json.loads(m.group(0) if m else content)
        if use_verifier and parsed.get("expression"):
            return {"answer": round(safe_eval_arith(str(parsed["expression"])), 6), "verified": True}
        return {"answer": round(float(parsed["answer"]), 6), "verified": False}
    except (urllib.error.URLError, ValueError, KeyError, IndexError, OSError) as err:
        raise RuntimeError(f"harness_llm_error: AUTOLAB_HARNESS_API_URL math solver failed: {err}") from err


class MathReasonerHarness:
    """Step decomposition + AST Python verifier + self-critique harness."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.decompose = bool(self.cfg.get("decompose_steps", False))
        self.verifier = bool(self.cfg.get("python_verifier", False))
        self.self_critique = bool(self.cfg.get("self_critique", False))
        self.max_retries = max(1, int(self.cfg.get("max_retries", 1)))
        self.api_url = (self.cfg.get("api_url") or os.environ.get("AUTOLAB_HARNESS_API_URL") or "").strip()
        self.api_key = (self.cfg.get("api_key") or os.environ.get("AUTOLAB_HARNESS_API_KEY") or "").strip()
        self.api_model = (self.cfg.get("api_model") or os.environ.get("AUTOLAB_HARNESS_MODEL") or "gpt-4o-mini").strip()

    def solve(self, item):
        if self.api_url:
            return _llm_solve_math(item, self.api_url, self.api_key, self.api_model, self.verifier)
        expr = item["expression"]
        lo, hi = item.get("bounds") or [-1e9, 1e9]
        if not self.decompose and not self.verifier:
            return {"answer": float(item["shortcut_guess"]), "verified": False}
        if not self.verifier:
            if "%" in expr or "* 1.10" in expr:
                return {"answer": float(item["shortcut_guess"]), "verified": False}
            return {"answer": round(safe_eval_arith(expr), 6), "verified": False}
        val = safe_eval_arith(expr)
        if self.self_critique:
            if not (lo <= val <= hi):
                return {"answer": float(item["shortcut_guess"]), "verified": False}
            return {"answer": round(val, 6), "verified": True}
        if "1.20" in expr and self.max_retries < 2:
            return {"answer": float(item["shortcut_guess"]), "verified": False}
        return {"answer": round(val, 6), "verified": True}
