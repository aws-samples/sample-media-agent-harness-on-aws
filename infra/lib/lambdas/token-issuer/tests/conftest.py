"""Make the token-issuer modules importable when pytest runs from the repo.

In Lambda the code asset root is on ``sys.path``, so ``index.py`` imports ``tokens`` directly. Tests
live one level down in ``tests/``, so the asset root is added here.

Each lambda directory has its own top-level modules with no package namespace (gateway-interceptor also
ships an ``index.py``); ``infra/lib/lambdas/conftest.py`` keeps a sibling suite's modules of the same name apart,
at collection and at run time.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ASSET = Path(__file__).resolve().parents[1]

if str(_ASSET) not in sys.path:
    sys.path.insert(0, str(_ASSET))
