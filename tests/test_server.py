"""Integration tests for the vintage-tsdb HTTP JSON API and Chrome UI."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from vintage_tsdb.engine import VintageTSDB
from vintage_tsdb.fixtures_loader import seed_database
from vintage_tsdb.server import create_server


@pytest.fixture()
def live_server(tmp_path: Path) -> Iterator[str]:
    db_path = tmp_path / "server.vts"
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


def test_html_ui_served_without_cdn(live_server: str) -> None:
    with urlopen(f"{live_server}/") as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8")

    assert '<svg id="overlay-chart"' in html
    assert '<svg id="delta-chart"' in html
    assert "Revision Triangle" in html
    assert 'id="vintage-scrubber"' in html
    assert 'id="btn-play"' in html
    assert 'id="triangle-table"' in html
    assert 'id="tel-crc-badge"' in html
    assert "Initial Release" in html
    assert "Latest Revised" in html
    assert "cdn." not in html.lower()
    assert "https://" not in html


def test_api_series_as_of_revisions_and_aggregate(live_server: str) -> None:
    status, series_payload = _get_json(f"{live_server}/api/series")
    assert status == 200
    series_ids = {s["series_id"] for s in series_payload["series"]}
    assert series_ids == {
        "US_CPI_YOY",
        "US_PAYROLLS",
        "US_POLICY_RATE",
        "US_REAL_GDP_QOQ",
        "US_UNRATE",
    }

    status, rev_payload = _get_json(
        f"{live_server}/api/revisions?series_id=US_REAL_GDP_QOQ&obs_date=2022-01-01"
    )
    assert status == 200
    assert len(rev_payload["revisions"]) == 4
    assert rev_payload["revisions"][0]["value"] == pytest.approx(-1.4)

    status, as_of_payload = _get_json(
        f"{live_server}/api/as_of?series_id=US_REAL_GDP_QOQ"
        "&as_of_ts=2022-05-01T00:00:00Z&start_date=2022-01-01&end_date=2022-12-31"
    )
    assert status == 200
    assert len(as_of_payload["points"]) == 1
    assert as_of_payload["points"][0]["value"] == pytest.approx(-1.4)

    status, agg_payload = _get_json(
        f"{live_server}/api/aggregate?series_id=US_UNRATE"
        "&as_of_ts=2026-12-31T00:00:00Z&start_date=2024-01-01&end_date=2024-12-01&agg=count"
    )
    assert status == 200
    assert agg_payload["value"] == 12

    status, tel_payload = _get_json(
        f"{live_server}/api/telemetry?series_id=US_REAL_GDP_QOQ"
    )
    assert status == 200
    assert tel_payload["series_id"] == "US_REAL_GDP_QOQ"
    assert tel_payload["log_crc_status"] == "VERIFIED"
    assert tel_payload["log_frames_verified"] > 0
    assert tel_payload["block_telemetry"]["crc_verified"] is True
    assert tel_payload["block_telemetry"]["crc32_hex"].startswith("0x")
    assert tel_payload["block_telemetry"]["compression_ratio"] > 1.0
    assert tel_payload["revision_stats"]["mean_abs_revision"] >= 0.0
    assert (
        tel_payload["revision_stats"]["max_abs_revision"]
        >= tel_payload["revision_stats"]["mean_abs_revision"]
    )


def test_api_ingest_persists_and_updates_as_of(live_server: str) -> None:
    status, ingest_res = _post_json(
        f"{live_server}/api/ingest",
        {
            "series_id": "US_REAL_GDP_QOQ",
            "obs_date": "2025-10-01",
            "vintage_ts": "2026-06-15T12:30:00Z",
            "value": 3.45,
        },
    )
    assert status == 201
    assert ingest_res["ingested"] == 1

    _, as_of_res = _get_json(
        f"{live_server}/api/as_of?series_id=US_REAL_GDP_QOQ"
        "&as_of_ts=2026-06-15T12:30:00Z&start_date=2025-10-01&end_date=2025-10-01"
    )
    assert as_of_res["points"][0]["value"] == pytest.approx(3.45)

    _, rev_res = _get_json(
        f"{live_server}/api/revisions?series_id=US_REAL_GDP_QOQ&obs_date=2025-10-01"
    )
    assert rev_res["revisions"][-1]["value"] == pytest.approx(3.45)


def test_api_bad_requests_return_400(live_server: str) -> None:
    bad_urls = [
        f"{live_server}/api/as_of?series_id=US_UNRATE",
        f"{live_server}/api/as_of?series_id=US_UNRATE&as_of_ts=not-a-timestamp",
        f"{live_server}/api/as_of?series_id=US_UNRATE&as_of_ts=2025-01-01T00:00:00Z&start_date=2025-05-01&end_date=2025-01-01",
        f"{live_server}/api/revisions?series_id=US_UNRATE&obs_date=invalid-date",
        f"{live_server}/api/aggregate?series_id=US_UNRATE&as_of_ts=2025-01-01T00:00:00Z&start_date=2024-01-01&end_date=2024-12-01&agg=stddev",
        f"{live_server}/api/telemetry?series_id=US_UNRATE&start_date=2025-05-01&end_date=2025-01-01",
    ]
    for url in bad_urls:
        with pytest.raises(HTTPError) as exc_info:
            urlopen(url)
        assert exc_info.value.code == 400

    req = Request(
        f"{live_server}/api/ingest",
        data=b'{"series_id": "", "obs_date": "2025-01-01", "vintage_ts": "2025-02-01T00:00:00Z", "value": 1.0}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(HTTPError) as exc_info:
        urlopen(req)
    assert exc_info.value.code == 400
