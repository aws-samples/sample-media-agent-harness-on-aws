"""Give every Lambda's tests that Lambda's OWN top-level modules, at collection and at run time alike.

Each Lambda directory ships flat top-level modules with no package namespace (``handler``, ``gateway_invoker``,
``index``, ``delegation``, ...), and several share a name: plan-chainer and polling-worker both have ``handler`` and
``gateway_invoker``; gateway-interceptor, oidc-publisher and token-issuer all have ``index``. ``sys.modules`` holds one
module per name, so running several Lambda suites in ONE pytest invocation pointed one suite at a sibling's module:

    AttributeError: <module 'handler' from '.../plan-chainer/handler.py'> has no attribute '_publish_job_result'

The per-directory conftests used to evict sibling modules when they were imported. That only fixed the order of
collection: pytest collects EVERY directory before it runs any test, so a test that resolves a module at run time
(``import x`` inside a test, a lazy import inside the Lambda's code, a string ``monkeypatch.setattr`` target) still got
whichever directory was collected last (26 failures for ``plan-chainer/ polling-worker/`` on staging), and a
directory collected second could bind its handler to the first one's ``gateway_invoker``.

So this switches the active Lambda around BOTH phases: before a test module is collected and before each test runs
(setup, call and teardown), it stashes the other Lambdas' own modules out of ``sys.modules``, restores this Lambda's,
and puts this Lambda's directory first on ``sys.path``. Each module object therefore exists once and is the one its
own tests bound at import. Suites run alone are unaffected (there is nothing to switch). The shared ``_layers`` tree
and ``_tests`` are not Lambdas: their modules are one implementation shared by all, so they are never switched.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import pytest

_LAMBDAS = Path(__file__).resolve().parent


def _own_module_names(directory: Path) -> frozenset:
    return frozenset(p.stem for p in directory.glob("*.py")
                     if p.name != "conftest.py" and not p.name.startswith("test_"))


#: Each Lambda directory and the top-level module names it ships.
_OWN = {d: _own_module_names(d) for d in sorted(_LAMBDAS.iterdir())
        if d.is_dir() and not d.name.startswith(("_", "."))}
_OWN = {d: names for d, names in _OWN.items() if names}
_ALL_NAMES = frozenset().union(*_OWN.values()) if _OWN else frozenset()
_STASH: dict = {d: {} for d in _OWN}
_active: Optional[Path] = None


def _lambda_of(path) -> Optional[Path]:
    """The Lambda directory ``path`` lies in, or ``None``."""
    try:
        resolved = Path(str(path)).resolve()
    except (OSError, ValueError):
        return None
    for directory in _OWN:
        if directory == resolved or directory in resolved.parents:
            return directory
    return None


def _module_owner(module) -> Optional[Path]:
    file = getattr(module, "__file__", None)
    return _lambda_of(file) if file else None


def _activate(directory: Optional[Path]) -> None:
    """Make ``directory``'s own modules the ones ``sys.modules`` and ``sys.path`` resolve. A no-op outside a Lambda."""
    global _active
    if directory is None or directory == _active:
        return
    for name in _ALL_NAMES:
        module = sys.modules.get(name)
        owner = _module_owner(module) if module is not None else None
        if owner is not None and owner != directory:
            _STASH[owner][name] = sys.modules.pop(name)
    for name, module in _STASH[directory].items():
        sys.modules.setdefault(name, module)
    _STASH[directory].clear()
    entry = str(directory)
    while entry in sys.path:
        sys.path.remove(entry)
    sys.path.insert(0, entry)
    _active = directory


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    """Before a test module is imported (collection), activate its Lambda."""
    if isinstance(collector, pytest.Module):
        _activate(_lambda_of(collector.path))
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """Before a test's setup, call and teardown, activate its Lambda."""
    _activate(_lambda_of(item.path))
    yield
