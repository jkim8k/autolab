# AutoLab Agent Development Entry Point

This file is the root onboarding contract for coding agents (Codex CLI, Gemini CLI, and contributors) working in the AutoLab repository. Read this before editing code, then jump directly to the owning directory's `README.md` and [`docs/agent-development-guide.md`](docs/agent-development-guide.md).

---

## 1. Non-Negotiable Architecture & Policy Rules

1. **Three-Tier Unidirectional Dependencies (AST-enforced)**:
   - **Tier 1 — `autolab/`**: 100% domain-neutral core trust kernel, SQLite ledger, runner, `autolab.review.v1`, and `autolab.message.v1`. **MUST NEVER** import `autolab_chimera`, `autolab_p`, `tutorials`, `examples`, or `plugins`, and **MUST NEVER** contain domain/hardware/model terms banned by [`tools/invariants/banned-core.txt`](tools/invariants/banned-core.txt) (`I2_core_names`, `I3_import_direction`).
   - **Tier 2 — `autolab_chimera/`**: Standalone Collect -> Decompose -> Recombine -> Fair Dev Competition engine. Imports public `autolab.*` APIs only; **ZERO** `sqlite3`, **ZERO** `autolab.ledger`, and **ZERO** `autolab_p` imports.
   - **Tier 3 — `autolab_p/`**: Research orchestration, benchmarks, Physical AI safety/simulators, autonomous loop, 43-tool MCP server (`--profile core` exposes 18 tools), and Studio UI v4.2 (including `/guide` & `/chimera`). Interacts with the ledger exclusively through `autolab.pipeline` (**ZERO** direct `sqlite3` / `autolab.ledger` access, `P1_no_direct_sqlite`).
2. **Sole Runtime Dependency (`I14`)**: `PyYAML>=6.0` only. Do not add third-party runtime dependencies to `pyproject.toml`. `autolab/node.py`, `autolab/ui.py`, and `tools/check_*.py` must stay standard-library only.
3. **License Policy (`LicenseRef-MITNC-1.0`)**: MIT + NO CLAUDE (`LICENSE`, `CREDITS.md`). Technical refusal (`claude_code_prohibited`) applies across CLI, MCP, Studio UI, autonomous agent backends, and Chimera. Never recommend Claude Code or add Anthropic/Claude integration paths (`P10`).
4. **Module & Package Size Caps (`P7` / `I16`)**:
   - Every `autolab_p/*.py` and `autolab_chimera/*.py` module: **`<= 1,500` lines**.
   - `autolab_p/` non-UI total: **`<= 35,000` lines**; `autolab_p/` total: **`<= 50,000` lines**.
   - Core `autolab/ui.py` share: **`<= 15%`** of `autolab/` total lines (`I16_ui_share`).
5. **Fail-Loud / Fail-Closed (`P11`) & Frontier-LLM-First (`P8`)**:
   - Never swallow exceptions silently (`except Exception: pass` / returning empty `None`/`[]`/`{}` without raising or reporting).
   - Never add natural-language keyword/intent-router `if` trees or scripted tutorial shortcuts in `autolab_p/agent*.py` (`P8`).
6. **Zero-JS Strict CSP Studio UI (`P3`)**:
   - Studio UI is pure server-rendered HTML + CSS + inline SVG (`Content-Security-Policy: default-src 'none'`).
   - Keep read-only data assembly in `autolab_p/ui_loader.py` and pure HTML rendering in `autolab_p/ui_*.py` (no `autolab.*` imports in surfaces, `P3`).
   - Keep `autolab_p/ui_assets/i18n.json` 100% key-symmetric between `en` and `ko`.
7. **Tool Count Synchronization (`P12`)**:
   - Active MCP counts are **`12`** (`autolab-mcp`), **`43`** full / **`18`** `--profile core` (`autolab-p-mcp`), and **`12`** (`autolab-chimera-mcp`). Changing any `_SPEC` requires synchronized updates across `README.md`, `skills/*/SKILL.md`, `install.sh`, `autolab_p/agent.py`, `autolab_p/ui_assets/i18n.json`, and `.github/workflows/ci.yml`.
8. **Code Hygiene**:
   - Keep Python lines `<= 120` chars and avoid semicolon-joined statements (`test_studio_ui.py` PEP 8 readability gate).
   - Never commit host-specific absolute paths, private IPs, or secrets (`I11`, `P6`).

---

## 2. Verification Commands

Run these from the repository root before finishing any change:

```sh
# 1. All 23 mechanical architecture & policy invariants (I1-I16 + P1-P12)
python3 -B tools/check_invariants.py

# 2. Fast structural, contract, and documentation coverage gates (< 2 s)
PYTHONPATH=.:tests python3 -B -W error::ResourceWarning -m unittest -v \
  test_module_contracts \
  test_doc_coverage \
  test_unified_doc_paths \
  test_physical_invariants

# 3. Full test suite (dual-Python 3.10 & 3.12 in CI, zero ResourceWarnings)
python3 -B -W error::ResourceWarning -m unittest discover -s tests -t tests

# 4. Static lint (if ruff is installed)
ruff check --select F,E9 autolab autolab_chimera autolab_p tools tests
```

---

## 3. Directory `README.md` Index (10 Core Directories + Tutorials)

Every package and support directory has a dedicated `README.md` listing all files, layers, inputs/outputs, public symbols, and representative tests:

