import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

MOMENT = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", ["", " ", "   "])
def test_an_empty_key_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    from compliance_backend.signing import sign

    monkeypatch.setenv("SIGNING_KEY", value)

    with pytest.raises(RuntimeError, match="SIGNING_KEY is not set"):
        sign("event-1", MOMENT, "demo-model", "1.0", "sha256-abc")


# there is no fallback key, a signature made with a default that everyone can read would prove nothing
def test_a_missing_key_is_refused_and_there_is_no_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from compliance_backend.signing import sign, verify

    monkeypatch.delenv("SIGNING_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SIGNING_KEY is not set"):
        sign("event-1", MOMENT, "demo-model", "1.0", "sha256-abc")
    with pytest.raises(RuntimeError, match="SIGNING_KEY is not set"):
        verify("event-1", MOMENT, "demo-model", "1.0", "sha256-abc", "0" * 64)


def test_a_signature_is_not_made_with_the_old_default_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from compliance_backend.signing import sign

    monkeypatch.setenv("SIGNING_KEY", "dev-secret")
    with_old_default = sign("event-1", MOMENT, "demo-model", "1.0", "sha256-abc")
    monkeypatch.setenv("SIGNING_KEY", "a-real-secret")

    assert sign("event-1", MOMENT, "demo-model", "1.0", "sha256-abc") != with_old_default


# the backend is started in a process of its own, the way uvicorn starts it
def start_backend(tmp_path: Path, **environment: str) -> subprocess.CompletedProcess[str]:
    base = {name: value for name, value in os.environ.items() if name != "SIGNING_KEY"}
    return subprocess.run(
        [sys.executable, "-c", "import compliance_backend.main"],
        cwd=tmp_path, env={**base, **environment}, capture_output=True, text=True, check=False,
    )


def test_the_backend_refuses_to_start_without_a_signing_key(tmp_path: Path) -> None:
    result = start_backend(tmp_path)

    assert result.returncode != 0
    assert "SIGNING_KEY is not set" in result.stderr
    assert not (tmp_path / "audit.db").exists()  # it stopped before it touched the database


def test_the_backend_refuses_to_start_with_a_blank_signing_key(tmp_path: Path) -> None:
    result = start_backend(tmp_path, SIGNING_KEY="  ")

    assert result.returncode != 0
    assert "SIGNING_KEY is not set" in result.stderr


def test_the_backend_starts_with_a_signing_key(tmp_path: Path) -> None:
    result = start_backend(tmp_path, SIGNING_KEY="a-real-secret")

    assert result.returncode == 0, result.stderr
