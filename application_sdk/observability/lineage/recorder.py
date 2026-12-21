"""What only the app knows: why lineage was not built, or why it can't be trusted.

The asset list, the Processes and the lookup refs are read from the app's own
output after the lineage step (:mod:`.reader`). The recorder holds the rest,
keyed by whatever key the app has at the call site (an id, a qualifiedName):

- :meth:`CoverageRecorder.missing`: this path did not build lineage, and why.
  Ignored for the verdict if the output shows lineage after all (another path
  built it); kept on the row as a failed attempt.
- :meth:`CoverageRecorder.partial`: lineage was built but is incomplete or may be
  wrong. The asset is INVALID even though the output shows lineage.
- :meth:`CoverageRecorder.unusable`: the output carries a Process for the asset,
  but the app knows it cannot resolve. The asset is MISSING.
- :meth:`CoverageRecorder.note`: dimensions for the row (connection types, kind).
- :meth:`CoverageRecorder.field_missing`: a count per parent and reason; fields
  get no state of their own.

Memory grows with failures and noted assets, not with assets. Every method is
guarded: an error stops recording and is swallowed (:mod:`.guard`). A call
whose reason is not a reason class or a code string is skipped and counted
(``skipped_calls``); recording carries on.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import orjson

from application_sdk.observability.lineage.guard import guarded, stop_recording
from application_sdk.observability.lineage.taxonomy import (
    GapCategory,
    LineageReason,
    ReasonCategory,
)

__all__ = [
    "CoverageRecorder",
    "NoOpCoverageRecorder",
    "Reason",
    "Recorded",
    "create_recorder",
]

Reason = type[LineageReason] | str

_MAX_DETAILS = 8


def _saved_codes(value: object) -> list[str]:
    """A code list from a recorder file. Raises ``TypeError`` if it is anything
    but a list of non-empty strings, so the entry is dropped, not half-read."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(
        isinstance(code, str) and code for code in value
    ):
        raise TypeError("not a list of reason codes")
    return list(value)


def _saved_mapping(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError("not an object")
    return dict(value)


def _definition(reason: type[LineageReason]) -> dict[str, Any]:
    """What a reason class declares, as it is saved beside its code."""
    gap = reason.gap
    return {
        "name": reason.__name__,
        "category": reason.category.value,
        "gap": gap.value if gap is not None else None,
        "expected": bool(reason.expected),
        "description": reason.description,
        "customerMessage": reason.customer_message,
        "funnel": reason.funnel,
    }


def _from_definition(code: str, saved: object) -> type[LineageReason] | None:
    """The reason class a saved definition describes; ``None`` if it can't be
    rebuilt (the row then reads as the registry resolves the code)."""
    try:
        if not isinstance(saved, dict):
            return None
        gap = saved.get("gap")
        message = saved.get("customerMessage")
        funnel = saved.get("funnel")
        return type(
            str(saved.get("name") or "RecordedReason"),
            (LineageReason,),
            {
                "code": code,
                "category": ReasonCategory(saved["category"]),
                "gap": GapCategory(gap) if gap else None,
                "expected": saved.get("expected") is True,
                "description": str(saved.get("description") or ""),
                "customer_message": message if isinstance(message, str) else None,
                "funnel": funnel if isinstance(funnel, str) else None,
            },
        )
    except Exception:  # noqa: BLE001 - an unreadable definition is no definition
        return None


def _code(reason: object) -> str | None:
    """The reason's code, or ``None`` when ``reason`` is not a usable reason."""
    if isinstance(reason, str):
        return reason or None
    code = getattr(reason, "code", None)
    return code if isinstance(code, str) and code else None


@dataclass
class Recorded:
    """Everything recorded for one key."""

    missing: list[str] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)
    unusable: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    attributes: dict[str, Any] = field(default_factory=dict)
    field_missing: Counter[str] = field(default_factory=Counter)


