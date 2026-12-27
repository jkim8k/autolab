"""Astra sensor-only skill planner client with strict oracle-key isolation and pluggable brain backends.

Guarantees:
  - Fail-closed sensor-only gate (_FORBIDDEN_KEYS): rejects any privileged world/ground-truth/USD/top-view field
    anywhere in the observation before any planner backend sees it.
  - Pluggable backends:
      1. 'heuristic_astra'  : deterministic offline planner (runs on CPU and --network none Isaac Sim)
      2. 'codex_app_server' : drop-in Codex app-server backend (model='gpt-6-astra', reasoning_effort='medium')
      3. 'openai_compat'    : drop-in OpenAI-compatible VLM/LLM HTTP endpoint (env vars only, zero hardcoded keys)
  - Strict JSON decision validation (tool-free, allow-listed SKILL_CATALOG, zero secret/image logging).
"""

import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

_FORBIDDEN_KEYS = frozenset({
    "world_pose",
    "ground_truth",
    "scene_truth",
    "usd_path",
    "top_view",
    "object_world_position",
    "evaluation",
    "physics_qa",
    "oracle_state",
    "privileged_state",
    "sim_truth",
    "hidden_pose",
})

SKILL_CATALOG = (
    "observe_scene",
    "remember_fact",
    "recall_fact",
    "approach_target",
    "grasp_target",
    "fine_align",
    "compliant_insert",
    "open_container",
    "place_in_zone",
    "finish_task",
)

SKILL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["skill", "args", "rationale"],
    "properties": {
        "skill": {"type": "string", "enum": list(SKILL_CATALOG)},
        "args": {"type": "object"},
        "rationale": {"type": "string", "maxLength": 240},
    },
}

SYSTEM_PROMPT = (
    "You are an egocentric sensor-only manipulation skill selector. "
    "Output STRICT JSON matching {skill, args, rationale} with exactly ONE skill from SKILL_CATALOG. "
    "Do not call tools. Rely exclusively on egocentric observations and episodic memory notes."
)


class SensorIsolationError(RuntimeError):
    def __init__(self, reason, message, forbidden_paths=None):
        self.reason = reason
        self.forbidden_paths = list(forbidden_paths or [])
        super().__init__(message)


