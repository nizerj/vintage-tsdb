"""Bitemporal storage engine backed by an append-only binary log and in-memory index."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
import io
from pathlib import Path
from typing import BinaryIO, Iterable

from .codec import (
    HEADER_SIZE,
    CodecError,
    decode_record_at,
    encode_header,
    encode_record,
    parse_obs_date,
    parse_vintage_ts,
    read_next_record,
    validate_header,
)

SUPPORTED_AGGREGATIONS = frozenset(
    {"mean", "sum", "min", "max", "count", "first", "last"}
)


@dataclass(frozen=True, slots=True)
class IndexEntry:
    """In-memory pointer to a framed record in the append-only log."""

    offset: int
    obs_date: date
    vintage_ts: datetime


@dataclass(frozen=True, slots=True)
class SeriesSummary:
    """Summary metadata for one indexed time series."""

    series_id: str
    observation_count: int
    revision_count: int
    min_obs_date: date
    max_obs_date: date
    min_vintage_ts: datetime
    max_vintage_ts: datetime

    def to_dict(self) -> dict[str, str | int]:
        """Serialize summary fields into JSON-compatible primitives."""
        return {
            "series_id": self.series_id,
            "observation_count": self.observation_count,
            "revision_count": self.revision_count,
            "min_obs_date": self.min_obs_date.isoformat(),
            "max_obs_date": self.max_obs_date.isoformat(),
            "min_vintage_ts": self.min_vintage_ts.isoformat(),
            "max_vintage_ts": self.max_vintage_ts.isoformat(),
        }


class VintageTSDB:
    """Append-only bitemporal time-series database with AS OF revision queries."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._file: BinaryIO | None = None
        self._index: dict[str, list[IndexEntry]] = defaultdict(list)

    @property
    def is_open(self) -> bool:
        """Return whether the underlying log file is currently open."""
        return self._file is not None and not self._file.closed

    def open(self, *, strict: bool = True) -> VintageTSDB:
        """Open the log file, validate header, and rebuild the in-memory index."""
        if self.is_open:
            return self

        self.path.parent.mkdir(parents=True, exist_ok=True)
        exists = self.path.exists()
        mode = "r+b" if exists else "w+b"
        stream = self.path.open(mode)
        self._index = defaultdict(list)

        try:
            stream.seek(0, io.SEEK_END)
            file_size = stream.tell()
            if file_size == 0:
                stream.seek(0)
                stream.write(encode_header())
                stream.flush()
            else:
                stream.seek(0)
                header_bytes = stream.read(HEADER_SIZE)
                validate_header(header_bytes)
                self._replay_log(stream, strict=strict)
        except Exception:
            stream.close()
            self._index = defaultdict(list)
            raise

        self._file = stream
        return self

    def _replay_log(self, stream: BinaryIO, *, strict: bool) -> None:
        """Replay framed records from current stream offset to rebuild _index."""
        last_good_offset = HEADER_SIZE
        while True:
            try:
                item = read_next_record(stream)
            except CodecError:
                if strict:
                    raise
                stream.truncate(last_good_offset)
                stream.seek(last_good_offset)
                break

            if item is None:
                break
            offset, record = item
            self._index[record.series_id].append(
                IndexEntry(
                    offset=offset,
                    obs_date=record.obs_date,
                    vintage_ts=record.vintage_ts,
                )
            )
            last_good_offset = stream.tell()

    def close(self) -> None:
        """Flush and close the underlying log file."""
        if self._file is not None:
            try:
                if not self._file.closed:
                    self._file.flush()
                    self._file.close()
            finally:
                self._file = None

    def __enter__(self) -> VintageTSDB:
        return self.open()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _require_open(self) -> BinaryIO:
        if self._file is None or self._file.closed:
            raise RuntimeError("Database is not open; call open() first")
        return self._file

    def append(
        self,
        series_id: str,
        obs_date: date | str,
        vintage_ts: datetime | str | int,
        value: float,
    ) -> IndexEntry:
        """Append one bitemporal record to the log and update the index."""
        return self.append_batch([(series_id, obs_date, vintage_ts, value)])[0]

    def append_batch(
        self,
        records: Iterable[tuple[str, date | str, datetime | str | int, float]],
    ) -> list[IndexEntry]:
        """Atomically validate, encode, and append a batch of bitemporal records."""
        stream = self._require_open()
        prepared: list[tuple[str, date, datetime, bytes]] = []
        for series_id, obs_date, vintage_ts, value in records:
            frame = encode_record(series_id, obs_date, vintage_ts, value)
            prepared.append(
                (
                    series_id,
                    parse_obs_date(obs_date),
                    parse_vintage_ts(vintage_ts),
                    frame,
                )
            )

        if not prepared:
            return []

        stream.seek(0, io.SEEK_END)
        entries: list[IndexEntry] = []
        for series_id, norm_date, norm_ts, frame in prepared:
            offset = stream.tell()
            stream.write(frame)
            entry = IndexEntry(
                offset=offset,
                obs_date=norm_date,
                vintage_ts=norm_ts,
            )
            self._index[series_id].append(entry)
            entries.append(entry)
        stream.flush()
        return entries

    def query_as_of(
        self,
        series_id: str,
        as_of_ts: datetime | str | int,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
    ) -> list[tuple[date, float, datetime]]:
        """Reconstruct series values known as of as_of_ts, sorted by obs_date."""
        stream = self._require_open()
        norm_as_of = parse_vintage_ts(as_of_ts)
        norm_start = parse_obs_date(start_date) if start_date is not None else None
        norm_end = parse_obs_date(end_date) if end_date is not None else None

        if norm_start is not None and norm_end is not None and norm_start > norm_end:
            return []

        entries = self._index.get(series_id)
        if not entries:
            return []

        latest_by_date: dict[date, IndexEntry] = {}
        for entry in entries:
            if entry.vintage_ts > norm_as_of:
                continue
            if norm_start is not None and entry.obs_date < norm_start:
                continue
            if norm_end is not None and entry.obs_date > norm_end:
                continue

            prev = latest_by_date.get(entry.obs_date)
            if prev is None or (entry.vintage_ts, entry.offset) > (
                prev.vintage_ts,
                prev.offset,
            ):
                latest_by_date[entry.obs_date] = entry

        results: list[tuple[date, float, datetime]] = []
        for obs_dt in sorted(latest_by_date):
            winner = latest_by_date[obs_dt]
            record, _ = decode_record_at(stream, winner.offset)
            results.append((record.obs_date, record.value, record.vintage_ts))
        return results

    def query_revisions(
        self,
        series_id: str,
        obs_date: date | str,
    ) -> list[tuple[datetime, float]]:
        """Return chronological [(vintage_ts, value)] revision history for one obs_date."""
        stream = self._require_open()
        norm_date = parse_obs_date(obs_date)
        entries = self._index.get(series_id)
        if not entries:
            return []

        matching = [entry for entry in entries if entry.obs_date == norm_date]
        matching.sort(key=lambda e: (e.vintage_ts, e.offset))

        history: list[tuple[datetime, float]] = []
        for entry in matching:
            record, _ = decode_record_at(stream, entry.offset)
            history.append((record.vintage_ts, record.value))
        return history

    def aggregate_range(
        self,
        series_id: str,
        as_of_ts: datetime | str | int,
        start_date: date | str,
        end_date: date | str,
        agg: str = "mean",
    ) -> float | int | None:
        """Aggregate AS OF values over [start_date, end_date]."""
        if agg not in SUPPORTED_AGGREGATIONS:
            raise ValueError(
                f"Unsupported aggregation {agg!r}; expected one of "
                f"{sorted(SUPPORTED_AGGREGATIONS)}"
            )

        rows = self.query_as_of(
            series_id,
            as_of_ts,
            start_date=start_date,
            end_date=end_date,
        )
        if not rows:
            return 0 if agg == "count" else None

        values = [row[1] for row in rows]
        if agg == "count":
            return len(values)
        if agg == "sum":
            return sum(values)
        if agg == "mean":
            return sum(values) / len(values)
        if agg == "min":
            return min(values)
        if agg == "max":
            return max(values)
        if agg == "first":
            return values[0]
        return values[-1]

    def list_series(self) -> list[SeriesSummary]:
        """Return summary metadata for all series present in the index."""
        self._require_open()
        summaries: list[SeriesSummary] = []
        for series_id in sorted(self._index):
            entries = self._index[series_id]
            if not entries:
                continue
            unique_dates = {entry.obs_date for entry in entries}
            vintages = [entry.vintage_ts for entry in entries]
            summaries.append(
                SeriesSummary(
                    series_id=series_id,
                    observation_count=len(unique_dates),
                    revision_count=len(entries),
                    min_obs_date=min(unique_dates),
                    max_obs_date=max(unique_dates),
                    min_vintage_ts=min(vintages),
                    max_vintage_ts=max(vintages),
                )
            )
        return summaries

    def list_vintages(self, series_id: str | None = None) -> list[datetime]:
        """Return sorted unique vintage timestamps across one or all series."""
        self._require_open()
        if series_id is not None:
            entries = self._index.get(series_id, [])
            return sorted({entry.vintage_ts for entry in entries})
        all_vintages: set[datetime] = set()
        for entries in self._index.values():
            all_vintages.update(entry.vintage_ts for entry in entries)
        return sorted(all_vintages)
