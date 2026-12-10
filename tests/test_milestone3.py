"""Milestone 3 tests: query console, 5-series fixture, CRC32 block verification, and CSV export."""

from __future__ import annotations

from collections.abc import Iterator
import csv
from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from vintage_tsdb.codec import BLOCK_HEADER_SIZE
from vintage_tsdb.engine import VintageTSDB
from vintage_tsdb.fixtures_loader import default_fixtures_path, seed_database
from vintage_tsdb.query import (
    execute_console_query,
    format_query_csv,
    format_triangle_csv,
    parse_console_query,
)
from vintage_tsdb.server import create_server


@pytest.fixture()
def live_server_with_db(tmp_path: Path) -> Iterator[tuple[str, VintageTSDB]]:
    db_path = tmp_path / "m3_server.vts"
    with VintageTSDB(db_path) as db:
        seed_database(db)
        server = create_server(db, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}", db
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _get_json(url: str) -> tuple[int, dict]:
    with urlopen(url) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _get_text(url: str) -> tuple[int, str, str]:
    with urlopen(url) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")


def test_console_query_parsing() -> None:
    q = parse_console_query("series=GDP asof=2023-06-30 agg=yoy_pct window=4")
    assert q.series == "GDP"
    assert q.as_of_ts == datetime(2023, 6, 30, 23, 59, 59, 999999, tzinfo=timezone.utc)
    assert q.agg == "yoy_pct"
    assert q.window == 4
    assert q.start_date is None
    assert q.end_date is None

    q2 = parse_console_query(
        "series=US_PAYROLLS asof=2024-06-15T12:00:00Z start=2024-01-01 end=2024-05-01 agg=mean window=3 min_periods=2"
    )
    assert q2.series == "US_PAYROLLS"
    assert q2.as_of_ts == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
    assert q2.start_date == date(2024, 1, 1)
    assert q2.end_date == date(2024, 5, 1)
    assert q2.agg == "mean"
    assert q2.window == 3
    assert q2.min_periods == 2

    for bad in [
        "",
        "   ",
        "asof=2023-06-30",
        "series=GDP unknown=1",
        "series=GDP window=4",
        "series=GDP agg=count window=2",
        "series=GDP agg=mean window=0",
        "series=GDP agg=median",
        "series=GDP start=2025-01-01 end=2024-01-01",
        "series=GDP asof=not-a-date",
        "series=GDP series=CPI",
        "broken_token",
    ]:
        with pytest.raises(ValueError):
            parse_console_query(bad)


def test_all_five_series_load_with_revisions(tmp_path: Path) -> None:
    db_path = tmp_path / "five_series.vts"
    with VintageTSDB(db_path) as db:
        inserted = seed_database(db, default_fixtures_path())
        assert inserted == 364

        summaries = {s.series_id: s for s in db.list_series()}
        expected = {
            "US_REAL_GDP_QOQ",
            "US_CPI_YOY",
            "US_UNRATE",
            "US_PAYROLLS",
            "US_POLICY_RATE",
        }
        assert set(summaries) == expected

        assert summaries["US_PAYROLLS"].observation_count == 24
        assert summaries["US_PAYROLLS"].revision_count == 96
        assert summaries["US_POLICY_RATE"].observation_count == 24
        assert summaries["US_POLICY_RATE"].revision_count == 38

        # Payrolls has realistic multi-stage revisions
        payrolls_revs = db.query_revisions("US_PAYROLLS", "2024-01-01")
        assert len(payrolls_revs) == 4
        assert payrolls_revs[0][1] == pytest.approx(256.0)

        # Policy rate is mostly stable with sparse revisions
        pr_unrevised = db.query_revisions("US_POLICY_RATE", "2024-03-01")
        assert len(pr_unrevised) == 1
        assert pr_unrevised[0][1] == pytest.approx(5.33)

        # Alias execution across all 5 series
        for alias, canonical in [
            ("GDP", "US_REAL_GDP_QOQ"),
            ("CPI", "US_CPI_YOY"),
            ("UNRATE", "US_UNRATE"),
            ("PAYROLLS", "US_PAYROLLS"),
            ("POLICY_RATE", "US_POLICY_RATE"),
        ]:
            res = execute_console_query(db, f"series={alias}")
            assert res["series_id"] == canonical
            assert res["point_count"] > 0

        # Prompt example query executes and produces non-null YoY point
        gdp_yoy = execute_console_query(
            db, "series=GDP asof=2023-06-30 agg=yoy_pct window=4"
        )
        assert gdp_yoy["series_id"] == "US_REAL_GDP_QOQ"
        assert gdp_yoy["mode"] == "rolling"
        assert gdp_yoy["point_count"] == 5
        assert gdp_yoy["points"][0]["value"] is None
        assert gdp_yoy["points"][4]["value"] is not None


