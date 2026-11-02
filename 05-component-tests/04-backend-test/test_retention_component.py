import os
import subprocess
import sys
from pathlib import Path

import pytest
from compliance_backend.retention import (
    DEFAULT_RETENTION_DAYS,
    MINIMUM_RETENTION_DAYS,
    retention_days,
)


def test_the_default_is_the_minimum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RETENTION_DAYS", raising=False)

    assert retention_days() == 180
    assert DEFAULT_RETENTION_DAYS >= MINIMUM_RETENTION_DAYS


@pytest.mark.parametrize("days", ["180", "181", "365", "3650"])
def test_the_minimum_and_anything_longer_is_accepted(monkeypatch: pytest.MonkeyPatch, days: str) -> None:
    monkeypatch.setenv("RETENTION_DAYS", days)

    assert retention_days() == int(days)


@pytest.mark.parametrize("days", ["179", "90", "30", "1", "0", "-5"])
def test_a_period_shorter_than_the_minimum_is_refused(monkeypatch: pytest.MonkeyPatch, days: str) -> None:
    monkeypatch.setenv("RETENTION_DAYS", days)

    with pytest.raises(ValueError, match="at least 180 days"):
        retention_days()


@pytest.mark.parametrize("value", ["abc", "", " ", "180.5", "six months"])
def test_a_value_that_is_not_a_whole_number_is_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("RETENTION_DAYS", value)

    with pytest.raises(ValueError, match="whole number"):
        retention_days()


# the backend is started in a process of its own, the way uvicorn starts it: it imports the application
def start_backend(tmp_path: Path, days: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "RETENTION_DAYS": days, "SIGNING_KEY": "test-key"}
    return subprocess.run(
        [sys.executable, "-c", "import compliance_backend.main"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=False,
    )


def test_the_backend_refuses_to_start_with_a_period_below_the_minimum(tmp_path: Path) -> None:
    result = start_backend(tmp_path, "30")

    assert result.returncode != 0
    assert "RETENTION_DAYS is 30" in result.stderr
    assert not (tmp_path / "audit.db").exists()  # it stopped before it touched the database


def test_the_backend_refuses_to_start_with_a_value_that_is_not_a_number(tmp_path: Path) -> None:
    result = start_backend(tmp_path, "forever")

    assert result.returncode != 0
    assert "whole number" in result.stderr
    assert not (tmp_path / "audit.db").exists()


def test_the_backend_starts_with_the_minimum(tmp_path: Path) -> None:
    result = start_backend(tmp_path, "180")

    assert result.returncode == 0, result.stderr
