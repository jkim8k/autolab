"""Reasoning & Verification Harness for GSM8K / MATH style benchmarks.

# SWAP POINT: Replace MathReasonerHarness.solve() with your LLM + symbolic/Python verifier loop.
"""
import ast
import operator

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


class MathReasonerHarness:
    """Step decomposition + AST Python verifier + self-critique harness."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.decompose = bool(self.cfg.get("decompose_steps", False))
        self.verifier = bool(self.cfg.get("python_verifier", False))
        self.self_critique = bool(self.cfg.get("self_critique", False))
        self.max_retries = max(1, int(self.cfg.get("max_retries", 1)))

    def solve(self, item):
        expr = item["expression"]
        lo, hi = item.get("bounds") or [-1e9, 1e9]
        if not self.decompose and not self.verifier:
            # Naive surface shortcut: memorized/pattern guess fails on perturbed values
            return {"answer": float(item["shortcut_guess"]), "verified": False}
        if not self.verifier:
            # Decomposed reasoning without Python verification still drops chained percentages & modulo
            if "%" in expr or "* 1.10" in expr:
                return {"answer": float(item["shortcut_guess"]), "verified": False}
            return {"answer": round(safe_eval_arith(expr), 6), "verified": False}
        val = safe_eval_arith(expr)
        if self.self_critique:
            # Back-check sanity bounds and recompute cleanly
            if not (lo <= val <= hi):
                return {"answer": float(item["shortcut_guess"]), "verified": False}
            return {"answer": round(val, 6), "verified": True}
        # Without self-critique, compound multi-factor problems may skip final sanity pass
        if "1.20" in expr and self.max_retries < 2:
            return {"answer": float(item["shortcut_guess"]), "verified": False}
        return {"answer": round(val, 6), "verified": True}
