# `autolab_p/ui_assets/` — Studio UI Static Assets & Bilingual i18n (Tier 3)

## Purpose

Holds the two static assets served by AutoLab Studio UI v5.0 (`autolab_p/ui.py` & `autolab_p/ui_common.py`, including `/guide` and `/chimera`): the Zero-JS Calm Enterprise stylesheet (`style.css`) and the symmetric English/Korean translation catalog (`i18n.json`).

---

## Tier & Invariant Boundaries

- **Tier**: **Tier 3 (`autolab_p`)**
- **Served by**: [`../ui.py`](../ui.py) (`/static/style.css`) and [`../ui_common.py`](../ui_common.py) (`tr(lang, key)`).
- **Zero-JS & Zero-CDN**: No JavaScript files, external font imports, or third-party stylesheet URLs may ever be added here.
- **No banned names (`P2`)**: Every file under `autolab_p/` is scanned against [`../../tools/invariants/banned-physical.txt`](../../tools/invariants/banned-physical.txt).
- **Tool count sync (`P12`)**: `i18n.json` is checked by `P12_docs_tool_count_sync` and must reflect the live `autolab-p-mcp` tool count (**43** tools) with zero stale counts or stale disconnected-mode claims.

---

## Asset Catalog (2 / 2 Files)

| File | Responsibility | Structure / Scale | Consumers | Representative Tests |
|---|---|---|---|---|
| [`style.css`](style.css) | Calm Enterprise (Zinc/Neutral) design system: light & dark mode CSS tokens, 232 px fixed sidebar shell, 52 px top bar (with `.topbar-mode`), 34 px control grid, tabular-nums tables, `:focus-visible`, `@media print`, `.pointer-strip`, `.prob-kpis-2`, `.exp-toolbar`, `.callout-info`, `.diff-strip`, `.pipe-flow` (`nowrap`), `.guide-grid` & inline SVG styling | ~2,800 lines, pure CSS (`prefers-color-scheme: dark`, `html[lang="ko"]` `word-break: keep-all`) | `autolab_p/ui.py`, all `ui_*.py` renderers | `tests/test_studio_ui.py`, `tests/test_v0120_ui_ux.py`, `tests/test_v0130_ux_redesign.py` |
| [`i18n.json`](i18n.json) | Bilingual UI copy dictionary (`"en"` and `"ko"` top-level maps, 100% key-symmetric) | **673 keys** in `en` and **673 keys** in `ko` | `autolab_p/ui_common.py::tr()`, all `ui_*.py` renderers | `tests/test_ui_modules.py`, `tests/test_module_contracts.py`, `tests/test_v0130_ux_redesign.py` |

---

## `style.css` Design Tokens & Calm Enterprise Rules

Core `:root` tokens (automatically overridden in `@media (prefers-color-scheme: dark)`):
- **Surfaces & borders**: `--bg`, `--sidebar-bg`, `--surface`, `--surface-2`, `--surface-3`, `--border`, `--border-strong`
- **Typography & ink**: `--ink`, `--ink-2`, `--muted`, `--accent`, `--accent-soft`, `--accent-border`, `font-variant-numeric: tabular-nums`
- **Semantic status tokens**: `--ok` / `--ok-dot` / `--ok-bg`, `--bad` / `--bad-dot` / `--bad-bg`, `--warn` / `--warn-dot` / `--warn-bg`, `--info` / `--info-bg`, `--na` / `--na-bg`
- **Layout & geometry**: `--sidebar-w: 232px`, `--topbar-h: 52px`, `--ctrl-h: 34px`, `--radius: 8px`, `--radius-sm: 6px`

Anti-AI-Slop visual rules:
- Use monochrome minimal brand marks and `6px` status dots (`.dot`) — avoid rainbow gradients, heavy colored top borders on cards, or emoji/symbol clutter inside badges.
- Keep metadata compact and scannable; avoid stacking excessive pill badges per card/row.

---

## `i18n.json` Key Conventions & Verdict Symmetry

Major key prefixes:
- `b_*` — status, verdict, and evidence-tier badges (`b_improved`, `b_regressed`, `b_tied`, `b_constraint_violated`, `b_inconclusive`)
- `col_*` — table column headers
- `sec_*`, `title_*`, `sub_*`, `hdr_*` — page headers, section titles, and 1-line subtitles
- `prob_*`, `cmp_*`, `card_*`, `kpi_*`, `rd_*` — Problem, Compare, Card, KPI, and RoboDojo scope strings
- `agent_*`, `auto_*`, `btn_*`, `cta_*`, `dec_*`, `empty_*`, `lbl_*` — Agent Chat, Auto Mode, actions, decisions, and empty states

Strict rules when editing `i18n.json`:
1. **100% EN/KO key parity**: Every key added to `"en"` MUST be added to `"ko"` in the same commit (`tests/test_ui_modules.py` & `tests/test_module_contracts.py`).
2. **Natural Korean copy**: Prefer active, human-readable product Korean (`가설 통과`, `가설 기각`, `결과 기록`, `판단 보류`, `평가 미완료`) over literal passive translationese, and never surface internal domain-split jargon in UI copy.
3. **5-term `autolab.review.v1` verdict mapping**: Keep `b_improved`, `b_regressed`, `b_tied`, `b_constraint_violated`, and `b_inconclusive` aligned with [`../../docs/interfaces.md`](../../docs/interfaces.md) §3.
