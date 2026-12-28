"""Guarded dual-loop heterogeneous handover harness executor (HandoverProtocol + HostGate + Room)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import run_executor_main

if __name__ == "__main__":
    run_executor_main(mode="harness")
