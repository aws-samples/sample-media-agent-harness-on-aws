"""Make the shared result-resolution layer importable during tests.

In Lambda the layer is unpacked to ``/opt/python``, which is already on
``sys.path`` -- so ``handler.py`` can ``import result_resolution`` directly. Tests
run from the repo, where that mount does not exist, so this reproduces it.

Deliberately NOT solved by wrapping the import in try/except inside handler.py: a
missing layer in production would then degrade silently, and aggregation failing
quietly is the class of bug this whole change exists to remove.
"""
from __future__ import annotations

import sys
from pathlib import Path

_LAYER = Path(__file__).resolve().parents[1] / "_layers" / "result-resolution" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

# Sibling Lambdas' modules of the same name (handler, gateway_invoker, ...) are kept apart by
# ../conftest.py, at collection and at run time.
