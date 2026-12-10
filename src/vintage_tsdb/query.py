"""Console query parser, executor, and CSV export formatters for vintage-tsdb."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
import io
import re
import shlex
from typing import Any

from .codec import parse_obs_date, parse_vintage_ts
from .engine import (
    SUPPORTED_AGGREGATIONS,
    SUPPORTED_ROLLING_AGGREGATIONS,
    RevisionTriangle,
    VintageTSDB,
)

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SERIES_ALIASES: dict[str, str] = {
    "gdp": "US_REAL_GDP_QOQ",
    "cpi": "US_CPI_YOY",
    "unrate": "US_UNRATE",
    "unemployment": "US_UNRATE",
    "payrolls": "US_PAYROLLS",
    "nfp": "US_PAYROLLS",
    "policy_rate": "US_POLICY_RATE",
    "policyrate": "US_POLICY_RATE",
    "rate": "US_POLICY_RATE",
    "fedfunds": "US_POLICY_RATE",
}

_KEY_MAP: dict[str, str] = {
    "series": "series",
    "series_id": "series",
    "asof": "asof",
    "as_of": "asof",
    "as_of_ts": "asof",
    "start": "start",
    "start_date": "start",
    "end": "end",
    "end_date": "end",
    "agg": "agg",
    "window": "window",
    "min_periods": "min_periods",
}

_ALL_AGGS = SUPPORTED_AGGREGATIONS | SUPPORTED_ROLLING_AGGREGATIONS


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """Structured representation of a console key=value query string."""

    raw_query: str
    series: str
    as_of_ts: datetime | None = None
    start_date: date | None = None
    end_date: date | None = None
    agg: str | None = None
    window: int | None = None
    min_periods: int | None = None


def _parse_asof_value(raw: str) -> datetime:
    """Parse an asof value; date-only YYYY-MM-DD maps to end-of-day UTC."""
    text = raw.strip()
    if _DATE_ONLY_RE.match(text):
        d = parse_obs_date(text)
        return datetime(d.year, d.month, d.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
    return parse_vintage_ts(text)


def _parse_pos_int(key: str, raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {key}: {raw!r}") from exc
    if val < 1:
        raise ValueError(f"{key} must be >= 1, got {val}")
    return val


def parse_console_query(query_str: str) -> ParsedQuery:
    """Parse a console query such as 'series=GDP asof=2023-06-30 agg=yoy_pct window=4'."""
    if not isinstance(query_str, str) or not query_str.strip():
        raise ValueError("Query string cannot be empty")

    try:
        tokens = shlex.split(query_str.strip())
    except ValueError as exc:
        raise ValueError(f"Malformed query syntax: {exc}") from exc

    if not tokens:
        raise ValueError("Query string cannot be empty")

    parsed: dict[str, str] = {}
    for token in tokens:
        if "=" not in token:
            raise ValueError(f"Expected key=value token, got {token!r}")
        raw_key, raw_val = token.split("=", 1)
        key_lower = raw_key.strip().lower()
        val = raw_val.strip()
        if not key_lower:
            raise ValueError(f"Empty key in token {token!r}")
        if not val:
            raise ValueError(f"Empty value for key {raw_key!r}")

        canonical = _KEY_MAP.get(key_lower)
        if canonical is None:
            raise ValueError(
                f"Unknown query parameter {raw_key!r}; supported keys: "
                "series, asof, start, end, agg, window, min_periods"
            )
        if canonical in parsed:
            raise ValueError(f"Duplicate query parameter: {canonical}")
        parsed[canonical] = val

    if "series" not in parsed:
        raise ValueError("Query must specify 'series=<SERIES_ID>'")

    as_of_ts = _parse_asof_value(parsed["asof"]) if "asof" in parsed else None
    start_date = parse_obs_date(parsed["start"]) if "start" in parsed else None
    end_date = parse_obs_date(parsed["end"]) if "end" in parsed else None
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start date must be <= end date")

    agg = parsed["agg"].lower() if "agg" in parsed else None
    if agg is not None and agg not in _ALL_AGGS:
        raise ValueError(
            f"Unsupported agg {agg!r}; expected one of {sorted(_ALL_AGGS)}"
        )

    window = _parse_pos_int("window", parsed["window"]) if "window" in parsed else None
    min_periods = (
        _parse_pos_int("min_periods", parsed["min_periods"])
        if "min_periods" in parsed
        else None
    )

    if window is not None and agg is None:
        raise ValueError("'window' requires an 'agg' parameter")
    if window is not None and agg not in SUPPORTED_ROLLING_AGGREGATIONS:
        raise ValueError(
            f"'window' is not supported with agg={agg!r}; expected one of "
            f"{sorted(SUPPORTED_ROLLING_AGGREGATIONS)}"
        )
    if min_periods is not None:
        if agg not in {"mean", "sum", "min", "max"} or window is None:
            raise ValueError(
                "'min_periods' requires agg in {mean, sum, min, max} and a 'window'"
            )
        if min_periods > window:
            raise ValueError("min_periods must be <= window")

    return ParsedQuery(
        raw_query=query_str.strip(),
        series=parsed["series"],
        as_of_ts=as_of_ts,
        start_date=start_date,
        end_date=end_date,
        agg=agg,
        window=window,
        min_periods=min_periods,
    )


def resolve_series_id(db: VintageTSDB, series_token: str) -> str:
    """Resolve a user-provided series name or alias (e.g. 'GDP') to a stored series_id."""
    summaries = db.list_series()
    available = [s.series_id for s in summaries]

    if series_token in available:
        return series_token

    token_lower = series_token.lower()
    for sid in available:
        if sid.lower() == token_lower:
            return sid

    aliased = SERIES_ALIASES.get(token_lower)
    if aliased is not None:
        return aliased

    matches = [sid for sid in available if token_lower in sid.lower()]
    if len(matches) == 1:
        return matches[0]

    return series_token


def execute_console_query(db: VintageTSDB, query_str: str) -> dict[str, Any]:
    """Parse and execute a console query against an open VintageTSDB."""
    parsed = parse_console_query(query_str)
    series_id = resolve_series_id(db, parsed.series)

    if parsed.as_of_ts is not None:
        effective_as_of = parsed.as_of_ts
    else:
        vintages = db.list_vintages(series_id)
        effective_as_of = vintages[-1] if vintages else datetime.now(timezone.utc)

    is_rolling = (
        parsed.agg in {"yoy_pct", "qoq_ann"}
        or (parsed.agg in {"mean", "sum", "min", "max"} and parsed.window is not None)
    )

    scalar_aggregate: float | int | None = None
    points: list[dict[str, Any]] = []

    if is_rolling:
        assert parsed.agg is not None
        mode = "rolling"
        rolling_pts = db.rolling_aggregate(
            series_id,
            effective_as_of,
            agg=parsed.agg,
            window=parsed.window,
            start_date=parsed.start_date,
            end_date=parsed.end_date,
            min_periods=parsed.min_periods,
        )
        points = [pt.to_dict() for pt in rolling_pts]
    else:
        rows = db.query_as_of(
            series_id,
            effective_as_of,
            start_date=parsed.start_date,
            end_date=parsed.end_date,
        )
        points = [
            {
                "obs_date": obs_dt.isoformat(),
                "raw_value": val,
                "value": val,
                "vintage_ts": vt.isoformat(),
            }
            for obs_dt, val, vt in rows
        ]
        if parsed.agg is not None:
            mode = "scalar"
            if rows:
                eff_start = parsed.start_date or rows[0][0]
                eff_end = parsed.end_date or rows[-1][0]
                scalar_aggregate = db.aggregate_range(
                    series_id,
                    effective_as_of,
                    eff_start,
                    eff_end,
                    agg=parsed.agg,
                )
            else:
                scalar_aggregate = 0 if parsed.agg == "count" else None
        else:
            mode = "as_of"

    return {
        "query": parsed.raw_query,
        "series_id": series_id,
        "as_of_ts": effective_as_of.isoformat(),
        "start_date": parsed.start_date.isoformat() if parsed.start_date else None,
        "end_date": parsed.end_date.isoformat() if parsed.end_date else None,
        "agg": parsed.agg,
        "window": parsed.window,
        "mode": mode,
        "scalar_aggregate": scalar_aggregate,
        "point_count": len(points),
        "points": points,
    }


def format_query_csv(result: dict[str, Any]) -> str:
    """Serialize a console query result dictionary to RFC 4180 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["series_id", "obs_date", "vintage_ts", "raw_value", "agg", "value"])
    series_id = result.get("series_id", "")
    agg = result.get("agg") or ""
    for pt in result.get("points", []):
        raw_val = "" if pt.get("raw_value") is None else pt["raw_value"]
        val = "" if pt.get("value") is None else pt["value"]
        writer.writerow(
            [series_id, pt.get("obs_date", ""), pt.get("vintage_ts", ""), raw_val, agg, val]
        )
    return buf.getvalue()


def format_triangle_csv(triangle: RevisionTriangle) -> str:
    """Serialize a RevisionTriangle matrix to RFC 4180 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["obs_date", *[vt.isoformat() for vt in triangle.vintages]])
    for obs_dt, row in zip(triangle.obs_dates, triangle.matrix):
        writer.writerow([obs_dt.isoformat(), *["" if v is None else v for v in row]])
    return buf.getvalue()
