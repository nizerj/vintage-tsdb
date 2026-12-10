"""Binary append-only log codec for bitemporal vintage time-series records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
import struct
from typing import BinaryIO
import zlib

MAGIC_HEADER = b"VTSDB001"
FORMAT_VERSION = 1

HEADER_STRUCT = struct.Struct("<8sI")
HEADER_SIZE = HEADER_STRUCT.size

RECORD_LEN_STRUCT = struct.Struct("<I")
RECORD_BODY_STRUCT = struct.Struct("<iqdH")
CRC32_STRUCT = struct.Struct("<I")

MIN_PAYLOAD_SIZE = RECORD_BODY_STRUCT.size + 1
MAX_SERIES_ID_BYTES = 65535
MAX_PAYLOAD_SIZE = RECORD_BODY_STRUCT.size + MAX_SERIES_ID_BYTES

_EPOCH_DATE = date(1970, 1, 1)
_EPOCH_ORDINAL = _EPOCH_DATE.toordinal()
_EPOCH_DATETIME = datetime(1970, 1, 1, tzinfo=timezone.utc)


class CodecError(Exception):
    """Raised when a binary log header or record frame is invalid or corrupted."""


@dataclass(frozen=True, slots=True)
class VintageRecord:
    """Single immutable bitemporal record."""

    series_id: str
    obs_date: date
    vintage_ts: datetime
    value: float


def parse_obs_date(obs_date: date | str) -> date:
    """Normalize a date or YYYY-MM-DD string to a datetime.date."""
    if isinstance(obs_date, datetime):
        raise TypeError("obs_date must be a date or ISO date string, not datetime")
    if isinstance(obs_date, date):
        return obs_date
    if isinstance(obs_date, str):
        try:
            return date.fromisoformat(obs_date)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO obs_date {obs_date!r}: {exc}") from exc
    raise TypeError(f"Expected date or str for obs_date, got {type(obs_date).__name__}")


def parse_vintage_ts(vintage_ts: datetime | str | int) -> datetime:
    """Normalize a datetime, ISO-8601 string, or epoch microseconds to UTC datetime."""
    if isinstance(vintage_ts, bool):
        raise TypeError("vintage_ts cannot be a bool")
    if isinstance(vintage_ts, int):
        return _EPOCH_DATETIME + timedelta(microseconds=vintage_ts)
    if isinstance(vintage_ts, str):
        try:
            dt = datetime.fromisoformat(vintage_ts)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO vintage_ts {vintage_ts!r}: {exc}") from exc
    elif isinstance(vintage_ts, datetime):
        dt = vintage_ts
    else:
        raise TypeError(
            f"Expected datetime, str, or int for vintage_ts, got {type(vintage_ts).__name__}"
        )

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def date_to_days(obs_date: date) -> int:
    """Convert a calendar date to signed days since 1970-01-01."""
    return obs_date.toordinal() - _EPOCH_ORDINAL


def days_to_date(days: int) -> date:
    """Convert signed days since 1970-01-01 back to a calendar date."""
    try:
        return date.fromordinal(_EPOCH_ORDINAL + days)
    except (ValueError, OverflowError) as exc:
        raise CodecError(f"Invalid obs_date_days value {days}: {exc}") from exc


def datetime_to_us(vintage_ts: datetime) -> int:
    """Convert a UTC-normalized datetime to signed microseconds since Unix epoch."""
    utc_dt = parse_vintage_ts(vintage_ts)
    delta = utc_dt - _EPOCH_DATETIME
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def us_to_datetime(us: int) -> datetime:
    """Convert signed microseconds since Unix epoch to a UTC datetime."""
    try:
        return _EPOCH_DATETIME + timedelta(microseconds=us)
    except (ValueError, OverflowError) as exc:
        raise CodecError(f"Invalid vintage_ts_us value {us}: {exc}") from exc


def encode_header(version: int = FORMAT_VERSION) -> bytes:
    """Encode the 12-byte binary log file header."""
    if version != FORMAT_VERSION:
        raise CodecError(f"Unsupported format version {version}")
    return HEADER_STRUCT.pack(MAGIC_HEADER, version)


def validate_header(data: bytes) -> int:
    """Validate a binary log file header and return its format version."""
    if len(data) != HEADER_SIZE:
        raise CodecError(
            f"Invalid header length: expected {HEADER_SIZE} bytes, got {len(data)}"
        )
    magic, version = HEADER_STRUCT.unpack(data)
    if magic != MAGIC_HEADER:
        raise CodecError(f"Invalid magic header: expected {MAGIC_HEADER!r}, got {magic!r}")
    if version != FORMAT_VERSION:
        raise CodecError(f"Unsupported format version: {version}")
    return version


def encode_record(
    series_id: str,
    obs_date: date | str,
    vintage_ts: datetime | str | int,
    value: float,
) -> bytes:
    """Encode a single bitemporal record into a CRC32-framed binary record."""
    if not isinstance(series_id, str) or not series_id:
        raise ValueError("series_id must be a non-empty string")
    series_bytes = series_id.encode("utf-8")
    series_len = len(series_bytes)
    if series_len > MAX_SERIES_ID_BYTES:
        raise ValueError(
            f"series_id UTF-8 length {series_len} exceeds max {MAX_SERIES_ID_BYTES}"
        )

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"value must be numeric, got {type(value).__name__}")
    float_val = float(value)
    if not math.isfinite(float_val):
        raise ValueError(f"value must be finite, got {value!r}")

    norm_date = parse_obs_date(obs_date)
    norm_ts = parse_vintage_ts(vintage_ts)
    obs_days = date_to_days(norm_date)
    ts_us = datetime_to_us(norm_ts)

    body = RECORD_BODY_STRUCT.pack(obs_days, ts_us, float_val, series_len)
    payload = body + series_bytes
    crc = zlib.crc32(payload) & 0xFFFFFFFF

    return RECORD_LEN_STRUCT.pack(len(payload)) + payload + CRC32_STRUCT.pack(crc)


def _decode_payload_and_crc(payload: bytes, crc_bytes: bytes) -> VintageRecord:
    """Verify payload CRC32 and unpack payload fields into a VintageRecord."""
    if len(crc_bytes) != CRC32_STRUCT.size:
        raise CodecError("Truncated CRC32 trailer")
    (expected_crc,) = CRC32_STRUCT.unpack(crc_bytes)
    actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise CodecError(
            f"CRC32 mismatch: expected 0x{expected_crc:08x}, computed 0x{actual_crc:08x}"
        )

    if len(payload) < MIN_PAYLOAD_SIZE:
        raise CodecError(f"Record payload too short: {len(payload)} bytes")

    obs_days, ts_us, value, series_len = RECORD_BODY_STRUCT.unpack(
        payload[: RECORD_BODY_STRUCT.size]
    )
    expected_payload_len = RECORD_BODY_STRUCT.size + series_len
    if series_len == 0 or len(payload) != expected_payload_len:
        raise CodecError(
            f"Payload length mismatch: header declares {expected_payload_len}, "
            f"frame has {len(payload)}"
        )

    try:
        series_id = payload[RECORD_BODY_STRUCT.size :].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CodecError(f"Invalid UTF-8 in series_id: {exc}") from exc

    return VintageRecord(
        series_id=series_id,
        obs_date=days_to_date(obs_days),
        vintage_ts=us_to_datetime(ts_us),
        value=value,
    )


def decode_frame(frame: bytes) -> VintageRecord:
    """Decode and verify a complete single-record binary frame."""
    min_frame = RECORD_LEN_STRUCT.size + MIN_PAYLOAD_SIZE + CRC32_STRUCT.size
    if len(frame) < min_frame:
        raise CodecError(f"Truncated frame: got {len(frame)} bytes, need at least {min_frame}")

    (record_len,) = RECORD_LEN_STRUCT.unpack(frame[: RECORD_LEN_STRUCT.size])
    if record_len < MIN_PAYLOAD_SIZE or record_len > MAX_PAYLOAD_SIZE:
        raise CodecError(f"Invalid record_len: {record_len}")

    expected_total = RECORD_LEN_STRUCT.size + record_len + CRC32_STRUCT.size
    if len(frame) != expected_total:
        raise CodecError(
            f"Frame size mismatch: expected {expected_total} bytes, got {len(frame)}"
        )

    payload_start = RECORD_LEN_STRUCT.size
    payload_end = payload_start + record_len
    return _decode_payload_and_crc(
        frame[payload_start:payload_end],
        frame[payload_end : payload_end + CRC32_STRUCT.size],
    )


def read_next_record(stream: BinaryIO) -> tuple[int, VintageRecord] | None:
    """Read the next framed record from stream, returning None on clean EOF."""
    offset = stream.tell()
    len_bytes = stream.read(RECORD_LEN_STRUCT.size)
    if not len_bytes:
        return None
    if len(len_bytes) < RECORD_LEN_STRUCT.size:
        raise CodecError(
            f"Truncated record_len at offset {offset}: got {len(len_bytes)} bytes"
        )

    (record_len,) = RECORD_LEN_STRUCT.unpack(len_bytes)
    if record_len < MIN_PAYLOAD_SIZE or record_len > MAX_PAYLOAD_SIZE:
        raise CodecError(f"Invalid record_len {record_len} at offset {offset}")

    needed = record_len + CRC32_STRUCT.size
    rest = stream.read(needed)
    if len(rest) < needed:
        raise CodecError(
            f"Truncated record body at offset {offset}: expected {needed} bytes, got {len(rest)}"
        )

    record = _decode_payload_and_crc(rest[:record_len], rest[record_len:])
    return offset, record


def decode_record_at(stream: BinaryIO, offset: int) -> tuple[VintageRecord, int]:
    """Seek to offset and decode one framed record, returning (record, next_offset)."""
    if offset < HEADER_SIZE:
        raise CodecError(f"Invalid record offset {offset} (< {HEADER_SIZE})")
    stream.seek(offset)
    result = read_next_record(stream)
    if result is None:
        raise CodecError(f"Unexpected EOF when reading record at offset {offset}")
    _, record = result
    return record, stream.tell()
