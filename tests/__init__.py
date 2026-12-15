"""Test package. Puts this directory on sys.path so `from support import ...` works both under
`python -m unittest discover -s tests` and when a module runs as `python -m unittest tests.test_store`."""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
