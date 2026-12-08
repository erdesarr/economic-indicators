"""Relative plausibility guard: last-ok band, bootstrap range and drift warning."""

from __future__ import annotations

import csv
from pathlib import Path

DEFAULT_PLAUSIBILITY_PCT = 5.0
DRIFT_WARNING_PCT = 25.0
DRIFT_REFERENCE_DAYS = 30


def relative_change_pct(value: float, reference: float) -> float:
    """Absolute percentage change of ``value`` versus ``reference``."""

    if reference == 0:
        return 0.0 if value == 0 else float("inf")
    return abs(value - reference) / abs(reference) * 100.0


def within_relative_band(
    value: float, reference: float, pct: float = DEFAULT_PLAUSIBILITY_PCT
) -> bool:
    """True when the relative change is inside the allowed band (inclusive)."""

    return relative_change_pct(value, reference) <= pct


def load_plausibility_pct(path: Path | str) -> tuple[float, str | None]:
    """Read ``umbral_plausibilidad_pct`` from the sheet snapshot.

    Returns ``(pct, warning)``. A missing/invalid value falls back to the
    default 5 with a warning; the ETL must never crash because of this setting.
    """

    snapshot = Path(path)
    if not snapshot.exists():
        return (
            DEFAULT_PLAUSIBILITY_PCT,
            f"plausibility snapshot not found at {snapshot}; using default "
            f"{DEFAULT_PLAUSIBILITY_PCT:g}",
        )
    settings: dict[str, str] = {}
    with snapshot.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "clave" not in reader.fieldnames:
            return (
                DEFAULT_PLAUSIBILITY_PCT,
                f"plausibility snapshot {snapshot} has no settings rows; using default "
                f"{DEFAULT_PLAUSIBILITY_PCT:g}",
            )
        for record in reader:
            key = (record.get("clave") or "").strip()
            if key:
                settings[key] = (record.get("valor") or "").strip()

    raw = settings.get("umbral_plausibilidad_pct")
    if not raw:
        return (
            DEFAULT_PLAUSIBILITY_PCT,
            "umbral_plausibilidad_pct missing in sheet snapshot; using default "
            f"{DEFAULT_PLAUSIBILITY_PCT:g}",
        )
    try:
        pct = float(raw)
    except ValueError:
        return (
            DEFAULT_PLAUSIBILITY_PCT,
            f"invalid umbral_plausibilidad_pct {raw!r}; using default {DEFAULT_PLAUSIBILITY_PCT:g}",
        )
    if pct <= 0:
        return (
            DEFAULT_PLAUSIBILITY_PCT,
            f"invalid umbral_plausibilidad_pct {raw!r} (must be > 0); using default "
            f"{DEFAULT_PLAUSIBILITY_PCT:g}",
        )
    return pct, None
