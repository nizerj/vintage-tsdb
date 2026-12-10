"""Unit tests for binary log framing, header validation, and corruption detection."""

from datetime import date, datetime, timedelta, timezone
import io

import pytest

from vintage_tsdb.codec import (
    FORMAT_VERSION,
    HEADER_SIZE,
    MAGIC_HEADER,
    CodecError,
    VintageRecord,
    decode_frame,
    decode_record_at,
    encode_header,
    encode_record,
    read_next_record,
    validate_header,
)


def test_header_roundtrip_and_validation() -> None:
    header = encode_header()
    assert len(header) == HEADER_SIZE
    assert header.startswith(MAGIC_HEADER)
    assert validate_header(header) == FORMAT_VERSION

    with pytest.raises(CodecError, match="header length"):
        validate_header(header[:-1])

    with pytest.raises(CodecError, match="magic header"):
        validate_header(b"BADMAGIC" + header[8:])

    with pytest.raises(CodecError, match="Unsupported format version"):
        validate_header(MAGIC_HEADER + (99).to_bytes(4, "little"))


def test_record_roundtrip_and_timezone_normalization() -> None:
    tz_minus_5 = timezone(timedelta(hours=-5))
    ts_local = datetime(2025, 4, 28, 8, 30, 15, 123456, tzinfo=tz_minus_5)
    frame = encode_record("US_REAL_GDP_QOQ", "2025-01-01", ts_local, -1.75)

    record = decode_frame(frame)
    assert record == VintageRecord(
        series_id="US_REAL_GDP_QOQ",
        obs_date=date(2025, 1, 1),
        vintage_ts=datetime(2025, 4, 28, 13, 30, 15, 123456, tzinfo=timezone.utc),
        value=-1.75,
    )


def test_pre_epoch_dates_and_unicode_series_id() -> None:
    obs = date(1947, 1, 1)
    ts = datetime(1960, 7, 15, 12, 0, tzinfo=timezone.utc)
    frame = encode_record("BR_IPCA_MENSAL_µ", obs, ts, 4.125)
    record = decode_frame(frame)
    assert record.series_id == "BR_IPCA_MENSAL_µ"
    assert record.obs_date == obs
    assert record.vintage_ts == ts
    assert record.value == pytest.approx(4.125)


def test_stream_read_and_decode_at_offset() -> None:
    buf = io.BytesIO()
    buf.write(encode_header())
    off1 = buf.tell()
    buf.write(encode_record("S1", date(2024, 1, 1), "2024-02-01T00:00:00+00:00", 1.5))
    off2 = buf.tell()
    buf.write(encode_record("S1", date(2024, 2, 1), "2024-03-01T00:00:00+00:00", 2.5))

    buf.seek(HEADER_SIZE)
    first = read_next_record(buf)
    second = read_next_record(buf)
    eof = read_next_record(buf)

    assert first is not None and first[0] == off1 and first[1].value == 1.5
    assert second is not None and second[0] == off2 and second[1].value == 2.5
    assert eof is None

    rec2, next_off = decode_record_at(buf, off2)
    assert rec2.obs_date == date(2024, 2, 1)
    assert rec2.value == 2.5
    assert next_off == len(buf.getvalue())


def test_crc32_corruption_detection() -> None:
    frame = bytearray(encode_record("US_CPI_YOY", "2024-05-01", "2024-06-12T13:30:00Z", 3.3))

    # Flip a byte inside the payload (float value region)
    corrupted_payload = bytearray(frame)
    corrupted_payload[12] ^= 0xFF
    with pytest.raises(CodecError, match="CRC32 mismatch"):
        decode_frame(bytes(corrupted_payload))

    # Flip a byte inside the CRC32 trailer
    corrupted_crc = bytearray(frame)
    corrupted_crc[-1] ^= 0x01
    with pytest.raises(CodecError, match="CRC32 mismatch"):
        decode_frame(bytes(corrupted_crc))


def test_truncated_record_detection() -> None:
    frame = encode_record("US_UNRATE", "2024-08-01", "2024-09-06T13:30:00Z", 4.2)

    for cut in (1, 3, 4, 10, len(frame) - 1):
        with pytest.raises(CodecError):
            decode_frame(frame[:cut])

    stream = io.BytesIO(encode_header() + frame[:-2])
    stream.seek(HEADER_SIZE)
    with pytest.raises(CodecError, match="Truncated"):
        read_next_record(stream)

    len_only_stream = io.BytesIO(encode_header() + frame[:2])
    len_only_stream.seek(HEADER_SIZE)
    with pytest.raises(CodecError, match="Truncated"):
        read_next_record(len_only_stream)


def test_invalid_inputs_rejected() -> None:
    with pytest.raises(ValueError):
        encode_record("", "2024-01-01", "2024-02-01T00:00:00Z", 1.0)
    with pytest.raises(ValueError):
        encode_record("S1", "2024-01-01", "2024-02-01T00:00:00Z", float("nan"))
    with pytest.raises(TypeError):
        encode_record("S1", datetime(2024, 1, 1), "2024-02-01T00:00:00Z", 1.0)
    with pytest.raises(TypeError):
        encode_record("S1", "2024-01-01", "2024-02-01T00:00:00Z", True)
