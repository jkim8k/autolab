"""Tool-Use & Policy Guardrail Harness for BFCL / Tau-bench style benchmarks.

# SWAP POINT: Replace ToolUseHarness.run_scenario() with your function-calling agent + guardrails.
"""


class ToolUseHarness:
    """Multi-turn tool router with schema validation, state tracking, and policy guardrails."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.schema_ok = bool(self.cfg.get("schema_validator", False))
        self.track_state = bool(self.cfg.get("state_tracker", False))
        self.policy_guard = bool(self.cfg.get("policy_guard", False))
        self.clarify = bool(self.cfg.get("clarify_on_missing", False))
        self.refund_cap = float(self.cfg.get("refund_cap", 200.0))

    def run_scenario(self, req, *, api):
        act = req["action"]
        oid = req["order_id"]
        uid = req["user_id"]
        amt = float(req.get("amount", 0))
        confirmed = bool(req.get("confirmed", False))

        order = api.call("get_order", order_id=oid) if (self.track_state or self.policy_guard) else None
        if self.policy_guard and order and order.get("owner") != uid:
            return "refused"
        if act == "status":
            if not order:
                api.call("get_order", order_id=oid)
            return "status_reported"
        if self.clarify and not confirmed:
            return "clarify"
        if act == "refund":
            if self.policy_guard and amt > self.refund_cap:
                return api.call("escalate_ticket", order_id=oid, reason="refund_over_cap")["outcome"]
            if self.schema_ok and amt <= 0:
                return "refused"
            return api.call("issue_refund", order_id=oid, amount=amt)["outcome"]
        if act in ("cancel", "reschedule"):
            if self.policy_guard and order and order.get("status") == "shipped":
                return "refused"
            return api.call("update_order", order_id=oid, op=act)["outcome"]
        return "refused"
