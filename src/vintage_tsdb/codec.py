"""Binary append-only log codec for bitemporal vintage time-series records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
import struct
from typing import BinaryIO, Iterable
import zlib

MAGIC_HEADER = b"VTSDB001"
FORMAT_VERSION = 1

BLOCK_MAGIC = b"VTSBLK01"
BLOCK_VERSION = 1

HEADER_STRUCT = struct.Struct("<8sI")
HEADER_SIZE = HEADER_STRUCT.size

BLOCK_HEADER_STRUCT = struct.Struct("<8sHIII")
BLOCK_HEADER_SIZE = BLOCK_HEADER_STRUCT.size

RECORD_LEN_STRUCT = struct.Struct("<I")
RECORD_BODY_STRUCT = struct.Struct("<iqdH")
CRC32_STRUCT = struct.Struct("<I")

_XOR_ZERO_CTRL = 0x80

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


@dataclass(frozen=True, slots=True)
class BlockTelemetry:
    """Compression and integrity telemetry for a delta-encoded binary block."""

    record_count: int
    raw_bytes: int
    compressed_bytes: int
    compression_ratio: float
    bytes_per_record: float
    crc32: int

    def to_dict(self) -> dict[str, int | float]:
        """Serialize block telemetry into JSON-compatible primitives."""
        return {
            "record_count": self.record_count,
            "raw_bytes": self.raw_bytes,
            "compressed_bytes": self.compressed_bytes,
            "compression_ratio": self.compression_ratio,
            "bytes_per_record": self.bytes_per_record,
            "crc32": self.crc32,
        }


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


def _zigzag_encode(n: int) -> int:
    """Map signed integers to non-negative integers with small magnitudes."""
    return (n << 1) if n >= 0 else ((-n) << 1) - 1


def _zigzag_decode(z: int) -> int:
    """Invert zigzag encoding back to a signed integer."""
    return (z >> 1) ^ -(z & 1)


def _encode_uvarint(value: int, out: bytearray) -> None:
    """Append an unsigned LEB128 varint to out."""
    if value < 0:
        raise ValueError("uvarint value must be non-negative")
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def _decode_uvarint(buf: bytes | memoryview, pos: int, end: int) -> tuple[int, int]:
    """Read an unsigned LEB128 varint from buf[pos:end], returning (value, next_pos)."""
    result = 0
    shift = 0
    while pos < end:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 128:
            raise CodecError("Varint exceeds maximum encoded length")
    raise CodecError("Truncated varint in block payload")


def _normalize_block_record(
    item: VintageRecord | tuple[str, date | str, datetime | str | int, float],
) -> tuple[str, bytes, int, int, float]:
    """Validate and normalize one record input for block encoding."""
    if isinstance(item, VintageRecord):
        series_id = item.series_id
        obs_date = item.obs_date
        vintage_ts = item.vintage_ts
        value = item.value
    elif isinstance(item, tuple) and len(item) == 4:
        series_id, obs_date, vintage_ts, value = item
    else:
        raise TypeError(
            "Block record must be a VintageRecord or 4-tuple "
            "(series_id, obs_date, vintage_ts, value)"
        )

    if not isinstance(series_id, str) or not series_id:
        raise ValueError("series_id must be a non-empty string")
    series_bytes = series_id.encode("utf-8")
    if len(series_bytes) > MAX_SERIES_ID_BYTES:
        raise ValueError(
            f"series_id UTF-8 length {len(series_bytes)} exceeds max {MAX_SERIES_ID_BYTES}"
        )

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"value must be numeric, got {type(value).__name__}")
    float_val = float(value)
    if not math.isfinite(float_val):
        raise ValueError(f"value must be finite, got {value!r}")

    norm_date = parse_obs_date(obs_date)
    norm_ts = parse_vintage_ts(vintage_ts)
    return (
        series_id,
        series_bytes,
        date_to_days(norm_date),
        datetime_to_us(norm_ts),
        float_val,
    )


def _build_block_telemetry(
    record_count: int,
    raw_bytes: int,
    compressed_bytes: int,
    crc32: int,
) -> BlockTelemetry:
    """Construct BlockTelemetry with safe zero-record handling."""
    if record_count == 0:
        ratio = 1.0
        bpr = 0.0
    else:
        ratio = raw_bytes / compressed_bytes
        bpr = compressed_bytes / record_count
    return BlockTelemetry(
        record_count=record_count,
        raw_bytes=raw_bytes,
        compressed_bytes=compressed_bytes,
        compression_ratio=ratio,
        bytes_per_record=bpr,
        crc32=crc32,
    )


def encode_block_with_telemetry(
    records: Iterable[VintageRecord | tuple[str, date | str, datetime | str | int, float]],
) -> tuple[bytes, BlockTelemetry]:
    """Encode records into a delta-encoded, CRC32-verified binary block with telemetry."""
    series_table: list[bytes] = []
    series_indices: dict[bytes, int] = {}
    normalized: list[tuple[int, int, int, float]] = []
    raw_bytes = 0

    for item in records:
        _, series_bytes, obs_days, ts_us, float_val = _normalize_block_record(item)
        s_idx = series_indices.get(series_bytes)
        if s_idx is None:
            s_idx = len(series_table)
            series_indices[series_bytes] = s_idx
            series_table.append(series_bytes)
        normalized.append((s_idx, obs_days, ts_us, float_val))
        raw_bytes += (
            RECORD_LEN_STRUCT.size
            + RECORD_BODY_STRUCT.size
            + len(series_bytes)
            + CRC32_STRUCT.size
        )

    record_count = len(normalized)
    if record_count > 0xFFFFFFFF or raw_bytes > 0xFFFFFFFF:
        raise ValueError("Block exceeds maximum 32-bit record_count or raw_bytes limit")

    payload = bytearray()
    _encode_uvarint(len(series_table), payload)
    for s_bytes in series_table:
        _encode_uvarint(len(s_bytes), payload)
        payload.extend(s_bytes)

    multi_series = len(series_table) > 1
    prev_days = 0
    prev_days_delta = 0
    prev_ts_us = 0
    prev_ts_delta = 0
    prev_val_int = 0

    for s_idx, obs_days, ts_us, float_val in normalized:
        if multi_series:
            _encode_uvarint(s_idx, payload)

        days_delta = obs_days - prev_days
        days_dod = days_delta - prev_days_delta
        _encode_uvarint(_zigzag_encode(days_dod), payload)
        prev_days = obs_days
        prev_days_delta = days_delta

        ts_delta = ts_us - prev_ts_us
        ts_dod = ts_delta - prev_ts_delta
        _encode_uvarint(_zigzag_encode(ts_dod), payload)
        prev_ts_us = ts_us
        prev_ts_delta = ts_delta

        val_int = int.from_bytes(struct.pack(">d", float_val), "big")
        xor_int = val_int ^ prev_val_int
        if xor_int == 0:
            payload.append(_XOR_ZERO_CTRL)
        else:
            xor_bytes = xor_int.to_bytes(8, "big")
            lead = 0
            while lead < 7 and xor_bytes[lead] == 0:
                lead += 1
            trail = 0
            while trail < (7 - lead) and xor_bytes[7 - trail] == 0:
                trail += 1
            payload.append((lead << 3) | trail)
            payload.extend(xor_bytes[lead : 8 - trail])
        prev_val_int = val_int

    payload_bytes = bytes(payload)
    header = BLOCK_HEADER_STRUCT.pack(
        BLOCK_MAGIC,
        BLOCK_VERSION,
        record_count,
        raw_bytes,
        len(payload_bytes),
    )
    body = header + payload_bytes
    crc = zlib.crc32(body) & 0xFFFFFFFF
    block_bytes = body + CRC32_STRUCT.pack(crc)
    telemetry = _build_block_telemetry(record_count, raw_bytes, len(block_bytes), crc)
    return block_bytes, telemetry


def encode_block(
    records: Iterable[VintageRecord | tuple[str, date | str, datetime | str | int, float]],
) -> bytes:
    """Encode records into a delta-encoded, CRC32-verified binary block."""
    block_bytes, _ = encode_block_with_telemetry(records)
    return block_bytes


def decode_block_with_telemetry(data: bytes) -> tuple[list[VintageRecord], BlockTelemetry]:
    """Decode and CRC32-verify a delta-encoded binary block, returning records and telemetry."""
    min_size = BLOCK_HEADER_SIZE + CRC32_STRUCT.size
    if len(data) < min_size:
        raise CodecError(
            f"Truncated block: got {len(data)} bytes, need at least {min_size}"
        )

    magic, version, record_count, raw_bytes, payload_len = BLOCK_HEADER_STRUCT.unpack(
        data[:BLOCK_HEADER_SIZE]
    )
    if magic != BLOCK_MAGIC:
        raise CodecError(f"Invalid block magic: expected {BLOCK_MAGIC!r}, got {magic!r}")
    if version != BLOCK_VERSION:
        raise CodecError(f"Unsupported block version: {version}")

    expected_total = BLOCK_HEADER_SIZE + payload_len + CRC32_STRUCT.size
    if len(data) != expected_total:
        raise CodecError(
            f"Block size mismatch: expected {expected_total} bytes, got {len(data)}"
        )

    body_end = BLOCK_HEADER_SIZE + payload_len
    (expected_crc,) = CRC32_STRUCT.unpack(data[body_end:expected_total])
    actual_crc = zlib.crc32(data[:body_end]) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise CodecError(
            f"Block CRC32 mismatch: expected 0x{expected_crc:08x}, computed 0x{actual_crc:08x}"
        )

    payload = memoryview(data)[BLOCK_HEADER_SIZE:body_end]
    pos = 0
    end = payload_len

    series_count, pos = _decode_uvarint(payload, pos, end)
    if record_count > 0 and series_count == 0:
        raise CodecError("Non-empty block declares zero series in dictionary")

    series_table: list[str] = []
    for _ in range(series_count):
        s_len, pos = _decode_uvarint(payload, pos, end)
        if s_len == 0 or s_len > MAX_SERIES_ID_BYTES:
            raise CodecError(f"Invalid series_id length in block dictionary: {s_len}")
        if pos + s_len > end:
            raise CodecError("Truncated series_id in block dictionary")
        try:
            s_id = bytes(payload[pos : pos + s_len]).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CodecError(f"Invalid UTF-8 in block series_id: {exc}") from exc
        pos += s_len
        series_table.append(s_id)

    multi_series = series_count > 1
    single_series_id = series_table[0] if series_count == 1 else ""
    prev_days = 0
    prev_days_delta = 0
    prev_ts_us = 0
    prev_ts_delta = 0
    prev_val_int = 0

    records: list[VintageRecord] = []
    for _ in range(record_count):
        if multi_series:
            s_idx, pos = _decode_uvarint(payload, pos, end)
            if s_idx >= series_count:
                raise CodecError(f"Series index {s_idx} out of range ({series_count})")
            series_id = series_table[s_idx]
        else:
            series_id = single_series_id

        z_days, pos = _decode_uvarint(payload, pos, end)
        days_dod = _zigzag_decode(z_days)
        days_delta = prev_days_delta + days_dod
        obs_days = prev_days + days_delta
        prev_days = obs_days
        prev_days_delta = days_delta

        z_ts, pos = _decode_uvarint(payload, pos, end)
        ts_dod = _zigzag_decode(z_ts)
        ts_delta = prev_ts_delta + ts_dod
        ts_us = prev_ts_us + ts_delta
        prev_ts_us = ts_us
        prev_ts_delta = ts_delta

        if pos >= end:
            raise CodecError("Truncated float XOR control byte in block payload")
        ctrl = payload[pos]
        pos += 1
        if ctrl == _XOR_ZERO_CTRL:
            xor_int = 0
        elif ctrl < 64:
            lead = (ctrl >> 3) & 0x07
            trail = ctrl & 0x07
            mid_len = 8 - lead - trail
            if mid_len <= 0 or pos + mid_len > end:
                raise CodecError("Truncated float XOR payload in block")
            xor_bytes = (
                (b"\x00" * lead)
                + bytes(payload[pos : pos + mid_len])
                + (b"\x00" * trail)
            )
            pos += mid_len
            xor_int = int.from_bytes(xor_bytes, "big")
        else:
            raise CodecError(f"Invalid float XOR control byte: 0x{ctrl:02x}")

        val_int = prev_val_int ^ xor_int
        float_val = struct.unpack(">d", val_int.to_bytes(8, "big"))[0]
        if not math.isfinite(float_val):
            raise CodecError(f"Non-finite float value decoded in block: {float_val!r}")
        prev_val_int = val_int

        records.append(
            VintageRecord(
                series_id=series_id,
                obs_date=days_to_date(obs_days),
                vintage_ts=us_to_datetime(ts_us),
                value=float_val,
            )
        )

    if pos != end:
        raise CodecError(
            f"Block payload has {end - pos} unparsed trailing bytes"
        )

    telemetry = _build_block_telemetry(record_count, raw_bytes, len(data), actual_crc)
    return records, telemetry


def decode_block(data: bytes) -> list[VintageRecord]:
    """Decode and CRC32-verify a delta-encoded binary block."""
    records, _ = decode_block_with_telemetry(data)
    return records


def read_next_block(
    stream: BinaryIO,
) -> tuple[int, list[VintageRecord], BlockTelemetry] | None:
    """Read the next delta-encoded block from stream, returning None on clean EOF."""
    offset = stream.tell()
    header = stream.read(BLOCK_HEADER_SIZE)
    if not header:
        return None
    if len(header) < BLOCK_HEADER_SIZE:
        raise CodecError(
            f"Truncated block header at offset {offset}: got {len(header)} bytes"
        )

    magic, version, _, _, payload_len = BLOCK_HEADER_STRUCT.unpack(header)
    if magic != BLOCK_MAGIC:
        raise CodecError(
            f"Invalid block magic at offset {offset}: expected {BLOCK_MAGIC!r}, got {magic!r}"
        )
    if version != BLOCK_VERSION:
        raise CodecError(f"Unsupported block version at offset {offset}: {version}")

    needed = payload_len + CRC32_STRUCT.size
    rest = stream.read(needed)
    if len(rest) < needed:
        raise CodecError(
            f"Truncated block body at offset {offset}: expected {needed} bytes, got {len(rest)}"
        )

    records, telemetry = decode_block_with_telemetry(header + rest)
    return offset, records, telemetry
