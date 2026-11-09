"""The teststation package.

This file marks the folder as a Python package and picks out the names other
code is meant to use, so callers can write

    from teststation import load_preset

without knowing which file inside the package each name lives in.
"""

from .loader import CHECKS, PresetError, check_preset, load_preset, scan_presets
from .report import build_report
from .runs import Run, RunError, judge_run, load_run, mark_reviewed, record_verdict, scan_runs
from .schema import Preset
from .verdict import evaluate

# The public names of the package.
__all__ = [
    "CHECKS",
    "Preset",
    "PresetError",
    "Run",
    "RunError",
    "build_report",
    "check_preset",
    "evaluate",
    "judge_run",
    "load_preset",
    "load_run",
    "mark_reviewed",
    "record_verdict",
    "scan_presets",
    "scan_runs",
]