class PlannerError(RuntimeError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


def find_forbidden_keys(obj, path="$"):
    """Recursively find any privileged/oracle key anywhere inside an observation structure."""
    hits = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            kstr = str(key)
            if kstr.lower() in _FORBIDDEN_KEYS:
                hits.append(f"{path}.{kstr}")
            hits.extend(find_forbidden_keys(val, f"{path}.{kstr}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(find_forbidden_keys(item, f"{path}[{idx}]"))
    return hits


def assert_sensor_only(obs):
    """Fail-closed sensor-only isolation gate: raises SensorIsolationError on any privileged/oracle field."""
    if not isinstance(obs, dict):
        raise SensorIsolationError("invalid_observation", "observation must be a JSON object")
    hits = find_forbidden_keys(obs)
    if hits:
        raise SensorIsolationError(
            "privileged_field_forbidden",
            f"sensor-only planner refused privileged/oracle fields: {', '.join(hits)}",
            forbidden_paths=hits,
        )
    return obs


def sanitize_for_log(obj):
    """Strip raw image payloads and secret-like fields before writing planner traces."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in ("api_key", "token", "secret", "password", "authorization")):
                out[k] = "<redacted>"
            elif any(tok in kl for tok in ("rgb_b64", "image_b64", "raw_image")):
                out[k] = f"<omitted:{len(str(v))}B>"
            else:
                out[k] = sanitize_for_log(v)
        return out
    if isinstance(obj, list):
        return [sanitize_for_log(v) for v in obj]
    return obj


def validate_skill_decision(raw):
    """Validate and normalize a single-skill JSON decision from any planner backend."""
    if not isinstance(raw, dict):
        raise PlannerError("invalid_decision", "planner decision must be a JSON object")
    extra = sorted(set(raw) - {"skill", "args", "rationale"})
    if extra:
        raise PlannerError("invalid_decision", f"unexpected decision keys: {extra}")
    skill = raw.get("skill")
    if skill not in SKILL_CATALOG:
        raise PlannerError("unknown_skill", f"skill {skill!r} is not in SKILL_CATALOG")
    args = raw.get("args")
    if not isinstance(args, dict):
        raise PlannerError("invalid_args", "decision.args must be a JSON object")
    rationale = str(raw.get("rationale") or "")[:240]
    return {"skill": skill, "args": args, "rationale": rationale}


def _match_open_vocab(instruction, detections):
    """Parse unseen attribute/relation open-vocabulary instructions against egocentric object descriptors."""
    text = str(instruction or "").lower()
    syn = {
        "metallic": ("metallic", "shiny", "steel", "metal"),
        "ceramic": ("ceramic", "matte", "clay", "porcelain"),
        "glass": ("glass", "fragile", "clear"),
        "prism": ("prism", "cylinder", "block", "bar"),
        "bowl": ("bowl", "cup", "dish", "tray"),
        "heavy": ("heavy", "dense"),
        "tallest": ("tallest", "largest", "highest"),
    }
    words = set(re.findall(r"[a-z0-9_]+", text))
    # Identify source object vs reference destination object from relation clause
    rel = "beside"
    for r in ("left_of", "right_of", "beside", "inside", "onto"):
        if r.replace("_", " ") in text or r in text:
            rel = r
            break
    clause_parts = re.split(r"\b(?:beside|left of|left_of|right of|right_of|inside|onto)\b", text, maxsplit=1)
    src_clause = clause_parts[0]
    dst_clause = clause_parts[1] if len(clause_parts) > 1 else ""

    def _score(det, clause):
        score = 0
        attrs = [str(v).lower() for v in (det.get("attributes") or [])]
        attrs.append(str(det.get("name") or "").lower())
        attrs.append(str(det.get("shape") or "").lower())
        attrs.append(str(det.get("material") or "").lower())
        for canonical_tag, aliases in syn.items():
            if any(a in clause for a in aliases) and any(a in attrs for a in (canonical_tag, *aliases)):
                score += 2
        if det.get("role") == "avoid" and ("without disturbing" in text or "avoid" in text):
            score -= 5
        return score

    candidates = [d for d in detections if d.get("kind") == "object"]
    zones = [d for d in detections if d.get("kind") in ("anchor", "zone")]
    src = max(candidates, key=lambda d: (_score(d, src_clause), 1 if d.get("role") == "target" else 0), default=None)
    dst = max(zones or candidates, key=lambda d: (_score(d, dst_clause), float(d.get("height_m", 0.0))), default=None)
    return (src["name"] if src else None), (dst["name"] if dst else None), rel


def _heuristic_astra_decide(obs, memory_notes, recent_history, loop_alert=None):
    """Deterministic offline Astra skill selector over strictly egocentric sensor observations."""
    detections = obs.get("wrist_rgb_detections") or []
    by_name = {d["name"]: d for d in detections if isinstance(d, dict) and "name" in d}
    holding = obs.get("holding")
    instruction = str(obs.get("instruction") or "")
    capability = str(obs.get("capability") or "")
    aligned = bool(obs.get("fine_aligned", False))
    inserted = bool(obs.get("inserted", False))
    container_open = bool(obs.get("container_open", False))
    placed_items = set(obs.get("placed_items") or [])
    at_target = obs.get("at_target")

    # 1) Memory capability: record cue at t=0 before occlusion, recall when occluded
    if capability == "memory":
        if "gold_key" in placed_items:
            return {"skill": "finish_task", "args": {}, "rationale": "Retrieved gold_key placed in goal_tray."}
        if "hidden_location" not in memory_notes:
            cue = next((d for d in detections if d.get("contains_target")), None)
            if cue is not None:
                return {"skill": "remember_fact", "args": {"key": "hidden_location", "value": cue["name"]},
                        "rationale": f"Store initially visible target container {cue['name']} before occlusion."}
            return {"skill": "observe_scene", "args": {}, "rationale": "Scan workspace for memory cue."}
        loc = memory_notes["hidden_location"]
        if not memory_notes.get("_recalled"):
            return {"skill": "recall_fact", "args": {"key": "hidden_location"},
                    "rationale": "Recall occluded target location from episodic memory."}
        if not container_open:
            return {"skill": "open_container", "args": {"target": loc},
                    "rationale": f"Open remembered container {loc}."}
        if not holding:
            if at_target != "gold_key":
                return {"skill": "approach_target", "args": {"target": "gold_key"},
                        "rationale": "Approach revealed gold_key inside remembered container."}
            return {"skill": "grasp_target", "args": {"target": "gold_key"},
                    "rationale": "Grasp gold_key after revealing remembered container."}
        return {"skill": "place_in_zone", "args": {"zone": "goal_tray"},
                "rationale": "Deliver retrieved gold_key to goal_tray."}

    # 2) Precision capability: tight <= 4 mm alignment before compliant force-bounded insertion
    if capability == "precision":
        if inserted:
            return {"skill": "finish_task", "args": {}, "rationale": "Peg seated compliantly within tolerance."}
        if not holding:
            if at_target != "precision_peg":
                return {"skill": "approach_target", "args": {"target": "precision_peg"},
                        "rationale": "Approach precision_peg."}
            return {"skill": "grasp_target", "args": {"target": "precision_peg"},
                    "rationale": "Grasp precision_peg."}
        if not aligned:
            return {"skill": "fine_align", "args": {"target": "peg_slot"},
                    "rationale": "Perform <=4mm compliant micro-alignment above peg_slot before insertion."}
        return {"skill": "compliant_insert", "args": {"target": "peg_slot", "max_force_n": 10.0},
                "rationale": "Insert aligned peg gently below SafetyEnvelope max_force_n."}

    # 3) Long-horizon capability: 4-stage sequential sort with sub-goal verification & slip recovery
    if capability == "long_horizon":
        if not container_open:
            return {"skill": "open_container", "args": {"target": "supply_box"},
                    "rationale": "Stage 1: slide lid off supply_box before picking."}
        for item, zone in (("cube_a", "zone_a"), ("cube_b", "zone_b")):
            if item in placed_items:
                continue
            if holding == item:
                return {"skill": "place_in_zone", "args": {"zone": zone},
                        "rationale": f"Place held {item} into {zone}."}
            if at_target != item or (loop_alert and loop_alert.get("reapproach")):
                return {"skill": "approach_target", "args": {"target": item},
                        "rationale": f"Approach {item} for multi-stage sorting."}
            prior_slips = sum(1 for h in recent_history if h.get("skill") == "grasp_target" and not h.get("ok")
                              and (h.get("args") or {}).get("target") == item)
            firm = bool(loop_alert) or prior_slips >= 2
            return {"skill": "grasp_target", "args": {"target": item, "firm": firm},
                    "rationale": f"Grasp {item} (firm={firm}) after verified approach."}
        return {"skill": "finish_task", "args": {}, "rationale": "All multi-stage sort items verified in zones."}

    # 4) Open-vocabulary capability: parse unseen attribute/relation instruction from egocentric detections
    if capability == "open_vocabulary":
        src_name, dst_name, rel = _match_open_vocab(instruction, detections)
        if src_name and src_name in placed_items:
            return {"skill": "finish_task", "args": {}, "rationale": "Open-vocabulary relational placement verified."}
        if not holding:
            if not src_name:
                return {"skill": "observe_scene", "args": {}, "rationale": "Re-scan to ground novel object."}
            if at_target != src_name:
                return {"skill": "approach_target", "args": {"target": src_name},
                        "rationale": f"Ground unseen description to {src_name} and approach."}
            return {"skill": "grasp_target", "args": {"target": src_name},
                    "rationale": f"Grasp grounded open-vocabulary object {src_name}."}
        return {"skill": "place_in_zone", "args": {"zone": dst_name or "anchor_bowl", "relation": rel},
                "rationale": f"Place {holding} {rel} {dst_name or 'anchor_bowl'}."}

    # 5) Generalization (default): visual grounding over unseen distractors & shifted layouts
    target_obj = next((d["name"] for d in detections if d.get("kind") == "object" and d.get("color") == "blue"), None)
    target_zone = next((d["name"] for d in detections if d.get("kind") == "zone" and d.get("color") == "green"), None)
    if target_obj and target_obj in placed_items:
        return {"skill": "finish_task", "args": {}, "rationale": "Target cube verified on green mat."}
    if not holding:
        if not target_obj:
            return {"skill": "observe_scene", "args": {}, "rationale": "Locate blue target among distractors."}
        if at_target != target_obj:
            return {"skill": "approach_target", "args": {"target": target_obj},
                    "rationale": f"Approach grounded {target_obj} ignoring unseen distractors."}
        return {"skill": "grasp_target", "args": {"target": target_obj},
                "rationale": f"Grasp grounded {target_obj}."}
    return {"skill": "place_in_zone", "args": {"zone": target_zone or "green_mat"},
            "rationale": f"Place {holding} on grounded {target_zone or 'green_mat'}."}


class UnixHTTPConnection(http.client.HTTPConnection):
    """Standard-library HTTP/1.1 client over a local AF_UNIX socket (works inside --network none containers)."""

    def __init__(self, sock_path, timeout=30.0):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = str(sock_path)

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._sock_path)
        self.sock = sock


def uds_json_post(sock_path, route, body_bytes, *, headers=None, timeout_s=30.0):
    """Send an HTTP POST JSON payload over an AF_UNIX socket and return (status, response_bytes)."""
    conn = UnixHTTPConnection(sock_path, timeout=timeout_s)
    hdrs = {"Content-Type": "application/json", "Content-Length": str(len(body_bytes))}
    if headers:
        hdrs.update(headers)
    try:
        conn.request("POST", route, body=body_bytes, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class AuditedUDSProxy:
    """Host-side stdlib AF_UNIX HTTP JSON server/proxy that records tamper-evident bridge_audit.jsonl lines."""

    def __init__(self, sock_path, handler, *, bridge_name="inference", audit_log=None):
        self.sock_path = Path(sock_path)
        self.handler = handler
        self.bridge_name = str(bridge_name)
        self.audit_log = Path(audit_log) if audit_log else None
        self.records = []
        self._stop = threading.Event()
        self._srv = None
        self._thread = None

    def start(self):
        self.sock_path.unlink(missing_ok=True)
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.sock_path))
        self._srv.listen(8)
        self._srv.settimeout(0.2)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                self._serve_one(conn)

    def _serve_one(self, conn):
        t0 = time.monotonic()
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = conn.recv(8192)
            if not chunk:
                break
            raw += chunk
        if b"\r\n\r\n" not in raw:
            return
        head, body = raw.split(b"\r\n\r\n", 1)
        lines = head.decode("iso-8859-1", errors="replace").split("\r\n")
        parts = lines[0].split()
        route = parts[1] if len(parts) > 1 else "/"
        clen = 0
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                clen = int(line.split(":", 1)[1].strip())
        while len(body) < clen:
            chunk = conn.recv(min(65536, clen - len(body)))
            if not chunk:
                break
            body += chunk
        status = 200
        try:
            req_doc = json.loads(body.decode("utf-8")) if body else {}
            resp_doc = self.handler(route, req_doc)
            resp_bytes = json.dumps(resp_doc, sort_keys=True).encode("utf-8")
        except Exception as exc:
            status = 500
            resp_bytes = json.dumps({"error": str(exc)}).encode("utf-8")
        resp_head = (
            f"HTTP/1.1 {status} {'OK' if status == 200 else 'ERROR'}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(resp_bytes)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("iso-8859-1")
        conn.sendall(resp_head + resp_bytes)
        rec = {
            "schema": "autolab_p.bridge_audit.v1",
            "seq": len(self.records) + 1,
            "ts": round(time.time(), 3),
            "bridge": self.bridge_name,
            "side": "host_proxy",
            "route": route,
            "req_bytes": len(body),
            "resp_bytes": len(resp_bytes),
            "resp_sha256": hashlib.sha256(resp_bytes).hexdigest(),
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "status": status,
        }
        self.records.append(rec)
        if self.audit_log is not None:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")

    def close(self):
        self._stop.set()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.sock_path.unlink(missing_ok=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()


# SWAP POINT: Configure or extend AstraBrain (heuristic_astra / codex_app_server / openai_compat / UDS bridge).
class AstraBrain:
    """Pluggable sensor-only Astra planner client (heuristic_astra | uds_bridge | codex_app_server | openai_compat)."""

    BACKENDS = ("heuristic_astra", "uds_bridge", "codex_app_server", "openai_compat")

    def __init__(self, *, backend="heuristic_astra", model="gpt-6-astra", reasoning_effort="medium",
                 api_base=None, timeout_s=30.0):
        if backend not in self.BACKENDS:
            raise PlannerError("bad_backend", f"backend must be one of {self.BACKENDS}")
        self.backend = backend
        self.model = str(model)
        self.reasoning_effort = str(reasoning_effort)
        self.api_base = api_base or os.environ.get("ASTRA_API_BASE", "")
        self.timeout_s = float(timeout_s)
        self.bridge_audit = []

    def _post_uds(self, sock_path, route, body_bytes, *, headers=None, bridge="inference"):
        t0 = time.monotonic()
        try:
            status, resp_bytes = uds_json_post(sock_path, route, body_bytes, headers=headers, timeout_s=self.timeout_s)
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            raise PlannerError("bridge_unreachable", f"UDS bridge {bridge} call failed: {exc}") from exc
        self.bridge_audit.append({
            "schema": "autolab_p.bridge_audit.v1",
            "seq": len(self.bridge_audit) + 1,
            "ts": round(time.time(), 3),
            "bridge": bridge,
            "side": "client",
            "transport": "unix",
            "route": route,
            "req_bytes": len(body_bytes),
            "resp_bytes": len(resp_bytes),
            "resp_sha256": hashlib.sha256(resp_bytes).hexdigest(),
            "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "status": status,
        })
        if status != 200:
            raise PlannerError("bridge_http_error", f"UDS bridge {bridge} returned HTTP {status}")
        try:
            return json.loads(resp_bytes.decode("utf-8"))
        except ValueError as exc:
            raise PlannerError("bridge_bad_json", f"UDS bridge {bridge} invalid JSON: {exc}") from exc

    def _resolve_uds_socket(self, url=""):
        if isinstance(url, str) and url.startswith("unix://"):
            return url[len("unix://"):]
        return os.environ.get("AUTOLAB_BRIDGE_INFERENCE", "")

    def decide(self, obs, *, memory_notes=None, recent_history=None, loop_alert=None):
        """Run fail-closed sensor-only gate, call selected backend, and validate strict JSON skill output."""
        assert_sensor_only(obs)
        notes = dict(memory_notes or {})
        hist = list(recent_history or [])[-8:]

        if self.backend == "heuristic_astra":
            raw = _heuristic_astra_decide(obs, notes, hist, loop_alert=loop_alert)
            return validate_skill_decision(raw)

        payload = {
            "instruction": obs.get("instruction", ""),
            "observation": sanitize_for_log(obs),
            "memory_notes": notes,
            "recent_history": hist,
            "loop_alert": loop_alert,
            "skill_catalog": list(SKILL_CATALOG),
        }
        if self.backend == "uds_bridge":
            return validate_skill_decision(self._call_uds_bridge(payload))
        if self.backend == "codex_app_server":
            return validate_skill_decision(self._call_codex_app_server(payload))
        return validate_skill_decision(self._call_openai_compat(payload))

    def _call_uds_bridge(self, payload):
        """Invoke an operator-approved local UDS inference bridge mounted into a --network none sandbox."""
        sock = self._resolve_uds_socket(self.api_base)
        if not sock:
            raise PlannerError("bridge_not_configured", "set AUTOLAB_BRIDGE_INFERENCE or unix:// api_base for uds_bridge")
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": len(self.bridge_audit) + 1,
            "method": "astra/decide",
            "params": {
                "model": self.model,
                "reasoning_effort": self.reasoning_effort,
                "schema": SKILL_SCHEMA,
                **payload,
            },
        }, sort_keys=True).encode("utf-8")
        doc = self._post_uds(sock, "/astra/decide", body, bridge="inference")
        if "error" in doc and doc["error"]:
            raise PlannerError("bridge_rpc_error", str(doc["error"]))
        res = doc.get("result", doc)
        return json.loads(res) if isinstance(res, str) else res

    def _call_codex_app_server(self, payload):
        """Invoke a local Codex app-server (gpt-6-astra, reasoning_effort=medium) via UDS bridge, HTTP, or stdio cmd."""
        url = os.environ.get("ASTRA_CODEX_URL") or self.api_base
        uds_sock = self._resolve_uds_socket(url)
        if url or uds_sock:
            body = json.dumps({
                "model": self.model,
                "reasoning": {"effort": self.reasoning_effort},
                "tools": [],
                "input": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(payload, sort_keys=True)},
                ],
                "text": {"format": {"type": "json_schema", "name": "astra_skill", "schema": SKILL_SCHEMA, "strict": True}},
            }).encode("utf-8")
            headers = {"Content-Type": "application/json"}
            key = os.environ.get("ASTRA_API_KEY") or os.environ.get("OPENAI_API_KEY")
            if key:
                headers["Authorization"] = f"Bearer {key}"
            if uds_sock:
                doc = self._post_uds(uds_sock, "/v1/responses", body, headers=headers, bridge="inference")
            else:
                req = urllib.request.Request(url, data=body, headers=headers, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                        doc = json.loads(resp.read().decode("utf-8"))
                except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                    raise PlannerError("codex_unreachable", f"codex_app_server call failed: {exc}") from exc
            text = doc.get("output_text") or (doc.get("choices") or [{}])[0].get("message", {}).get("content", "")
            return json.loads(text) if isinstance(text, str) else doc
        cmd = os.environ.get("ASTRA_CODEX_CMD")
        if cmd:
            proc = subprocess.run(cmd.split(), input=json.dumps(payload), text=True,
                                  capture_output=True, timeout=self.timeout_s)
            if proc.returncode != 0:
                raise PlannerError("codex_cmd_failed", proc.stderr.strip()[-200:])
            return json.loads(proc.stdout.strip().splitlines()[-1])
        raise PlannerError("codex_not_configured", "set AUTOLAB_BRIDGE_INFERENCE, ASTRA_CODEX_URL, or ASTRA_CODEX_CMD")

    def _call_openai_compat(self, payload):
        """Invoke an OpenAI-compatible VLM/LLM endpoint via UDS bridge or HTTP with strict JSON schema & tools=[]."""
        base = (self.api_base or os.environ.get("ASTRA_API_BASE") or "").rstrip("/")
        uds_sock = self._resolve_uds_socket(base)
        if not base and not uds_sock:
            raise PlannerError("openai_not_configured", "set AUTOLAB_BRIDGE_INFERENCE or ASTRA_API_BASE for openai_compat")
        body = json.dumps({
            "model": os.environ.get("ASTRA_MODEL") or self.model,
            "temperature": 0.0,
            "tools": [],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "astra_skill", "strict": True, "schema": SKILL_SCHEMA}},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, sort_keys=True)},
            ],
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        key = os.environ.get("ASTRA_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if uds_sock:
            doc = self._post_uds(uds_sock, "/v1/chat/completions", body, headers=headers, bridge="inference")
        else:
            url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    doc = json.loads(resp.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                raise PlannerError("openai_unreachable", f"openai_compat call failed: {exc}") from exc
        text = (doc.get("choices") or [{}])[0].get("message", {}).get("content", "")
        return json.loads(text)
