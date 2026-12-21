"""AppError — canonical SDK exception base (kw-only dataclass)."""

from __future__ import annotations

import dataclasses
import re
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pydantic import AnyUrl, BaseModel, MongoDsn, NatsDsn, PostgresDsn

from application_sdk import _deprecation
from application_sdk.errors._legacy_codes import ErrorCode, legacy_code_for
from application_sdk.errors.categories import Audience, FailureCategory

if TYPE_CHECKING:
    from application_sdk.errors.wire import FailureDetails

__all__ = [
    "AppError",
    "Audience",
    "FailureCategory",
    "is_secret_name",
    "redact_and_cap",
    "redact_secrets",
    "redact_wire_value",
    "safe_traceback",
    "sanitize_cause_repr",
]


# Cap for the cause string carried on the wire envelope. Sized so a full
# provider error response survives intact. An object-store error's ``str()`` is
# "[preamble + request URL][provider XML/JSON body][Rust ``Debug source:`` dump]"
# — measured at ~800 chars for a typical artifact key. The previous 500 spent
# 374 on the URL preamble alone and cut the provider's ``<Message>`` in half,
# deleting the only sentence that named what the store rejected. (FND-957)
_CAUSE_MAX_LEN = 2000
# Past the cap, keep BOTH ends rather than the head only: a backend error puts
# the request URL at the head and what the provider said at the tail, so a
# head-only cut spends the whole budget on boilerplate. The two lengths sum to
# less than _CAUSE_MAX_LEN so the elision marker only appears when there is
# genuinely something elided.
_CAUSE_HEAD_LEN = 1200
_CAUSE_TAIL_LEN = 700
_TRACEBACK_MAX_LEN = 8000
#: Recursion bound for :func:`redact_wire_value`. A pathologically deep
#: hand-built structure must truncate rather than overflow the stack.
_REDACT_MAX_DEPTH: int = 32
# Matches URL userinfo of any shape — ``user:pass@``, a bare token as the whole
# userinfo (git remotes, registries, webhook URLs), an empty user with a
# password (``redis://:pw@``) — up to the ``@`` that ends it, which must come
# before any ``/`` or whitespace, so an ``@`` in a path or query string is never
# userinfo. A password containing ``@`` is taken whole: further ``xxx@`` runs
# before the first ``/`` belong to the same userinfo. The one exemption lives in
# :func:`_sub_userinfo`: in the Azure blob schemes ``container@account`` is
# addressing, not a credential, and is left alone while no password is present.
# The negative lookbehind makes the scheme start at a token boundary — without
# it the engine, refused at ``abfss://``, retries at ``bfss://`` and redacts the
# container anyway. (An earlier cut required a ``:`` in the userinfo instead;
# that dropped the bare-token class the greedy form had always covered.)
_URL_USERINFO_RE = re.compile(
    r"(?<![A-Za-z0-9+.-])([a-z][a-z0-9+.-]*://)((?:[^@\s/]*@)+)", re.IGNORECASE
)
_STRUCTURAL_USERINFO_SCHEMES = frozenset({"abfss", "abfs", "wasbs", "wasb"})


def _sub_userinfo(m: re.Match[str]) -> str:
    """Replacement for :data:`_URL_USERINFO_RE`: redact, unless it is Azure addressing."""
    scheme, userinfo = m.group(1), m.group(2)
    if scheme[:-3].lower() in _STRUCTURAL_USERINFO_SCHEMES and ":" not in userinfo:
        return m.group(0)
    return f"{scheme}***@"