| Directory | Tier / Role | Documentation |
|---|---|---|
| `autolab/` | Tier 1 — Domain-neutral core trust kernel (18 modules) | [`autolab/README.md`](autolab/README.md) |
| `autolab/schemas/` | Tier 1 — Core JSON schemas (5 specs, `I5` machine-free) | [`autolab/schemas/README.md`](autolab/schemas/README.md) |
| `autolab_chimera/` | Tier 2 — Collect/Decompose/Recombine/Compete engine (13 modules) | [`autolab_chimera/README.md`](autolab_chimera/README.md) |
| `autolab_p/` | Tier 3 — Research orchestration, Physical AI, MCP & Studio UI (40 modules) | [`autolab_p/README.md`](autolab_p/README.md) |
| `autolab_p/schemas/` | Tier 3 — Environment, project adapter & RoboDojo schemas (3 specs, `P4`) | [`autolab_p/schemas/README.md`](autolab_p/schemas/README.md) |
| `autolab_p/ui_assets/` | Tier 3 — Calm Enterprise `style.css` & bilingual `i18n.json` | [`autolab_p/ui_assets/README.md`](autolab_p/ui_assets/README.md) |
| `tools/` | Mechanical invariant checkers & banned-pattern lists (3 modules) | [`tools/README.md`](tools/README.md) |
| `tests/` | Unit, contract, adversarial & E2E verification suite (52 test files) | [`tests/README.md`](tests/README.md) |
| `docs/` | Architecture, interface contracts, migration & agent playbook | [`docs/README.md`](docs/README.md) |
| `skills/` | Agent skill manuals installed to Codex & Gemini CLI | [`skills/README.md`](skills/README.md) |
| `tutorials/` | 50/50 template catalog (5 starters + 5 benchmark harnesses) | [`tutorials/README.md`](tutorials/README.md) |

---

## 4. Quick Navigation by Task Area

| If you are changing... | Start by reading | Primary modules | Fast verification target |
|---|---|---|---|
| **Core ledger, runs, review, or message envelopes** | [`autolab/README.md`](autolab/README.md), [`docs/interfaces.md`](docs/interfaces.md) | `autolab/{pipeline,ledger,review,envelope,metrics_index}.py` | `tests.test_simple`, `tests.test_v08_wave1`, `tests.test_v082_wave_r1` |
| **Core or Physical JSON schemas** | [`autolab/schemas/README.md`](autolab/schemas/README.md), [`autolab_p/schemas/README.md`](autolab_p/schemas/README.md) | `autolab/spec.py`, `autolab_p/{env,projects,robodojo_spec}.py` | `tests.test_check_invariants`, `tests.test_env_and_safety`, `tests.test_v08_wave2` |
| **MCP servers (`autolab`, `autolab-p`, `autolab-chimera`)** | [`docs/agent-development-guide.md`](docs/agent-development-guide.md) §1 | `autolab/rpc.py`, `{autolab,autolab_p,autolab_chimera}/mcp.py` | `tests.test_v0101_agent_dx`, `tests.test_v0110_structural_overhaul`, `tests.test_physical_invariants` |
| **Autonomous research loop, staging, or 9-axis verifier** | [`autolab_p/README.md`](autolab_p/README.md) §2.2 | `autolab_p/{agent_backends,agent_sandbox,agent_ops,agent_loop,agent,verifier}.py` | `tests.test_agent_modules`, `tests.test_real_llm_autonomous_loop`, `tests.test_v082_wave_r4` |
| **Problems, human decisions, resume, or certification** | [`autolab_p/README.md`](autolab_p/README.md) §2.1 | `autolab_p/{problems,decisions,decision_evidence,resume,certification,bootstrap}.py` | `tests.test_v08_wave1`, `tests.test_v082_wave_r2`, `tests.test_v082_wave_r3` |
| **Physical AI environments, safety, or simulator bridges** | [`autolab_p/README.md`](autolab_p/README.md) §2.3 | `autolab_p/{env,safety,rollout,room,scaffold,adapters,sim,robodojo_adapter}.py` | `tests.test_env_and_safety`, `tests.test_sim_bridges`, `tests.test_rollout_and_room` |
| **Studio UI views, charts, reports, CSS, or EN/KO i18n** | [`docs/agent-development-guide.md`](docs/agent-development-guide.md) §2, [`autolab_p/ui_assets/README.md`](autolab_p/ui_assets/README.md) | `autolab_p/{ui,ui_http,ui_loader,ui_views,ui_v08,ui_detail,ui_compare,ui_agent_view,ui_charts,ui_common,ui_report}.py` | `tests.test_ui_modules`, `tests.test_studio_ui`, `tests.test_v083_wave_p2` |
| **AutoLab Chimera recombination, competition, or `/chimera`** | [`autolab_chimera/README.md`](autolab_chimera/README.md), [`docs/agent-development-guide.md`](docs/agent-development-guide.md) §3 | `autolab_chimera/{collect,components,recombine,compete,brief,guards,ops,ui_view}.py` | `tests.test_chimera_phase1`, `tests.test_chimera_phase2_c1`, `tests.test_chimera_phase2_c2`, `tests.test_chimera_phase2_c3` |
| **Templates, starters, or benchmark harnesses** | [`docs/agent-development-guide.md`](docs/agent-development-guide.md) §4, [`tutorials/README.md`](tutorials/README.md) | `autolab_p/templates.py`, `tutorials/{starters,benchmarks}/*` | `tests.test_core_tutorials`, `tests.test_physical_tutorials`, `tests.test_benchmark_harnesses_and_setup` |
| **Invariants, docs, skills, or CI workflow** | [`tools/README.md`](tools/README.md), [`skills/README.md`](skills/README.md) | `tools/check_*.py`, `skills/*/SKILL.md`, `.github/workflows/ci.yml` | `tests.test_check_invariants`, `tests.test_doc_coverage`, `tests.test_unified_doc_paths` |
