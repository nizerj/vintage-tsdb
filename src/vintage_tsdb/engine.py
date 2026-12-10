"""Bitemporal storage engine backed by an append-only binary log and in-memory index."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
import io
import math
from pathlib import Path
from typing import BinaryIO, Iterable

from .codec import (
    BLOCK_HEADER_SIZE,
    BLOCK_HEADER_STRUCT,
    BLOCK_MAGIC,
    BLOCK_VERSION,
    CRC32_STRUCT,
    HEADER_SIZE,
    CodecError,
    VintageRecord,
    decode_block_with_telemetry,
    decode_record_at,
    encode_block_with_telemetry,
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
SUPPORTED_ROLLING_AGGREGATIONS = frozenset(
    {"mean", "sum", "min", "max", "yoy_pct", "qoq_ann"}
)


def _shift_years(d: date, years: int) -> date:
    """Shift a calendar date by whole years, clamping Feb 29 to Feb 28 if needed."""
    target_year = d.year + years
    try:
        return d.replace(year=target_year)
    except ValueError:
        return date(target_year, d.month, 28)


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


@dataclass(frozen=True, slots=True)
class ReleaseLagBucket:
    """Revision magnitude and lag summary for a single revision step index."""

    lag: int
    count: int
    mean_abs_revision: float
    max_abs_revision: float
    mean_abs_step_revision: float
    max_abs_step_revision: float
    mean_lag_days: float
    max_lag_days: float

    def to_dict(self) -> dict[str, int | float]:
        """Serialize lag bucket metrics into JSON-compatible primitives."""
        return {
            "lag": self.lag,
            "count": self.count,
            "mean_abs_revision": self.mean_abs_revision,
            "max_abs_revision": self.max_abs_revision,
            "mean_abs_step_revision": self.mean_abs_step_revision,
            "max_abs_step_revision": self.max_abs_step_revision,
            "mean_lag_days": self.mean_lag_days,
            "max_lag_days": self.max_lag_days,
        }


@dataclass(frozen=True, slots=True)
class ReleaseLagSummary:
    """Aggregate release-lag and revision-magnitude statistics for a series."""

    series_id: str
    observation_count: int
    revised_observation_count: int
    revision_count: int
    mean_abs_revision: float
    max_abs_revision: float
    mean_abs_final_revision: float
    max_abs_final_revision: float
    mean_initial_release_lag_days: float
    by_lag: list[ReleaseLagBucket]

    def to_dict(self) -> dict[str, object]:
        """Serialize release-lag summary into JSON-compatible primitives."""
        return {
            "series_id": self.series_id,
            "observation_count": self.observation_count,
            "revised_observation_count": self.revised_observation_count,
            "revision_count": self.revision_count,
            "mean_abs_revision": self.mean_abs_revision,
            "max_abs_revision": self.max_abs_revision,
            "mean_abs_final_revision": self.mean_abs_final_revision,
            "max_abs_final_revision": self.max_abs_final_revision,
            "mean_initial_release_lag_days": self.mean_initial_release_lag_days,
            "by_lag": [bucket.to_dict() for bucket in self.by_lag],
        }


@dataclass(frozen=True, slots=True)
class RevisionTriangle:
    """Revision-triangle matrix (obs_date rows x vintage_ts columns) with lag stats."""

    series_id: str
    obs_dates: list[date]
    vintages: list[datetime]
    matrix: list[list[float | None]]
    release_lag_stats: ReleaseLagSummary

    def to_dict(self) -> dict[str, object]:
        """Serialize revision triangle and lag statistics into JSON-compatible primitives."""
        return {
            "series_id": self.series_id,
            "obs_dates": [d.isoformat() for d in self.obs_dates],
            "vintages": [v.isoformat() for v in self.vintages],
            "matrix": self.matrix,
            "release_lag_stats": self.release_lag_stats.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class RollingPoint:
    """Single point produced by a windowed rolling or growth-rate aggregation."""

    obs_date: date
    raw_value: float
    value: float | None
    vintage_ts: datetime

    def to_dict(self) -> dict[str, str | float | None]:
        """Serialize rolling aggregate point into JSON-compatible primitives."""
        return {
            "obs_date": self.obs_date.isoformat(),
            "raw_value": self.raw_value,
            "value": self.value,
            "vintage_ts": self.vintage_ts.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class BlockCheckResult:
    """CRC32 verification outcome for a single stored binary block."""

    block_index: int
    offset: int
    size_bytes: int
    record_count: int
    series_ids: list[str]
    crc32_hex: str | None
    compression_ratio: float | None
    status: str
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize block check result into JSON-compatible primitives."""
        return {
            "block_index": self.block_index,
            "offset": self.offset,
            "size_bytes": self.size_bytes,
            "record_count": self.record_count,
            "series_ids": self.series_ids,
            "crc32_hex": self.crc32_hex,
            "compression_ratio": self.compression_ratio,
            "status": self.status,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Aggregate CRC32 verification summary across all stored blocks."""

    status: str
    total_blocks: int
    passed_blocks: int
    failed_blocks: int
    total_records: int
    total_bytes: int
    blocks: list[BlockCheckResult]

    def to_dict(self) -> dict[str, object]:
        """Serialize integrity report into JSON-compatible primitives."""
        return {
            "status": self.status,
            "total_blocks": self.total_blocks,
            "passed_blocks": self.passed_blocks,
            "failed_blocks": self.failed_blocks,
            "total_records": self.total_records,
            "total_bytes": self.total_bytes,
            "blocks": [b.to_dict() for b in self.blocks],
        }


class VintageTSDB:
    """Append-only bitemporal time-series database with AS OF revision queries."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.blocks_path = self.path.with_suffix(".vtsb")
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

    def _append_blocks(self, records: list[VintageRecord]) -> None:
        """Append one delta-encoded VTSBLK01 block per series to the companion block store."""
        if not records:
            return
        by_series: dict[str, list[VintageRecord]] = defaultdict(list)
        for rec in records:
            by_series[rec.series_id].append(rec)

        with self.blocks_path.open("ab") as bstream:
            for sid in sorted(by_series):
                block_bytes, _ = encode_block_with_telemetry(by_series[sid])
                bstream.write(block_bytes)
            bstream.flush()

    def rebuild_blocks(self) -> int:
        """Materialize one compressed VTSBLK01 block per indexed series into blocks_path."""
        stream = self._require_open()
        written = 0
        with self.blocks_path.open("wb") as bstream:
            for sid in sorted(self._index):
                entries = self._index[sid]
                if not entries:
                    continue
                recs: list[VintageRecord] = []
                for entry in entries:
                    rec, _ = decode_record_at(stream, entry.offset)
                    recs.append(rec)
                block_bytes, _ = encode_block_with_telemetry(recs)
                bstream.write(block_bytes)
                written += 1
            bstream.flush()
        return written

    def verify_blocks(self) -> IntegrityReport:
        """Run a CRC32 integrity check over all stored VTSBLK01 blocks."""
        self._require_open()
        if not self.blocks_path.exists():
            if any(self._index.values()):
                self.rebuild_blocks()
            else:
                return IntegrityReport(
                    status="VERIFIED",
                    total_blocks=0,
                    passed_blocks=0,
                    failed_blocks=0,
                    total_records=0,
                    total_bytes=0,
                    blocks=[],
                )

        results: list[BlockCheckResult] = []
        passed = 0
        failed = 0
        total_records = 0
        total_bytes = 0
        block_index = 0

        with self.blocks_path.open("rb") as bstream:
            while True:
                offset = bstream.tell()
                header = bstream.read(BLOCK_HEADER_SIZE)
                if not header:
                    break

                if len(header) < BLOCK_HEADER_SIZE:
                    failed += 1
                    total_bytes += len(header)
                    results.append(
                        BlockCheckResult(
                            block_index=block_index,
                            offset=offset,
                            size_bytes=len(header),
                            record_count=0,
                            series_ids=[],
                            crc32_hex=None,
                            compression_ratio=None,
                            status="FAIL",
                            error=f"Truncated block header at offset {offset}: got {len(header)} bytes",
                        )
                    )
                    break

                magic, version, record_count, _raw_bytes, payload_len = (
                    BLOCK_HEADER_STRUCT.unpack(header)
                )
                if magic != BLOCK_MAGIC or version != BLOCK_VERSION:
                    remaining = bstream.read()
                    chunk_len = len(header) + len(remaining)
                    failed += 1
                    total_bytes += chunk_len
                    results.append(
                        BlockCheckResult(
                            block_index=block_index,
                            offset=offset,
                            size_bytes=chunk_len,
                            record_count=0,
                            series_ids=[],
                            crc32_hex=None,
                            compression_ratio=None,
                            status="FAIL",
                            error=(
                                f"Invalid block header at offset {offset}: "
                                f"magic={magic!r}, version={version}"
                            ),
                        )
                    )
                    break

                needed = payload_len + CRC32_STRUCT.size
                rest = bstream.read(needed)
                chunk = header + rest
                total_bytes += len(chunk)

                if len(rest) < needed:
                    failed += 1
                    results.append(
                        BlockCheckResult(
                            block_index=block_index,
                            offset=offset,
                            size_bytes=len(chunk),
                            record_count=record_count,
                            series_ids=[],
                            crc32_hex=None,
                            compression_ratio=None,
                            status="FAIL",
                            error=(
                                f"Truncated block body at offset {offset}: "
                                f"expected {needed} bytes, got {len(rest)}"
                            ),
                        )
                    )
                    break

                try:
                    recs, telemetry = decode_block_with_telemetry(chunk)
                    passed += 1
                    total_records += telemetry.record_count
                    results.append(
                        BlockCheckResult(
                            block_index=block_index,
                            offset=offset,
                            size_bytes=len(chunk),
                            record_count=telemetry.record_count,
                            series_ids=sorted({r.series_id for r in recs}),
                            crc32_hex=f"0x{telemetry.crc32:08X}",
                            compression_ratio=telemetry.compression_ratio,
                            status="PASS",
                            error=None,
                        )
                    )
                except CodecError as exc:
                    failed += 1
                    results.append(
                        BlockCheckResult(
                            block_index=block_index,
                            offset=offset,
                            size_bytes=len(chunk),
                            record_count=record_count,
                            series_ids=[],
                            crc32_hex=None,
                            compression_ratio=None,
                            status="FAIL",
                            error=str(exc),
                        )
                    )

                block_index += 1

        status = "VERIFIED" if failed == 0 else "CORRUPTED"
        return IntegrityReport(
            status=status,
            total_blocks=len(results),
            passed_blocks=passed,
            failed_blocks=failed,
            total_records=total_records,
            total_bytes=total_bytes,
            blocks=results,
        )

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
        prepared: list[tuple[str, date, datetime, float, bytes]] = []
        for series_id, obs_date, vintage_ts, value in records:
            frame = encode_record(series_id, obs_date, vintage_ts, value)
            prepared.append(
                (
                    series_id,
                    parse_obs_date(obs_date),
                    parse_vintage_ts(vintage_ts),
                    float(value),
                    frame,
                )
            )

        if not prepared:
            return []

        stream.seek(0, io.SEEK_END)
        entries: list[IndexEntry] = []
        vrecords: list[VintageRecord] = []
        for series_id, norm_date, norm_ts, float_val, frame in prepared:
            offset = stream.tell()
            stream.write(frame)
            entry = IndexEntry(
                offset=offset,
                obs_date=norm_date,
                vintage_ts=norm_ts,
            )
            self._index[series_id].append(entry)
            entries.append(entry)
            vrecords.append(VintageRecord(series_id, norm_date, norm_ts, float_val))
        stream.flush()
        self._append_blocks(vrecords)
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

    def _collect_vintage_map(
        self,
        series_id: str,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        as_of_ts: datetime | str | int | None = None,
    ) -> tuple[list[date], list[datetime], dict[tuple[date, datetime], float]]:
        """Collect sorted obs_dates, sorted vintages, and winning values per (obs_date, vintage_ts)."""
        stream = self._require_open()
        norm_start = parse_obs_date(start_date) if start_date is not None else None
        norm_end = parse_obs_date(end_date) if end_date is not None else None
        norm_as_of = parse_vintage_ts(as_of_ts) if as_of_ts is not None else None

        if norm_start is not None and norm_end is not None and norm_start > norm_end:
            return [], [], {}

        entries = self._index.get(series_id)
        if not entries:
            return [], [], {}

        winning_entries: dict[tuple[date, datetime], IndexEntry] = {}
        for entry in entries:
            if norm_as_of is not None and entry.vintage_ts > norm_as_of:
                continue
            if norm_start is not None and entry.obs_date < norm_start:
                continue
            if norm_end is not None and entry.obs_date > norm_end:
                continue

            key = (entry.obs_date, entry.vintage_ts)
            prev = winning_entries.get(key)
            if prev is None or entry.offset > prev.offset:
                winning_entries[key] = entry

        if not winning_entries:
            return [], [], {}

        obs_dates = sorted({entry.obs_date for entry in winning_entries.values()})
        vintages = sorted({entry.vintage_ts for entry in winning_entries.values()})
        values_by_key: dict[tuple[date, datetime], float] = {}
        for key, entry in winning_entries.items():
            record, _ = decode_record_at(stream, entry.offset)
            values_by_key[key] = record.value
        return obs_dates, vintages, values_by_key

    def _compute_release_lag_summary(
        self,
        series_id: str,
        obs_dates: list[date],
        vintages: list[datetime],
        values_by_key: dict[tuple[date, datetime], float],
    ) -> ReleaseLagSummary:
        """Compute release-lag and absolute-revision statistics from collected triangle cells."""
        if not obs_dates:
            return ReleaseLagSummary(
                series_id=series_id,
                observation_count=0,
                revised_observation_count=0,
                revision_count=0,
                mean_abs_revision=0.0,
                max_abs_revision=0.0,
                mean_abs_final_revision=0.0,
                max_abs_final_revision=0.0,
                mean_initial_release_lag_days=0.0,
                by_lag=[],
            )

        all_abs_revs: list[float] = []
        final_abs_revs: list[float] = []
        initial_lag_days: list[int] = []
        revised_obs_count = 0
        bucket_acc: dict[int, list[tuple[float, float, float]]] = defaultdict(list)

        for obs_dt in obs_dates:
            releases = [
                (vt, values_by_key[(obs_dt, vt)])
                for vt in vintages
                if (obs_dt, vt) in values_by_key
            ]
            if not releases:
                continue

            vt_0, val_0 = releases[0]
            initial_lag_days.append((vt_0.date() - obs_dt).days)

            if len(releases) > 1:
                if any(val != val_0 for _, val in releases[1:]):
                    revised_obs_count += 1
                final_abs_revs.append(abs(releases[-1][1] - val_0))

                for lag, (vt_k, val_k) in enumerate(releases[1:], start=1):
                    abs_rev = abs(val_k - val_0)
                    abs_step = abs(val_k - releases[lag - 1][1])
                    lag_days = (vt_k - vt_0).total_seconds() / 86_400.0
                    all_abs_revs.append(abs_rev)
                    bucket_acc[lag].append((abs_rev, abs_step, lag_days))

        by_lag: list[ReleaseLagBucket] = []
        for lag in sorted(bucket_acc):
            samples = bucket_acc[lag]
            abs_revs = [s[0] for s in samples]
            abs_steps = [s[1] for s in samples]
            lag_days_list = [s[2] for s in samples]
            count = len(samples)
            by_lag.append(
                ReleaseLagBucket(
                    lag=lag,
                    count=count,
                    mean_abs_revision=sum(abs_revs) / count,
                    max_abs_revision=max(abs_revs),
                    mean_abs_step_revision=sum(abs_steps) / count,
                    max_abs_step_revision=max(abs_steps),
                    mean_lag_days=sum(lag_days_list) / count,
                    max_lag_days=max(lag_days_list),
                )
            )

        return ReleaseLagSummary(
            series_id=series_id,
            observation_count=len(obs_dates),
            revised_observation_count=revised_obs_count,
            revision_count=len(all_abs_revs),
            mean_abs_revision=(
                sum(all_abs_revs) / len(all_abs_revs) if all_abs_revs else 0.0
            ),
            max_abs_revision=max(all_abs_revs) if all_abs_revs else 0.0,
            mean_abs_final_revision=(
                sum(final_abs_revs) / len(final_abs_revs) if final_abs_revs else 0.0
            ),
            max_abs_final_revision=max(final_abs_revs) if final_abs_revs else 0.0,
            mean_initial_release_lag_days=(
                sum(initial_lag_days) / len(initial_lag_days)
                if initial_lag_days
                else 0.0
            ),
            by_lag=by_lag,
        )

    def release_lag_stats(
        self,
        series_id: str,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        as_of_ts: datetime | str | int | None = None,
    ) -> ReleaseLagSummary:
        """Compute release-lag and absolute-revision statistics for one series."""
        obs_dates, vintages, values_by_key = self._collect_vintage_map(
            series_id,
            start_date=start_date,
            end_date=end_date,
            as_of_ts=as_of_ts,
        )
        return self._compute_release_lag_summary(
            series_id,
            obs_dates,
            vintages,
            values_by_key,
        )

    def build_revision_triangle(
        self,
        series_id: str,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        as_of_ts: datetime | str | int | None = None,
        *,
        carry_forward: bool = True,
    ) -> RevisionTriangle:
        """Build an obs_date x vintage_ts revision-triangle matrix and lag statistics."""
        obs_dates, vintages, values_by_key = self._collect_vintage_map(
            series_id,
            start_date=start_date,
            end_date=end_date,
            as_of_ts=as_of_ts,
        )

        matrix: list[list[float | None]] = []
        for obs_dt in obs_dates:
            row: list[float | None] = []
            current_val: float | None = None
            for vt in vintages:
                exact = values_by_key.get((obs_dt, vt))
                if carry_forward:
                    if exact is not None:
                        current_val = exact
                    row.append(current_val)
                else:
                    row.append(exact)
            matrix.append(row)

        lag_stats = self._compute_release_lag_summary(
            series_id,
            obs_dates,
            vintages,
            values_by_key,
        )
        return RevisionTriangle(
            series_id=series_id,
            obs_dates=obs_dates,
            vintages=vintages,
            matrix=matrix,
            release_lag_stats=lag_stats,
        )

    def rolling_aggregate(
        self,
        series_id: str,
        as_of_ts: datetime | str | int,
        agg: str = "mean",
        window: int | None = None,
        start_date: date | str | None = None,
        end_date: date | str | None = None,
        min_periods: int | None = None,
    ) -> list[RollingPoint]:
        """Compute windowed rolling or growth-rate aggregates on an AS OF series."""
        if agg not in SUPPORTED_ROLLING_AGGREGATIONS:
            raise ValueError(
                f"Unsupported rolling aggregation {agg!r}; expected one of "
                f"{sorted(SUPPORTED_ROLLING_AGGREGATIONS)}"
            )

        norm_start = parse_obs_date(start_date) if start_date is not None else None
        norm_end = parse_obs_date(end_date) if end_date is not None else None

        if agg in {"mean", "sum", "min", "max"}:
            if window is None or isinstance(window, bool) or not isinstance(window, int) or window < 1:
                raise ValueError(f"window must be an integer >= 1 for rolling {agg!r}")
            eff_min = window if min_periods is None else min_periods
            if (
                isinstance(eff_min, bool)
                or not isinstance(eff_min, int)
                or eff_min < 1
                or eff_min > window
            ):
                raise ValueError("min_periods must be an integer between 1 and window")
        else:
            if window is not None and (
                isinstance(window, bool) or not isinstance(window, int) or window < 1
            ):
                raise ValueError("window must be an integer >= 1")
            if min_periods is not None:
                raise ValueError(
                    "min_periods is only supported for window aggregations (mean, sum, min, max)"
                )
            eff_min = 1

        if norm_start is not None and norm_end is not None and norm_start > norm_end:
            return []

        rows = self.query_as_of(
            series_id,
            as_of_ts,
            start_date=None,
            end_date=norm_end,
        )
        if not rows:
            return []

        points: list[RollingPoint] = []
        if agg in {"mean", "sum", "min", "max"}:
            assert window is not None
            for idx, (obs_dt, raw_val, vt) in enumerate(rows):
                win_vals = [r[1] for r in rows[max(0, idx - window + 1) : idx + 1]]
                if len(win_vals) < eff_min:
                    calc: float | None = None
                elif agg == "sum":
                    calc = sum(win_vals)
                elif agg == "mean":
                    calc = sum(win_vals) / len(win_vals)
                elif agg == "min":
                    calc = min(win_vals)
                else:
                    calc = max(win_vals)
                points.append(
                    RollingPoint(
                        obs_date=obs_dt,
                        raw_value=raw_val,
                        value=calc,
                        vintage_ts=vt,
                    )
                )
        elif agg == "yoy_pct":
            by_date = {obs_dt: raw_val for obs_dt, raw_val, _ in rows}
            for idx, (obs_dt, raw_val, vt) in enumerate(rows):
                if window is None:
                    prev_val = by_date.get(_shift_years(obs_dt, -1))
                elif idx >= window:
                    prev_val = rows[idx - window][1]
                else:
                    prev_val = None

                if prev_val is None or prev_val == 0.0:
                    calc = None
                else:
                    candidate = ((raw_val / prev_val) - 1.0) * 100.0
                    calc = candidate if math.isfinite(candidate) else None
                points.append(
                    RollingPoint(
                        obs_date=obs_dt,
                        raw_value=raw_val,
                        value=calc,
                        vintage_ts=vt,
                    )
                )
        else:  # agg == "qoq_ann"
            step = 1 if window is None else window
            for idx, (obs_dt, raw_val, vt) in enumerate(rows):
                if idx < step:
                    calc = None
                else:
                    prev_val = rows[idx - step][1]
                    if prev_val == 0.0:
                        calc = None
                    else:
                        try:
                            candidate = (((raw_val / prev_val) ** 4) - 1.0) * 100.0
                            calc = candidate if math.isfinite(candidate) else None
                        except OverflowError:
                            calc = None
                points.append(
                    RollingPoint(
                        obs_date=obs_dt,
                        raw_value=raw_val,
                        value=calc,
                        vintage_ts=vt,
                    )
                )

        if norm_start is not None:
            return [pt for pt in points if pt.obs_date >= norm_start]
        return points
