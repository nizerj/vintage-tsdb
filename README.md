# vintage-tsdb

`vintage-tsdb` is a bitemporal time-series database implemented from scratch in the Python 3.14 standard library. It stores immutable historical releases for macroeconomic and operational series so callers can reconstruct the exact dataset available at any point in time (`AS OF`) and inspect full revision histories per observation date.

## Bitemporal Data Model

Every record is keyed by `(series_id, obs_date, vintage_ts, value)`:

- `series_id`: UTF-8 series identifier (for example, `US_REAL_GDP_QOQ`, `US_CPI_YOY`, `US_UNRATE`, `US_PAYROLLS`, `US_POLICY_RATE`).
- `obs_date`: calendar observation date (`YYYY-MM-DD`, stored as signed 32-bit days since `1970-01-01`).
- `vintage_ts`: UTC release/revision timestamp (stored as signed 64-bit microseconds since the Unix epoch).
- `value`: 64-bit IEEE-754 floating-point measurement (`float64`).

Appends are immutable: releasing a revised number for an existing `(series_id, obs_date)` appends a new record with a newer `vintage_ts` rather than overwriting history. Queries at `as_of_ts` filter records with `vintage_ts <= as_of_ts` and select the latest revision per `obs_date` using `(vintage_ts, offset)` ordering.

## Implemented Baseline

- **Binary Append-Only Log & Delta Blocks (`vintage_tsdb.codec`)**:
  - 12-byte file header (`VTSDB001` 8-byte magic + little-endian `uint32` format version).
  - Length-prefixed binary frames containing `record_len`, `obs_date_days` (`int32`), `vintage_ts_us` (`int64`), `value` (`float64`), `series_id_len` (`uint16`), UTF-8 `series_id`, and a `uint32` CRC32 checksum over the record payload.
  - Delta-of-delta + XOR-encoded `VTSBLK01` binary blocks with per-block CRC32 checksums and compression telemetry.
  - Explicit `CodecError` diagnostics on invalid headers, truncated frames, or CRC32 mismatches.
- **Storage Engine (`vintage_tsdb.engine`)**:
  - `VintageTSDB` opens or creates `.vts` log files and companion `.vtsb` block files, replays all valid frames on startup to rebuild the in-memory `series_id -> list[IndexEntry(offset, obs_date, vintage_ts)]` index, and supports `append`, `append_batch`, `query_as_of`, `query_revisions`, `aggregate_range` (`mean`, `sum`, `min`, `max`, `count`, `first`, `last`), `rolling_aggregate` (`mean`, `sum`, `min`, `max`, `yoy_pct`, `qoq_ann`), `build_revision_triangle`, `release_lag_stats`, `list_series`, and `verify_blocks` CRC32 block integrity checks.
- **Console Query Engine & CSV Export (`vintage_tsdb.query`)**:
  - Parses and executes `key=value` queries (such as `series=GDP asof=2023-06-30 agg=yoy_pct window=4`) with series alias resolution, date-only end-of-day UTC `asof` handling, and RFC 4180 CSV export for query results and revision triangles.
- **Expanded Synthetic Macro Fixtures (`vintage_tsdb.fixtures_loader`, `fixtures/macro_vintages.json`)**:
  - Deterministic multi-vintage macroeconomic dataset covering 5 series (`US_REAL_GDP_QOQ`, `US_CPI_YOY`, `US_UNRATE`, `US_PAYROLLS`, and `US_POLICY_RATE`) with realistic synthetic revision patterns across initial releases, monthly revisions, and annual benchmark updates.
- **HTTP JSON/CSV API & Chrome UI (`vintage_tsdb.server`)**:
  - Zero-dependency `http.server` exposing `/api/series`, `/api/as_of`, `/api/revisions`, `/api/triangle`, `/api/telemetry`, `/api/aggregate`, `/api/query`, `/api/verify`, `/api/export/query.csv`, `/api/export/triangle.csv`, and `/api/ingest`.
  - Self-contained offline HTML + SVG UI with an interactive Query Console (results table, SVG chart, preset chips, and CSV export), dual-vintage overlay lines, `Vintage B - Vintage A` delta bars, clickable Revision Triangle heatmap with CSV export, Block Storage Integrity panel with a "Verify blocks" CRC32 check reporting pass/fail counts, and live revision ingestion.
- **Test Suite (`tests/`)**:
  - Unit and integration coverage across codec framing/corruption detection, engine persistence/bitemporal semantics/aggregations, revision triangles, console query parsing, 5-series fixture loading, CRC32 block corruption detection, CSV output validation, and live HTTP API endpoints.

## Running Tests and Server

Run the test suite from the repository root:

```bash
pytest -v
```

Start the local HTTP API and revision comparison UI (default `http://127.0.0.1:8082`):

```bash
PYTHONPATH=src python3 -m vintage_tsdb.server
```

Useful server options:

```bash
PYTHONPATH=src python3 -m vintage_tsdb.server --host 127.0.0.1 --port 8082 --db vintage_tsdb.vts --fixtures fixtures/macro_vintages.json --no-browser
```

## Roadmap Beyond Baseline

The remaining multi-day engineering roadmap targets full production storage and query capabilities:

1. **Compressed Columnar Segments**: Compact immutable log runs into columnar blocks using delta-of-delta timestamp encoding and Gorilla/XOR floating-point compression (`< 2 bytes/reading`).
2. **WAL & `fsync` Crash Recovery**: Pre-allocated write-ahead log with `fsync` barriers and torn-tail truncation recovery verified across 500 `kill -9` crash-recovery runs.
3. **High-Throughput Ingestion**: Buffered batch writer, zero-copy framing, and partitioned segment builders targeting `500k+ readings/sec` ingestion.
4. **Windowed Resampling & SQL-Subset Planner**: Calendar resampling (`Q`, `M`, `W`, `D`), rollups, and a vectorized query planner supporting `AS OF` bitemporal joins.

## Done When Benchmark

- Exact value and vintage parity against `pandas` reference semantics across 500 randomized bitemporal revision queries.
- Columnar segment storage achieving `< 2 bytes/reading` on macroeconomic and sensor workloads.
- Sustained ingestion throughput exceeding `500,000 readings/sec`.
- Zero data loss or unrecoverable index state across 500 `kill -9` crash-recovery runs.
