"""Record-level counting for ``sdk:store-assert`` ``RECORDS`` checks (FND-3571).

Pure functions over bytes already fetched from the store: no I/O, no Temporal.
Parquet, JSONL and Avro rows are all turned into plain Python values, so one
condition means the same thing in any format.

pyarrow is imported only inside :func:`count_parquet`, and fastavro only inside
:func:`count_avro`: neither is a core SDK dependency, and importing this module
(which every worker does) must not load them.
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Protocol
from urllib.parse import unquote

import msgspec

from application_sdk.errors.leaves import DataIntegrityError, UnimplementedError

if TYPE_CHECKING:
    from pyarrow.parquet import ParquetFile

#: Rows decoded per parquet batch; bounds memory to one batch of the projected
#: columns rather than a whole file.
PARQUET_BATCH_ROWS = 10_000


@dataclass(kw_only=True)
class ParquetUnavailableError(UnimplementedError):
    """pyarrow is not installed on this worker, so parquet cannot be read."""

    code: ClassVar[str] = "UNIMPLEMENTED_STORE_ASSERT_PARQUET"
    message: str = "parquet checks need pyarrow, which this app does not install"


@dataclass(kw_only=True)
class AvroUnavailableError(UnimplementedError):
    """fastavro is not installed on this worker, so Avro cannot be read."""

    code: ClassVar[str] = "UNIMPLEMENTED_STORE_ASSERT_AVRO"
    message: str = "avro checks need fastavro, which this app does not install"


@dataclass(kw_only=True)
class MalformedRecordsError(DataIntegrityError):
    """A file's contents are not records in the declared format."""

    code: ClassVar[str] = "DATA_INTEGRITY_STORE_ASSERT_MALFORMED_RECORDS"


class Condition(Protocol):
    """What :func:`record_matches` needs from a condition."""

    @property
    def path(self) -> tuple[str, ...]: ...

    def holds(self, value: object) -> bool: ...


class _Missing:
    """The field is not in the record at all (distinct from a null value)."""

    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()


def partition_fields(key: str, listing_prefix: str) -> dict[str, str]:
    """Hive partition values from the directories between *listing_prefix* and
    the file: ``.../type_name=Table/part-0.parquet`` gives ``{"type_name":
    "Table"}``. Writers that partition this way leave the column out of the
    file, so a condition on it can only be answered from the path."""
    relative = key[len(listing_prefix) :] if key.startswith(listing_prefix) else key
    fields: dict[str, str] = {}
    for segment in relative.split("/")[:-1]:
        name, sep, value = segment.partition("=")
        if sep and name:
            fields[unquote(name)] = unquote(value)
    return fields


def lookup(
    record: Mapping[str, Any], path: Sequence[str], partitions: Mapping[str, str]
) -> object:
    """The value at dotted *path*, or :data:`MISSING`.

    The first segment is a column (or JSONL key); a column the file lacks falls
    back to a Hive partition value. Later segments walk nested objects — struct
    columns, JSON objects, and string columns holding JSON (publish stores
    whole entities that way), which are parsed on demand.
    """
    head = path[0]
    if head in record:
        value: object = record[head]
    elif head in partitions:
        value = partitions[head]
    else:
        return MISSING
    for segment in path[1:]:
        if isinstance(value, (str, bytes)):
            try:
                value = msgspec.json.decode(value)
            except (msgspec.DecodeError, UnicodeDecodeError):
                return MISSING
        if not isinstance(value, Mapping) or segment not in value:
            return MISSING
        value = value[segment]
    return value


def has_value(value: object) -> bool:
    """Present, not null, and not empty (``""``, ``[]``, ``{}``)."""
    if value is MISSING or value is None:
        return False
    if isinstance(value, (str, bytes, list, tuple, dict)):
        return len(value) > 0
    return True