# Matches secret query params: api_key=value → api_key=***
# ``pwd`` covers ODBC/DSN keyword syntax (``UID=sa;PWD=…``), which no other
# keyword here matches — ODBC connectors do not use ``password=``.
# The value alternation tries a braced value first: ODBC quotes values that
# contain the ``;`` separator as ``PWD={secret;with;semicolons}``, and the
# bare-value class ``[^\s&,;#]+`` would stop at the first ``;`` inside the
# braces and leak the password tail. An escaped closing brace (``}}`` per the
# ODBC spec) is part of the value, as is anything touching the final brace; a
# ``}}`` can only extend the value within its line, so an unrelated ``}``
# further down a traceback is not swallowed. The bare class still stops at
# ``;``, so the following key=value pair survives.
# ``uid`` is deliberately absent. It is a user name, not a credential, and
# dropping it would remove "which account failed to log in" from every auth
# failure. It also has no word boundary in this alternation, so it would match
# the tail of ``run_guid=`` and ``correlation_uuid=`` — redacting the exact
# correlation IDs an on-call needs.
# ``token`` is matched bare and as a ``_token`` suffix (``oauth_token``,
# ``github_token``, ``api_token``), except after the pagination prefixes in
# :data:`_CURSOR_TOKEN_PREFIXES`: ``next_token=`` / ``page_token=`` /
# ``continuation_token=`` are the cursors an on-call needs to see. The
# exemption is an allowlist on purpose. An unlisted cursor name is masked, which
# costs a log line some detail; an unlisted credential name left readable would
# put the credential in the failure envelope, which :func:`is_secret_name` gates
# on this same list. A letter or digit straight before ``token`` still stops the
# match, so camelCase cursors (``nextToken``, ``nextPageToken``) stay readable.
# ``signature`` and ``sig`` cover presigned object-store URLs, which object-store
# errors quote verbatim in their message: AWS SigV4 ``X-Amz-Signature``, GCS
# ``X-Goog-Signature``, and Azure SAS ``sig``. ``credential`` already matched
# ``X-Amz-Credential`` (an access-key id plus scope), but the signature is the
# part that actually authorises the request, so redacting only the credential
# left the usable half in the string. ``sig`` carries a lookbehind because it is
# short enough to appear as the tail of a longer word; the other tokens are
# distinctive enough not to need one.
#
# Inside an absolute URL none of this matters: :data:`_URL_QUERY_FRAGMENT_RE`
# redacts every query value, cursors included. This list only governs bare
# ``key=value`` text with no URL around it (connection strings, DSNs, prose),
# where a cursor is still worth keeping. ``token`` and ``auth`` therefore carry
# the same lookbehind as ``sig``: they match the bare name but not the tail of
# ``next_token`` / ``page_token`` / ``oauth``. ``code`` is deliberately absent —
# bare, it is far more often ``status code=500`` than an OAuth code.
# The leading ``\*\*\*`` alternative leaves a value the URL pass already
# redacted alone, so the quote that closes ``'https://h/p?token=***'`` survives;
# it only applies when ``***`` is the whole value, so it can never stop short
# of a real secret. The negative lookahead after ``=`` likewise leaves a quoted
# value :data:`_QUOTED_SECRET_RE` already masked (``password='***'``) intact.
#
# Object-store credentials, as obstore's S3 / Azure / GCS config, boto, minio
# and the Azure SDKs name them. Each is a full name, never a looser ``key`` or
# ``token`` suffix, so the cursors above still survive. Suffix matching covers
# the prefixed forms: ``access_key`` / ``accesskey`` cover ``secret_access_key``,
# ``aws_secret_access_key``, ``SecretAccessKey`` and
# ``azure_storage_access_key``; ``account_key`` covers ``azure_storage_account_key``
# and GCS ``service_account_key``; ``session_token`` / ``sessiontoken`` cover
# ``aws_session_token``, ``fabric_session_token`` and STS ``SessionToken``.
# ``sas_token``, ``sas_key``, ``bearer_token`` and ``security_token`` are listed
# because ``token`` carries the lookbehind above and so misses them.
# ``access_key`` on its own is masked on purpose: in obstore's Azure config it
# *is* the storage account key (``AzureAccessKey.access_key``). The AWS access
# key *id* is an identifier, not a secret, and stays readable under the names it
# actually travels as — ``access_key_id``, ``aws_access_key_id``,
# ``AWSAccessKeyId`` — which end in ``id`` and so match nothing here; a
# wrong-key error stays diagnosable. ``private_key_id``, ``client_email`` and
# ``sse_kms_key_id`` are likewise identifiers and are not listed.
# Pagination-cursor prefixes before ``_token``; see the ``token`` note above.
_CURSOR_TOKEN_PREFIXES = (
    "next",
    "page",
    "continuation",
    "pagination",
    "sync",
    "delta",
    "skip",
    "resume",
)
# Names that may also appear plural (``credentials``, ``secrets``,
# ``passwords``, ``api_keys``): a field or dict key holding several secrets is
# as secret as one holding one.
_SECRET_NAMES_PLURALISABLE = r"api_key|apikey|api-key|access_token|auth_token|refresh_token|id_token|password|passwd|pwd|secret|credential|private_key|signature|sharedaccesskey|accountkey|account_key|access_key|accesskey|secret_key|sas_token|sastoken|sas_key|session_token|sessiontoken|security_token|bearer_token|encryption_key|auth_header"
_SECRET_NAMES = (
    r"(?:(?:"
    + _SECRET_NAMES_PLURALISABLE
    + r")s?|(?<![a-z0-9_])(?:sig|auth)|(?<![a-z0-9])"
    + "".join(f"(?<!{p}_)" for p in _CURSOR_TOKEN_PREFIXES)
    + r"token)"
)
# A credential-bearing HTTP header. Matched as a suffix like the names above, so
# ``proxy-authorization``, ``set-cookie``, ``x-api-key`` and ``x-auth-token``
# are covered by ``authorization``, ``cookie``, ``api-key`` and ``auth-token``.
_SECRET_HEADER_NAMES = r"(?:(?:authorization|cookie|api-key|auth-token)s?)"
# The first letters of every name in the two lists above. ``re`` cannot
# prefilter an alternation that holds a lookbehind, so without this it tries
# every name at every offset; the lookahead rejects most offsets in one step,
# which made the quoted pass ~6x faster on a 20 KB traceback. A name added to
# either list must start with one of these letters
# (``test_every_secret_name_passes_the_first_letter_gate`` checks).
_SECRET_NAME_START = r"(?=[abceiprst])"
# An ``Authorization`` scheme, kept in front of the masked credential so the
# line still says how the request authenticated.
_AUTH_SCHEME = r"(?:(?:bearer|basic|token)\s+)?"
# A bare ``name=value`` pair under a secret name or a credential header name
# (``cookies=…``, ``authorization=Basic …``): every name :func:`is_secret_name`
# matches is masked in this form too. An ``Authorization`` scheme stays in front
# of the masked value, as in the header passes, so ``authorization=Basic x``
# masks the credential rather than the word ``Basic``.
_SECRET_PARAM_RE = re.compile(
    r"(?i)("
    + _SECRET_NAME_START
    + "(?:"
    + _SECRET_NAMES
    + "|"
    + _SECRET_HEADER_NAMES
    + r")="
    + _AUTH_SCHEME
    + r")(?!(['\"])\*\*\*\2)"
    r"(?:\*\*\*(?=['\"<>]?(?:[\s&,;#]|$))|\{[^}]*+(?:\}\}[^}\n]*+)*\}[^\s&,;#]*|[^\s&,;#]+)",
)
# Where a header name or ``Bearer`` may start: a token boundary, or just after
# an escaped ``\n`` / ``\r`` / ``\t``. A message rendered through ``repr()``
# (loguru's ``diagnose`` annotations, an exception repr) puts each header on
# the same physical line after a literal ``\n``, whose ``n`` would otherwise
# fail the boundary.
_TOKEN_START = r"(?:(?<![a-z0-9_-])|(?<=\\[nrt]))"
# A quoted value under a secret name: a dict or JSON entry (``'password': 'x'``,
# ``"api_key":"x"``), httpx's raw header pairs (``(b'cookie', b'x')``) or a
# keyword repr (``password='x'``). The value is masked up to its closing quote,
# so a value holding a space, ``,`` or ``;`` — where the bare pass would stop —
# cannot leak a tail, and the entries after it survive. Escapes are honoured
# (``'it\'s'``); an unterminated value is masked to the end of the line. A
# quoted key has its closing quote right after the name, so ``'next_token'``
# and ``'token_type'`` keep the same boundaries as the bare pass. An unquoted
# key needs ``=``: ``secret: 'x'`` is as likely prose naming a secret as a
# secret, and a header line with an unquoted name is
# :data:`_SECRET_HEADER_LINE_RE`'s.
_QUOTED_SECRET_RE = re.compile(
    r"(?im)("
    + _SECRET_NAME_START
    + "(?:"
    + _SECRET_NAMES
    + "|"
    + _SECRET_HEADER_NAMES
    + r")"
    r"(?:['\"]\s*[:,]|=)\s*b?(['\"])" + _AUTH_SCHEME + r")"
    r"(?:\\.|(?!\2)[^\\\n])*(\2|$)",
)
# A raw ``Name: value`` header line. A header value runs to the end of the line,
# and a cookie's has spaces and ``;`` in it, so everything after the name (and
# any ``Authorization`` scheme) is masked; in a ``repr()``'d message that is
# the rest of the repr, which over-masks rather than leaks. The lookahead
# straight after ``:`` leaves an already-masked value alone; placed after the
# optional spaces and scheme instead, the engine would backtrack them to empty
# and re-mask ``Authorization: ***`` as ``Authorization:***``. Only a value
# that is exactly ``***`` to the end of the line counts as masked: a value that
# merely starts with it (``X-Api-Key: ***FAKEKEY``) is masked again.
_SECRET_HEADER_LINE_RE = re.compile(
    r"(?im)("
    + _TOKEN_START
    + r"(?:proxy-authorization|authorization|set-cookie|cookie|x-api-key|api-key|x-auth-token)"
    r"[ \t]*:(?![ \t]*"
    + _AUTH_SCHEME
    + r"\*\*\*[ \t]*\r?$)[ \t]*"
    + _AUTH_SCHEME
    + r")[^\r\n]+",
)
# A ``Bearer <token68>`` with no header name around it, as exception text
# quotes it. The word ``token`` on its own is skipped so ``invalid bearer
# token`` stays readable, but ``token-…`` and ``token.…`` are token68 and are
# masked. ``*`` is in the value class and ``***`` is exempt only when nothing
# token-like follows it, so ``Bearer ***FAKE`` cannot pass as already masked.
_BEARER_TOKEN_RE = re.compile(
    r"(?i)(" + _TOKEN_START + r"bearer\s+)"
    r"(?!(?:\*\*\*|token)(?![a-z0-9._~+/*=-]))[a-z0-9._~+/*-]+=*",
)
# An absolute URL's query and/or fragment: everything from the first ``?`` or
# ``#`` up to the end of the URL. The URL ends at whitespace, a quote or an angle
# bracket, which covers the ways a URL is quoted inside an error message or a
# traceback source line. The scheme boundary is the one :data:`_URL_USERINFO_RE`
# uses.
_URL_QUERY_FRAGMENT_RE = re.compile(
    r"(?<![A-Za-z0-9+.-])([a-z][a-z0-9+.-]*://[^\s?#'\"<>]*)([?#][^\s'\"<>]*)",
    re.IGNORECASE,
)
# Query params are split on ``;`` as well as ``&``: some servers accept either,
# and splitting on ``&`` alone would let an allowlisted ``page=2;owner=x`` carry
# the unknown ``owner`` value through whole.
_QUERY_SEPARATOR_RE = re.compile(r"([&;])")
# ANSI CSI escapes (loguru's colorized console). Stripped before matching: a
# colour code ending in ``m`` glued to ``https://`` defeats the scheme-boundary
# lookbehind, and a code inside a URL would end the match early.
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# Substrings, one of which every name in :data:`_SECRET_NAMES`,
# :data:`_SECRET_HEADER_NAMES` and the :data:`_SECRET_HEADER_LINE_RE` header list
# contains (``test_every_secret_name_contains_a_prefilter_needle`` checks). A
# name added to any of those lists must contain one of these, or the passes that
# key on it are skipped for text that holds only that name.
_SECRET_NAME_NEEDLES = (
    "token",
    "auth",
    "sig",
    "pass",
    "pwd",
    "secret",
    "credential",
    "cookie",
    "api_key",
    "apikey",
    "api-key",
    "private_key",
    "access_key",
    "accesskey",
    "account_key",
    "accountkey",
    "sas_key",
    "encryption_key",
)


