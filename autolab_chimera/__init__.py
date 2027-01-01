"""AutoLab Chimera: Collect -> Decompose -> Recombine -> Fair Competition & Marginal Ablation."""

from .collect import SOURCE_SCHEMA, collect_source, get_source, list_sources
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
from .recombine import (
    COMBINATION_SCHEMA,
    get_combination,
    list_combinations,
    recombine_components,
    recombine_from_matrix,
)
from .store import ChimeraError, parse_pin
from . import cli as _cli, collect as _collect, compete as _compete, components as _components
from . import recombine as _recombine, store as _store

__version__ = "0.9.0"
MODULE_VERSIONS = {
    "store": _store.MODULE_VERSION,
    "collect": _collect.MODULE_VERSION,
    "components": _components.MODULE_VERSION,
    "recombine": _recombine.MODULE_VERSION,
    "compete": _compete.MODULE_VERSION,
    "cli": _cli.MODULE_VERSION,
}
__all__ = [
    "COMBINATION_SCHEMA",
    "COMPONENT_SCHEMA",
    "MODULE_VERSIONS",
    "SOURCE_SCHEMA",
    "STRATEGIES",
    "TOURNAMENT_SCHEMA",
    "ChimeraError",
    "__version__",
    "collect_source",
    "compute_marginal_ablation",
    "decompose_component",
    "decompose_from_spec",
    "get_ablation",
    "get_combination",
    "get_component",
    "get_leaderboard",
    "get_source",
    "get_tournament",
    "list_combinations",
    "list_components",
    "list_sources",
    "parse_pin",
    "recombine_components",
    "recombine_from_matrix",
    "run_competition",
]
