"""Synthetic macroeconomic vintage dataset generator and JSON fixture loader."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path

from .codec import VintageRecord, parse_obs_date, parse_vintage_ts
from .engine import VintageTSDB


def default_fixtures_path() -> Path:
    """Return the default repository fixtures JSON path if present."""
    return Path(__file__).resolve().parents[2] / "fixtures" / "macro_vintages.json"


def _quarter_end(year: int, quarter: int) -> date:
    month = quarter * 3
    if month == 3:
        return date(year, 3, 31)
    if month == 6:
        return date(year, 6, 30)
    if month == 9:
        return date(year, 9, 30)
    return date(year, 12, 31)


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def _utc_release(day: date, hour: int = 12, minute: int = 30) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)


def generate_macro_vintages() -> list[VintageRecord]:
    """Generate deterministic multi-vintage records for 5 US macro series."""
    records: list[VintageRecord] = []

    # 1. US_REAL_GDP_QOQ (annualized QoQ %, 2022-Q1 .. 2025-Q4)
    gdp_base = [
        -1.4, -0.6, 2.6, 2.9,   # 2022
        1.1, 2.4, 4.9, 3.2,    # 2023
        1.6, 2.8, 3.1, 2.3,    # 2024
        -0.3, 3.0, 2.7, 2.5,   # 2025
    ]
    for idx, advance in enumerate(gdp_base):
        year = 2022 + idx // 4
        quarter = (idx % 4) + 1
        obs_date = date(year, (quarter - 1) * 3 + 1, 1)
        q_end = _quarter_end(year, quarter)

        rev2 = round(advance + 0.3 * math.sin(idx * 1.15 + 0.4), 2)
        rev3 = round(rev2 + 0.18 * math.cos(idx * 0.9 + 0.2), 2)
        bench = round(rev3 + 0.42 * math.sin(idx * 0.7 - 0.5), 2)

        records.append(
            VintageRecord(
                "US_REAL_GDP_QOQ",
                obs_date,
                _utc_release(q_end + timedelta(days=28), 12, 30),
                advance,
            )
        )
        records.append(
            VintageRecord(
                "US_REAL_GDP_QOQ",
                obs_date,
                _utc_release(q_end + timedelta(days=58), 12, 30),
                rev2,
            )
        )
        records.append(
            VintageRecord(
                "US_REAL_GDP_QOQ",
                obs_date,
                _utc_release(q_end + timedelta(days=88), 12, 30),
                rev3,
            )
        )
        if year < 2025 or quarter <= 2:
            bench_date = date(year + 1, 9, 26)
            records.append(
                VintageRecord(
                    "US_REAL_GDP_QOQ",
                    obs_date,
                    _utc_release(bench_date, 12, 30),
                    bench,
                )
            )

    # 2. US_CPI_YOY (monthly YoY %, 2024-01 .. 2025-12)
    cpi_base = [
        3.1, 3.2, 3.5, 3.4, 3.3, 3.0, 2.9, 2.5, 2.4, 2.6, 2.7, 2.9,
        3.0, 2.8, 2.4, 2.3, 2.4, 2.7, 2.7, 2.9, 3.0, 2.8, 2.7, 2.6,
    ]
    for idx, initial in enumerate(cpi_base):
        year = 2024 + idx // 12
        month = (idx % 12) + 1
        obs_date = date(year, month, 1)
        m_end = _month_end(year, month)

        seasonal_rev = round(initial + 0.14 * math.sin(idx * 0.8 + 0.3), 2)
        annual_rev = round(seasonal_rev + 0.11 * math.cos(idx * 0.65), 2)

        records.append(
            VintageRecord(
                "US_CPI_YOY",
                obs_date,
                _utc_release(m_end + timedelta(days=13), 13, 30),
                initial,
            )
        )
        records.append(
            VintageRecord(
                "US_CPI_YOY",
                obs_date,
                _utc_release(m_end + timedelta(days=44), 13, 30),
                seasonal_rev,
            )
        )
        if year == 2024:
            records.append(
                VintageRecord(
                    "US_CPI_YOY",
                    obs_date,
                    _utc_release(date(2025, 2, 12), 13, 30),
                    annual_rev,
                )
            )
        else:
            records.append(
                VintageRecord(
                    "US_CPI_YOY",
                    obs_date,
                    _utc_release(date(2026, 2, 11), 13, 30),
                    annual_rev,
                )
            )

    # 3. US_UNRATE (monthly unemployment rate %, 2024-01 .. 2025-12)
    unrate_base = [
        3.7, 3.9, 3.8, 3.9, 4.0, 4.1, 4.3, 4.2, 4.1, 4.1, 4.2, 4.1,
        4.0, 4.1, 4.2, 4.2, 4.2, 4.1, 4.2, 4.3, 4.4, 4.3, 4.2, 4.1,
    ]
    for idx, initial in enumerate(unrate_base):
        year = 2024 + idx // 12
        month = (idx % 12) + 1
        obs_date = date(year, month, 1)
        m_end = _month_end(year, month)

        rev1 = round(initial + 0.1 * math.cos(idx * 1.1), 2)
        rev2 = round(rev1 + 0.1 * math.sin(idx * 0.75 + 0.6), 2)
        annual = round(rev2 + (0.1 if idx % 3 == 0 else -0.1), 2)

        records.append(
            VintageRecord(
                "US_UNRATE",
                obs_date,
                _utc_release(m_end + timedelta(days=5), 13, 30),
                initial,
            )
        )
        records.append(
            VintageRecord(
                "US_UNRATE",
                obs_date,
                _utc_release(m_end + timedelta(days=35), 13, 30),
                rev1,
            )
        )
        records.append(
            VintageRecord(
                "US_UNRATE",
                obs_date,
                _utc_release(m_end + timedelta(days=65), 13, 30),
                rev2,
            )
        )
        annual_date = date(year + 1, 1, 10)
        records.append(
            VintageRecord(
                "US_UNRATE",
                obs_date,
                _utc_release(annual_date, 13, 30),
                annual,
            )
        )

    # 4. US_PAYROLLS (monthly nonfarm payrolls change in thousands, 2024-01 .. 2025-12)
    payrolls_base = [
        256.0, 229.0, 303.0, 175.0, 218.0, 179.0, 114.0, 142.0, 254.0, 36.0, 227.0, 256.0,
        143.0, 151.0, 185.0, 177.0, 139.0, 147.0, 118.0, 134.0, 162.0, 128.0, 155.0, 170.0,
    ]
    for idx, initial in enumerate(payrolls_base):
        year = 2024 + idx // 12
        month = (idx % 12) + 1
        obs_date = date(year, month, 1)
        m_end = _month_end(year, month)

        rev1 = round(initial + 26.0 * math.sin(idx * 0.95 - 0.3), 1)
        rev2 = round(rev1 + 14.0 * math.cos(idx * 0.7 + 0.5), 1)
        qcew_bench = round(rev2 - 22.0 + 18.0 * math.sin(idx * 0.55), 1)

        records.append(
            VintageRecord(
                "US_PAYROLLS",
                obs_date,
                _utc_release(m_end + timedelta(days=5), 13, 30),
                initial,
            )
        )
        records.append(
            VintageRecord(
                "US_PAYROLLS",
                obs_date,
                _utc_release(m_end + timedelta(days=35), 13, 30),
                rev1,
            )
        )
        records.append(
            VintageRecord(
                "US_PAYROLLS",
                obs_date,
                _utc_release(m_end + timedelta(days=65), 13, 30),
                rev2,
            )
        )
        bench_date = date(year + 1, 2, 7)
        records.append(
            VintageRecord(
                "US_PAYROLLS",
                obs_date,
                _utc_release(bench_date, 13, 30),
                qcew_bench,
            )
        )

    # 5. US_POLICY_RATE (monthly effective policy rate %, 2024-01 .. 2025-12)
    policy_rate_base = [
        5.33, 5.33, 5.33, 5.33, 5.33, 5.33, 5.33, 5.33, 5.13, 4.83, 4.64, 4.48,
        4.33, 4.33, 4.33, 4.33, 4.33, 4.08, 4.08, 4.08, 3.83, 3.83, 3.83, 3.58,
    ]
    for idx, initial in enumerate(policy_rate_base):
        year = 2024 + idx // 12
        month = (idx % 12) + 1
        obs_date = date(year, month, 1)
        m_end = _month_end(year, month)

        records.append(
            VintageRecord(
                "US_POLICY_RATE",
                obs_date,
                _utc_release(m_end + timedelta(days=2), 14, 0),
                initial,
            )
        )
        # Policy rates rarely revise; include sparse effective-rate reconciliation adjustments
        if idx % 3 == 1:
            reconciled = round(initial + (0.02 if idx % 2 == 0 else -0.02), 2)
            records.append(
                VintageRecord(
                    "US_POLICY_RATE",
                    obs_date,
                    _utc_release(m_end + timedelta(days=32), 14, 0),
                    reconciled,
                )
            )
        if idx % 4 == 0:
            annual_adj = round(initial + (0.01 if idx % 8 == 0 else -0.01), 2)
            records.append(
                VintageRecord(
                    "US_POLICY_RATE",
                    obs_date,
                    _utc_release(date(year + 1, 1, 15), 14, 0),
                    annual_adj,
                )
            )

    records.sort(key=lambda r: (r.vintage_ts, r.series_id, r.obs_date))
    return records


def write_macro_fixtures(path: str | Path | None = None) -> Path:
    """Write the deterministic synthetic macroeconomic dataset to JSON."""
    target = Path(path) if path is not None else default_fixtures_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    records = generate_macro_vintages()
    payload = {
        "metadata": {
            "description": "Synthetic macroeconomic vintage dataset for vintage-tsdb",
            "series": sorted({r.series_id for r in records}),
            "record_count": len(records),
        },
        "records": [
            {
                "series_id": r.series_id,
                "obs_date": r.obs_date.isoformat(),
                "vintage_ts": r.vintage_ts.isoformat(),
                "value": r.value,
            }
            for r in records
        ],
    }
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return target


def load_fixtures_json(path: str | Path) -> list[VintageRecord]:
    """Load vintage records from a JSON fixtures file."""
    src = Path(path)
    raw = json.loads(src.read_text(encoding="utf-8"))
    items = raw["records"] if isinstance(raw, dict) else raw
    records: list[VintageRecord] = []
    for item in items:
        records.append(
            VintageRecord(
                series_id=str(item["series_id"]),
                obs_date=parse_obs_date(item["obs_date"]),
                vintage_ts=parse_vintage_ts(item["vintage_ts"]),
                value=float(item["value"]),
            )
        )
    return records


def seed_database(
    db: VintageTSDB,
    fixtures_path: str | Path | None = None,
) -> int:
    """Append fixture records into an open VintageTSDB and return inserted count."""
    if fixtures_path is not None:
        records = load_fixtures_json(fixtures_path)
    else:
        default_path = default_fixtures_path()
        if default_path.exists():
            records = load_fixtures_json(default_path)
        else:
            records = generate_macro_vintages()

    entries = db.append_batch(
        (r.series_id, r.obs_date, r.vintage_ts, r.value) for r in records
    )
    return len(entries)
