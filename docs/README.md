# `docs/` — Architecture, Contracts & Developer Documentation

## Purpose

Central map of AutoLab's design documents, CI-enforced interface contracts, migration guides, coding-agent playbooks, and per-directory developer references.

---

## Documents in `docs/`

| File | Audience | Responsibility |
|---|---|---|
| [`agent-development-guide.md`](agent-development-guide.md) | Coding agents & contributors | Practical checklists for adding MCP tools, Studio UI views, Chimera ops, and tutorials + complete **74-module -> test files** mapping table |
| [`interfaces.md`](interfaces.md) | Architects, agents & CI | Authoritative, CI-enforced 3-tier dependency boundaries, versioned schemas, 5-term `autolab.review.v1` verdict vocabulary, payload shapes & public Python signatures (`tests/test_module_contracts.py`) |
| [`concepts.md`](concepts.md) | New users & researchers | Conceptual overview, architecture diagrams, 5-axis verdict model & workflow mental model |
| [`design.md`](design.md) | Core maintainers | Core `autolab/` design rationale, invariants `I1`–`I16`, and 20 historical counterexamples |
| [`migration-v08.md`](migration-v08.md) | Operators & upgraders | Copy-restore migration (`migrate-verify`, including `<home>/chimera/`), SHA-256 verification, index rebuild & rollback (`rollback-export`) |

Visual documentation screenshots live under `docs/assets/` (referenced from the root [`README.md`](../README.md)).

---

## Complete Repository Documentation Map

| Scope | Entry Point |
|---|---|
| Repository overview & quick start | [`../README.md`](../README.md) |
| Coding-agent root entry point | [`../AGENTS.md`](../AGENTS.md) |
| Tier 1 Core (`autolab/`, 18 modules) | [`../autolab/README.md`](../autolab/README.md) · [`../autolab/schemas/README.md`](../autolab/schemas/README.md) |
| Tier 2 Chimera (`autolab_chimera/`, 13 modules) | [`../autolab_chimera/README.md`](../autolab_chimera/README.md) |
| Tier 3 Unified Layer (`autolab_p/`, 40 modules) | [`../autolab_p/README.md`](../autolab_p/README.md) · [`../autolab_p/schemas/README.md`](../autolab_p/schemas/README.md) · [`../autolab_p/ui_assets/README.md`](../autolab_p/ui_assets/README.md) |
| Mechanical invariant checkers (`tools/`, 3 modules) | [`../tools/README.md`](../tools/README.md) |
| Test suite index (`tests/`, 53 files) | [`../tests/README.md`](../tests/README.md) |
| Agent skill manuals (`skills/`) | [`../skills/README.md`](../skills/README.md) |
| 50/50 Tutorial & Benchmark catalog (`tutorials/`) | [`../tutorials/README.md`](../tutorials/README.md) · [`../tutorials/starters/README.md`](../tutorials/starters/README.md) · [`../tutorials/benchmarks/README.md`](../tutorials/benchmarks/README.md) |