def equals(actual: object, expected: object) -> bool:
    """Type-aware equality: ``True`` never equals ``1``, and a string never
    equals a number, so a condition cannot pass by coercion."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is bool and type(expected) is bool and actual == expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return actual == expected
    if isinstance(expected, str) and isinstance(actual, str):
        return actual == expected
    return False


def record_matches(
    record: Mapping[str, Any],
    conditions: Iterable[Condition],
    partitions: Mapping[str, str],
) -> bool:
    """Whether every condition holds for *record*."""
    return all(c.holds(lookup(record, c.path, partitions)) for c in conditions)


def _lines(data: bytes) -> Iterator[bytes]:
    """Each ``\\n``-separated line of *data*, one at a time.

    ``bytes.splitlines()`` would build every line up front: millions of short
    records cost several times the file's size before the first is counted.
    A trailing ``\\r`` is JSON whitespace, so CRLF files parse unchanged.
    """
    start = 0
    while start < len(data):
        end = data.find(b"\n", start)
        if end == -1:
            end = len(data)
        yield data[start:end]
        start = end + 1


def count_jsonl(
    data: bytes, conditions: Sequence[Condition], partitions: Mapping[str, str]
) -> tuple[int, int]:
    """Rows and matching rows in a JSON Lines file.

    Raises:
        MalformedRecordsError: A non-blank line is not a JSON object.
    """
    scanned = matched = 0
    for line in _lines(data):
        if not line.strip():
            continue
        try:
            record = msgspec.json.decode(line)
        except (msgspec.DecodeError, UnicodeDecodeError) as exc:
            raise MalformedRecordsError(message="a line is not valid JSON") from exc
        if not isinstance(record, dict):
            raise MalformedRecordsError(message="a line is not a JSON object")
        scanned += 1
        matched += record_matches(record, conditions, partitions)
    return scanned, matched


def count_parquet(
    data: bytes, conditions: Sequence[Condition], partitions: Mapping[str, str]
) -> tuple[int, int]:
    """Rows and matching rows in a parquet file.

    Reads only the columns the conditions name; with no conditions, only the
    footer's row count.

    Raises:
        ParquetUnavailableError: pyarrow is not installed.
        MalformedRecordsError: *data* is not a parquet file, or a page in it
            cannot be decoded.
    """
    try:
        import pyarrow as pa  # noqa: PLC0415 — optional extra; see module docstring
        import pyarrow.parquet as pq  # noqa: PLC0415
    except ImportError as exc:
        raise ParquetUnavailableError() from exc
    try:
        parquet_file = pq.ParquetFile(pa.BufferReader(data))
    except (pa.ArrowException, OSError) as exc:
        raise MalformedRecordsError(message="not a parquet file") from exc
    # A readable footer says nothing about the pages: a corrupt or truncated
    # one only fails when its batch is decoded.
    try:
        return _count_parquet_rows(parquet_file, conditions, partitions)
    except (pa.ArrowException, OSError) as exc:
        raise MalformedRecordsError(message="a data page could not be decoded") from exc


def _count_parquet_rows(
    parquet_file: ParquetFile,
    conditions: Sequence[Condition],
    partitions: Mapping[str, str],
) -> tuple[int, int]:
    """:func:`count_parquet` past the footer; pyarrow errors propagate."""
    rows = parquet_file.metadata.num_rows
    if not conditions:
        return rows, rows
    columns = sorted(
        {c.path[0] for c in conditions} & set(parquet_file.schema_arrow.names)
    )
    if not columns:
        # Every condition is answered by partitions or MISSING: same for each row.
        return rows, rows if record_matches({}, conditions, partitions) else 0
    matched = 0
    for batch in parquet_file.iter_batches(
        batch_size=PARQUET_BATCH_ROWS, columns=columns
    ):
        matched += sum(
            record_matches(record, conditions, partitions)
            for record in batch.to_pylist()
        )
    return rows, matched


def count_avro(
    data: bytes, conditions: Sequence[Condition], partitions: Mapping[str, str]
) -> tuple[int, int]:
    """Rows and matching rows in an Avro object container file.

    Records are decoded one at a time, so memory holds one record, not the file.

    fastavro has no common base error: corrupt bytes surface as whatever the
    codec or decoder hit (``zlib.error``, ``LZMAError``, ``IndexError``,
    ``KeyError``, ...). Both handlers are therefore broad, and wrap only the
    fastavro calls, so an error in matching a record still propagates.

    Raises:
        AvroUnavailableError: fastavro is not installed, or it cannot read the
            file's compression codec.
        MalformedRecordsError: *data* is not an Avro container file, or a block
            in it cannot be decoded.
    """
    try:
        import fastavro  # noqa: PLC0415 — not a core dependency; see module docstring
    except ImportError as exc:
        raise AvroUnavailableError() from exc
    try:
        records = iter(fastavro.reader(io.BytesIO(data)))
    except Exception as exc:
        raise MalformedRecordsError(message="not an Avro container file") from exc
    scanned = matched = 0
    while True:
        # A readable header says nothing about the blocks: a corrupt or
        # truncated one only fails when it is decoded.
        try:
            record = next(records)
        except StopIteration:
            return scanned, matched
        except Exception as exc:
            # An unknown codec, or one whose library is missing, is a plain
            # ValueError naming it. UnicodeDecodeError also says "codec", but
            # is a subclass and means corrupt text.
            if type(exc) is ValueError and "codec" in str(exc):
                raise AvroUnavailableError(
                    message="an avro file uses a compression codec this app cannot read"
                ) from exc
            raise MalformedRecordsError(
                message="an Avro block could not be decoded"
            ) from exc
        if not isinstance(record, dict):
            raise MalformedRecordsError(message="a record is not an Avro record")
        scanned += 1
        matched += record_matches(record, conditions, partitions)
