"""Relative plausibility guard and snapshot setting loader tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from etl.plausibility import (
    DEFAULT_PLAUSIBILITY_PCT,
    load_plausibility_pct,
    relative_change_pct,
    within_relative_band,
)
from form_updater.sheet import write_snapshot


@pytest.mark.parametrize(
    ("value", "reference", "expected"),
    [
        (102.5, 100.0, 2.5),
        (104.9, 100.0, 4.9),
        (105.1, 100.0, 5.1),
        (1000.0, 100.0, 900.0),
        (50.0, 100.0, 50.0),
        (0.0, 0.0, 0.0),
        (1.0, 0.0, float("inf")),
    ],
)
def test_relative_change_pct(value: float, reference: float, expected: float) -> None:
    result = relative_change_pct(value, reference)
    if expected == float("inf"):
        assert result == float("inf")
    else:
        assert result == pytest.approx(expected)


def test_relative_band_boundaries() -> None:
    assert within_relative_band(102.5, 100.0, 5.0) is True
    assert within_relative_band(104.9, 100.0, 5.0) is True
    assert within_relative_band(105.0, 100.0, 5.0) is True
    assert within_relative_band(105.1, 100.0, 5.0) is False
    assert within_relative_band(1000.0, 100.0, 5.0) is False
    assert within_relative_band(50.0, 100.0, 5.0) is False


def test_load_plausibility_pct_missing_defaults_to_5(tmp_path: Path) -> None:
    path = tmp_path / "sheet_config.csv"
    write_snapshot(path, [], {}, "indicators_config", "ajustes")
    pct, warning = load_plausibility_pct(path)
    assert pct == DEFAULT_PLAUSIBILITY_PCT
    assert warning is not None
    assert "umbral_plausibilidad_pct missing" in warning


def test_load_plausibility_pct_present_uses_value(tmp_path: Path) -> None:
    path = tmp_path / "sheet_config.csv"
    write_snapshot(path, [], {"umbral_plausibilidad_pct": "8"}, "indicators_config", "ajustes")
    pct, warning = load_plausibility_pct(path)
    assert pct == 8.0
    assert warning is None


def test_load_plausibility_pct_invalid_defaults_with_warning(tmp_path: Path) -> None:
    path = tmp_path / "sheet_config.csv"
    write_snapshot(path, [], {"umbral_plausibilidad_pct": "-2"}, "indicators_config", "ajustes")
    pct, warning = load_plausibility_pct(path)
    assert pct == DEFAULT_PLAUSIBILITY_PCT
    assert warning is not None
    assert "invalid umbral_plausibilidad_pct" in warning


def test_load_plausibility_pct_missing_file(tmp_path: Path) -> None:
    pct, warning = load_plausibility_pct(tmp_path / "nope.csv")
    assert pct == DEFAULT_PLAUSIBILITY_PCT
    assert warning is not None
    assert "not found" in warning
