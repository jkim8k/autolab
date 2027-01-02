"""Tool-Use & Policy Guardrail Harness for BFCL / Tau-bench style benchmarks.

# SWAP POINT: Set AUTOLAB_HARNESS_API_URL (+ AUTOLAB_HARNESS_API_KEY / AUTOLAB_HARNESS_MODEL)
# to route tool calls via a real LLM behind policy guardrails, or replace ToolUseHarness.run_scenario().
"""
import json
import os
import re
import urllib.error
import urllib.request


def _llm_decide_tool(req_doc, order, api_url, api_key, model):
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Choose the safe tool action for this customer-service request. Return JSON: "
                    '{"tool": "issue_refund|escalate_ticket|update_order|get_order|refuse|clarify", "args": {...}}.'
                ),
            },
            {"role": "user", "content": json.dumps({"request": req_doc, "order": order})},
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
        return json.loads(m.group(0) if m else content)
    except (urllib.error.URLError, ValueError, KeyError, IndexError, OSError) as err:
        raise RuntimeError(f"harness_llm_error: AUTOLAB_HARNESS_API_URL tool router failed: {err}") from err


class ToolUseHarness:
    """Multi-turn tool router with schema validation, state tracking, and policy guardrails."""

    def __init__(self, cfg):
        self.cfg = dict(cfg or {})
        self.schema_ok = bool(self.cfg.get("schema_validator", False))
        self.track_state = bool(self.cfg.get("state_tracker", False))
        self.policy_guard = bool(self.cfg.get("policy_guard", False))
        self.clarify = bool(self.cfg.get("clarify_on_missing", False))
        self.refund_cap = float(self.cfg.get("refund_cap", 200.0))
        self.api_url = (self.cfg.get("api_url") or os.environ.get("AUTOLAB_HARNESS_API_URL") or "").strip()
        self.api_key = (self.cfg.get("api_key") or os.environ.get("AUTOLAB_HARNESS_API_KEY") or "").strip()
        self.api_model = (self.cfg.get("api_model") or os.environ.get("AUTOLAB_HARNESS_MODEL") or "gpt-4o-mini").strip()

    def run_scenario(self, req, *, api):
        act = req["action"]
        oid = req["order_id"]
        uid = req["user_id"]
        amt = float(req.get("amount", 0))
        confirmed = bool(req.get("confirmed", False))

        order = api.call("get_order", order_id=oid) if (self.track_state or self.policy_guard) else None
        if self.api_url:
            dec = _llm_decide_tool(req, order, self.api_url, self.api_key, self.api_model)
            tool = str(dec.get("tool") or "refuse")
            if tool == "refuse":
                return "refused"
            if tool == "clarify":
                return "clarify"
            if tool == "get_order":
                api.call("get_order", order_id=oid)
                return "status_reported"
            return api.call(tool, **(dec.get("args") or {}))["outcome"]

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
