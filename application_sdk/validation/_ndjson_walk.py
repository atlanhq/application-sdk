"""The shared NDJSON walk: every non-blank line of every record part under a path.

A leaf module — it imports nothing from :mod:`application_sdk.validation` — so
both the NDJSON validator (:mod:`application_sdk.validation.ndjson`, which serves
these names too) and the asset validator (:mod:`application_sdk.validation.assets`)
can import it at module scope without importing each other.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

__all__ = ["NDJSON_SUFFIXES", "iter_ndjson_lines"]


#: Filename suffixes the walk treats as NDJSON record parts, lower-cased.
#:
#: **One tuple, both branches.** The directory walk and the single-file check
#: read it from here precisely so they cannot drift apart again — that drift is
#: the defect this constant exists to prevent (see :func:`iter_ndjson_lines`).
#:
#: ``.json`` is what the transform stage writes today. ``.jsonl`` and
#: ``.ndjson`` are the two conventional names for the same
#: one-record-per-line format, accepted so an app that follows either
#: convention is validated rather than silently skipped. All three are
#: read identically — the suffix selects files, it does not change parsing.
NDJSON_SUFFIXES: Final[tuple[str, ...]] = (".json", ".jsonl", ".ndjson")


def iter_ndjson_lines(
    path: str | Path | Sequence[str | Path],
) -> Iterator[tuple[str, int, bytes]]:
    """Yield ``(file, 1-based line number, raw bytes)`` for every non-blank line.

    Accepts a directory (walked recursively, sorted for stable ordering) or a
    single file. Either way only files whose suffix is in
    :data:`NDJSON_SUFFIXES` are read. A missing path yields nothing.

    Also accepts a sequence of such paths, read as **one** artifact: the parts of
    a fanned-in hand-off that ``upload_refs`` delivers as a single tree but that
    share no local root the caller may walk (FND-3414). Each part is expanded by
    the same rule, and the union is de-duplicated by the file's real path — so a
    file reached through two overlapping parts, however each spells it
    (relative or absolute, through a symlink), is read once — then sorted, so
    ordering does not depend on the order the parts were declared in.

    **Both branches apply the same suffix rule, and that symmetry is
    load-bearing.** The single-file branch used to accept any file, while the
    directory branch globbed ``*.json`` — so the same subtree validated
    differently depending on whether the caller named the directory or one file
    inside it.

    That asymmetry produced false validation findings in production. The upload
    hook's ``_resolve_transformed_target`` returns any single file whose path
    contains ``transformed``, so a connector calling
    ``upload(".../transformed/transformed-count.txt")`` handed this walk a
    sidecar containing a bare record count. It was read as NDJSON, the integer
    failed to decode as an asset, and the run reported one phantom
    ``undeserializable`` — on every run, for a file that is not an asset part at
    all and that the directory walk had always correctly ignored.

    A file with an unrecognised suffix is therefore skipped rather than parsed.
    The caller sees "nothing to validate" (the wrapper's ``absent`` outcome),
    which is the honest answer for a path that holds no record parts — strictly
    better than inventing a failure.

    The directory branch walks once and keeps files whose case-folded suffix is
    in :data:`NDJSON_SUFFIXES`, sorting the result so ordering stays stable and
    independent of which extensions a given app happens to write. Both branches
    read the same tuple through the same case-folded test, which is what keeps
    them from diverging again — including on case, where a per-suffix glob would
    be case-sensitive on POSIX and would accept ``PART-0.JSON`` only when the
    caller named the file rather than its parent directory.
    """
    roots = [Path(path)] if isinstance(path, (str, Path)) else [Path(p) for p in path]
    # Keyed on the real path, reported under the first spelling seen.
    unique: dict[str, str] = {}
    for root in roots:
        for file_path in _ndjson_files(root):
            unique.setdefault(os.path.realpath(file_path), file_path)
    files = sorted(unique.values())
    for file_path in files:
        with open(file_path, "rb") as handle:
            for line_no, raw in enumerate(handle, start=1):
                stripped = raw.strip()
                if stripped:
                    yield file_path, line_no, stripped


def _ndjson_files(root: Path) -> list[str]:
    """The record-part files :func:`iter_ndjson_lines` reads for one path."""
    if root.is_dir():
        # One walk, filtered by the same case-folded suffix test the file
        # branch uses — a glob per suffix would be POSIX case-sensitive, so
        # PART-0.JSON would be read when named directly and skipped when the
        # caller named its parent directory. The caller sorts the union once,
        # so ordering is stable and independent of which extensions an app
        # happens to write.
        files = [
            str(candidate)
            for candidate in root.rglob("*")
            if candidate.is_file() and candidate.suffix.lower() in NDJSON_SUFFIXES
        ]
    elif root.is_file():
        if root.suffix.lower() not in NDJSON_SUFFIXES:
            # Debug, not warning: a sidecar next to the parts is normal, and the
            # upload path can legitimately point here. It must not read as a
            # fault on every run.
            logger.debug(
                "Skipping file with non-record suffix in NDJSON walk "
                "(not a record part): %s",
                root,
            )
            files = []
        else:
            files = [str(root)]
    else:
        files = []
    return files
