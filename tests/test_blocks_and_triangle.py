"""Unit and integration tests for delta-encoded binary blocks, revision triangles, and rolling aggregates."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
import io
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from vintage_tsdb.codec import (
    BLOCK_HEADER_SIZE,
    BLOCK_MAGIC,
    CodecError,
    VintageRecord,
    decode_block,
    decode_block_with_telemetry,
    encode_block,
    encode_block_with_telemetry,
    encode_record,
    read_next_block,
)
from vintage_tsdb.engine import VintageTSDB
from vintage_tsdb.fixtures_loader import load_fixtures_json, default_fixtures_path, seed_database
from vintage_tsdb.server import create_server


@pytest.fixture()
def live_server(tmp_path: Path) -> Iterator[str]:
    db_path = tmp_path / "server_m1.vts"
    with VintageTSDB(db_path) as db:
        seed_database(db)
        server = create_server(db, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _get_json(url: str) -> tuple[int, dict]:
    with urlopen(url) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post_json(url: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_block_codec_roundtrip_and_compression_telemetry() -> None:
    fixture_records = load_fixtures_json(default_fixtures_path())
    gdp_records = [r for r in fixture_records if r.series_id == "US_REAL_GDP_QOQ"]

    block, enc_telemetry = encode_block_with_telemetry(gdp_records)
    expected_raw = sum(
        len(encode_record(r.series_id, r.obs_date, r.vintage_ts, r.value))
        for r in gdp_records
    )

    assert block.startswith(BLOCK_MAGIC)
    assert enc_telemetry.record_count == len(gdp_records)
    assert enc_telemetry.raw_bytes == expected_raw
    assert enc_telemetry.compressed_bytes == len(block)
    assert enc_telemetry.compressed_bytes < enc_telemetry.raw_bytes
    assert enc_telemetry.compression_ratio > 1.5
    assert enc_telemetry.bytes_per_record == pytest.approx(len(block) / len(gdp_records))

    decoded, dec_telemetry = decode_block_with_telemetry(block)
    assert decoded == gdp_records
    assert dec_telemetry == enc_telemetry


def test_block_codec_multi_series_edge_cases_and_stream() -> None:
    tz_minus_3 = timezone(timedelta(hours=-3))
    batch1 = [
        ("SERIES_A", date(1965, 1, 1), datetime(1965, 2, 1, 9, 0, tzinfo=tz_minus_3), -0.0),
        ("SERIES_A", date(1965, 2, 1), datetime(1965, 3, 1, 12, 0, tzinfo=timezone.utc), 10.25),
        ("SERIES_B_µ", date(1965, 2, 1), datetime(1965, 3, 1, 12, 0, tzinfo=timezone.utc), 10.25),
        ("SERIES_A", date(1965, 3, 1), datetime(1965, 4, 1, 12, 0, tzinfo=timezone.utc), 10.25),
    ]
    batch2 = [
        VintageRecord("SERIES_C", date(2025, 1, 1), datetime(2025, 2, 1, tzinfo=timezone.utc), 42.5),
    ]

    b1 = encode_block(batch1)
    b2 = encode_block(batch2)
    empty_block = encode_block([])
    assert decode_block(empty_block) == []

    stream = io.BytesIO(b1 + b2)
    item1 = read_next_block(stream)
    item2 = read_next_block(stream)
    eof = read_next_block(stream)

    assert item1 is not None and item1[0] == 0 and len(item1[1]) == 4
    assert item1[1][0].vintage_ts == datetime(1965, 2, 1, 12, 0, tzinfo=timezone.utc)
    assert item1[1][2].series_id == "SERIES_B_µ"
    assert item2 is not None and item2[0] == len(b1) and item2[1] == batch2
    assert eof is None


def test_block_codec_crc32_and_truncation_detection() -> None:
    records = [
        ("CPI", "2024-01-01", "2024-02-13T13:30:00Z", 3.1),
        ("CPI", "2024-02-01", "2024-03-12T13:30:00Z", 3.2),
        ("CPI", "2024-03-01", "2024-04-10T13:30:00Z", 3.5),
    ]
    block = bytearray(encode_block(records))

    # Corrupt payload byte
    bad_payload = bytearray(block)
    bad_payload[BLOCK_HEADER_SIZE + 2] ^= 0x55
    with pytest.raises(CodecError, match="CRC32 mismatch"):
        decode_block(bytes(bad_payload))

    # Corrupt header field (covered by CRC32)
    bad_header = bytearray(block)
    bad_header[10] ^= 0x01
    with pytest.raises(CodecError, match="CRC32 mismatch"):
        decode_block(bytes(bad_header))

    # Corrupt trailer CRC32
    bad_crc = bytearray(block)
    bad_crc[-1] ^= 0x80
    with pytest.raises(CodecError, match="CRC32 mismatch"):
        decode_block(bytes(bad_crc))

    # Truncated block
    for cut in (1, BLOCK_HEADER_SIZE - 1, BLOCK_HEADER_SIZE + 1, len(block) - 1):
        with pytest.raises(CodecError):
            decode_block(bytes(block[:cut]))


def test_revision_triangle_and_release_lag_stats(tmp_path: Path) -> None:
    db_path = tmp_path / "triangle.vts"
    with VintageTSDB(db_path) as db:
        db.append_batch(
            [
                # 2024-01-01: 10.0 -> 10.5 (lag 1, +30d) -> 10.2 (lag 2, +60d)
                ("IND", "2024-01-01", "2024-02-01T00:00:00Z", 10.0),
                ("IND", "2024-01-01", "2024-03-02T00:00:00Z", 10.5),
                ("IND", "2024-01-01", "2024-04-01T00:00:00Z", 10.2),
                # 2024-02-01: 20.0 -> 19.0 (lag 1, +30d), with same-ts override 19.2
                ("IND", "2024-02-01", "2024-03-02T00:00:00Z", 20.0),
                ("IND", "2024-02-01", "2024-04-01T00:00:00Z", 19.0),
                ("IND", "2024-02-01", "2024-04-01T00:00:00Z", 19.2),
                # 2024-03-01: 30.0 (unrevised)
                ("IND", "2024-03-01", "2024-04-01T00:00:00Z", 30.0),
            ]
        )

        tri = db.build_revision_triangle("IND")
        assert tri.obs_dates == [date(2024, 1, 1), date(2024, 2, 1), date(2024, 3, 1)]
        assert len(tri.vintages) == 3
        assert tri.matrix == [
            [10.0, 10.5, 10.2],
            [None, 20.0, 19.2],
            [None, None, 30.0],
        ]

        # Every column of the carried-forward triangle matches query_as_of
        for col_idx, vt in enumerate(tri.vintages):
            snap = {obs_dt: val for obs_dt, val, _ in db.query_as_of("IND", vt)}
            for row_idx, obs_dt in enumerate(tri.obs_dates):
                assert tri.matrix[row_idx][col_idx] == snap.get(obs_dt)

        sparse_tri = db.build_revision_triangle("IND", carry_forward=False)
        assert sparse_tri.matrix == [
            [10.0, 10.5, 10.2],
            [None, 20.0, 19.2],
            [None, None, 30.0],
        ]

        # Check lag stats:
        # Lag 1 samples: |10.5 - 10.0| = 0.5 (30d), |19.2 - 20.0| = 0.8 (30d)
        # Lag 2 sample:  |10.2 - 10.0| = 0.2 (60d), step |10.2 - 10.5| = 0.3
        stats = tri.release_lag_stats
        assert stats.observation_count == 3
        assert stats.revised_observation_count == 2
        assert stats.revision_count == 3
        assert stats.mean_abs_revision == pytest.approx((0.5 + 0.8 + 0.2) / 3)
        assert stats.max_abs_revision == pytest.approx(0.8)
        assert stats.mean_abs_final_revision == pytest.approx((0.2 + 0.8) / 2)
        assert stats.max_abs_final_revision == pytest.approx(0.8)
        assert len(stats.by_lag) == 2

        lag1, lag2 = stats.by_lag
        assert lag1.lag == 1 and lag1.count == 2
        assert lag1.mean_abs_revision == pytest.approx(0.65)
        assert lag1.max_abs_revision == pytest.approx(0.8)
        assert lag1.mean_lag_days == pytest.approx(30.0)
        assert lag2.lag == 2 and lag2.count == 1
        assert lag2.mean_abs_revision == pytest.approx(0.2)
        assert lag2.mean_abs_step_revision == pytest.approx(0.3)
        assert lag2.max_lag_days == pytest.approx(60.0)

        # Missing series returns empty triangle
        empty_tri = db.build_revision_triangle("MISSING")
        assert empty_tri.obs_dates == []
        assert empty_tri.vintages == []
        assert empty_tri.matrix == []
        assert empty_tri.release_lag_stats.revision_count == 0


def test_rolling_aggregates_windowed_yoy_and_qoq_ann(tmp_path: Path) -> None:
    db_path = tmp_path / "rolling.vts"
    with VintageTSDB(db_path) as db:
        db.append_batch(
            [
                ("GDP_LVL", "2023-01-01", "2024-05-01T00:00:00Z", 100.0),
                ("GDP_LVL", "2023-04-01", "2024-05-01T00:00:00Z", 102.0),
                ("GDP_LVL", "2023-07-01", "2024-05-01T00:00:00Z", 105.0),
                ("GDP_LVL", "2023-10-01", "2024-05-01T00:00:00Z", 103.0),
                ("GDP_LVL", "2024-01-01", "2024-05-01T00:00:00Z", 110.0),
                ("GDP_LVL", "2024-02-29", "2024-05-01T00:00:00Z", 120.0),
                ("GDP_LVL", "2023-02-28", "2024-05-01T00:00:00Z", 100.0),
            ]
        )

        # Test rolling mean/sum/min/max over quarterly subset
        as_of = "2024-06-01T00:00:00Z"
        mean_pts = db.rolling_aggregate(
            "GDP_LVL", as_of, agg="mean", window=2, end_date="2024-01-01"
        )
        # Sorted dates <= 2024-01-01: 2023-01-01(100), 2023-02-28(100), 2023-04-01(102), 2023-07-01(105), 2023-10-01(103), 2024-01-01(110)
        assert mean_pts[0].value is None
        assert mean_pts[1].value == pytest.approx(100.0)
        assert mean_pts[-1].value == pytest.approx((103.0 + 110.0) / 2)

        sum_pts = db.rolling_aggregate(
            "GDP_LVL", as_of, agg="sum", window=3, start_date="2023-10-01", end_date="2024-01-01"
        )
        assert [p.obs_date for p in sum_pts] == [date(2023, 10, 1), date(2024, 1, 1)]
        assert sum_pts[0].value == pytest.approx(102.0 + 105.0 + 103.0)
        assert sum_pts[1].value == pytest.approx(105.0 + 103.0 + 110.0)

        min_pts = db.rolling_aggregate(
            "GDP_LVL", as_of, agg="min", window=2, min_periods=1, end_date="2023-04-01"
        )
        assert [p.value for p in min_pts] == [100.0, 100.0, 100.0]

        max_pts = db.rolling_aggregate(
            "GDP_LVL", as_of, agg="max", window=3, end_date="2023-10-01"
        )
        assert max_pts[-1].value == pytest.approx(105.0)

        # YoY% calendar lookback: 2024-01-01 vs 2023-01-01 (+10%), 2024-02-29 vs 2023-02-28 (+20%)
        yoy_pts = db.rolling_aggregate(
            "GDP_LVL", as_of, agg="yoy_pct", start_date="2024-01-01"
        )
        assert yoy_pts[0].obs_date == date(2024, 1, 1)
        assert yoy_pts[0].value == pytest.approx(10.0)
        assert yoy_pts[1].obs_date == date(2024, 2, 29)
        assert yoy_pts[1].value == pytest.approx(20.0)

        # QoQ annualized on clean quarterly series
        db.append_batch(
            [
                ("Q_IDX", "2024-01-01", "2025-01-01T00:00:00Z", 100.0),
                ("Q_IDX", "2024-04-01", "2025-01-01T00:00:00Z", 101.0),
                ("Q_IDX", "2024-07-01", "2025-01-01T00:00:00Z", 0.0),
                ("Q_IDX", "2024-10-01", "2025-01-01T00:00:00Z", 105.0),
            ]
        )
        qoq_pts = db.rolling_aggregate("Q_IDX", "2025-02-01T00:00:00Z", agg="qoq_ann")
        assert qoq_pts[0].value is None
        assert qoq_pts[1].value == pytest.approx(((1.01 ** 4) - 1.0) * 100.0)
        assert qoq_pts[2].value == pytest.approx(-100.0)
        # Zero denominator in prior period -> None
        assert qoq_pts[3].value is None

        with pytest.raises(ValueError, match="window must be an integer >= 1"):
            db.rolling_aggregate("Q_IDX", "2025-02-01T00:00:00Z", agg="mean", window=0)
        with pytest.raises(ValueError, match="Unsupported rolling aggregation"):
            db.rolling_aggregate("Q_IDX", "2025-02-01T00:00:00Z", agg="median", window=2)


def test_http_triangle_aggregate_and_block_ingest(live_server: str) -> None:
    # 1. GET /api/triangle
    status, tri = _get_json(
        f"{live_server}/api/triangle?series_id=US_REAL_GDP_QOQ"
        "&start_date=2022-01-01&end_date=2022-07-01"
    )
    assert status == 200
    assert tri["series_id"] == "US_REAL_GDP_QOQ"
    assert tri["obs_dates"] == ["2022-01-01", "2022-04-01", "2022-07-01"]
    assert len(tri["matrix"]) == 3
    assert len(tri["matrix"][0]) == len(tri["vintages"])
    assert tri["matrix"][0][0] == pytest.approx(-1.4)
    assert tri["matrix"][0][3] == pytest.approx(-1.1)
    assert tri["matrix"][1][0] is None
    assert tri["release_lag_stats"]["observation_count"] == 3
    assert tri["release_lag_stats"]["revision_count"] > 0
    assert tri["release_lag_stats"]["max_abs_revision"] > 0.0

    status, sparse_tri = _get_json(
        f"{live_server}/api/triangle?series_id=US_REAL_GDP_QOQ"
        "&start_date=2022-01-01&end_date=2022-07-01&carry_forward=false"
    )
    assert status == 200
    assert sparse_tri["matrix"][0][3] is None

    # 2. GET /api/aggregate rolling mean and yoy_pct
    status, roll_mean = _get_json(
        f"{live_server}/api/aggregate?series_id=US_UNRATE"
        "&as_of_ts=2026-12-31T00:00:00Z&agg=mean&window=3"
        "&start_date=2024-03-01&end_date=2024-05-01"
    )
    assert status == 200
    assert roll_mean["agg"] == "mean"
    assert roll_mean["window"] == 3
    assert len(roll_mean["points"]) == 3
    assert all(pt["value"] is not None for pt in roll_mean["points"])

    status, yoy = _get_json(
        f"{live_server}/api/aggregate?series_id=US_CPI_YOY"
        "&as_of_ts=2026-12-31T00:00:00Z&agg=yoy_pct&start_date=2025-01-01&end_date=2025-03-01"
    )
    assert status == 200
    assert yoy["agg"] == "yoy_pct"
    assert len(yoy["points"]) == 3
    assert all(pt["value"] is not None for pt in yoy["points"])

    # 3. POST /api/ingest with binary block_b64
    block_bytes, block_tel = encode_block_with_telemetry(
        [
            ("SYN_LEVEL", "2024-01-01", "2024-02-01T00:00:00Z", 100.0),
            ("SYN_LEVEL", "2024-04-01", "2024-05-01T00:00:00Z", 102.0),
        ]
    )
    status, ingest_res = _post_json(
        f"{live_server}/api/ingest",
        {"block_b64": base64.b64encode(block_bytes).decode("ascii")},
    )
    assert status == 201
    assert ingest_res["ingested"] == 2
    assert ingest_res["block_telemetry"]["crc32"] == block_tel.crc32

    status, qoq_res = _get_json(
        f"{live_server}/api/aggregate?series_id=SYN_LEVEL"
        "&as_of_ts=2025-01-01T00:00:00Z&agg=qoq_ann"
    )
    assert status == 200
    assert qoq_res["points"][0]["value"] is None
    assert qoq_res["points"][1]["value"] == pytest.approx(((1.02 ** 4) - 1.0) * 100.0)

    # 4. Bad requests return 400
    for bad_url in [
        f"{live_server}/api/triangle",
        f"{live_server}/api/triangle?series_id=US_UNRATE&start_date=2025-05-01&end_date=2025-01-01",
        f"{live_server}/api/triangle?series_id=US_UNRATE&carry_forward=maybe",
        f"{live_server}/api/aggregate?series_id=US_UNRATE&as_of_ts=2025-01-01T00:00:00Z&agg=mean&window=0",
        f"{live_server}/api/aggregate?series_id=US_UNRATE&as_of_ts=2025-01-01T00:00:00Z&agg=count&window=2",
    ]:
        with pytest.raises(HTTPError) as exc_info:
            urlopen(bad_url)
        assert exc_info.value.code == 400
