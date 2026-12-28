"""Baseline single-loop handover executor WITHOUT HandoverProtocol.release_guard or recovery replanning."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import run_executor_main

if __name__ == "__main__":
    run_executor_main(mode="naive")
