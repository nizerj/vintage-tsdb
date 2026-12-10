"""Unit and integration tests for the VintageTSDB storage engine."""

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from vintage_tsdb.codec import CodecError
from vintage_tsdb.engine import VintageTSDB
from vintage_tsdb.fixtures_loader import default_fixtures_path, seed_database


def test_persistence_across_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "test.vts"
    with VintageTSDB(db_path) as db:
        db.append("GDP", "2024-01-01", "2024-04-25T12:30:00Z", 1.6)
        db.append("GDP", "2024-04-01", "2024-07-25T12:30:00Z", 2.8)
        db.append("GDP", "2024-01-01", "2024-05-30T12:30:00Z", 1.3)

    with VintageTSDB(db_path) as reopened:
        snap = reopened.query_as_of("GDP", "2024-08-01T00:00:00Z")
        assert snap == [
            (date(2024, 1, 1), 1.3, datetime(2024, 5, 30, 12, 30, tzinfo=timezone.utc)),
            (date(2024, 4, 1), 2.8, datetime(2024, 7, 25, 12, 30, tzinfo=timezone.utc)),
        ]
        revs = reopened.query_revisions("GDP", "2024-01-01")
        assert revs == [
            (datetime(2024, 4, 25, 12, 30, tzinfo=timezone.utc), 1.6),
            (datetime(2024, 5, 30, 12, 30, tzinfo=timezone.utc), 1.3),
        ]


def test_bitemporal_as_of_and_same_timestamp_tie_breaking(tmp_path: Path) -> None:
    db_path = tmp_path / "revisions.vts"
    with VintageTSDB(db_path) as db:
        db.append_batch(
            [
                ("CPI", "2024-01-01", "2024-02-13T13:30:00Z", 3.1),
                ("CPI", "2024-02-01", "2024-03-12T13:30:00Z", 3.2),
                # Same-timestamp correction for 2024-01-01: later append must win
                ("CPI", "2024-01-01", "2024-03-12T13:30:00Z", 3.15),
                ("CPI", "2024-01-01", "2024-03-12T13:30:00Z", 3.18),
                # Future annual benchmark
                ("CPI", "2024-01-01", "2025-02-12T13:30:00Z", 3.22),
            ]
        )

        assert db.query_as_of("CPI", "2024-02-01T00:00:00Z") == []
        assert db.query_as_of("CPI", "2024-02-13T13:30:00Z") == [
            (date(2024, 1, 1), 3.1, datetime(2024, 2, 13, 13, 30, tzinfo=timezone.utc))
        ]
        assert db.query_as_of("CPI", "2024-03-12T13:30:00Z") == [
            (date(2024, 1, 1), 3.18, datetime(2024, 3, 12, 13, 30, tzinfo=timezone.utc)),
            (date(2024, 2, 1), 3.2, datetime(2024, 3, 12, 13, 30, tzinfo=timezone.utc)),
        ]
        assert db.query_as_of("CPI", "2026-01-01T00:00:00Z") == [
            (date(2024, 1, 1), 3.22, datetime(2025, 2, 12, 13, 30, tzinfo=timezone.utc)),
            (date(2024, 2, 1), 3.2, datetime(2024, 3, 12, 13, 30, tzinfo=timezone.utc)),
        ]


def test_date_range_filtering_and_aggregations(tmp_path: Path) -> None:
    db_path = tmp_path / "agg.vts"
    with VintageTSDB(db_path) as db:
        db.append_batch(
            [
                ("UNRATE", "2024-01-01", "2024-02-02T13:30:00Z", 3.7),
                ("UNRATE", "2024-02-01", "2024-03-08T13:30:00Z", 3.9),
                ("UNRATE", "2024-03-01", "2024-04-05T13:30:00Z", 3.8),
                ("UNRATE", "2024-04-01", "2024-05-03T13:30:00Z", 4.1),
                # Revision to Feb after April
                ("UNRATE", "2024-02-01", "2024-06-01T13:30:00Z", 4.0),
            ]
        )

        # Filtered range [2024-02-01, 2024-04-01] as of May 2024: [3.9, 3.8, 4.1]
        as_of_may = "2024-05-15T00:00:00Z"
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "count") == 3
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "sum") == pytest.approx(11.8)
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "mean") == pytest.approx(11.8 / 3)
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "min") == pytest.approx(3.8)
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "max") == pytest.approx(4.1)
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "first") == pytest.approx(3.9)
        assert db.aggregate_range("UNRATE", as_of_may, "2024-02-01", "2024-04-01", "last") == pytest.approx(4.1)

        # Empty queries
        assert db.query_as_of("MISSING", as_of_may) == []
        assert db.query_as_of("UNRATE", as_of_may, "2024-05-01", "2024-01-01") == []
        assert db.query_revisions("MISSING", "2024-01-01") == []
        assert db.aggregate_range("MISSING", as_of_may, "2024-01-01", "2024-12-31", "count") == 0
        assert db.aggregate_range("MISSING", as_of_may, "2024-01-01", "2024-12-31", "mean") is None

        with pytest.raises(ValueError, match="Unsupported aggregation"):
            db.aggregate_range("UNRATE", as_of_may, "2024-01-01", "2024-12-31", "median")


def test_corrupt_log_handling_and_closed_db_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt.vts"
    with VintageTSDB(db_path) as db:
        db.append("S1", "2024-01-01", "2024-02-01T00:00:00Z", 10.0)
        db.append("S1", "2024-02-01", "2024-03-01T00:00:00Z", 20.0)

    with pytest.raises(RuntimeError, match="not open"):
        db.query_as_of("S1", "2024-04-01T00:00:00Z")

    # Truncate trailing 5 bytes to simulate torn write
    raw = db_path.read_bytes()
    db_path.write_bytes(raw[:-5])

    with pytest.raises(CodecError):
        VintageTSDB(db_path).open(strict=True)

    with VintageTSDB(db_path).open(strict=False) as recovered:
        rows = recovered.query_as_of("S1", "2024-04-01T00:00:00Z")
        assert len(rows) == 1
        assert rows[0][1] == 10.0


def test_macro_fixtures_seed_and_series_metadata(tmp_path: Path) -> None:
    fixtures_path = default_fixtures_path()
    assert fixtures_path.exists()

    db_path = tmp_path / "macro.vts"
    with VintageTSDB(db_path) as db:
        inserted = seed_database(db, fixtures_path)
        assert inserted == 364

        summaries = {s.series_id: s for s in db.list_series()}
        assert set(summaries) == {
            "US_CPI_YOY",
            "US_PAYROLLS",
            "US_POLICY_RATE",
            "US_REAL_GDP_QOQ",
            "US_UNRATE",
        }

        gdp = summaries["US_REAL_GDP_QOQ"]
        assert gdp.observation_count == 16
        assert gdp.revision_count == 62
        assert gdp.min_obs_date == date(2022, 1, 1)
        assert gdp.max_obs_date == date(2025, 10, 1)

        revs = db.query_revisions("US_REAL_GDP_QOQ", "2022-01-01")
        assert len(revs) == 4
        assert revs[0][1] == pytest.approx(-1.4)

        # Verify AS OF mid-2022 only sees early quarters and pre-benchmark values
        snap_mid_2022 = db.query_as_of("US_REAL_GDP_QOQ", "2022-08-01T00:00:00Z")
        assert [r[0] for r in snap_mid_2022] == [date(2022, 1, 1), date(2022, 4, 1)]
        assert snap_mid_2022[1][1] == pytest.approx(-0.6)
