"""Reactive stateless baseline entrypoint for Tutorial 07 RoboDojo A/B comparison."""
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from run_astra import run_robodojo_suite

if __name__ == "__main__":
    run_robodojo_suite(mode="reactive")
