"""Tests for Kosha Core configuration."""

import pytest

from kosha_core.config import (
    DEFAULT_OLLAMA_GENERATION_TIMEOUT_SECONDS,
    Settings,
)


def test_generation_timeout_has_expected_default() -> None:
    settings = Settings.from_environment()

    assert settings.ollama_generation_timeout_seconds == DEFAULT_OLLAMA_GENERATION_TIMEOUT_SECONDS


def test_generation_timeout_can_be_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS",
        "900",
    )

    settings = Settings.from_environment()

    assert settings.ollama_generation_timeout_seconds == 900.0


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "-1",
        "nan",
        "inf",
        "-inf",
        "invalid",
    ],
)
def test_generation_timeout_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv(
        "KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS",
        value,
    )

    with pytest.raises(
        ValueError,
        match="KOSHA_OLLAMA_GENERATION_TIMEOUT_SECONDS",
    ):
        Settings.from_environment()
