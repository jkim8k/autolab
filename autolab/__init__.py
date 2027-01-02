"""AutoLab: auditable, reproducible experiment control plane (Tier 1 core kernel).

INPUT:
  Package import by CLI, MCP, read-only UI, or higher-tier orchestration layers.
OUTPUT:
  Exposes the canonical distribution ``__version__`` constant for the core package.
GUARANTEES:
  100% domain-neutral (I2), strictly unidirectional lower-tier boundary (I3), and
  zero side effects or SQLite ledger access on import (I1).
"""

__version__ = "0.12.0"