def test_verify_blocks_detects_corrupted_block(tmp_path: Path) -> None:
    db_path = tmp_path / "integrity.vts"
    with VintageTSDB(db_path) as db:
        seed_database(db, default_fixtures_path())

        clean = db.verify_blocks()
        assert clean.status == "VERIFIED"
        assert clean.total_blocks == 5
        assert clean.passed_blocks == 5
        assert clean.failed_blocks == 0
        assert clean.total_records == 364
        assert all(b.status == "PASS" for b in clean.blocks)

        # Deliberately corrupt one payload byte inside block #1 (leaving header intact)
        target_block = clean.blocks[1]
        raw = bytearray(db.blocks_path.read_bytes())
        corrupt_pos = target_block.offset + BLOCK_HEADER_SIZE + 2
        raw[corrupt_pos] ^= 0xFF
        db.blocks_path.write_bytes(bytes(raw))

        corrupted = db.verify_blocks()
        assert corrupted.status == "CORRUPTED"
        assert corrupted.total_blocks == 5
        assert corrupted.passed_blocks == 4
        assert corrupted.failed_blocks == 1
        assert corrupted.blocks[1].status == "FAIL"
        assert corrupted.blocks[1].error is not None
        assert "CRC32 mismatch" in corrupted.blocks[1].error
        assert [b.status for b in corrupted.blocks] == [
            "PASS",
            "FAIL",
            "PASS",
            "PASS",
            "PASS",
        ]


def test_csv_formatters_and_http_endpoints(
    live_server_with_db: tuple[str, VintageTSDB],
) -> None:
    base_url, db = live_server_with_db

    # 1. GET /api/query
    q = "series=GDP asof=2023-06-30 agg=yoy_pct window=4"
    status, payload = _get_json(f"{base_url}/api/query?q={quote(q)}")
    assert status == 200
    assert payload["series_id"] == "US_REAL_GDP_QOQ"
    assert payload["point_count"] == 5

    # 2. GET /api/export/query.csv matches format_query_csv
    status, ctype, csv_body = _get_text(f"{base_url}/api/export/query.csv?q={quote(q)}")
    assert status == 200
    assert "text/csv" in ctype
    assert csv_body == format_query_csv(payload)
    rows = list(csv.reader(io.StringIO(csv_body)))
    assert rows[0] == ["series_id", "obs_date", "vintage_ts", "raw_value", "agg", "value"]
    assert len(rows) == 6
    assert rows[1][0] == "US_REAL_GDP_QOQ"
    assert rows[1][1] == "2022-01-01"
    assert rows[1][4] == "yoy_pct"
    assert rows[1][5] == ""
    assert rows[5][1] == "2023-01-01"
    assert float(rows[5][5]) == pytest.approx(payload["points"][4]["value"])

    # 3. GET /api/export/triangle.csv matches format_triangle_csv
    status, ctype, tri_csv = _get_text(
        f"{base_url}/api/export/triangle.csv?series_id=US_REAL_GDP_QOQ"
        "&start_date=2022-01-01&end_date=2022-07-01"
    )
    assert status == 200
    assert "text/csv" in ctype
    expected_tri = db.build_revision_triangle(
        "US_REAL_GDP_QOQ", start_date="2022-01-01", end_date="2022-07-01"
    )
    assert tri_csv == format_triangle_csv(expected_tri)
    tri_rows = list(csv.reader(io.StringIO(tri_csv)))
    assert tri_rows[0][0] == "obs_date"
    assert len(tri_rows) == 4
    assert [r[0] for r in tri_rows[1:]] == ["2022-01-01", "2022-04-01", "2022-07-01"]
    assert float(tri_rows[1][1]) == pytest.approx(-1.4)
    assert tri_rows[2][1] == ""

    # 4. GET /api/verify clean and after deliberate corruption
    status, verify_ok = _get_json(f"{base_url}/api/verify")
    assert status == 200
    assert verify_ok["status"] == "VERIFIED"
    assert verify_ok["passed_blocks"] == 5
    assert verify_ok["failed_blocks"] == 0

    raw = bytearray(db.blocks_path.read_bytes())
    raw[verify_ok["blocks"][0]["offset"] + BLOCK_HEADER_SIZE + 1] ^= 0xAA
    db.blocks_path.write_bytes(bytes(raw))

    status, verify_bad = _get_json(f"{base_url}/api/verify")
    assert status == 200
    assert verify_bad["status"] == "CORRUPTED"
    assert verify_bad["passed_blocks"] == 4
    assert verify_bad["failed_blocks"] == 1

    # 5. Bad query returns 400
    with pytest.raises(HTTPError) as exc_info:
        urlopen(f"{base_url}/api/query?q={quote('series=GDP agg=bogus')}")
    assert exc_info.value.code == 400

    # 6. UI contains new M3 controls without external URLs
    status, _, html = _get_text(f"{base_url}/")
    assert status == 200
    assert 'id="console-query-input"' in html
    assert 'id="console-chart"' in html
    assert 'id="console-results-table"' in html
    assert 'id="btn-export-query-csv"' in html
    assert 'id="btn-export-triangle-csv"' in html
    assert 'id="btn-verify-blocks"' in html
    assert "https://" not in html
    assert "cdn." not in html.lower()
