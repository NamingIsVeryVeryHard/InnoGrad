"""Preserve the endurance entry point with the formal DOCX workload."""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("h77-analyze.py")), run_name="__main__")
