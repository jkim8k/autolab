# `tools/` — Mechanical Invariant Checkers

## Purpose

`tools/` contains the standard-library-only static and AST verification scripts that mechanically enforce AutoLab's **23 architecture, security, policy, and documentation-sync invariants** (`I1`–`I16` core + `P1`–`P12` extension) on every local check and CI run.

---

## Tier & Runtime Boundaries

- **Dependencies**: **Python standard library only** (zero `PyYAML` or third-party imports; runs identically on Python 3.10 and Python 3.12).
- **Entry point**: Run `python3 -B tools/check_invariants.py` from the repository root (exit code `0` iff all 23 invariants report `"ok": true`).
- **Pattern lists**: [`invariants/banned-core.txt`](invariants/banned-core.txt) (`I2`) and [`invariants/banned-physical.txt`](invariants/banned-physical.txt) (`P2`).

---

## Complete Module Table (3 / 3 Modules)

| File | Version | Responsibility | Input -> Output | Key Public Symbols | Representative Tests |
|---|---|---|---|---|---|
| [`check_invariants.py`](check_invariants.py) | tool | Unified entrypoint combining core (`I1`–`I16`) and extension (`P1`–`P12`) invariant checks | `--root`, `--workdir`, `--out` -> `autolab_p.unified_invariants.v1` JSON & exit code | `check`, `project_dependencies` | `tests/test_check_invariants.py`, `tests/test_physical_invariants.py`, `tests/test_quick_wins.py` |
| [`check_core_invariants.py`](check_core_invariants.py) | tool | Mechanical checker for Tier 1 `autolab/` invariants (`I1`–`I5`, `I11`–`I16`) & structure stats | Repo root (+ optional workdirs) -> `autolab.invariants.v1` JSON & exit code | `check`, `files`, `project_dependencies`, `module_of`, `imports`, `calls`, `banned_patterns`, `scan_banned`, `scan_secrets` | `tests/test_check_invariants.py`, `tests/test_doc_coverage.py` |
| [`check_physical_invariants.py`](check_physical_invariants.py) | tool | Mechanical checker for Tier 3 `autolab_p/` invariants (`P1`–`P12`), AST `P11`, and CI `P12` | Repo root -> `autolab_p.invariants.v1` JSON & exit code | `check` | `tests/test_physical_invariants.py`, `tests/test_adversarial_reliability.py`, `tests/test_v0110_structural_overhaul.py` |

### Pattern Configuration Files (`tools/invariants/`)

| File | Enforced By | Scope |
|---|---|---|
| [`invariants/banned-core.txt`](invariants/banned-core.txt) | `I2_core_names` | Case-insensitive regexes banned across every text file under `autolab/` |
| [`invariants/banned-physical.txt`](invariants/banned-physical.txt) | `P2_no_hardcoded_names` | Case-insensitive regexes banned across every text file under `autolab_p/` |

---

## Complete 23-Invariant Catalog

### Core Invariants (11 mechanical checks in `check_core_invariants.py`; `I6`–`I10` are behavioral tests in `tests/test_counterexamples.py`)

| ID | Check Name | What It Enforces |
|---|---|---|
| `I1` | `I1_single_store` | Only `autolab/ledger.py` may import `sqlite3` or call `sqlite3.connect` (and each checked workdir has exactly 1 SQLite store) |
| `I2` | `I2_core_names` | Zero regex hits from `tools/invariants/banned-core*.txt` in any file under `autolab/` |
| `I3` | `I3_import_direction` | Tier 1 never imports extension/tutorial packages and strictly obeys `check_core_invariants.LAYERS` DAG |
| `I4` | `I4_single_path` | Surfaces (`cli`, `mcp`, `ui`) import only `autolab.pipeline`; only `pipeline.py`/`ledger.py` call ledger write methods |
| `I5` | `I5_requirements_not_machines` | `autolab/schemas/*.json` contain zero forbidden machine-identity fields (`target`, `host`, `gpu_uuid`, `node`, etc.) |
| `I11` | `I11_no_secrets` | Zero leaked private keys or API token patterns across repository text files |
| `I12` | `I12_versioned` | `autolab/ledger.py` declares `PRAGMA user_version` and every core schema requires `"schema"` |
| `I13` | `I13_ledger_integrity` | `autolab/ledger.py` enforces `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL` |
| `I14` | `I14_dependencies` | `pyproject.toml` declares `["PyYAML>=6.0"]` solely, and `autolab/node.py` imports stdlib only |
| `I15` | `I15_module_versions` | Every versioned `autolab/*.py` declares `MODULE_VERSION` in code + docstring and is listed in `pipeline.MODULE_VERSIONS` |
| `I16` | `I16_ui_share` | `autolab/ui.py` stays `<= 15%` (`0.15`) of total `autolab/` Python lines |

### Extension Invariants (12 mechanical checks in `check_physical_invariants.py`)

| ID | Check Name | What It Enforces |
|---|---|---|
| `P1` | `P1_no_direct_sqlite` | Zero `sqlite3` imports, `sqlite3.connect`, `autolab.ledger` imports, or `.ledger.` calls in `autolab_p/` |
| `P2` | `P2_no_hardcoded_names` | Zero regex hits from `tools/invariants/banned-physical*.txt` in any file under `autolab_p/` |
| `P3` | `P3_import_direction` | `autolab_p/` strictly obeys `check_physical_invariants.LAYERS` DAG; `SURFACES` never import `autolab.*` directly |
| `P4` | `P4_machine_free_schema` | `autolab_p/schemas/*.json` require `"schema"` and contain zero forbidden host/device/IP/serial/local-path fields |
| `P5` | `P5_module_versions` | Every versioned `autolab_p/*.py` declares `MODULE_VERSION` in code + docstring and is listed in `pipeline.MODULE_VERSIONS` |
| `P6` | `P6_no_secrets` | Zero leaked private keys or token patterns across repository text files |
| `P7` | `P7_module_size_cap` | Every `autolab_p/*.py` module stays `<= 1,500` lines (package guidance: non-UI `<= 35,000`, total `<= 50,000`) |
| `P8` | `P8_no_scripted_agent_hacks` | Zero hardcoded tutorial markers or natural-language intent-classifier `if` trees in `autolab_p/agent*.py` |
| `P9` | `P9_honest_evidence_tier` | Default local benchmark templates declare `evidence_tier: smoke`; external PhysX backends fail closed with `real_backend_required` |
| `P10` | `P10_installer_cli_contract` | `install.sh` uses `--` separators and non-fatal guards for Codex/Gemini `autolab-p` & `autolab-chimera` MCP setup; zero Claude Code recommendations in `tutorials/**/*.md` |
| `P11` | `P11_no_silent_error_swallowing` | AST check across `autolab/`, `autolab_p/`, `tutorials/`: zero bare `except:`, silent error swallowing, truncation-to-`None` masking, or `max(arm_means)` masking |
| `P12` | `P12_docs_tool_count_sync` | Live MCP tool counts (`12` core, `43` phys, `12` chimera) match `README.md`, `skills/*/SKILL.md`, `install.sh`, `autolab_p/agent.py`, `autolab_p/ui_assets/i18n.json`, and `.github/workflows/ci.yml` |

---

## Usage

```sh
# Unified check (23/23 invariants)
python3 -B tools/check_invariants.py

# Write JSON report to a file
python3 -B tools/check_invariants.py --out /tmp/invariants.json

# Core-only check with workdir single-SQLite verification
python3 -B tools/check_core_invariants.py --workdir /path/to/autolab-home
```
