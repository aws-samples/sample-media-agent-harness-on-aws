"""The CDK zip-packager installs a complete LOCK in one resolution and refuses anything else.

INCIDENT 2026-12-10 (1.3.0 fresh deploy): ``download_wheels`` ran two pip downloads into one folder, the
agent requirements and then an unpinned ``aws-opentelemetry-distro``. They resolved different
OpenTelemetry releases (1.46.1 and 1.45.2), ``extract_wheels`` unzipped both in glob order, and when the
API and SDK came from different releases ``from strands import Agent`` raised ImportError and every
runtime exited at start. The packaging step still reported success.

These tests drive the packager with a fake ``pip download`` (no network): one resolution with nothing
added, a loud failure on a range, a duplicated distribution or an incomplete lock, extraction in a fixed
order, and the otel entrypoint only where the distro is installed.
"""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

PACKAGER = Path(__file__).resolve().parents[2] / "infra" / "lib" / "zip-packager" / "index.py"


@pytest.fixture()
def packager():
    spec = importlib.util.spec_from_file_location("zip_packager_under_test", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_pip(monkeypatch, packager, wheel_names: list[str]) -> list[dict]:
    """Replace the packager's process runner with a `pip download` that writes empty wheels."""
    calls: list[dict] = []

    def run(cmd, check):
        assert check is True
        dest = Path(cmd[cmd.index("-d") + 1])
        req_file = Path(cmd[cmd.index("-r") + 1])
        calls.append({"cmd": cmd, "requirements": req_file.read_text().splitlines()})
        for name in wheel_names:
            (dest / name).write_bytes(b"")

    monkeypatch.setattr(packager, "_run", run)
    return calls


def test_the_packager_imports_without_boto3(monkeypatch) -> None:
    # The lock tool and CI load it to resolve and verify locks; neither needs an AWS SDK for that.
    monkeypatch.setitem(sys.modules, "boto3", None)
    spec = importlib.util.spec_from_file_location("zip_packager_no_boto3", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert callable(module.download_locked_wheels)


def test_one_pip_resolution_of_exactly_the_requirements(packager, monkeypatch, tmp_path) -> None:
    calls = _fake_pip(monkeypatch, packager, ["strands_agents-1.55.1-py3-none-any.whl"])

    packager.download_wheels(["strands-agents==1.55.1"], tmp_path)

    assert len(calls) == 1, "every requirement resolves in ONE pip run"
    assert calls[0]["requirements"] == ["strands-agents==1.55.1"], "the packager adds nothing to a lock"
    cmd = calls[0]["cmd"]
    assert cmd[1:4] == ["-m", "pip", "download"]
    assert cmd[cmd.index("--platform") + 1] == "manylinux2014_aarch64"
    assert "--only-binary=:all:" in cmd


def test_a_distribution_in_two_versions_fails_the_package(packager, monkeypatch, tmp_path) -> None:
    _fake_pip(monkeypatch, packager, [
        "opentelemetry_api-1.45.2-py3-none-any.whl",
        "opentelemetry_api-1.46.1-py3-none-any.whl",
        "opentelemetry_sdk-1.45.2-py3-none-any.whl",
        "PyYAML-6.0.3-cp313-cp313-manylinux2014_aarch64.whl",
        "pyyaml-6.0.4-cp313-cp313-manylinux2014_aarch64.whl",
    ])

    with pytest.raises(RuntimeError) as err:
        packager.download_wheels(["strands-agents==1.55.1"], tmp_path)

    message = str(err.value)
    assert "opentelemetry-api 1.45.2 and 1.46.1" in message
    assert "pyyaml 6.0.3 and 6.0.4" in message
    assert "opentelemetry-sdk" not in message


@pytest.mark.parametrize("loose", ["mcp>=2.1.1", "aws-opentelemetry-distro", "pyyaml==6.*", "mcp~=2.1"])
def test_a_range_is_refused_before_pip_runs(packager, monkeypatch, tmp_path, loose) -> None:
    calls = _fake_pip(monkeypatch, packager, [])

    with pytest.raises(RuntimeError, match="must be a lock"):
        packager.download_locked_wheels(["strands-agents==1.55.1", loose], tmp_path)

    assert calls == [], "a range never reaches pip: it would be resolved at deploy time"


def test_an_incomplete_lock_fails_naming_what_it_misses(packager, monkeypatch, tmp_path) -> None:
    _fake_pip(monkeypatch, packager, [
        "mcp-2.1.1-py3-none-any.whl",
        "jeepney-0.9.0-py3-none-any.whl",
        "SecretStorage-3.5.0-py3-none-any.whl",
    ])

    with pytest.raises(RuntimeError, match=r"does not pin every downloaded distribution: jeepney, secretstorage\."):
        packager.download_locked_wheels(["mcp==2.1.1"], tmp_path)


def test_a_complete_lock_returns_its_wheels_sorted(packager, monkeypatch, tmp_path) -> None:
    _fake_pip(monkeypatch, packager, [
        "opentelemetry_api-1.45.2-py3-none-any.whl",
        "aws_opentelemetry_distro-0.24.0-py3-none-any.whl",
    ])

    wheels = packager.download_locked_wheels(
        ["# a comment", "Opentelemetry_API==1.45.2", "aws-opentelemetry-distro==0.24.0", ""], tmp_path
    )

    assert [w.name for w in wheels] == [
        "aws_opentelemetry_distro-0.24.0-py3-none-any.whl",
        "opentelemetry_api-1.45.2-py3-none-any.whl",
    ]


def test_wheels_extract_in_file_name_order(packager, tmp_path) -> None:
    def wheel(name: str, body: str) -> Path:
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("shared/marker.txt", body)
        return path

    first = wheel("a_pkg-1.0-py3-none-any.whl", "a")
    second = wheel("b_pkg-1.0-py3-none-any.whl", "b")
    out = tmp_path / "package"
    out.mkdir()

    packager.extract_wheels([second, first], out)

    assert (out / "shared" / "marker.txt").read_text() == "b"


class _FakeS3:
    def __init__(self, uploads: dict):
        self.uploads = uploads

    def upload_file(self, path, bucket, key):
        with zipfile.ZipFile(path) as zf:
            self.uploads[key] = sorted(zf.namelist())

    def head_object(self, Bucket, Key):
        assert Key in self.uploads


def _package(packager, monkeypatch, wheel_names: list[str], requirements: list[str]) -> tuple[list, dict]:
    _fake_pip(monkeypatch, packager, wheel_names)
    uploads: dict = {}
    responses: list[tuple] = []
    monkeypatch.setattr(packager, "_s3", lambda: _FakeS3(uploads))
    monkeypatch.setattr(packager, "extract_wheels", lambda wheels, out: None)
    monkeypatch.setattr(
        packager, "send_response", lambda e, c, status, reason="", **_: responses.append((status, reason))
    )
    event = {
        "RequestType": "Create",
        "ResourceProperties": {
            "BucketName": "b", "ObjectKey": "k.zip", "Requirements": requirements,
            "AgentCode": {"main.py": ""},
        },
    }
    packager.handler(event, context=None)
    return responses, uploads


def test_the_handler_refuses_a_loose_requirement(packager, monkeypatch) -> None:
    responses, uploads = _package(packager, monkeypatch, [], ["pillow==13.0.0", "pypdf>=6"])

    assert responses[0][0] == "FAILED" and "must be a lock" in responses[0][1]
    assert uploads == {}


def test_the_otel_entrypoint_ships_only_with_the_distro(packager, monkeypatch) -> None:
    responses, uploads = _package(
        packager, monkeypatch, ["aws_opentelemetry_distro-0.24.0-py3-none-any.whl"], ["aws-opentelemetry-distro==0.24.0"]
    )
    assert responses == [("SUCCESS", "")]
    assert "bin/opentelemetry-instrument" in uploads["k.zip"]

    responses, uploads = _package(packager, monkeypatch, ["pillow-13.0.0-cp313-cp313-any.whl"], ["pillow==13.0.0"])
    assert responses == [("SUCCESS", "")]
    assert "bin/opentelemetry-instrument" not in uploads["k.zip"], "a plain Lambda zip gets no dead wrapper"