# Query params whose value is kept. An allowlist, so an unknown name is redacted
# by default; add a name only if its value can never be a credential. The Azure
# SAS fields say which resource, which permissions and which validity window a
# URL had (``se`` is what tells an on-call the SAS expired); the rest are
# pagination. These values reach the ``FailureDetails`` envelope a person
# reads, not only logs.
_SAFE_QUERY_PARAMS = frozenset({"sv", "se", "sr", "sp", "limit", "page", "offset"})


def _redact_query_param(param: str) -> str:
    """``name=value`` → ``name=***``; a value-less param could be a bare token."""
    name, sep, value = param.partition("=")
    if sep:
        if not value or name.lower() in _SAFE_QUERY_PARAMS:
            return param
        return f"{name}=***"
    return "***" if param else param


def _sub_query_fragment(m: re.Match[str]) -> str:
    """Replacement for :data:`_URL_QUERY_FRAGMENT_RE`: keep param names, drop values."""
    tail = m.group(2)
    query, hash_, fragment = tail.partition("#")
    if query.startswith("?"):
        query = "?" + "".join(
            part if part in ("&", ";") else _redact_query_param(part)
            for part in _QUERY_SEPARATOR_RE.split(query[1:])
        )
    if hash_:
        query += "#***" if fragment else "#"
    return m.group(1) + query


