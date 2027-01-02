"""AutoLab Chimera: Collect -> Decompose -> Recombine -> Fair Competition & Marginal Ablation.

INPUT:
  Package import by CLI (``autolab-chimera``), MCP (``autolab-chimera-mcp``), Studio UI
  read-only adapters, or user automation scripts.
OUTPUT:
  Re-exports the public Chimera stage functions, schema version constants, security
  guards, report/backup helpers, ``ChimeraError``, and ``__version__``.
GUARANTEES:
  Tier 2 standalone package with zero direct database or ledger-module access, zero
  higher-tier package imports, fail-closed private-path/hardware guards, and MITNC-1.0 enforcement.
"""

from .brief import BRIEF_SCHEMA, chimera_brief, resolve_problem_pins
from .collect import SOURCE_SCHEMA, collect_source, get_source, list_sources, snapshot_inline_files
from .guards import assert_no_hardware_gate, assert_no_symlink_ancestors, is_adoptable_winner
from .compete import (
    STRATEGIES,
    TOURNAMENT_SCHEMA,
    compute_marginal_ablation,
    get_ablation,
    get_leaderboard,
    get_tournament,
    run_competition,
)
from .components import (
    COMPONENT_SCHEMA,
    decompose_component,
    decompose_from_spec,
    get_component,
    list_components,
)
from .demo import DEMO_SCHEMA, run_demo
from .ops import (
    CHIMERA_BACKUP_MANIFEST,
    CHIMERA_BACKUP_SCHEMA,
    REPORT_SCHEMA,
    VERIFY_SCHEMA,
    WINNER_EXPORT_SCHEMA,
    assert_not_private_home_path,
    backup_chimera_tree,
    export_tournament_report,
    export_winner,
    restore_chimera_tree,
    verify_chimera_home,
)
from .recombine import (
    COMBINATION_SCHEMA,
    get_combination,
    list_combinations,
    recombine_components,
    recombine_from_matrix,
)
from .store import ChimeraError, parse_pin
from . import brief as _brief, cli as _cli, collect as _collect, compete as _compete, components as _components
from . import demo as _demo, guards as _guards, mcp as _mcp, ops as _ops, recombine as _recombine
from . import store as _store, ui_view as _ui_view

__version__ = "0.12.0"
MODULE_VERSIONS = {
    "store": _store.MODULE_VERSION,
    "guards": _guards.MODULE_VERSION,
    "collect": _collect.MODULE_VERSION,
    "components": _components.MODULE_VERSION,
    "recombine": _recombine.MODULE_VERSION,
    "compete": _compete.MODULE_VERSION,
    "ops": _ops.MODULE_VERSION,
    "demo": _demo.MODULE_VERSION,
    "mcp": _mcp.MODULE_VERSION,
    "cli": _cli.MODULE_VERSION,
    "brief": _brief.MODULE_VERSION,
    "ui_view": _ui_view.MODULE_VERSION,
}
__all__ = [
    "BRIEF_SCHEMA",
    "CHIMERA_BACKUP_MANIFEST",
    "CHIMERA_BACKUP_SCHEMA",
    "COMBINATION_SCHEMA",
    "COMPONENT_SCHEMA",
    "DEMO_SCHEMA",
    "MODULE_VERSIONS",
    "REPORT_SCHEMA",
    "SOURCE_SCHEMA",
    "STRATEGIES",
    "TOURNAMENT_SCHEMA",
    "VERIFY_SCHEMA",
    "WINNER_EXPORT_SCHEMA",
    "ChimeraError",
    "__version__",
    "assert_no_hardware_gate",
    "assert_no_symlink_ancestors",
    "assert_not_private_home_path",
    "backup_chimera_tree",
    "chimera_brief",
    "collect_source",
    "compute_marginal_ablation",
    "decompose_component",
    "decompose_from_spec",
    "export_tournament_report",
    "export_winner",
    "get_ablation",
    "get_combination",
    "get_component",
    "get_leaderboard",
    "get_source",
    "get_tournament",
    "is_adoptable_winner",
    "list_combinations",
    "list_components",
    "list_sources",
    "parse_pin",
    "recombine_components",
    "recombine_from_matrix",
    "resolve_problem_pins",
    "restore_chimera_tree",
    "run_competition",
    "run_demo",
    "snapshot_inline_files",
    "verify_chimera_home",
]
