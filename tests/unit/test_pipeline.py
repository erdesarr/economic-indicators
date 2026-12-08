"""Pipeline tests: persistence, forward-fill, stale detection, exit codes."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import pytest

from etl.alerts import build_run_body
from etl.models import (
    AppConfig,
    IndicatorConfig,
    Settings,
    SourceConfig,
    SourceResult,
)
from etl.pipeline import PipelineDeps, report_to_dict, run_etl
from etl.storage import connect, indicator_id
from tests.conftest import live_values


class FakeAdapter:
    name = "fake"

    def __init__(
        self,
        values: dict[str, float],
        errors: dict[str, str] | None = None,
        source_dates: dict[str, date] | None = None,
    ) -> None:
        self.values = values
        self.errors = errors or {}
        self.source_dates = source_dates or {}

    def fetch(
        self,
        indicators: Sequence[IndicatorConfig],
        source: SourceConfig,
        settings: Settings,
        client: object,
    ) -> dict[str, SourceResult]:
        results: dict[str, SourceResult] = {}
        for indicator in indicators:
            if indicator.slug in self.errors:
                results[indicator.slug] = SourceResult(
                    slug=indicator.slug, error=self.errors[indicator.slug]
                )
                continue
            results[indicator.slug] = SourceResult(
                slug=indicator.slug,
                value=self.values.get(indicator.slug, 100.0),
                raw_text=f"{self.values.get(indicator.slug, 100.0)}",
                unit_as_published="unidad",
                raw_label=indicator.visible_label,
                source_date=self.source_dates.get(indicator.slug),
            )
        return results


def make_deps(
    config: AppConfig,
    values: dict[str, float],
    errors: dict[str, str] | None = None,
    source_dates: dict[str, date] | None = None,
) -> PipelineDeps:
    adapter = FakeAdapter(values, errors, source_dates)
    return PipelineDeps(adapters=dict.fromkeys(config.sources, adapter))


def test_full_run_persists_all_ok(tmp_path: Path, config: AppConfig) -> None:
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    deps = make_deps(config, values)
    report = run_etl(config, deps=deps, run_date=date(2026, 10, 8), db_path=str(tmp_path / "t.db"))
    assert report.ok_count == len(config.indicators)
    assert report.exit_code == 0
    assert report.failures_detail == []
    conn = connect(tmp_path / "t.db")
    try:
        rows = conn.execute("SELECT COUNT(*) AS n FROM reading WHERE status = 'ok'").fetchone()
        assert rows["n"] == len(config.indicators)
    finally:
        conn.close()


def test_forward_fill_on_failure(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0

    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    failing = make_deps(config, values, errors={"euro": "timeout"})
    report = run_etl(config, deps=failing, run_date=date(2026, 10, 9), db_path=db)
    assert len(report.failures) == 1
    assert report.failures[0].slug == "euro"
    assert len(report.failures_detail) == 1
    assert report.failures_detail[0].status == "forward_filled"

    conn = connect(db)
    try:
        iid = indicator_id(conn, "euro")
        row = conn.execute(
            "SELECT * FROM reading WHERE indicator_id = ? AND date = ?",
            (iid, "2026-10-09"),
        ).fetchone()
        assert row["status"] == "forward_filled"
        assert row["value"] == pytest.approx(values["euro"])
        assert row["reason"] == "timeout"
        assert row["base_gap"] == 1
    finally:
        conn.close()


def test_out_of_range_is_forward_filled(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    bad_values = dict(values)
    bad_values["uvr"] = 99999.0
    report = run_etl(
        config,
        deps=make_deps(config, bad_values),
        run_date=date(2026, 10, 9),
        db_path=db,
    )
    assert any(r.slug == "uvr" and r.status == "forward_filled" for r in report.results)
    assert any(item.slug == "uvr" for item in report.failures_detail)


@pytest.mark.parametrize(
    ("base", "factor", "expected_status"),
    [
        (3900.0, 1.025, "ok"),  # +2.5% and above the old absolute max 3968
        (3800.0, 1.049, "ok"),  # +4.9% and above the old absolute max 3968
        (3700.0, 1.051, "forward_filled"),  # +5.1% inside the old absolute range
        (3625.0, 10.0, "forward_filled"),  # 10x
        (3625.0, 0.5, "forward_filled"),  # -50%
    ],
)
def test_relative_plausibility_band(
    tmp_path: Path, config: AppConfig, base: float, factor: float, expected_status: str
) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    values["euro"] = base
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    current = dict(values)
    current["euro"] = base * factor
    report = run_etl(
        config,
        deps=make_deps(config, current),
        run_date=date(2026, 10, 9),
        db_path=db,
        plausibility_pct=5.0,
    )
    euro = next(result for result in report.results if result.slug == "euro")
    assert euro.status == expected_status
    if expected_status == "forward_filled":
        item = next(item for item in report.failures_detail if item.slug == "euro")
        assert item.expected is False  # euro is a full-day window -> /fail
        assert "relative plausibility band" in (item.error or "")


def test_no_history_uses_bootstrap_range(tmp_path: Path, config: AppConfig) -> None:
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    values["euro"] = 3247.0  # euro plausible_range min
    db = str(tmp_path / "ok.db")
    report = run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)
    euro = next(result for result in report.results if result.slug == "euro")
    assert euro.status == "ok"

    outside = dict(values)
    outside["euro"] = 3246.0
    report = run_etl(
        config,
        deps=make_deps(config, outside),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "bad.db"),
    )
    euro = next(result for result in report.results if result.slug == "euro")
    assert euro.status == "failed"  # no previous reading -> no forward-fill
    assert "bootstrap plausible_range" in (euro.error or "")


def test_plausibility_pct_8_accepts_6_percent(tmp_path: Path, config: AppConfig) -> None:
    base = 3700.0
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    values["euro"] = base
    run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
    )
    current = dict(values)
    current["euro"] = base * 1.06
    accepted = run_etl(
        config,
        deps=make_deps(config, current),
        run_date=date(2026, 10, 9),
        db_path=str(tmp_path / "t.db"),
        plausibility_pct=8.0,
    )
    euro = next(result for result in accepted.results if result.slug == "euro")
    assert euro.status == "ok"


def test_plausibility_pct_5_rejects_6_percent(tmp_path: Path, config: AppConfig) -> None:
    base = 3700.0
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    values["euro"] = base
    run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
    )
    current = dict(values)
    current["euro"] = base * 1.06
    rejected = run_etl(
        config,
        deps=make_deps(config, current),
        run_date=date(2026, 10, 9),
        db_path=str(tmp_path / "t.db"),
        plausibility_pct=5.0,
    )
    euro = next(result for result in rejected.results if result.slug == "euro")
    assert euro.status == "forward_filled"


def test_30_day_drift_warning_does_not_block(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    values["euro"] = 3300.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 9, 9), db_path=db)

    values["euro"] = 4125.0  # +25% vs the 30-day reference; P=100 for the seed
    run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 8),
        db_path=db,
        plausibility_pct=100.0,
    )

    values["euro"] = 4290.0  # +4% vs yesterday (accepted); +30% vs 30d (warn)
    report = run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 9),
        db_path=db,
        plausibility_pct=5.0,
    )
    euro = next(result for result in report.results if result.slug == "euro")
    assert euro.status == "ok"
    assert report.failures_detail == []
    drill = [item for item in report.drift_detail if item.slug == "euro"]
    assert len(drill) == 1
    assert "deriva acumulada" in drill[0].error
    assert "revisar parse lento" in drill[0].error
    payload = report_to_dict(report)
    assert payload["drift_warnings"][0]["slug"] == "euro"
    body = build_run_body(payload)
    assert "deriva acumulada" in body
    assert "revisar parse lento" in body


def test_all_failures_without_previous_exits_1(tmp_path: Path, config: AppConfig) -> None:
    errors = {indicator.slug: "boom" for indicator in config.indicators}
    report = run_etl(
        config,
        deps=make_deps(config, {}, errors=errors),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
    )
    assert report.exit_code == 1
    assert all(r.status == "failed" for r in report.results)
    assert all("sin histórico para forward-fill" in (r.error or "") for r in report.results)


def test_stale_source_date_warning(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(
        config,
        deps=make_deps(config, values, source_dates={"uvr": date(2026, 10, 6)}),
        run_date=date(2026, 10, 8),
        db_path=db,
    )

    report = run_etl(
        config,
        deps=make_deps(config, values, source_dates={"uvr": date(2026, 10, 6)}),
        run_date=date(2026, 10, 9),
        db_path=db,
    )
    stale = [r for r in report.results if r.stale_warning]
    assert [r.slug for r in stale] == ["uvr"]
    assert [item.slug for item in report.stale_detail] == ["uvr"]


def test_manana_missing_block_forward_fills(tmp_path: Path, config: AppConfig) -> None:
    """Simulates a page without the 'DÓLAR OFICIAL MAÑANA' block."""

    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    missing = make_deps(config, values, errors={"dolar_oficial_manana": "label not found in page"})
    report = run_etl(config, deps=missing, run_date=date(2026, 10, 9), db_path=db)
    assert any(
        r.slug == "dolar_oficial_manana" and r.status == "forward_filled" for r in report.results
    )
    conn = connect(db)
    try:
        iid = indicator_id(conn, "dolar_oficial_manana")
        row = conn.execute(
            "SELECT * FROM reading WHERE indicator_id = ? AND date = ?",
            (iid, "2026-10-09"),
        ).fetchone()
        assert row["status"] == "forward_filled"
        assert row["value"] == pytest.approx(3250.0)
    finally:
        conn.close()


def test_manana_ff_outside_window_is_expected(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    missing = make_deps(config, values, errors={"dolar_oficial_manana": "label not found"})
    report = run_etl(
        config,
        deps=missing,
        run_date=date(2026, 10, 9),
        db_path=db,
        run_at=datetime.fromisoformat("2026-10-09T10:00:00-05:00"),
    )
    assert len(report.failures_detail) == 1
    item = report.failures_detail[0]
    assert item.slug == "dolar_oficial_manana"
    assert item.expected is True
    assert item.publication_window == "15:00-20:00"

    payload = report_to_dict(report)
    assert payload["run_at"].startswith("2026-10-09T10:00")
    assert payload["failures"][0]["expected"] is True
    assert payload["failures"][0]["publication_window"] == "15:00-20:00"


def test_manana_ff_inside_window_is_unexpected(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    missing = make_deps(config, values, errors={"dolar_oficial_manana": "label not found"})
    report = run_etl(
        config,
        deps=missing,
        run_date=date(2026, 10, 9),
        db_path=db,
        run_at=datetime.fromisoformat("2026-10-09T16:00:00-05:00"),
    )
    assert report.failures_detail[0].expected is False


def test_forced_failure_test_aid_applies_window_policy(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    report = run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 9),
        db_path=db,
        run_at=datetime.fromisoformat("2026-10-09T16:00:00-05:00"),
        forced_failures={"dolar_oficial_manana"},
    )
    assert len(report.failures_detail) == 1
    assert report.failures_detail[0].slug == "dolar_oficial_manana"
    assert report.failures_detail[0].expected is False
    assert "test aid" in (report.failures_detail[0].error or "")


def test_source_down_inside_window_is_unexpected(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    failing = make_deps(config, values, errors={"euro": "timeout"})
    report = run_etl(
        config,
        deps=failing,
        run_date=date(2026, 10, 9),
        db_path=db,
        run_at=datetime.fromisoformat("2026-10-09T16:00:00-05:00"),
    )
    assert len(report.failures_detail) == 1
    assert report.failures_detail[0].slug == "euro"
    assert report.failures_detail[0].expected is False


def test_prune_runs_on_successful_run(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    report = run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)
    assert report.pruned_rows == 0

    conn = connect(db)
    try:
        iid = indicator_id(conn, "uvr")
        conn.execute(
            "INSERT INTO reading (indicator_id, date, value, status, base_gap, created_at, run_id) "
            "VALUES (?, '2026-01-01', 1.0, 'ok', 0, 'x', 'old')",
            (iid,),
        )
        conn.commit()
    finally:
        conn.close()

    report2 = run_etl(
        config, deps=make_deps(config, values), run_date=date(2026, 10, 9), db_path=db
    )
    assert report2.pruned_rows == 1


def test_variation_between_consecutive_runs(tmp_path: Path, config: AppConfig) -> None:
    db = str(tmp_path / "t.db")
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    run_etl(config, deps=make_deps(config, values), run_date=date(2026, 10, 8), db_path=db)

    changed = dict(values)
    changed["uvr"] = values["uvr"] * 1.04
    run_etl(config, deps=make_deps(config, changed), run_date=date(2026, 10, 9), db_path=db)

    conn = connect(db)
    try:
        iid = indicator_id(conn, "uvr")
        row = conn.execute(
            "SELECT * FROM reading WHERE indicator_id = ? AND date = '2026-10-09'", (iid,)
        ).fetchone()
        assert row["base_gap"] == 0
    finally:
        conn.close()


def test_run_report_failures_property(tmp_path: Path, config: AppConfig) -> None:
    errors = {i.slug: "x" for i in config.indicators}
    report = run_etl(
        config,
        deps=make_deps(config, {}, errors=errors),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
    )
    assert len(report.failures) == len(config.indicators)
    assert isinstance(connect(str(tmp_path / "t.db")), sqlite3.Connection)


def test_report_to_dict_shape(tmp_path: Path, config: AppConfig) -> None:
    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    report = run_etl(
        config,
        deps=make_deps(config, values, errors={"euro": "timeout"}),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
    )
    payload = report_to_dict(report)
    assert payload["ok"] == 17
    assert payload["run_date"] == "2026-10-08"
    failures = payload["failures"]
    assert isinstance(failures, list)
    assert len(failures) == 1
    assert failures[0]["slug"] == "euro"
    assert failures[0]["forward_filled_value"] is None  # no previous reading
    assert "results" in payload


def test_source_exception_is_contained(tmp_path: Path, config: AppConfig) -> None:
    class Exploding:
        name = "boom"

        def fetch(self, indicators, source, settings, client):  # type: ignore[no-untyped-def]
            raise RuntimeError("kaboom")

    deps = PipelineDeps(adapters=dict.fromkeys(config.sources, Exploding()))
    report = run_etl(config, deps=deps, run_date=date(2026, 10, 8), db_path=str(tmp_path / "t.db"))
    assert report.exit_code == 1
    assert all("source failure" in (r.error or "") for r in report.results)


def test_format_report_contains_run_id(tmp_path: Path, config: AppConfig) -> None:
    from etl.pipeline import format_report

    values = live_values(config)
    values["dolar_oficial_manana"] = 3250.0
    report = run_etl(
        config,
        deps=make_deps(config, values),
        run_date=date(2026, 10, 8),
        db_path=str(tmp_path / "t.db"),
        run_id="fixed-run-id",
    )
    text = format_report(report)
    assert "fixed-run-id" in text
    assert "ok=18" in text


def test_local_run_date_handles_naive_datetime() -> None:
    from datetime import datetime

    from etl.models import Settings
    from etl.pipeline import local_run_date

    settings = Settings(
        timezone="America/Bogota",
        history_days=31,
        database="x",
        max_gap_days=7,
        politeness_seconds=0.0,
        request_timeout=5,
        artifacts_dir="a",
        user_agents=("ua",),
    )
    assert local_run_date(settings, datetime(2026, 10, 8, 12, 0)).isoformat() == "2026-10-08"


def test_make_run_id_unique() -> None:
    from etl.pipeline import make_run_id

    assert make_run_id() != make_run_id()
