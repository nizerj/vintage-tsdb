"""vintage-tsdb: Bitemporal vintage time-series database."""

from .codec import (
    FORMAT_VERSION,
    HEADER_SIZE,
    MAGIC_HEADER,
    CodecError,
    VintageRecord,
)
from .engine import (
    SUPPORTED_AGGREGATIONS,
    IndexEntry,
    SeriesSummary,
    VintageTSDB,
)

__all__ = [
    "CodecError",
    "FORMAT_VERSION",
    "HEADER_SIZE",
    "IndexEntry",
    "MAGIC_HEADER",
    "SUPPORTED_AGGREGATIONS",
    "SeriesSummary",
    "VintageRecord",
    "VintageTSDB",
]