class CoverageRecorder:
    """Single-threaded, in memory. One per lineage step."""

    def __init__(self) -> None:
        self.enabled = True
        self.error: str | None = None
        #: Calls dropped because their reason was not usable. Their reasons are
        #: missing from the rows, so the run reads DEGRADED.
        self.skipped_calls = 0
        self._by_key: dict[str, Recorded] = {}
        #: The reason classes this recorder was handed, by code: the first
        #: class seen for a code stands. A code recorded only as a string has
        #: no entry.
        self._classes: dict[str, type[LineageReason]] = {}

    def _keep_class(self, reason: object) -> None:
        if isinstance(reason, type) and issubclass(reason, LineageReason):
            self._classes.setdefault(reason.code, reason)

    def reason_class(self, code: str) -> type[LineageReason] | None:
        """The class recorded under ``code``; ``None`` if it only ever arrived
        as a string. Never raises."""
        try:
            return self._classes.get(code)
        except Exception:  # noqa: BLE001
            return None

    def _get(self, key: str) -> Recorded:
        entry = self._by_key.get(key)
        if entry is None:
            entry = self._by_key[key] = Recorded()
        return entry

    def _add(
        self,
        codes: list[str],
        entry: Recorded,
        reason: Reason,
        details: Mapping[str, Any] | None,
    ) -> None:
        code = _code(reason)
        if code is None:
            return
        self._keep_class(reason)
        if code not in codes:
            codes.append(code)
        if details and len(entry.details) < _MAX_DETAILS:
            # Whatever the app passed is kept, as a mapping if it is one.
            kept = (
                dict(details)
                if isinstance(details, Mapping)
                else {"detail": str(details)}
            )
            entry.details.setdefault(code, kept)

    def _usable(self, reason: object) -> bool:
        if _code(reason) is None:
            self.skipped_calls += 1
            return False
        return True

    @guarded
    def missing(
        self, key: str, reason: Reason, details: Mapping[str, Any] | None = None
    ) -> None:
        if self._usable(reason):
            entry = self._get(str(key))
            self._add(entry.missing, entry, reason, details)

    @guarded
    def partial(
        self, key: str, reason: Reason, details: Mapping[str, Any] | None = None
    ) -> None:
        if self._usable(reason):
            entry = self._get(str(key))
            self._add(entry.partial, entry, reason, details)

    @guarded
    def unusable(
        self, key: str, reason: Reason, details: Mapping[str, Any] | None = None
    ) -> None:
        if self._usable(reason):
            entry = self._get(str(key))
            self._add(entry.unusable, entry, reason, details)

    @guarded
    def note(self, key: str, **attributes: object) -> None:
        entry = self._get(str(key))
        entry.attributes.update({k: v for k, v in attributes.items() if v is not None})

    @guarded
    def field_missing(self, parent_key: str, reason: Reason, count: int = 1) -> None:
        code = _code(reason)
        if code is None or not isinstance(count, int) or isinstance(count, bool):
            self.skipped_calls += 1
            return
        self._keep_class(reason)
        self._get(str(parent_key)).field_missing[code] += count

    def get(self, key: str) -> Recorded | None:
        """What was recorded for ``key``; ``None`` if nothing. Never raises."""
        try:
            return self._by_key.get(str(key))
        except Exception:  # noqa: BLE001
            return None

    def save(self, path: str) -> None:
        """Write what was recorded, so a later step (another activity, another
        process) can run coverage. The file holds reason codes, what each
        recorded reason class declares, the details and attributes the app
        passed, and whether recording stopped early. Written
        even after recording stopped, so the later step can say why. Never raises.

        The payload is serialised before the file is opened and the file is
        renamed into place, so a failure never leaves an empty or half-written
        file. If what was recorded can't be serialised, the file holds the error
        alone and the later step reports DEGRADED.
        """
        try:
            payload = {
                "error": self.error,
                "skippedCalls": self.skipped_calls,
                "reasons": {
                    code: _definition(reason) for code, reason in self._classes.items()
                },
                "keys": {
                    key: {
                        "missing": entry.missing,
                        "partial": entry.partial,
                        "unusable": entry.unusable,
                        "details": entry.details,
                        "attributes": entry.attributes,
                        "fieldMissing": dict(entry.field_missing),
                    }
                    for key, entry in self._by_key.items()
                },
            }
            try:
                data = orjson.dumps(
                    payload, default=str, option=orjson.OPT_NON_STR_KEYS
                )
            except Exception as exc:  # noqa: BLE001 - keep the error, drop the rest
                stop_recording(self, exc)
                data = orjson.dumps(
                    {
                        "error": self.error,
                        "skippedCalls": self.skipped_calls,
                        "keys": {},
                    }
                )
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            # A name of its own, so two writers can't share a temp file, and
            # removed if the write or the rename fails.
            tmp = f"{path}.{uuid.uuid4().hex}.tmp"
            try:
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, path)
            finally:
                with contextlib.suppress(OSError):
                    if os.path.exists(tmp):
                        os.remove(tmp)
        except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
            stop_recording(self, exc)

    @classmethod
    def load(cls, path: str) -> CoverageRecorder:
        """The recorder a lineage step saved. Never raises.

        A file that is missing, empty or not what :meth:`save` writes gives an
        empty recorder whose ``error`` names what went wrong, so the coverage
        step still writes rows from the output and reports DEGRADED. An entry
        that is malformed is dropped the same way; the rest are kept.
        """
        recorder = cls()
        recorder.enabled = False  # a loaded recorder is read-only
        try:
            with open(path, "rb") as fh:
                payload = orjson.loads(fh.read())
            if not isinstance(payload, dict):
                raise TypeError("recorder file is not an object")
            error = payload.get("error")
            recorder.error = str(error) if error else None
            skipped = payload.get("skippedCalls") or 0
            if not isinstance(skipped, int) or isinstance(skipped, bool):
                raise TypeError("recorder skippedCalls is not a count")
            recorder.skipped_calls = skipped
            # Absent in a file from before classes were kept; a definition
            # that can't be rebuilt is skipped, never an error.
            saved_reasons = payload.get("reasons")
            if isinstance(saved_reasons, dict):
                for code, saved in saved_reasons.items():
                    rebuilt = _from_definition(str(code), saved)
                    if rebuilt is not None:
                        recorder._classes[str(code)] = rebuilt
            keys = payload.get("keys")
            if keys is not None and not isinstance(keys, dict):
                raise TypeError("recorder keys is not an object")
            for key, saved in (keys or {}).items():
                try:
                    recorder._by_key[str(key)] = Recorded(
                        missing=_saved_codes(saved.get("missing")),
                        partial=_saved_codes(saved.get("partial")),
                        unusable=_saved_codes(saved.get("unusable")),
                        details=_saved_mapping(saved.get("details")),
                        attributes=_saved_mapping(saved.get("attributes")),
                        field_missing=Counter(
                            {
                                str(code): int(count)
                                for code, count in _saved_mapping(
                                    saved.get("fieldMissing")
                                ).items()
                            }
                        ),
                    )
                except Exception:  # noqa: BLE001 - drop the entry, keep the rest
                    recorder.error = recorder.error or "MalformedRecorderEntry"
        except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
            recorder.error = recorder.error or type(exc).__name__
        return recorder

    def reason_keys(self) -> list[str]:
        """The keys that hold a reason (not only notes). Never raises."""
        try:
            return [
                key
                for key, entry in self._by_key.items()
                if entry.missing
                or entry.partial
                or entry.unusable
                or entry.field_missing
            ]
        except Exception:  # noqa: BLE001
            return []

    @property
    def recorded_keys(self) -> int:
        """How many keys hold anything. Not ``__len__``: a recorder must stay
        truthy when empty, or ``recorder or fallback`` in app code drops it."""
        return len(self._by_key)


class NoOpCoverageRecorder:
    """Coverage off: every call returns at once and nothing is held."""

    enabled = False
    error: str | None = None
    skipped_calls = 0

    def missing(self, *args: object, **kwargs: object) -> None:
        return None

    partial = unusable = note = field_missing = save = missing

    recorded_keys = 0

    def get(self, key: str) -> None:
        return None

    def reason_class(self, code: str) -> None:
        return None

    def reason_keys(self) -> list[str]:
        return []


def create_recorder(enabled: bool) -> CoverageRecorder | NoOpCoverageRecorder:
    """A recorder, or the no-op when coverage is off. Never raises."""
    try:
        return CoverageRecorder() if enabled else NoOpCoverageRecorder()
    except Exception:  # noqa: BLE001
        return NoOpCoverageRecorder()
