"""External AI backend resolution & structured JSON proposal client (MITNC-1.0, stdlib only).

INPUT : (mode, cmd) -> BackendSpec; (BackendSpec, PromptPayload) -> BackendProposal | str
OUTPUT: Frozen BackendSpec / BackendProposal (or AutoModeError fail-closed refusal)
PURITY: Pure external AI I/O + claude_code_prohibited guard (zero pipeline, zero ledger, zero workspace writes)
MODULE_VERSION 1.3 (1.2: patches, charter; 1.3: final synthesis, multi-JSON extract, dev-only prompt)
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
import json
import os
import re
import shlex
import shutil
import subprocess
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MODULE_VERSION = "1.4"
AGENT_MODES = ("auto", "codex", "gemini", "openai", "command", "none")
_CLAUDE_PROHIBITED_RE = re.compile(r"(?:^|[/\\@=_-])(claude|claude-code|anthropic)(?:$|[/\\@=._-])", re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)


class AutoModeError(RuntimeError):
    """Structured error for agent backend, sandbox, hardware, and Auto Mode refusals."""

    def __init__(self, reason: str, message: str, detail: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.detail = dict(detail or {})
        super().__init__(message)


class _DictAccessMixin:
    """Allows frozen dataclasses to interoperate seamlessly with dict-style consumers."""

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BackendSpec(_DictAccessMixin):
    kind: str
    connected: bool
    label: str
    cmd: str | None = None
    url: str | None = None
    key: str | None = None
    model: str | None = None


@dataclass(frozen=True)
class PromptPayload(_DictAccessMixin):
    system_prompt: str
    user_prompt: str
    timeout: int = 120


@dataclass(frozen=True)
class BackendProposal(_DictAccessMixin):
    analysis: str
    hypothesis: str
    files: dict[str, str] = field(default_factory=dict)
    param_updates: dict[str, Any] = field(default_factory=dict)
    patches: dict[str, list[dict[str, str]]] = field(default_factory=dict)


def _assert_no_claude_str(val: str | None, label: str) -> None:
    if not val:
        return
    low = str(val).lower()
    if "claude" in low or "anthropic" in low or _CLAUDE_PROHIBITED_RE.search(low):
        raise AutoModeError(
            "claude_code_prohibited",
            f"Claude / Anthropic {label} is prohibited under MIT + NO CLAUDE License (MITNC-1.0).",
            {label: str(val)},
        )


def _assert_safe_http_url(url: str | None) -> str:
    s = str(url or "").strip()
    parsed = urllib.parse.urlparse(s)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AutoModeError(
            "unsafe_backend_url", f"AI backend URL must use http:// or https:// scheme with host, got {s!r}",
        )
    _assert_no_claude_str(s, "api_url")
    return s


def assert_no_claude_cmd(cmd: str | None) -> None:
    if not cmd:
        return
    try:
        tokens = shlex.split(cmd)
    except ValueError as err:
        raise AutoModeError("invalid_agent_cmd", f"Invalid agent command syntax: {err}") from err
    targets = list(tokens)
    if tokens:
        found = shutil.which(tokens[0]) or (tokens[0] if Path(tokens[0]).exists() else None)
        if found:
            try:
                targets.append(str(Path(found).resolve()))
            except OSError as err:
                raise AutoModeError("invalid_agent_cmd", f"Cannot resolve agent command {found!r}: {err}") from err
    for tok in targets:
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
                "Use Codex CLI (codex), Gemini CLI (gemini), openai, or command backend.",
                {"command": cmd},
            )


def _disconnected(label: str = "none") -> BackendSpec:
    return BackendSpec(kind="none", connected=False, label=label)


def resolve_backend(mode: str = "auto", cmd: str | None = None) -> BackendSpec:
    raw_mode = str(mode or "auto").strip().lower()
    if raw_mode in ("claude", "claude-code", "anthropic"):
        raise AutoModeError(
            "claude_code_prohibited",
            "Claude Code backend is prohibited under MIT + NO CLAUDE License (MITNC-1.0). "
            "Use --agent-mode codex, gemini, openai, command, or none.",
        )
    eff_cmd = (cmd or os.environ.get("AUTOLAB_AGENT_CMD") or "").strip()
    assert_no_claude_cmd(eff_cmd)
    api_url = (os.environ.get("AUTOLAB_AGENT_API_URL") or os.environ.get("OPENAI_BASE_URL") or "").strip()
    api_key = (os.environ.get("AUTOLAB_AGENT_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    api_model = (
        os.environ.get("AUTOLAB_AGENT_MODEL")
        or os.environ.get("AUTOLAB_LLM_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or ("gpt-4o-mini" if (api_url and api_key) else "")
    ).strip()
    if raw_mode in ("none", "builtin"):
        return _disconnected("none")
    if raw_mode == "codex":
        chosen = eff_cmd or ("codex exec -" if shutil.which("codex") else "")
        if chosen:
            return BackendSpec("codex", True, "Codex CLI", cmd=chosen)
        return _disconnected("none (codex CLI not found)")
    if raw_mode == "gemini":
        chosen = eff_cmd or ("gemini" if shutil.which("gemini") else "")
        if chosen:
            return BackendSpec("gemini", True, "Gemini CLI", cmd=chosen)
        return _disconnected("none (gemini CLI not found)")
    if raw_mode == "command":
        if eff_cmd:
            return BackendSpec("command", True, f"CLI ({Path(shlex.split(eff_cmd)[0]).name})", cmd=eff_cmd)
        return _disconnected("none (no --agent-cmd)")
    if raw_mode == "openai":
        if api_url and api_key and api_model:
            _assert_safe_http_url(api_url)
            _assert_no_claude_str(api_model, "api_model")
            return BackendSpec("openai", True, f"OpenAI ({api_model})", url=api_url, key=api_key, model=api_model)
        return _disconnected("none (AUTOLAB_AGENT_API_* unset)")
    if eff_cmd:
        return BackendSpec("command", True, f"CLI ({Path(shlex.split(eff_cmd)[0]).name})", cmd=eff_cmd)
    if api_url and api_key and api_model:
        _assert_safe_http_url(api_url)
        _assert_no_claude_str(api_model, "api_model")
        return BackendSpec("openai", True, f"OpenAI ({api_model})", url=api_url, key=api_key, model=api_model)
    if shutil.which("codex"):
        return BackendSpec("codex", True, "Codex CLI", cmd="codex exec -")
    if shutil.which("gemini"):
        return BackendSpec("gemini", True, "Gemini CLI", cmd="gemini")
    return _disconnected("none")


def _extract_choice_message(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError(f"response JSON must be object, got {type(doc).__name__}")
    choices = doc.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("response JSON missing valid choices[0]")
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        raise ValueError("response JSON missing choices[0].message object")
    return msg


def invoke_payload(backend: BackendSpec | dict[str, Any] | None, payload: PromptPayload) -> str:
    """Execute (BackendSpec, PromptPayload) -> raw text response."""
    if not backend or not backend.get("connected"):
        raise AutoModeError(
            "ai_backend_required",
            "No external AI backend is connected. Restart Studio with "
            "'autolab-p ui --agent --agent-mode codex|gemini|openai|command' "
            "or use Codex CLI / Gemini CLI via autolab-p-mcp.",
            {"backend": (backend or {}).get("label", "none")},
        )
    kind = backend["kind"]
    if kind == "openai":
        base_url = _assert_safe_http_url(backend.get("url"))
        _assert_no_claude_str(backend.get("model"), "model")
        url = base_url.rstrip("/") + "/chat/completions"
        req_body = json.dumps({
            "model": backend["model"],
            "messages": [
                {"role": "system", "content": payload.system_prompt},
                {"role": "user", "content": payload.user_prompt},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            url, data=req_body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {backend['key']}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=payload.timeout) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            msg = _extract_choice_message(doc)
            content = msg.get("content")
            return "" if content is None else str(content).strip()
        except (urllib.error.URLError, ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as err:
            raise AutoModeError("ai_backend_error", f"OpenAI-compatible backend failed: {err}") from err
    if kind in ("codex", "gemini", "command"):
        assert_no_claude_cmd(backend["cmd"])
        full_prompt = f"{payload.system_prompt}\n\n{payload.user_prompt}"
        argv = shlex.split(backend["cmd"])
        try:
            proc = subprocess.run(argv, input=full_prompt, capture_output=True, text=True, timeout=payload.timeout)
        except (OSError, subprocess.SubprocessError) as err:
            raise AutoModeError("ai_backend_error", f"CLI backend {backend['label']} failed: {err}") from err
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise AutoModeError(
                "ai_backend_error", f"CLI backend {backend['label']} exited {proc.returncode}: {err_tail}",
            )
        return (proc.stdout or "").strip()
    raise AutoModeError("ai_backend_required", f"Unsupported AI backend kind: {kind!r}")


def invoke_openai_tools(
    backend: BackendSpec | dict[str, Any] | None,
    system_prompt: str,
    user_prompt: str,
    tool_defs: Sequence[tuple[str, str, dict[str, Any]]],
    tool_runner: Callable[[str, dict[str, Any]], tuple[Any, bool]],
    *,
    max_steps: int = 6,
    timeout: int = 120,
) -> tuple[str, list[dict[str, Any]]]:
    """Native OpenAI tool-calling bridge: lets the LLM call atomic modules directly (no Python state machine)."""
    if not backend or not backend.get("connected") or backend["kind"] != "openai":
        raise AutoModeError("ai_backend_required", "OpenAI tool-calling requires a connected openai backend")
    base_url = _assert_safe_http_url(backend.get("url"))
    _assert_no_claude_str(backend.get("model"), "model")
    url = base_url.rstrip("/") + "/chat/completions"
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    tools_payload = [
        {"type": "function", "function": {"name": n, "description": d, "parameters": p}}
        for n, d, p in tool_defs
    ]
    executed: list[dict[str, Any]] = []
    for _ in range(max(1, min(10, int(max_steps)))):
        req_body = json.dumps({"model": backend["model"], "messages": messages, "tools": tools_payload}).encode("utf-8")
        req = urllib.request.Request(
            url, data=req_body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {backend['key']}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            msg = _extract_choice_message(doc)
        except (urllib.error.URLError, ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as err:
            raise AutoModeError("ai_backend_error", f"OpenAI tool-calling failed: {err}") from err
        raw_tcalls = msg.get("tool_calls")
        if raw_tcalls is None:
            tcalls = []
        elif isinstance(raw_tcalls, list):
            tcalls = raw_tcalls
        else:
            raise AutoModeError("ai_backend_error", "OpenAI response tool_calls must be a list")
        if not tcalls:
            content = msg.get("content")
            return ("" if content is None else str(content).strip()), executed
        messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": tcalls})
        for tc in tcalls:
            if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
                raise AutoModeError("ai_backend_error", "OpenAI tool_calls entry must be an object with function")
            fn = tc["function"]
            tname = str(fn.get("name") or "")
            raw_args = fn.get("arguments")
            if raw_args is None or raw_args == "":
                raw_args = "{}"
            try:
                targs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (ValueError, TypeError) as err:
                raise AutoModeError(
                    "invalid_tool_arguments", f"Model returned invalid JSON arguments for {tname!r}: {err}"
                ) from err
            if not isinstance(targs, dict):
                raise AutoModeError(
                    "invalid_tool_arguments", f"Model returned non-object arguments for {tname!r}"
                )
            res, ok = tool_runner(tname, targs)
            executed.append({"tool": tname, "args": targs, "ok": ok})
            messages.append({
                "role": "tool", "tool_call_id": str(tc.get("id") or tname),
                "content": json.dumps(res, ensure_ascii=False, default=str),
            })
    # Final synthesis pass without tools so max_steps exhaustion never returns an empty reply
    synth_msgs = [
        *messages,
        {"role": "user", "content": "Summarize the executed tool results concisely without calling more tools."},
    ]
    req_body = json.dumps({"model": backend["model"], "messages": synth_msgs}).encode("utf-8")
    req = urllib.request.Request(
        url, data=req_body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {backend['key']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        msg = _extract_choice_message(doc)
        content = msg.get("content")
        return ("" if content is None else str(content).strip()), executed
    except (urllib.error.URLError, ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as err:
        raise AutoModeError("ai_backend_error", f"OpenAI final synthesis failed: {err}") from err


def invoke_text(
    backend: BackendSpec | dict[str, Any] | None,
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: int = 120,
) -> str:
    return invoke_payload(backend, PromptPayload(system_prompt=system_prompt, user_prompt=user_prompt, timeout=timeout))


_PROPOSAL_KEYS = frozenset({"files", "patches", "param_updates", "hypothesis", "analysis"})


def extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise AutoModeError("invalid_ai_patch_response", "AI backend returned empty output")
    try:
        direct = json.loads(text)
        if isinstance(direct, dict):
            return direct
    except json.JSONDecodeError:
        pass
    found: list[dict[str, Any]] = []
    for m in _FENCE_RE.finditer(text):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                found.append(obj)
        except json.JSONDecodeError:
            continue
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                        if isinstance(obj, dict):
                            found.append(obj)
                    except json.JSONDecodeError:
                        break
                    break
        start = text.find("{", start + 1)
    if found:
        for obj in found:
            if _PROPOSAL_KEYS & set(obj.keys()):
                return obj
        return found[0]
    raise AutoModeError("invalid_ai_patch_response", f"Could not parse JSON object from AI output: {text[:240]}")


def _normalize_patches(raw_patches: Any) -> dict[str, list[dict[str, str]]]:
    if raw_patches is None:
        return {}
    if not isinstance(raw_patches, dict):
        raise AutoModeError("invalid_ai_patch_response", "'patches' must be a mapping of path -> list of {old, new}")
    out: dict[str, list[dict[str, str]]] = {}
    for rel, hunks in raw_patches.items():
        if not isinstance(rel, str) or not isinstance(hunks, list) or not hunks:
            raise AutoModeError(
                "invalid_ai_patch_response", f"'patches[{rel!r}]' must be a non-empty list of {{old, new}} objects",
            )
        norm_hunks: list[dict[str, str]] = []
        for idx, hunk in enumerate(hunks, 1):
            if (
                not isinstance(hunk, dict)
                or not isinstance(hunk.get("old"), str)
                or not hunk["old"]
                or not isinstance(hunk.get("new"), str)
            ):
                raise AutoModeError(
                    "invalid_ai_patch_response",
                    f"'patches[{rel!r}][{idx - 1}]' must contain non-empty string 'old' and string 'new'",
                )
            norm_hunks.append({"old": hunk["old"], "new": hunk["new"]})
        out[rel] = norm_hunks
    return out


def request_hypothesis_patch(
    backend: BackendSpec | dict[str, Any],
    context: dict[str, Any],
    *,
    lang: str = "en",
    timeout: int = 120,
) -> BackendProposal:
    """Execute (BackendSpec, context dict) -> BackendProposal."""
    lang_hint = "Korean" if lang == "ko" else "English"
    skill_hint = (
        "You follow AutoLab SKILL.md atomic research ops (problem_observe -> candidate_stage -> candidate_run).\n"
        if backend.get("kind") in ("codex", "gemini") else ""
    )
    sys_prompt = (
        skill_hint
        + "You are an autonomous scientific experimentation agent working inside AutoLab.\n"
        "You inspect the current candidate executor source code, declared params, optional 'research_charter' "
        "(program.md), and recent dev benchmark results (primary dev metric and dev failure excerpts only).\n"
        "You MUST return ONLY one valid JSON object with keys:\n"
        '  {"analysis": string, "hypothesis": string, '
        '"files": {relative_path: full_file_content}, '
        '"patches": {relative_path: [{"old": exact_unique_snippet, "new": replacement}]}, '
        '"param_updates": {declared_param_name: value}}\n'
        "Rules:\n"
        "1. NEVER attempt to modify benchmark/, environment/, runtime/, or any path outside the candidate directory.\n"
        "2. Use 'patches' (search-replace, each 'old' matching exactly once) for surgical edits, or 'files' for full "
        "file rewrites; do not put the same path in both.\n"
        "3. All edited Python files must remain syntactically valid Python source.\n"
        "4. Write 'analysis' and 'hypothesis' clearly in " + lang_hint + ".\n"
        "5. Respect 'research_charter' when present, and propose a concrete, falsifiable improvement."
    )
    user_prompt = "Workspace & Experiment Context (JSON):\n" + json.dumps(
        context, indent=2, ensure_ascii=False, default=str,
    )
    raw = invoke_payload(backend, PromptPayload(system_prompt=sys_prompt, user_prompt=user_prompt, timeout=timeout))
    doc = extract_json_object(raw)
    analysis = str(doc.get("analysis") or "").strip()
    hypothesis = str(doc.get("hypothesis") or "").strip()
    files = doc.get("files") if doc.get("files") is not None else {}
    patches = _normalize_patches(doc.get("patches"))
    param_updates = doc.get("param_updates") if doc.get("param_updates") is not None else {}
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        raise AutoModeError("invalid_ai_patch_response", "'files' must be a mapping of relative path -> file text")
    if not isinstance(param_updates, dict):
        raise AutoModeError("invalid_ai_patch_response", "'param_updates' must be a JSON object")
    if not files and not patches and not param_updates:
        raise AutoModeError(
            "invalid_ai_patch_response",
            "AI response proposed none of 'files', 'patches', or 'param_updates'",
        )
    return BackendProposal(
        analysis=analysis or ("이전 실험 결과를 분석했습니다." if lang == "ko" else "Analyzed previous results."),
        hypothesis=hypothesis or str(context.get("goal_or_hypothesis") or "Candidate improvement"),
        files=dict(files),
        param_updates=dict(param_updates),
        patches=patches,
    )
