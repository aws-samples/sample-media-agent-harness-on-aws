#!/usr/bin/env python3
"""Regenerate every requirements LOCK the harness installs: the four runtime / Lambda zips and two images.

Each target has an intent file (its direct requirements, edited by people) and a lock beside it (every
distribution pinned ``==``, generated here, never edited). What ships installs the lock:

* zips (``kind="zip"``): the CDK zip-packager pip-downloads the lock and refuses a line that is not
  ``==`` or a downloaded distribution the lock does not list.
* images (``kind="image"``): the Dockerfile runs ``pip install --no-deps -r <lock>`` and ``pip check``.

A lock is resolved WHERE it is installed, because pip evaluates environment markers
(``platform_system``, ``platform_machine``) on the machine it runs on, not on ``--platform``: a lock
resolved on macOS missed keyring's Linux-only ``jeepney`` / ``secretstorage``, which the packager
(x86_64 Linux) would then have refused. So every target resolves in a pinned linux/amd64 container from
``infra/lib/distribution/base-image-pins.json``: a zip with the packager's own ``download_wheels`` in the
Python 3.13 image (the packager Lambda is CPython 3.13 on x86_64 Linux), an image in its own base.

Needs Docker and network (PyPI). Usage::

    python3 agent/scripts/lock_requirements.py                  # rewrite every lock
    python3 agent/scripts/lock_requirements.py agent ingestion  # only these targets
    python3 agent/scripts/lock_requirements.py --check          # exit 1 if any lock is stale

Then commit each intent file with its lock. ``agent/tests/test_requirements_locks.py`` checks the pairs
offline, and CI's ``test:agent-deploy-deps`` runs the packager's locked download for every zip lock.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGER = REPO / "infra" / "lib" / "zip-packager" / "index.py"
BASE_IMAGES = REPO / "infra" / "lib" / "distribution" / "base-image-pins.json"


@dataclass(frozen=True)
class Target:
    intent: str
    lock: str
    kind: str  # "zip" | "image"
    base: str = "python313"  # key in base-image-pins.json
    pip_args: tuple[str, ...] = field(default_factory=tuple)


TARGETS: dict[str, Target] = {
    # The AgentCore runtimes (main, task, planning, render) share this zip.
    "agent": Target("agent/src/requirements.txt", "agent/src/requirements.lock", "zip"),
    "aws-mcp": Target(
        "agent/mcp-servers/aws-mcp/requirements.txt", "agent/mcp-servers/aws-mcp/requirements.lock", "zip"
    ),
    "ingestion": Target("agent/ingestion-requirements.txt", "agent/ingestion-requirements.lock", "zip"),
    "hero-frame": Target("agent/hero-frame-requirements.txt", "agent/hero-frame-requirements.lock", "zip"),
    "capability": Target("agent/capability-requirements.txt", "agent/capability-requirements.lock", "image"),
    "graph": Target(
        "agent/graph-requirements.txt", "agent/graph-requirements.lock", "image",
        base="python312", pip_args=("--only-binary=:all:",),
    ),
}


def base_image(key: str) -> str:
    return json.loads(BASE_IMAGES.read_text(encoding="utf-8"))[key]


def read_requirements(path: Path) -> list[str]:
    lines = (raw.split("#", 1)[0].strip() for raw in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# ---- inside the container ------------------------------------------------------------------------------


def _packager():
    spec = importlib.util.spec_from_file_location("zip_packager", PACKAGER)
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)
    return packager


def verify_zips_here() -> int:
    """Run the packager's deploy path (download_locked_wheels) on every zip lock, in THIS environment.

    CI runs it on x86_64 Linux CPython 3.13, the packager Lambda's platform: a lock the packager would
    refuse at deploy time fails here first, naming the packages.
    """
    packager, failed = _packager(), 0
    for name, target in TARGETS.items():
        if target.kind != "zip":
            continue
        with tempfile.TemporaryDirectory() as tmp:
            try:
                wheels = packager.download_locked_wheels(read_requirements(REPO / target.lock), Path(tmp))
                print(f"{name}: {target.lock} OK ({len(wheels)} wheels)")
            except Exception as exc:  # noqa: BLE001 — report every target, then fail
                failed += 1
                print(f"{name}: {target.lock} FAILED: {exc}")
    return 1 if failed else 0


def _resolve_zip(target: Target) -> list[str]:
    packager = _packager()
    with tempfile.TemporaryDirectory() as tmp:
        wheels = packager.download_wheels(read_requirements(REPO / target.intent), Path(tmp))
        return [f"{name}=={version}" for name, version in map(packager.wheel_distribution, wheels)]


def _resolve_image(target: Target) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet",
             "--report", str(report), *target.pip_args, "-r", str(REPO / target.intent)],
            check=True, stdout=sys.stderr,
        )
        installs = json.loads(report.read_text())["install"]
    return [f"{canonical(i['metadata']['name'])}=={i['metadata']['version']}" for i in installs]


def resolve_here(name: str) -> None:
    target = TARGETS[name]
    pins = _resolve_zip(target) if target.kind == "zip" else _resolve_image(target)
    print(json.dumps(sorted(pins, key=lambda p: p.split("==")[0])))


# ---- on the host ---------------------------------------------------------------------------------------


def resolve_in_container(name: str) -> list[str]:
    target = TARGETS[name]
    image = base_image(target.base)
    out = subprocess.run(
        ["docker", "run", "--rm", "--platform", "linux/amd64",
         "-e", "PIP_ROOT_USER_ACTION=ignore", "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1", "-e", "PYTHONDONTWRITEBYTECODE=1",
         "-v", f"{REPO}:/repo:ro", image,
         "python", "/repo/agent/scripts/lock_requirements.py", "--resolve-here", name],
        check=True, stdout=subprocess.PIPE, text=True,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def render(name: str, pins: list[str]) -> str:
    target = TARGETS[name]
    where = (
        "for the zip-packager (arm64 / CPython 3.13 wheels, resolved on linux/amd64 like the packager Lambda)"
        if target.kind == "zip"
        else f"in the image's base ({base_image(target.base).split('@')[0]}, linux/amd64)"
    )
    return (
        f"# GENERATED by agent/scripts/lock_requirements.py from {Path(target.intent).name}. Do not edit.\n"
        f"# Every distribution pinned, {where}.\n"
        + "\n".join(pins) + "\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="report stale locks instead of rewriting them")
    parser.add_argument("--resolve-here", metavar="TARGET", help=argparse.SUPPRESS)
    parser.add_argument(
        "--verify-zips-here", action="store_true",
        help="run the packager's locked download for every zip lock in this environment (CI)",
    )
    parser.add_argument("targets", nargs="*", help=f"any of {', '.join(TARGETS)} (default: all)")
    args = parser.parse_args()
    if args.verify_zips_here:
        return verify_zips_here()
    if args.resolve_here:
        resolve_here(args.resolve_here)
        return 0
    unknown = sorted(set(args.targets) - set(TARGETS))
    if unknown:
        parser.error(f"unknown target(s): {', '.join(unknown)}")

    stale = []
    for name in args.targets or TARGETS:
        lock = REPO / TARGETS[name].lock
        rendered = render(name, resolve_in_container(name))
        current = lock.read_text(encoding="utf-8") if lock.exists() else ""
        if rendered == current:
            print(f"{name}: {TARGETS[name].lock} is current")
        elif args.check:
            stale.append(name)
            print(f"{name}: {TARGETS[name].lock} is STALE")
        else:
            lock.write_text(rendered, encoding="utf-8")
            print(f"{name}: wrote {TARGETS[name].lock} ({rendered.count('==')} pins)")
    return 1 if stale else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.exit(main())
