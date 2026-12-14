"""Static resolution of the name each App-family class registers.

Formerly the P025 AppNameContractCodeDrift check (BLDX-1491). P025 is now part of
P074 AppNameNotDerived (``checks.app_identity``), which uses
:mod:`._code_app_name` to find every leaf App-family class and resolve the name
the SDK registers it under, mirroring ``App.__init_subclass__``:
``cls.name or _pascal_to_kebab(cls.__name__)``. This package holds only that
resolver and no longer registers a check of its own.
"""

from __future__ import annotations