# A whole name that is, or ends in, a secret name: the suffix form of the names
# :func:`redact_secrets` masks as quoted keys, so a name is masked in a log
# line exactly when it is masked or refused in the envelope.
_SECRET_NAME_RE = re.compile(
    r"(?i)(?:" + _SECRET_NAMES + "|" + _SECRET_HEADER_NAMES + r")\Z"
)


def is_secret_name(name: str) -> bool:
    """Whether a field, key or parameter called ``name`` holds a secret.

    The one name rule shared by every place the SDK judges a name rather than
    a value: :func:`redact_secrets` masks the value under such a name, the
    ``FailureDetails`` envelope refuses it as an ``evidence`` key and masks it
    in a nested evidence value, and ``Input._log_summary`` leaves it out. A
    name matches when it is, or ends in, one of the credential names in this
    module (case-insensitive), so ``client_secret``, ``db_password``,
    ``aws_secret_access_key`` and ``credentials`` match. Identifiers that end
    in ``id`` (``access_key_id``, ``private_key_id``, ``credential_guid``) do
    not, nor do names that only contain a secret word (``author``,
    ``object_key``, ``token_count``), nor pagination cursors
    (``next_token``, ``page_token``).

    Args:
        name: The field, key or parameter name to judge.

    Returns:
        ``True`` when a value under ``name`` must be masked.

    Example:
        >>> is_secret_name("account_key"), is_secret_name("access_key_id")
        (True, False)
    """
    return _SECRET_NAME_RE.search(name) is not None


