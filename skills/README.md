# `skills/` — AI Agent Skill Manuals

## Purpose

Contains the self-contained skill manuals installed for Codex CLI and Gemini CLI so autonomous coding agents can drive AutoLab cleanly through MCP tools without ad-hoc shell guesswork.

---

## Skill Catalog (2 / 2 Skills)

| Directory / File | Target MCP Server(s) | Tool Scope | Responsibility |
|---|---|---|---|
| [`autolab/SKILL.md`](autolab/SKILL.md) | `autolab-mcp` | **12 tools** (core) | Minimal domain-agnostic core workflow: `pool_status`, `spec_register`, `exp_plan`, `exp_run`, `exp_status`, `exp_compare`, `run_log`, `run_artifact`, `exp_cancel`, etc. |
| [`autolab-p/SKILL.md`](autolab-p/SKILL.md) | `autolab-p-mcp` & `autolab-chimera-mcp` | **43 tools** full (**18** under `--profile core`) + **12 Chimera tools** | Primary unified agent skill: one-shot `setup_problem`, atomic research ops (`problem_observe` w/ `include_sources`, `candidate_stage`, `candidate_run`), `exp_review`, `exp_failures`, `replay_check`, `message_trace`, frozen `certify`, human decisions, `research_resume`, `project_check`/`results_import`, `robodojo_*`, 10-template catalog & Chimera recombination workflow |

---

## Codex & Gemini CLI Installation Paths (`install.sh`)

Running [`../install.sh`](../install.sh) installs both skills to the standard agent skill directories and registers both MCP servers (`autolab-p` and `autolab-chimera`):

| Agent CLI | Installed Skill Paths | MCP Registration Commands (`P10`) |
|---|---|---|
| **Codex CLI (`codex`)** | `~/.codex/skills/autolab/SKILL.md`<br>`~/.codex/skills/autolab-p/SKILL.md` | `codex mcp add autolab-p -- <bin>/autolab-p-mcp --caller <caller>`<br>`codex mcp add autolab-chimera -- <bin>/autolab-chimera-mcp --caller <caller>` |
| **Gemini CLI (`gemini`)** | `~/.gemini/skills/autolab/SKILL.md`<br>`~/.gemini/skills/autolab-p/SKILL.md` | `gemini mcp add autolab-p -- <bin>/autolab-p-mcp --caller <caller>`<br>`gemini mcp add autolab-chimera -- <bin>/autolab-chimera-mcp --caller <caller>` |

> **Policy (`LicenseRef-MITNC-1.0` & `P10`)**: AutoLab supports Codex CLI, Gemini CLI, and OpenAI-compatible clients. Never add Claude Code installation paths or recommendations to `skills/` or `install.sh`.

---

## `P12` Tool-Count Synchronization Rules

[`../tools/check_physical_invariants.py`](../tools/check_physical_invariants.py) (`P12_docs_tool_count_sync`) mechanically verifies both `SKILL.md` files against the actual `_SPEC` dictionaries in `autolab/mcp.py`, `autolab_p/mcp.py`, and `autolab_chimera/mcp.py`:

1. Keep `skills/autolab/SKILL.md` aligned with the live `autolab-mcp` tool count (**12 tools**) and `autolab-p-mcp` count (**43 tools**).
2. Keep `skills/autolab-p/SKILL.md` aligned with the live `autolab-p-mcp` tool count (**43 tools**, plus **18 tools** for `--profile core`) and `autolab-chimera-mcp` (**12 tools**).
3. Never leave superseded tool counts anywhere in `skills/*/SKILL.md`, and always re-run `python3 -B tools/check_invariants.py` and `PYTHONPATH=.:tests python3 -B -m unittest test_unified_doc_paths test_doc_coverage` after editing a skill manual.
