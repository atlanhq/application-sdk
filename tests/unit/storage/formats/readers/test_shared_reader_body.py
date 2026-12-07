"""The parquet and JSON readers share one ``read`` / ``read_batches`` body."""

from __future__ import annotations

from pathlib import Path

import pytest

from application_sdk.common.types import DataframeType
from application_sdk.storage.formats import _DataFrameFileReader
from application_sdk.storage.formats.format_errors import (
    ReaderClosedError,
    UnsupportedDataframeTypeError,
)
from application_sdk.storage.formats.json import JsonFileReader
from application_sdk.storage.formats.parquet import ParquetFileReader

_READERS = [JsonFileReader, ParquetFileReader]


@pytest.mark.parametrize("reader_cls", _READERS)
def test_read_and_read_batches_are_the_shared_definitions(
    reader_cls: type[_DataFrameFileReader],
) -> None:
    assert reader_cls.read is _DataFrameFileReader.read
    assert reader_cls.read_batches is _DataFrameFileReader.read_batches


@pytest.mark.parametrize("reader_cls", _READERS)
async def test_closed_reader_refuses_both_reads(
    reader_cls: type[_DataFrameFileReader], tmp_path: Path
) -> None:
    reader = reader_cls(path=str(tmp_path))
    await reader.close()
    with pytest.raises(ReaderClosedError):
        await reader.read()
    with pytest.raises(ReaderClosedError):
        reader.read_batches()


@pytest.mark.parametrize("reader_cls", _READERS)
async def test_non_pandas_dataframe_type_is_refused(
    reader_cls: type[_DataFrameFileReader], tmp_path: Path
) -> None:
    reader = reader_cls(path=str(tmp_path))
    reader.dataframe_type = DataframeType.daft
    with pytest.raises(UnsupportedDataframeTypeError):
        await reader.read()
    with pytest.raises(UnsupportedDataframeTypeError):
        reader.read_batches()