def redact_secrets(text: str) -> str:
    """Redact credentials from a string bound for a log or the wire.

    ANSI colour escapes are stripped first, then these passes, in order:

    * URL userinfo (``scheme://user:pass@``) → ``scheme://***@``, except Azure
      blob ``container@account`` addressing.
    * Every query value and the whole fragment of any absolute URL →
      ``?owner=***&token=***#***``, except values of the few params in
      :data:`_SAFE_QUERY_PARAMS` (pagination, Azure SAS scope and expiry).
      Param names stay so the line is still diagnosable. The URL ends at
      whitespace, a quote or ``<``/``>``.
    * Quoted values under a credential name or header in a dict, JSON or
      keyword repr → ``{'password': '***'}``, ``password='***'``,
      ``{'Authorization': 'Bearer ***'}``, masked up to the closing quote.
    * Raw credential header lines (``Authorization``, ``Proxy-Authorization``,
      ``Cookie``, ``Set-Cookie``, ``X-Api-Key``, ``Api-Key``, ``X-Auth-Token``)
      → ``Authorization: Bearer ***``, masked to the end of the line.
    * A bare ``Bearer <token>`` → ``Bearer ***``.
    * Bare ``key=value`` pairs outside a URL whose key is a known credential
      name (``password``, ``token``, ``apikey``, ``pwd``, ``sig``, …),
      including object-store credentials (``secret_access_key``,
      ``account_key``, ``sas_token``, ``session_token``, ``access_key``, …).
      The AWS access-key *id* (``access_key_id``) is an identifier and is kept.

    Why a URL query is redact-by-default but bare text is redact-by-name: a
    URL's ``?`` marks exactly where its params start, so every value can be
    masked and only known-harmless ones kept. Free text has no such marker —
    ``status code=500``, ``attempt=3``, ``run_guid=…`` and ``next_token=…`` are
    diagnostics, not secrets — so outside a URL only names that are always
    credentials can be masked without wiping every message.

    Known limits: a secret in a URL *path* (``/keys/<token>/…``) is not
    redacted, nor is a URL with no ``scheme://`` (``host/p?token=x``) or one
    escaped inside JSON (``https:\\/\\/…``); bare pairs under an unlisted key
    name survive, as does a non-string value (``'auth': ('u', 'pw')``), a JSON
    object escaped inside a string (``{\\"password\\": …}``) and a secret in
    free text with no recognisable key. Redaction is a denylist of shapes:
    defence in depth, not a guarantee. Use it as a backstop, not a licence to
    log raw payloads. loguru's ``diagnose`` stays off by default for the same
    reason: with it on, every local is rendered and only these shapes are
    masked.

    Use this when logging strings that may embed credentials but are not a
    single cause exception — e.g. a formatted traceback whose frames are worth
    keeping but whose driver messages embed connection-string passwords.

    ``text`` must be a ``str`` — callers holding an exception or other object
    should stringify first (the sibling :func:`sanitize_cause_repr` does this
    for cause exceptions). Non-``str`` input raises ``TypeError`` via ``re``.
    """
    if "\x1b" in text:
        text = _ANSI_ESCAPE_RE.sub("", text)
    if "://" in text:
        text = _URL_USERINFO_RE.sub(_sub_userinfo, text)
        text = _URL_QUERY_FRAGMENT_RE.sub(_sub_query_fragment, text)
    # The remaining passes are case-insensitive and key on a literal name, so a
    # substring scan of the lowered text says whether each can match at all —
    # about 100x cheaper than the ~80 ns per character a pass costs even when
    # nothing matches, and most log text (a secret-free traceback) holds no
    # secret name. Non-ASCII text runs every pass: under ``re.IGNORECASE``
    # ``ſ``, ``K``, ``ı`` and ``İ`` match ``s``, ``k`` and ``i``, which
    # ``str.lower()`` does not reproduce, so skipping would change the output.
    if text.isascii():
        lowered = text.lower()
        has_name = any(needle in lowered for needle in _SECRET_NAME_NEEDLES)
        has_bearer = "bearer" in lowered
    else:
        has_name = has_bearer = True
    if has_name:
        text = _QUOTED_SECRET_RE.sub(r"\1***\3", text)
        text = _SECRET_HEADER_LINE_RE.sub(r"\1***", text)
    if has_bearer:
        text = _BEARER_TOKEN_RE.sub(r"\1***", text)
    if has_name:
        text = _SECRET_PARAM_RE.sub(r"\1***", text)
    return text


