"""AutoLab-P: Physical AI, benchmark-harness & autonomous research orchestration over AutoLab.

INPUT:
  Package import by unified CLI (``autolab-p``), MCP server (``autolab-p-mcp``),
  Studio UI v4.1, or downstream research automation workflows.
OUTPUT:
  Exposes the unified distribution ``__version__`` constant aligned across all three tiers.
GUARANTEES:
  Tier 3 orchestration layer with zero direct ``sqlite3`` or ``autolab.ledger`` access (P1),
  strict unidirectional ``LAYERS`` boundaries (P3), and zero side effects on import.
"""

__version__ = "0.12.0"
