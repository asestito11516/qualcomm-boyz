"""The teststation package.

This file marks the folder as a Python package and picks out the names other
code is meant to use, so callers can write

    from teststation import load_preset

without knowing which file inside the package each name lives in.
"""

from .loader import CHECKS, PresetError, check_preset, load_preset, scan_presets
from .schema import Preset

# The public names of the package.
__all__ = ["CHECKS", "Preset", "PresetError", "check_preset", "load_preset", "scan_presets"]