def redact_wire_value(value: Any, seen: set[int] | None = None, depth: int = 0) -> Any:
    """Redact every string reachable inside a value bound for the wire.

    Strings are redacted wherever they appear inside dict / list / tuple / set
    structures; other non-string values are left untouched. The recursive
    counterpart to :func:`redact_secrets`, which handles one string.

    A pydantic model or a dataclass instance is walked as the mapping it
    serialises to (``model_dump()``, or its fields) and comes back as a plain
    ``dict``: pydantic writes both out field by field, so passing one through
    opaquely would ship every string field inside it, a ``password`` or a
    DSN included, verbatim.

    Args:
        value: Any value bound for a wire — typically a ``model_dump`` result or
            an evidence mapping.
        seen: Container ids on the current recursion path. Callers pass nothing;
            the walker threads it through itself.
        depth: Current recursion depth. Callers pass nothing.

    Returns:
        The same shape with every reachable string redacted. A revisited
        container yields ``None`` and anything past :data:`_REDACT_MAX_DEPTH`
        yields ``"…"``, so a hostile structure truncates rather than hangs.
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, _URL_TYPES):
        # pydantic writes a URL object out as its string, userinfo included,
        # so it is redacted as one.
        return redact_secrets(str(value))
    if isinstance(value, dict):
        if seen is None:
            seen = set()
        # Guard the two ways a hand-built container can crash the walk:
        #   * a self-referential container recurses forever — prune a revisit
        #     rather than render it;
        #   * a pathologically deep acyclic structure overflows the stack —
        #     bound depth and truncate past it.
        # ``seen`` is a mutable add/remove recursion stack shared along the path,
        # so diamond-shared (acyclic) subcontainers are redacted, not falsely
        # pruned, and no frozenset is allocated per level.
        if id(value) in seen:
            return None
        if depth >= _REDACT_MAX_DEPTH:
            return "…"
        seen.add(id(value))
        try:
            return {k: redact_wire_value(v, seen, depth + 1) for k, v in value.items()}
        finally:
            seen.discard(id(value))
    if isinstance(value, BaseModel) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    ):
        # The mapping is built fresh on every visit, so the cycle guard keys on
        # the instance itself: a dataclass that points back at itself is
        # pruned like a self-referential dict.
        if seen is None:
            seen = set()
        if id(value) in seen:
            return None
        seen.add(id(value))
        try:
            return redact_wire_value(_as_wire_mapping(value), seen, depth)
        finally:
            seen.discard(id(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        if seen is None:
            seen = set()
        if id(value) in seen:
            return None
        if depth >= _REDACT_MAX_DEPTH:
            return "…"
        seen.add(id(value))
        try:
            redacted = [redact_wire_value(v, seen, depth + 1) for v in value]
        finally:
            seen.discard(id(value))
        if isinstance(value, tuple) and hasattr(type(value), "_fields"):
            # A NamedTuple takes positional fields, not an iterable —
            # ``type(value)(redacted)`` crashes a 2+-field one and silently
            # retypes a 1-field one (its sole field becomes the redacted
            # *list*). Rebuild with positional expansion so the shape survives.
            try:
                return type(value)(*redacted)
            except Exception:  # noqa: BLE001 — see fallback below
                return tuple(redacted)
        try:
            return type(value)(redacted)
        except Exception:  # noqa: BLE001 — a connector-authored container
            # subclass whose constructor raises (any type, not just
            # TypeError/ValueError) must not crash through the degrade either;
            # fall back to a plain container of the same shape. Values are
            # redacted either way, and evidence serialises as JSON arrays
            # regardless.
            return tuple(redacted) if isinstance(value, tuple) else redacted
    return value


#: pydantic's URL types. Not ``str`` subclasses, so the string redaction would
#: pass them through, yet pydantic serialises each one as its full URL string,
#: password included. ``AnyUrl`` is the base of every single-host URL and DSN
#: type; the multi-host DSNs share only a private base, so they are named.
_URL_TYPES: tuple[type, ...] = (AnyUrl, PostgresDsn, MongoDsn, NatsDsn)


def _as_wire_mapping(value: object) -> dict[str, Any] | str:
    """The mapping pydantic serialises a model or dataclass instance to.

    A model is dumped in JSON mode, the form it takes on the wire, so every
    pydantic-specific value inside it (a URL with userinfo, a DSN) is already
    the string the redaction can see. A dataclass is shallow: nested values
    are left for :func:`redact_wire_value` to walk, so its cycle and depth
    guards still apply. A model whose ``model_dump()`` raises would fail the
    envelope's own serialisation too, so it is replaced by a placeholder
    naming its type rather than allowed to crash the redaction.
    """
    if isinstance(value, BaseModel):
        try:
            return value.model_dump(mode="json")
        except Exception:  # noqa: BLE001 — a connector model's serializer may raise anything; redaction must not
            return f"<unserialisable {type(value).__name__}>"
    return {
        f.name: getattr(value, f.name, None)
        for f in dataclasses.fields(cast("Any", value))
    }


# ``object_store`` (via obstore) appends a multi-line Rust ``Debug`` dump to
# every error's ``str()``. It sits *after* the provider's XML/JSON body, so it
# competes with the diagnostic for the budget — and a keep-the-tail truncation
# would preserve the dump and drop the body. Measured on a real GCS write
# failure: [374 chars URL+status][206 chars provider XML][218 chars Debug dump].
# Strip it before capping; the routing-relevant facts reach consumers as typed
# evidence instead. (FND-957)
_DEBUG_SOURCE_TAIL_RE = re.compile(r"\n+Debug source:\n.*\Z", re.DOTALL)


def redact_and_cap(text: str) -> str:
    """Redact secrets in ``text``, then cap it, keeping both ends.

    The one cap block: :func:`sanitize_cause_repr` builds on it for cause
    exceptions, the preflight outcome rows call it on the handler's own
    ``message`` before it becomes a log attribute, and the activity boundary
    calls it on ``str(e)`` before it becomes the Temporal failure message. Not
    re-exported from ``application_sdk.errors`` — those are its consumers.

    Truncation keeps both ends because a backend error puts the request URL at
    the head and what the provider said at the tail; a head-only cut spends the
    budget on boilerplate. Redaction runs *before* truncation, so retaining a
    tail can never expose an unredacted secret. (FND-957)
    """
    text = redact_secrets(text)
    if len(text) > _CAUSE_MAX_LEN:
        elided = len(text) - _CAUSE_HEAD_LEN - _CAUSE_TAIL_LEN
        text = (
            text[:_CAUSE_HEAD_LEN]
            + f"…[{elided} chars elided]…"
            + text[-_CAUSE_TAIL_LEN:]
        )
    return text


def sanitize_cause_repr(exc: BaseException) -> str:
    """Return a length-capped, secret-redacted string for a cause exception.

    Truncation keeps both ends. A backend error puts the request URL at the
    head and the reason at the tail, so a head-only cut spends the whole
    budget on boilerplate and deletes the diagnostic. Redaction runs *before*
    truncation, so retaining a tail can never expose an unredacted secret.
    (FND-957)
    """
    text = _DEBUG_SOURCE_TAIL_RE.sub("", str(exc))
    return f"{type(exc).__name__}: {redact_and_cap(text)}"


def safe_traceback(exc: BaseException | None, max_len: int = _TRACEBACK_MAX_LEN) -> str:
    """Return a secret-redacted, length-capped full-frame traceback.

    For logging a traceback whose frames are worth keeping but whose driver
    messages may embed connection-string passwords. Redacts URL userinfo and
    known secret params, then caps the total length with an ellipsis marker.
    Returns ``""`` for ``None``; an exception never raised (no ``__traceback__``)
    yields just its formatted type/message line.
    """
    if exc is None:
        return ""
    text = redact_secrets("".join(traceback.format_exception(exc)))
    if len(text) > max_len:
        text = text[:max_len] + "…"
    return text


class _DeprecatedDefaultErrorCode:
    """``Cls.DEFAULT_ERROR_CODE``: the class's legacy ``AAF-*`` code, with a warning.

    Classes no longer declare ``DEFAULT_ERROR_CODE``; the code comes from the
    one table in ``errors._legacy_codes``. This descriptor keeps the name
    readable on the class and on an instance until v4.0.0 (FND-4299).
    """

    def __get__(self, obj: object, owner: type) -> ErrorCode | None:
        _deprecation.warn_deprecated(
            "DEFAULT_ERROR_CODE",
            "the error class's code ClassVar",
            "4.0.0",
            note="AAF-* codes are a second error vocabulary beside code",
        )
        return legacy_code_for(owner)


class _LegacyErrorCodeMixin:
    """The back-compat ``AAF-*`` surface of an ``AppError`` that had a legacy ``ErrorCode``.

    Put it before the categorical leaf in the bases so its ``__str__`` wins
    over ``AppError.__str__``. A subclass names the evidence ``str()`` prints
    in ``_STR_FIELDS`` as ``(attribute, label)`` pairs. Its ``AAF-*`` code is
    not declared on the class: ``errors._legacy_codes._CLASS_CODES`` records
    it, once, and ``code`` is the class's only vocabulary (FND-4299).

    The text is ``[AAF-…] message | label=value | … | caused_by=…``. Falsy
    values are left out. The cause always goes through
    :func:`sanitize_cause_repr`, because ``str(exc)`` reaches HTTP responses
    (``detail=str(e)``) and logs, and a driver message can embed a connection
    string. Before this mixin each class copied the body, and most copies
    printed the cause raw (FND-4917).

    ``DEFAULT_ERROR_CODE``, ``error_code`` and the ``error_code=`` keyword
    still work and warn. A constructor that accepts the keyword hands it to
    :meth:`_set_legacy_error_code`, the one place it is handled.

    A plain class, not a dataclass, so ``_error_code`` never becomes a field
    and never reaches ``to_failure_details().evidence``. Removed with
    ``ErrorCode`` in v4.0.
    """

    DEFAULT_ERROR_CODE = _DeprecatedDefaultErrorCode()
    _STR_FIELDS: ClassVar[tuple[tuple[str, str], ...]] = ()
    #: Per-instance override from the deprecated ``error_code=`` keyword. The
    #: class's own code applies when it is ``None``.
    _error_code: ErrorCode | None = None

    # Supplied by AppError, which every user of this mixin also inherits.
    message: str
    cause: BaseException | None

    def _set_legacy_error_code(self, error_code: ErrorCode | None) -> None:
        """Record the deprecated ``error_code=`` keyword a constructor received.

        ``None`` (the keyword's default) records nothing and does not warn.
        """
        if error_code is None:
            return
        # stacklevel 3: this helper, then the constructor, then the raise site.
        _deprecation.warn_deprecated(
            "the error_code= keyword of an SDK error",
            "an AppError subclass whose code ClassVar names the failure",
            "4.0.0",
            note="AAF-* codes are a second error vocabulary beside code",
            stacklevel=3,
        )
        self._error_code = error_code

    def _legacy_code(self) -> ErrorCode | None:
        """The per-instance override, else the class's ``AAF-*`` code. Never warns."""
        if self._error_code is not None:
            return self._error_code
        return legacy_code_for(type(self))

    @property
    def error_code(self) -> ErrorCode | None:
        """Deprecated legacy ``AAF-…`` code: the per-instance override, else the class's."""
        _deprecation.warn_deprecated(
            "error_code",
            "the error's code (or qualified_code)",
            "4.0.0",
            note="AAF-* codes are a second error vocabulary beside code",
        )
        return self._legacy_code()

    def __str__(self) -> str:
        legacy = self._legacy_code()
        head = f"[{legacy.code}] {self.message}" if legacy else self.message
        parts = [head]
        for attr, label in self._STR_FIELDS:
            value = getattr(self, attr, None)
            if value:
                parts.append(f"{label}={value}")
        if self.cause:
            parts.append(f"caused_by={sanitize_cause_repr(self.cause)}")
        return " | ".join(parts)


@dataclass(kw_only=True)
class AppError(Exception):
    """Canonical SDK exception base.

    Subclass one of the categorical leaves (AuthError, AppNotFoundError, …)
    to define a typed error. Add dataclass fields to carry structured
    evidence — they appear automatically in ``to_failure_details()``.
    """

    message: str
    retryable: bool | None = None
    cause: BaseException | None = None
    app_name: str | None = None
    run_id: str | None = None
    suggested_action: str | None = None

    category: ClassVar[FailureCategory] = FailureCategory.INTERNAL
    default_retryable: ClassVar[bool] = False
    code: ClassVar[str] = "INTERNAL"
    audience: ClassVar[Audience] = Audience.APP_OWNER

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)
        if self.cause is not None and self.__cause__ is None:
            self.__cause__ = self.cause

    def __str__(self) -> str:
        return self.message

    @property
    def effective_retryable(self) -> bool:
        """Per-instance retryable, falling back to class default."""
        return self.default_retryable if self.retryable is None else self.retryable

    @property
    def qualified_code(self) -> str:
        """``CATEGORY.CODE`` string for log lines and human-readable surfaces."""
        return f"{self.category.name}.{self.code}"

    def to_failure_details(self) -> FailureDetails:
        """Build the Pydantic wire envelope from this error's dataclass fields.

        Non-base fields become ``evidence``. The Error dataclass is the schema
        source — no separate model to keep in sync.

        Tenant identity is intentionally NOT included here. The producer
        (the failing app) does not know or carry tenant context; per-tenant
        attribution is the consumer's responsibility (the Automation Engine
        or another consumer reading ``ApplicationError.details`` attaches
        tenant from its own context at ingest time).
        """
        return self._failure_details_with(self._wire_evidence())

    def _wire_evidence(self) -> dict[str, Any]:
        """Return the fields that travel as ``evidence``, before validation.

        Every dataclass field except :data:`_BASE_FIELDS`. The one source of
        the evidence dict for :meth:`to_failure_details` and for
        :func:`~application_sdk.errors.wire.degraded_failure_details`, so a
        field added to ``AppError`` or a leaf reaches both the same way.
        """
        return {
            f.name: getattr(self, f.name)
            for f in dataclasses.fields(self)
            if f.name not in _BASE_FIELDS
        }

    def _wire_cause_repr(self) -> str | None:
        """Return the envelope's ``cause_repr``: the sanitised cause, if any."""
        return sanitize_cause_repr(self.cause) if self.cause else None

    def _failure_details_with(self, evidence: dict[str, Any]) -> FailureDetails:
        """Assemble the envelope from this error's routing and *evidence*.

        Routing is read instance-level (``self.audience``, not
        ``type(self).audience``) so a leaf that serves it as a property, like
        the wire reconstruction leaf, is honoured. Raises ``ValidationError``
        when the envelope refuses *evidence*.
        """
        from application_sdk.errors.wire import FailureDetails  # noqa: PLC0415

        return FailureDetails(
            category=self.category,
            code=self.code,
            retryable=self.effective_retryable,
            audience=self.audience,
            message=self.message,
            suggested_action=self.suggested_action,
            evidence=evidence,
            app_name=self.app_name,
            run_id=self.run_id,
            cause_repr=self._wire_cause_repr(),
        )


#: Fields present on every AppError. They travel as the envelope's own fields,
#: never as ``evidence``. Derived from the dataclass, so a field added to
#: ``AppError`` is excluded from evidence on every serialisation path at once.
_BASE_FIELDS: frozenset[str] = frozenset(f.name for f in dataclasses.fields(AppError))
