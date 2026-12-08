"""Markdown summary builder tests (Healthchecks ping bodies)."""

from __future__ import annotations

from etl.alerts import FailureItem, build_failure_table_markdown, build_run_body


def failure() -> FailureItem:
    return FailureItem(
        slug="euro",
        source="larepublica_main",
        error="timeout | after retries",
        forward_filled_value=3625.6,
        status="forward_filled",
    )


def test_failure_table_markdown() -> None:
    table = build_failure_table_markdown([failure()])
    lines = table.splitlines()
    assert lines[0] == "| Indicador | Fuente | Error | Valor forward-fill | Status |"
    assert lines[1] == "|---|---|---|---|---|"
    assert lines[2].startswith("| euro | larepublica_main | timeout \\| after retries |")
    assert "3625.6" in lines[2]
    assert lines[2].endswith("| forward_filled |")


def test_failure_table_null_value() -> None:
    item = FailureItem(
        slug="manana",
        source="larepublica_main",
        error="label not found",
        forward_filled_value=None,
        status="failed",
    )
    assert "| — |" in build_failure_table_markdown([item])


def test_run_body_with_failures() -> None:
    body = build_run_body(
        {
            "run_id": "r1",
            "run_date": "2026-10-08",
            "ok": 17,
            "pruned_rows": 2,
            "failures": [failure().__dict__],
            "stale_warnings": [],
        }
    )
    assert "run_id=r1 date=2026-10-08" in body
    assert "ok=17 failures=1 expected=0 stale=0 pruned=2" in body
    assert "**Fallos (forward-fill inesperado dentro de la ventana):**" in body


def test_run_body_expected_forward_fill_is_a_warning() -> None:
    expected = FailureItem(
        slug="dolar_oficial_manana",
        source="larepublica_main",
        error="label not found in page",
        forward_filled_value=3250.0,
        status="forward_filled",
        expected=True,
        publication_window="15:00-20:00",
    )
    body = build_run_body(
        {
            "run_id": "r3",
            "run_date": "2026-10-22",
            "ok": 17,
            "pruned_rows": 0,
            "failures": [expected.__dict__],
            "stale_warnings": [],
        }
    )
    assert "failures=0 expected=1" in body
    assert "forward-fill esperado fuera de ventana" in body
    assert "dolar_oficial_manana" in body
    assert "15:00-20:00" in body
    assert "Fallos" not in body


def test_run_body_drift_warning_is_not_a_failure() -> None:
    drift = FailureItem(
        slug="euro",
        source="larepublica_main",
        error=(
            "deriva acumulada 30.0% en 30 días para euro (ref 2026-09-09=3300); revisar parse lento"
        ),
        forward_filled_value=4290.0,
        status="drift",
    )
    body = build_run_body(
        {
            "run_id": "r-drift",
            "run_date": "2026-10-09",
            "ok": 18,
            "pruned_rows": 0,
            "failures": [],
            "stale_warnings": [],
            "drift_warnings": [drift.__dict__],
        }
    )
    assert "failures=0" in body
    assert "deriva acumulada 30.0%" in body
    assert "revisar parse lento" in body
    assert "Fallos" not in body


def test_run_body_stale_only_is_success_shaped() -> None:
    stale = FailureItem(
        slug="uvr",
        source="larepublica_main",
        error="source_date=2026-10-07",
        forward_filled_value=419.29,
        status="stale",
        stale_warning=True,
    )
    body = build_run_body(
        {
            "run_id": "r2",
            "run_date": "2026-10-08",
            "ok": 18,
            "pruned_rows": 0,
            "failures": [],
            "stale_warnings": [stale.__dict__],
        }
    )
    assert "failures=0" in body
    assert "stale=1" in body
    assert "dato stale" in body
    assert "Fallos" not in body
