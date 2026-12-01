"""Helpers shared by the storage.transfer unit tests.

Shared by ``test_transfer.py`` and ``test_transfer_source_store.py``: the
SHA-256 hex digest helper.
"""

from __future__ import annotations

import hashlib


def _hash_bytes(data: bytes) -> str:
    h = hashlib.sha256()
    h.update(data)
    return h.hexdigest()
