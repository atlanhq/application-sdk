"""Which agent-credential fields hold secrets, for the literal-value guard.

An SDR workflow's ``agent_json`` names, per field, either a secret-store
reference or a plain value, and the legacy formats cannot say which: a value
the store has no entry for is kept as entered. For a sensitive field
(a password, a private key, a token) that fallback is how a real secret gets
typed into the workflow config and stored with it. The resolvers therefore
refuse to keep a literal value for a sensitive field: it must come from the
secret store.

A field is sensitive when either source says so:

* **The app's own credential template.** Every connector image ships its
  generated credential form under ``app/generated``
  (``atlan-connectors-*.json`` / ``csa-connectors-*.json``). A property the
  form renders with the ``password`` widget, or marks ``sensitive``, is
  sensitive. Form paths can carry a UI group prefix the ``agent_json`` keys
  do not (``jdbcUrl.basic.password`` vs ``basic.password``), so a path
  matches on its dotted suffix.
* **Its name.** :func:`~application_sdk.errors.base.is_secret_name`, plus
  :data:`SECRET_NAME_SUFFIXES` compared separator- and case-insensitively, so
  camelCase spellings (``privateKey``, ``refreshToken``) and credential-form
  words it leaves out (``passphrase``, ``keytab``, ``service_account_json``,
  ``connection_string``) count too. This covers apps whose template is
  missing or does not mark a field.

The module has no credential-subsystem imports, so both the agent resolver
and the GUID-config vault path can use it without an import cycle; callers
raise their own error from the field names it reports.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from application_sdk._env import env_str
from application_sdk.common._generated_tree import CREDENTIAL_TEMPLATE_PREFIXES
from application_sdk.errors.base import is_secret_name

__all__ = [
    "SECRET_NAME_SUFFIXES",
    "app_sensitive_fields",
    "is_sensitive_field",
    "literal_sensitive_fields",
]

#: The credential-form widget that masks its input.
_PASSWORD_WIDGET = "password"

#: Credential-field name endings that hold a secret, compared against the
#: field's last dotted segment lower-cased with ``_`` and ``-`` removed, so
#: ``privateKey`` / ``private_key`` / ``private-key`` all read ``privatekey``.
#: :func:`is_secret_name` (tuned for log redaction) matches only the
#: snake_case spellings and leaves out ``passphrase``, ``keytab`` and friends;
#: credential forms use every spelling. An ``…id`` ending (``access_key_id``)
#: never matches. Conformance P076 mirrors this tuple: change both together.
SECRET_NAME_SUFFIXES: tuple[str, ...] = (
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "secretkey",
    "credential",
    "credentials",
    "privatekey",
    "apikey",
    "accesskey",
    "accountkey",
    "sharedaccesskey",
    "saskey",
    "encryptionkey",
    "signature",
    "token",
    "authheader",
    "keytab",
    "keytabfile",
    "serviceaccountjson",
    "connectionstring",
)

_SEPARATORS_RE = re.compile(r"[_\-]")


def _name_is_secret(key: str) -> bool:
    """Whether the last dotted segment of *key* names a secret."""
    leaf = key.rsplit(".", 1)[-1]
    if is_secret_name(leaf):
        return True
    return _SEPARATORS_RE.sub("", leaf).lower().endswith(SECRET_NAME_SUFFIXES)


def _template_paths(node: object, prefix: str) -> Iterator[str]:
    """Dotted paths of the masked or ``sensitive`` properties under *node*."""
    if not isinstance(node, Mapping):
        return
    properties = node.get("properties")
    if not isinstance(properties, Mapping):
        return
    for name, child in properties.items():
        if not isinstance(child, Mapping):
            continue
        path = f"{prefix}.{name}" if prefix else str(name)
        ui = child.get("ui")
        ui = ui if isinstance(ui, Mapping) else {}
        if (
            ui.get("widget") == _PASSWORD_WIDGET
            or child.get("sensitive") is True
            or ui.get("sensitive") is True
        ):
            yield path
        yield from _template_paths(child, path)


@functools.lru_cache(maxsize=8)
def _sensitive_paths_in(generated_dir: str) -> frozenset[str]:
    directory = Path(generated_dir)
    if not directory.is_dir():
        return frozenset()
    paths: set[str] = set()
    for template in sorted(directory.glob("*.json")):
        if not template.name.startswith(CREDENTIAL_TEMPLATE_PREFIXES):
            continue
        try:
            document = json.loads(template.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # An unreadable template only loses its widget signal; the name
            # rule still applies to every field.
            continue
        if isinstance(document, Mapping):
            paths.update(_template_paths(document.get("config"), ""))
    return frozenset(paths)


def app_sensitive_fields(generated_dir: str | None = None) -> frozenset[str]:
    """Dotted paths the app's credential templates mark as sensitive.

    Reads ``atlan-connectors-*.json`` / ``csa-connectors-*.json`` in the
    generated directory (``ATLAN_CONTRACT_GENERATED_DIR``, default
    ``app/generated``). Returns an empty set when there is no such directory
    or template, so callers fall back to the name rule alone. Cached per
    directory: the templates ship in the image and do not change at runtime.

    Args:
        generated_dir: The generated directory to read. Defaults to
            ``ATLAN_CONTRACT_GENERATED_DIR``.

    Returns:
        The dotted paths (e.g. ``basic.password``,
        ``jdbcUrl.basic.password``) of every masked or ``sensitive`` property.
    """
    directory = generated_dir or env_str(
        "ATLAN_CONTRACT_GENERATED_DIR", "app/generated"
    )
    return _sensitive_paths_in(directory)


def is_sensitive_field(key: str, template_paths: frozenset[str] = frozenset()) -> bool:
    """Whether the credential field *key* holds a secret.

    Args:
        key: A dotted credential field key (``basic.password``,
            ``extra.private_key``, ``password``).
        template_paths: Paths from :func:`app_sensitive_fields`. A path
            matches when it equals *key* or ends in ``.`` + *key*, so a form
            group prefix (``jdbcUrl.``) or an auth-type prefix the key lacks
            does not hide it.

    Returns:
        ``True`` when the template marks the field or its name is a secret
        name.
    """
    if _name_is_secret(key):
        return True
    suffix = f".{key}"
    return any(path == key or path.endswith(suffix) for path in template_paths)


def _flat_items(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for key, value in data.items():
        dotted = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            yield from _flat_items(value, dotted)
        else:
            yield dotted, value


def literal_sensitive_fields(
    credential: Mapping[str, Any],
    from_store: set[str] | frozenset[str],
    *,
    auth_type: str | None,
    skip: frozenset[str] = frozenset(),
    template_paths: frozenset[str] | None = None,
) -> list[str]:
    """The sensitive fields of *credential* whose value did not come from the store.

    Only fields the run uses count: a field under another auth type's group
    (``iam_user.password`` when ``auth-type`` is ``basic``) is a left-over
    from a form tab the user did not pick and is never sent, so it does not
    fail the run. Empty and non-string values are not literals.

    Args:
        credential: The credential, flat (``basic.password``) or nested
            (``{"extra": {"password": ...}}``); nested dicts are read as
            dotted keys.
        from_store: Dotted keys whose value the secret store supplied.
        auth_type: The selected auth type, or ``None`` to check every group.
        skip: Keys that are never secrets (the agent envelope keys).
        template_paths: Sensitive template paths; defaults to
            :func:`app_sensitive_fields`.

    Returns:
        The offending field keys, sorted. Field names only, never values.
    """
    paths = app_sensitive_fields() if template_paths is None else template_paths
    offending: list[str] = []
    for key, value in _flat_items(credential):
        if key in skip or key in from_store:
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        group = key.split(".", 1)[0]
        if "." in key and auth_type and group not in (auth_type, "extra"):
            continue
        if is_sensitive_field(key, paths):
            offending.append(key)
    return sorted(offending)
