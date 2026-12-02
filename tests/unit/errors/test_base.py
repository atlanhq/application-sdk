"""Tests for AppError dataclass and FailureDetails wire envelope."""

import pytest
from pydantic import TypeAdapter

from application_sdk.errors.base import _BASE_FIELDS, AppError
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import AuthError, InternalError
from application_sdk.errors.wire import FailureDetails


def test_construction_kw_only() -> None:
    e = AuthError(message="bad creds")
    assert e.message == "bad creds"
    assert str(e) == "bad creds"


def test_construction_rejects_positional() -> None:
    with pytest.raises(TypeError):
        AuthError("bad creds")  # type: ignore[call-arg]


def test_effective_retryable_uses_class_default_when_none() -> None:
    e = AuthError(message="x")
    assert e.retryable is None
    assert e.effective_retryable is False  # AuthError.default_retryable = False


def test_effective_retryable_per_instance_overrides() -> None:
    e = AuthError(message="x", retryable=True)
    assert e.effective_retryable is True


def test_cause_kwarg_sets_dunder_cause() -> None:
    root = ValueError("root")
    e = AuthError(message="wrapper", cause=root)
    assert e.__cause__ is root
    assert e.cause is root


def test_raise_from_also_sets_cause() -> None:
    root = ValueError("root")
    try:
        try:
            raise root
        except ValueError as exc:
            raise AuthError(message="wrapper") from exc
    except AuthError as caught:
        assert caught.__cause__ is root


def test_add_note_works() -> None:
    e = InternalError(message="boom")
    e.add_note("context note")
    assert "context note" in e.__notes__  # type: ignore[attr-defined]


def test_str_equals_message() -> None:
    e = AuthError(message="hello")
    assert str(e) == "hello"


def test_qualified_code() -> None:
    e = AuthError(message="x")
    assert e.qualified_code == "AUTH.AUTH"


def test_to_failure_details_returns_pydantic_model() -> None:
    from application_sdk.errors.categories import Audience

    e = AuthError(message="bad creds", auth_method="basic", principal="user")
    fd = e.to_failure_details()
    assert isinstance(fd, FailureDetails)
    assert fd.category is FailureCategory.AUTH
    assert fd.code == "AUTH"
    assert fd.retryable is False
    assert fd.audience is Audience.USER
    assert fd.message == "bad creds"
    assert fd.suggested_action is None
    assert fd.evidence["auth_method"] == "basic"
    assert fd.evidence["principal"] == "user"


def test_to_failure_details_excludes_base_fields() -> None:
    e = AuthError(message="x", app_name="myapp", run_id="run-1")
    fd = e.to_failure_details()
    assert "message" not in fd.evidence
    assert "app_name" not in fd.evidence
    assert "run_id" not in fd.evidence
    assert fd.app_name == "myapp"
    assert fd.run_id == "run-1"


def test_to_failure_details_cause_repr() -> None:
    root = ValueError("root cause")
    e = AuthError(message="x", cause=root)
    fd = e.to_failure_details()
    assert fd.cause_repr is not None
    assert "ValueError" in fd.cause_repr


def test_cause_repr_redacts_url_credentials() -> None:
    cause = ValueError("GET https://admin:s3cr3t@host.example.com/path failed")
    e = AuthError(message="x", cause=cause)
    fd = e.to_failure_details()
    assert fd.cause_repr is not None
    assert "s3cr3t" not in fd.cause_repr
    assert "admin:s3cr3t" not in fd.cause_repr
    assert "***@host.example.com" in fd.cause_repr


def test_cause_repr_redacts_query_param_secrets() -> None:
    cause = ValueError("GET https://api.example.com/data?api_key=sk-secret123&limit=10")
    e = AuthError(message="x", cause=cause)
    fd = e.to_failure_details()
    assert fd.cause_repr is not None
    assert "sk-secret123" not in fd.cause_repr
    assert "api_key=***" in fd.cause_repr
    assert "limit=10" in fd.cause_repr


def test_cause_repr_truncates_long_messages() -> None:
    cause = ValueError("x" * 2600)
    e = AuthError(message="x", cause=cause)
    fd = e.to_failure_details()
    assert fd.cause_repr is not None
    # 1200 head + 700 tail + the elision marker, under the type-name prefix.
    assert len(fd.cause_repr) < len("ValueError: ") + 2000 + len(
        "…[9999 chars elided]…"
    )


def test_redacts_presigned_url_signature_params() -> None:
    """Every cloud store's presigned-URL signature is bearer-equivalent material.

    None of these matched the keyword list before, so a signed URL embedded in
    a driver error survived redaction intact -- while the ``X-Goog-Credential``
    sitting next to it *was* redacted, purely because it happens to end in
    ``credential``. That inconsistency is what made the logged copy of a driver
    error unsafe. (FND-957 review)
    """
    from application_sdk.errors import redact_secrets

    gcs = redact_secrets(
        "https://storage.googleapis.com/b/k"
        "?X-Goog-Credential=svc%40p.iam&X-Goog-Signature=deadbeefcafe0123"
    )
    assert "deadbeefcafe0123" not in gcs
    assert "X-Goog-Signature=***" in gcs

    s3 = redact_secrets(
        "https://b.s3.amazonaws.com/k"
        "?X-Amz-Credential=AKIA%2F20260831&X-Amz-Signature=abc123def456"
    )
    assert "abc123def456" not in s3
    assert "X-Amz-Signature=***" in s3

    # Azure SAS names the signature ``sig``, which no longer-form keyword covers.
    azure = redact_secrets(
        "https://acct.blob.core.windows.net/c/k?sv=2021&sig=Zm9vYmFyc2ln%3D&se=2026"
    )
    assert "Zm9vYmFyc2ln" not in azure
    assert "sig=***" in azure
    # Non-secret SAS params stay readable -- they say which container and window.
    assert "sv=2021" in azure
    assert "se=2026" in azure


def test_signature_redaction_does_not_eat_pagination_cursors() -> None:
    """The keyword list is an enumeration, not a wildcard, and must stay one.

    A generic ``token`` would redact the pagination cursors an on-call needs,
    which is the same reason ``uid`` is deliberately absent. This pins the line.
    """
    from application_sdk.errors import redact_secrets

    for diagnostic in (
        "next_token=abc123&page_token=xyz",
        "continuation_token=deadbeef",
        "run_guid=01a0-sig-99",
        "config=prod&design=v2&assign=me",
        "uid=svc_account",
    ):
        assert redact_secrets(diagnostic) == diagnostic


# --- FND-4153: HTTP header and dict/keyword-repr secret forms ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "send failed\nAuthorization: Bearer FAKEJWT.abc-def\nAccept: */*",
            "send failed\nAuthorization: Bearer ***\nAccept: */*",
        ),
        ("authorization: Basic RkFLRTpGQUtF", "authorization: Basic ***"),
        ("Proxy-Authorization: FAKEPROXY", "Proxy-Authorization: ***"),
        ("Cookie: session=FAKESESS; theme=dark", "Cookie: ***"),
        ("set-cookie: sid=FAKESID; Path=/", "set-cookie: ***"),
        ("X-Api-Key: FAKEXKEY", "X-Api-Key: ***"),
        ("Api-Key:FAKEKEY", "Api-Key:***"),
        ("X-Auth-Token: FAKEXTOK", "X-Auth-Token: ***"),
        # A repr()'d message: the escaped newline must not hide the name.
        (
            "ConnectionError('retry\\nCookie: sid=FAKESID')",
            "ConnectionError('retry\\nCookie: ***",
        ),
        # Only a whole ``***`` value counts as already masked, not a prefix.
        ("X-Api-Key: ***FAKEKEY", "X-Api-Key: ***"),
        ("Authorization: Bearer ***FAKE", "Authorization: Bearer ***"),
        ("Cookie: *** FAKESID", "Cookie: ***"),
    ],
)
def test_redacts_raw_header_lines(text: str, expected: str) -> None:
    """A header line's value runs to the end of the line: a cookie's value has
    spaces and ``;`` in it, so the whole rest of the line is the secret. The
    header name and the ``Authorization`` scheme stay."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "headers={'Authorization': 'Bearer FAKEJWT', 'Accept': '*/*'}",
            "headers={'Authorization': 'Bearer ***', 'Accept': '*/*'}",
        ),
        ('{"cookie": "a=FAKEA; b=FAKEB"}', '{"cookie": "***"}'),
        (
            "[(b'x-api-key', b'FAKEXKEY'), (b'accept', b'*/*')]",
            "[(b'x-api-key', b'***'), (b'accept', b'*/*')]",
        ),
        (
            "{'Proxy-Authorization': 'Token FAKEPT'}",
            "{'Proxy-Authorization': 'Token ***'}",
        ),
    ],
)
def test_redacts_header_entries_in_reprs(text: str, expected: str) -> None:
    """A headers mapping rendered as a dict, a JSON object or httpx's raw
    ``(name, value)`` pairs: the value is masked up to its closing quote, so the
    entries after it survive."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected


def test_redacts_a_bare_bearer_token() -> None:
    """Exception text often quotes the credential without the header name."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("401 for Bearer FAKEJWT.eyJ-x_y+z/w== at /api")
        == "401 for Bearer *** at /api"
    )
    # Prose about the token is not a token, and stays readable.
    assert redact_secrets("invalid bearer token") == "invalid bearer token"
    assert redact_secrets("bearer token, expired") == "bearer token, expired"
    # ...but a token that merely starts with the word is a token.
    assert redact_secrets("401 Bearer token-FAKEXYZ") == "401 Bearer ***"
    assert redact_secrets("Bearer token.FAKE") == "Bearer ***"
    # A leading ``***`` is not proof the value was masked.
    assert redact_secrets("Bearer ***FAKE") == "Bearer ***"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{'password': 'FAKEPW'}", "{'password': '***'}"),
        ('{"api_key": "FAKE KEY, with spaces"}', '{"api_key": "***"}'),
        (
            "{'db_password': 'FAKE\\'PW', 'host': 'h'}",
            "{'db_password': '***', 'host': 'h'}",
        ),
        (
            '{"client_secret":"FAKECS","scope":"read"}',
            '{"client_secret":"***","scope":"read"}',
        ),
        ("{'token': 'FAKETOK'}", "{'token': '***'}"),
    ],
)
def test_redacts_dict_repr_entries(text: str, expected: str) -> None:
    """Known secret names as quoted keys: the value is masked to its closing
    quote, so a value with spaces, commas or an escaped quote cannot leak a
    tail, and the key stays."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Conn(host='h', password='FAKE PW,1', port=5432)",
            "Conn(host='h', password='***', port=5432)",
        ),
        ('Cfg(api_key="FAKE;KEY")', 'Cfg(api_key="***")'),
    ],
)
def test_redacts_keyword_repr_entries(text: str, expected: str) -> None:
    """A dataclass/keyword repr quotes the value. The bare ``key=value`` pass
    stops at the first space, comma or ``;``, which leaked the rest of it."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "name",
    [
        "api_key",
        "apikey",
        "api-key",
        "access_token",
        "auth_token",
        "refresh_token",
        "id_token",
        "password",
        "passwd",
        "pwd",
        "secret",
        "credential",
        "private_key",
        "signature",
        "sharedaccesskey",
        "accountkey",
        "access_key",
        "accesskey",
        "secret_key",
        "account_key",
        "sas_token",
        "sastoken",
        "sas_key",
        "session_token",
        "sessiontoken",
        "security_token",
        "bearer_token",
        "encryption_key",
        "auth_header",
        "oauth_token",
        "github_token",
        "sig",
        "token",
        "auth",
        "Authorization",
        "Proxy-Authorization",
        "Cookie",
        "Set-Cookie",
        "X-Api-Key",
        "X-Auth-Token",
    ],
)
def test_every_secret_name_passes_the_first_letter_gate(name: str) -> None:
    """``_SECRET_NAME_START`` is a speed-up that must never drop a name: every
    name in the lists is masked as a quoted key."""
    import re

    from application_sdk.errors import redact_secrets
    from application_sdk.errors.base import _SECRET_HEADER_NAMES, _SECRET_NAMES

    listed = re.findall(
        r"[a-z_-]{3,}", _strip_lookbehinds(_SECRET_NAMES + _SECRET_HEADER_NAMES)
    )
    assert name.lower() in listed or any(name.lower().endswith(n) for n in listed)
    assert redact_secrets(f"{{'{name}': 'FAKEV'}}") == f"{{'{name}': '***'}}"


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer FAKEJWT",
        "Authorization: FAKERAW",
        "Cookie:  a=FAKEA",
        "{'Authorization': 'Bearer FAKEJWT'}",
        "password='FAKE PW'",
        "Bearer FAKEJWT",
        "https://u:FAKEP@h/p?token=FAKET",
    ],
)
def test_redaction_is_idempotent(text: str) -> None:
    """The test harness's ``redact_text`` masks before calling ``redact_secrets``,
    so an already-masked value must come back unchanged, spacing included."""
    from application_sdk.errors import redact_secrets

    once = redact_secrets(text)
    assert "FAKE" not in once
    assert redact_secrets(once) == once


def _strip_lookbehinds(pattern: str) -> str:
    """``pattern`` without its ``(?<!…)`` groups, which hold the cursor prefixes
    exempted from ``token`` (``next_``, ``page_``), not secret names."""
    import re

    return re.sub(r"\(\?<![^)]*\)", "", pattern)


def _listed_secret_names() -> list[str]:
    """Every literal name the name-keyed redaction passes match on."""
    import re

    from application_sdk.errors.base import (
        _SECRET_HEADER_LINE_RE,
        _SECRET_HEADER_NAMES,
        _SECRET_NAMES,
    )

    names = re.findall(
        r"[a-z_-]{3,}", _strip_lookbehinds(_SECRET_NAMES + _SECRET_HEADER_NAMES)
    )
    header_lines = re.search(
        r"\(\?:(proxy-authorization[a-z|-]*)\)", _SECRET_HEADER_LINE_RE.pattern
    )
    assert header_lines is not None
    names += header_lines.group(1).split("|")
    return [n for n in names if n != "a-z"]


def test_every_secret_name_contains_a_prefilter_needle() -> None:
    """``redact_secrets`` skips the name-keyed passes when no needle is in the
    text, so a listed name without a needle would silently stop being masked."""
    from application_sdk.errors.base import _SECRET_NAME_NEEDLES

    names = _listed_secret_names()
    assert len(names) > 30
    missing = [n for n in names if not any(x in n for x in _SECRET_NAME_NEEDLES)]
    assert missing == []


def _redact_every_pass(text: str) -> str:
    """``redact_secrets`` with no prefilter: every pass runs on every text."""
    from application_sdk.errors import base

    text = base._ANSI_ESCAPE_RE.sub("", text)
    text = base._URL_USERINFO_RE.sub(base._sub_userinfo, text)
    text = base._URL_QUERY_FRAGMENT_RE.sub(base._sub_query_fragment, text)
    text = base._QUOTED_SECRET_RE.sub(r"\1***\3", text)
    text = base._SECRET_HEADER_LINE_RE.sub(r"\1***", text)
    text = base._BEARER_TOKEN_RE.sub(r"\1***", text)
    return base._SECRET_PARAM_RE.sub(r"\1***", text)


def _clean_traceback(size: int = 4096) -> str:
    """A traceback with no secret name, ``://`` or ``Bearer`` in it.

    Built from fixed frames rather than a raised exception, so the checkout path
    (which could hold a needle such as ``auth``) cannot change what it contains.
    """
    frame = (
        '  File "/app/connector/extract/tables.py", line {n}, in fetch_rows\n'
        "    rows = await self._client.run(query, timeout=self._timeout)\n"
        "           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
    )
    body = "Traceback (most recent call last):\n"
    n = 0
    while len(body) < size:
        n += 1
        body += frame.format(n=n)
    return (body + "ValueError: connection refused while reading table orders")[:size]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "plain message, nothing to mask",
        "Authorization: Bearer FAKEJWT",
        "PROXY-AUTHORIZATION: FAKERAW",
        "Set-Cookie: a=FAKEA; b=FAKEB",
        "{'X-Api-Key': 'FAKEKEY'}",
        "PASSWORD='FAKE PW' and Pwd=FAKEPWD",
        "SecretAccessKey=FAKESAK; AccountKey=FAKEAK",
        "conn failed: Sig=FAKESIG&SAS_TOKEN=FAKESAS",
        "bearer FAKEJWT",
        "BEARER token is invalid",
        "HTTPS://u:FAKEP@h/p?owner=FAKEO#frag",
        "abfss://container@account.dfs.core.windows.net/p",
        "\x1b[31mhttps://u:FAKEP@h\x1b[0m password=FAKEPW",
        # Non-ASCII: under re.IGNORECASE these case-fold onto ASCII letters
        # that str.lower() does not produce, so the prefilter must not skip.
        "pa\u017f\u017fword=FAKEPW",
        "API_\u212aEY=FAKEKEY",
        "Cook\u0131e: a=FAKEA",
        "caf\u00e9 Bearer FAKEJWT",
    ],
)
def test_prefiltered_redaction_matches_every_pass(text: str) -> None:
    """Skipping passes is an optimisation only: the output is what running
    every pass gives."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == _redact_every_pass(text)


def test_prefiltered_redaction_matches_every_pass_on_a_traceback() -> None:
    from application_sdk.errors import redact_secrets

    text = _clean_traceback()
    assert redact_secrets(text) == _redact_every_pass(text) == text


def test_secret_free_traceback_redacts_in_under_a_tenth_of_every_pass() -> None:
    """A 4 KB traceback with no secret name, ``://`` or ``Bearer`` in it skips
    every regex pass. Measured as a ratio in one process (best of several runs)
    so machine speed cancels out; today it is about 4%."""
    import time

    from application_sdk.errors import redact_secrets

    text = _clean_traceback()

    def best(fn) -> float:  # type: ignore[no-untyped-def]
        runs = []
        for _ in range(7):
            start = time.perf_counter()
            for _ in range(20):
                fn(text)
            runs.append(time.perf_counter() - start)
        return min(runs)

    assert best(redact_secrets) < 0.1 * best(_redact_every_pass)


# Credential key names the object-store clients use (obstore's S3 / Azure / GCS
# config, boto, minio, Azure SDKs). Each is suffix-matched, so a prefixed form
# of a listed name is covered by that name.
_OBJECT_STORE_SECRET_KEYS = [
    "secret_access_key",
    "aws_secret_access_key",
    "SecretAccessKey",
    "AWS_SECRET_ACCESS_KEY",
    "access_key",
    "azure_storage_access_key",
    "secret_key",
    "account_key",
    "AccountKey",
    "azure_storage_account_key",
    "service_account_key",
    "sas_token",
    "SasToken",
    "sas_key",
    "session_token",
    "aws_session_token",
    "SessionToken",
    "fabric_session_token",
    "security_token",
    "bearer_token",
    "encryption_key",
]


@pytest.mark.parametrize("name", _OBJECT_STORE_SECRET_KEYS)
def test_redacts_object_store_secret_as_a_bare_pair(name: str) -> None:
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets(f"upload failed: {name}=FAKEOS bucket=b")
        == f"upload failed: {name}=*** bucket=b"
    )


@pytest.mark.parametrize("name", _OBJECT_STORE_SECRET_KEYS)
@pytest.mark.parametrize("quote", ["'", '"'])
def test_redacts_object_store_secret_as_a_quoted_key(name: str, quote: str) -> None:
    """A dict repr (single quotes) and a JSON object (double quotes)."""
    from application_sdk.errors import redact_secrets

    q = quote
    text = f"{{{q}{name}{q}: {q}FAKE OS,1{q}, {q}bucket{q}: {q}b{q}}}"
    expected = f"{{{q}{name}{q}: {q}***{q}, {q}bucket{q}: {q}b{q}}}"
    assert redact_secrets(text) == expected


@pytest.mark.parametrize("name", _OBJECT_STORE_SECRET_KEYS)
def test_redacts_object_store_secret_in_a_keyword_repr(name: str) -> None:
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets(f"S3Config(region='r', {name}='FAKE OS;1', bucket='b')")
        == f"S3Config(region='r', {name}='***', bucket='b')"
    )


@pytest.mark.parametrize(
    "diagnostic",
    [
        # Pagination cursors and correlation ids.
        "next_token=abc123 page_token=xyz continuation_token=c1",
        "key_count=12 run_guid=0f1e2d",
        # The AWS access-key *id* is an identifier: it stays visible so a
        # wrong-key error is still diagnosable. Only ``access_key`` exactly
        # (obstore's Azure account key) and longer names ending in it are masked.
        "access_key_id=AKIAFAKEID aws_access_key_id=AKIAFAKEID",
        "{'AWSAccessKeyId': 'AKIAFAKEID', 'sse_kms_key_id': 'k1'}",
        # GCS service-account identifiers are not secrets.
        "{'private_key_id': 'pk1', 'client_email': 'sa@example.com'}",
        "S3Config(access_key_id='AKIAFAKEID', token_type='Bearer')",
    ],
)
def test_object_store_identifiers_and_cursors_survive(diagnostic: str) -> None:
    from application_sdk.errors import redact_secrets

    assert redact_secrets(diagnostic) == diagnostic


@pytest.mark.parametrize("name", ["credentials", "secrets", "passwords", "api_keys"])
def test_redacts_a_plural_secret_name(name: str) -> None:
    """A key holding several secrets is as secret as one holding one."""
    from application_sdk.errors import redact_secrets

    assert redact_secrets(f"{{'{name}': 'FAKEV'}}") == f"{{'{name}': '***'}}"
    assert redact_secrets(f"{name}=FAKEV") == f"{name}=***"


def test_redacts_a_plural_header_name_as_a_quoted_key() -> None:
    from application_sdk.errors import redact_secrets

    assert redact_secrets("{'Cookies': 'FAKEV'}") == "{'Cookies': '***'}"


def test_redacts_a_token_suffix_but_keeps_cursors() -> None:
    """``*_token`` is a credential unless a pagination prefix names a cursor:
    the exemption is an allowlist, so an unknown ``*_token`` fails closed."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("oauth_token=FAKE1 github_token=FAKE2 api_token=FAKE3")
        == "oauth_token=*** github_token=*** api_token=***"
    )
    cursors = (
        "sync_token=s1 delta_token=d1 skip_token=k1 resume_token=r1 "
        "pagination_token=p1 nextToken=n1 max_tokens=4096"
    )
    assert redact_secrets(cursors) == cursors


def test_quoted_pass_keeps_pagination_cursors() -> None:
    """``token`` as a quoted key keeps the same boundary as the bare pass."""
    from application_sdk.errors import redact_secrets

    for diagnostic in (
        "{'next_token': 'abc123', 'page_token': 'xyz'}",
        "Page(continuation_token='deadbeef')",
        "{'token_type': 'Bearer', 'expires_in': 3600}",
    ):
        assert redact_secrets(diagnostic) == diagnostic


def test_logged_cause_of_a_signed_url_error_carries_no_signature() -> None:
    """The log copy of a driver error is uncapped-ish (8000) and indexed.

    ``storage.ops`` passes ``redact_secrets(str(exc))`` as the ``error_message``
    log field, so whatever survives redaction is what gets indexed. A signed
    URL in the driver string must not.
    """
    from application_sdk.errors import redact_secrets

    driver_error = (
        "Generic GCS error: Error performing PUT "
        "https://storage.googleapis.com/bkt/artifacts%2Ft.json"
        "?X-Goog-Signature=1a2b3c4d5e6f7890 in 53ms - "
        "Server returned non-2xx status code: 500 Internal Server Error"
    )
    out = redact_secrets(driver_error)
    assert "1a2b3c4d5e6f7890" not in out
    # The rest of the diagnostic survives -- redaction must not cost the reason.
    assert "500 Internal Server Error" in out
    assert "artifacts%2Ft.json" in out


def test_cause_repr_keeps_both_ends_of_a_long_message() -> None:
    """A backend error puts the request URL at the head and the reason at the tail.

    Head-only truncation spent the whole budget on the URL and deleted the
    provider's explanation — the failure mode FND-957 was filed for. Both ends
    must survive, with an explicit marker for what was dropped in between.
    """
    cause = ValueError("HEAD_MARKER" + "x" * 2600 + "TAIL_MARKER")
    fd = AuthError(message="x", cause=cause).to_failure_details()
    assert fd.cause_repr is not None
    assert "HEAD_MARKER" in fd.cause_repr
    assert "TAIL_MARKER" in fd.cause_repr
    assert "chars elided" in fd.cause_repr


def test_cause_repr_keeps_a_full_provider_body_uncut() -> None:
    """The reported GCS envelope must survive the cap intact.

    Shape and sizes are taken from the real failure: a percent-encoded request
    URL, the status line, the provider's XML body, then obstore's Rust debug
    dump. At the old 500-char cap the URL alone consumed 374 and the cut landed
    inside ``<Message>``. (FND-957)
    """
    key = (
        "artifacts/apps/example-app/workflows/09f02b09-898f-482f-a018-c8a0bb6c6e96/"
        "runs/01a04040-1c14-7591-b735-b9bde93b9560/transformed/table/chunk-part0000.json"
    )
    url = f"https://storage.googleapis.com/example-bucket/{key.replace('/', '%2F')}"
    body = (
        "<?xml version='1.0' encoding='UTF-8'?><Error><Code>PreconditionFailed</Code>"
        "<Message>Invalid precondition during the request: at least one of the "
        "pre-conditions you specified did not hold.</Message></Error>"
    )
    cause = ValueError(
        f"Generic GCS error: Error performing POST {url}?uploads= in 53.300492ms - "
        f"Server returned non-2xx status code: 400 Bad Request: {body}"
        '\n\nDebug source:\nGeneric {\n    store: "GCS",\n}'
    )
    fd = AuthError(message="x", cause=cause).to_failure_details()
    assert fd.cause_repr is not None
    assert body in fd.cause_repr
    assert "chars elided" not in fd.cause_repr


def test_cause_repr_strips_the_obstore_debug_dump() -> None:
    """obstore appends a Rust ``Debug source:`` dump after the provider body.

    It is low-density text that competes with the diagnostic for the cap, and
    keeping it would make a tail-preserving truncation retain the dump instead
    of the provider's reason.
    """
    cause = ValueError(
        "Generic GCS error: the part that matters"
        '\n\nDebug source:\nGeneric {\n    store: "GCS",\n    source: Status,\n}'
    )
    fd = AuthError(message="x", cause=cause).to_failure_details()
    assert fd.cause_repr is not None
    assert "the part that matters" in fd.cause_repr
    assert "Debug source" not in fd.cause_repr


def test_cause_repr_redacts_before_truncating_so_the_tail_is_safe() -> None:
    """Retaining a tail must not be able to expose an unredacted secret."""
    cause = ValueError(
        "connect https://user:hunter2@host/x "
        + "PAD" * 900
        + " retry_with api_key=sk-secret123"
    )
    fd = AuthError(message="x", cause=cause).to_failure_details()
    assert fd.cause_repr is not None
    assert "hunter2" not in fd.cause_repr
    assert "sk-secret123" not in fd.cause_repr
    assert "api_key=***" in fd.cause_repr


def test_failure_details_json_round_trip() -> None:
    e = AuthError(message="bad creds", auth_method="basic")
    fd = e.to_failure_details()
    json_str = fd.model_dump_json()
    ta = TypeAdapter(FailureDetails)
    fd2 = ta.validate_json(json_str)
    assert fd2.category is FailureCategory.AUTH
    assert fd2.message == "bad creds"
    assert fd2.evidence["auth_method"] == "basic"


def test_isinstance_hierarchy() -> None:
    e = AuthError(message="x")
    assert isinstance(e, AppError)
    assert isinstance(e, Exception)


def test_failure_details_suggested_action_none_by_default() -> None:
    fd = AuthError(message="x").to_failure_details()
    assert fd.suggested_action is None


def test_failure_details_evidence_denylist_rejects_secret_keys() -> None:
    from pydantic import ValidationError

    from application_sdk.errors.categories import Audience, FailureCategory
    from application_sdk.errors.wire import FailureDetails

    with pytest.raises(ValidationError, match="secret-named"):
        FailureDetails(
            category=FailureCategory.AUTH,
            code="AUTH",
            retryable=False,
            audience=Audience.USER,
            message="x",
            evidence={"token": "bearer abc123"},
        )


def test_base_fields_sentinel() -> None:
    assert "message" in _BASE_FIELDS
    assert "retryable" in _BASE_FIELDS
    assert "cause" in _BASE_FIELDS
    assert "app_name" in _BASE_FIELDS
    assert "run_id" in _BASE_FIELDS


def test_sanitize_cause_repr_redacts_userinfo_for_any_url_scheme() -> None:
    from application_sdk.errors import sanitize_cause_repr

    cases = {
        "postgresql+psycopg://user:s3cret@db.internal:5432/prod": "postgresql+psycopg://***@db.internal:5432/prod",
        "mysql://root:hunter2@10.0.0.5/app": "mysql://***@10.0.0.5/app",
        "https://alice:tok3n@api.example.com/v1": "https://***@api.example.com/v1",
        "snowflake://svc:pw@acct.snowflakecomputing.com": "snowflake://***@acct.snowflakecomputing.com",
    }
    for raw, expected in cases.items():
        out = sanitize_cause_repr(Exception(f"connect failed for {raw}"))
        assert expected in out, out
        assert "s3cret" not in out and "hunter2" not in out
        assert "tok3n" not in out and ":pw@" not in out


def test_sanitize_cause_repr_still_redacts_secret_params() -> None:
    from application_sdk.errors import sanitize_cause_repr

    out = sanitize_cause_repr(Exception("call failed: api_key=abc123&x=1"))
    assert "api_key=***" in out
    assert "abc123" not in out


def test_redact_secrets_userinfo_and_params() -> None:
    """redact_secrets() on plain strings: URL userinfo + known secret params."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("postgresql://user:s3cret@db.internal/prod")
        == "postgresql://***@db.internal/prod"
    )
    out = redact_secrets("boom api_key=abc123&password=hunter2")
    assert "api_key=***" in out and "password=***" in out
    assert "abc123" not in out and "hunter2" not in out


def test_redact_secrets_redacts_presigned_url_signatures() -> None:
    """A presigned object-store URL must not survive in a log or a cause.

    Object-store errors quote the request URL verbatim, so a failure against a
    presigned URL carries the signature that authorises it. ``credential``
    already matched ``X-Amz-Credential`` (key id plus scope) — the signature is
    the half that grants access.
    """
    from application_sdk.errors import redact_secrets

    aws = redact_secrets(
        "error sending request for url (https://b.s3.amazonaws.com/k"
        "?X-Amz-Signature=deadbeefcafe&X-Amz-Credential=AKIAEX%2Fscope)"
    )
    assert "deadbeefcafe" not in aws
    assert "X-Amz-Signature=***" in aws

    gcs = redact_secrets("https://storage.googleapis.com/k?X-Goog-Signature=abc123")
    assert "abc123" not in gcs

    azure = redact_secrets("https://a.blob.core.windows.net/k?sv=2021&sig=s3cr3t&se=x")
    assert "s3cr3t" not in azure
    assert "sig=***" in azure
    # The non-secret parts an on-call reads stay intact.
    assert "sv=2021" in azure and "se=x" in azure


def test_redact_secrets_leaves_words_ending_in_sig_alone() -> None:
    """``sig`` is short, so it carries a lookbehind: only a real param matches."""
    from application_sdk.errors import redact_secrets

    for benign in ("design=modern", "config=prod", "assign=me"):
        assert redact_secrets(benign) == benign


def test_redact_secrets_consumes_at_in_password() -> None:
    """A raw `@` inside the password must not leave the tail exposed."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets("connect failed for postgresql://u:p@ssw0rd@host:5432/db")
    assert "p@ssw0rd" not in out
    assert "ssw0rd" not in out
    assert out == "connect failed for postgresql://***@host:5432/db"


# ODBC/DSN keyword syntax (CNCT-198). ODBC connection strings use `PWD=`,
# not `password=`, and they are not URLs, so neither of the two existing
# patterns covered them. Synthetic value, not a real credential.
_ODBC_DSN = (
    "DRIVER={ODBC Driver 18 for SQL Server};SERVER=host.example.com,1433;"
    "DATABASE=metadata;UID=sa;PWD=SyntheticValue123;Encrypt=yes"
)


def test_redact_secrets_redacts_odbc_pwd_keyword() -> None:
    from application_sdk.errors import redact_secrets

    assert "SyntheticValue123" not in redact_secrets(_ODBC_DSN)


def test_redact_secrets_stops_at_the_odbc_separator() -> None:
    """`[^\\s&,;#]+` already ends the match at `;`, so the pairs that follow
    the password survive. Losing them would strip the driver, host and
    encryption mode an on-call reads to diagnose the connection."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets(_ODBC_DSN)
    assert "Encrypt=yes" in out
    assert "DATABASE=metadata" in out


def test_redact_secrets_keeps_odbc_uid() -> None:
    """`UID` is a user name, not a credential. Redacting it would remove
    "which account failed to log in" from every auth failure."""
    from application_sdk.errors import redact_secrets

    assert "UID=sa" in redact_secrets(_ODBC_DSN)


def test_redact_secrets_redacts_braced_odbc_pwd() -> None:
    """ODBC quotes values containing `;` as `PWD={secret;with;semicolons}`.
    The bare value class stops at the first `;` inside the braces and leaks
    the password tail, so braced values are consumed as a unit."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets("PWD={secret;with;semicolons};Database=db")
    assert out == "PWD=***;Database=db"
    assert "secret" not in out and "semicolons" not in out


def test_redact_secrets_braced_pwd_inside_full_dsn() -> None:
    """End to end: a braced password inside a full DSN is masked while the
    surrounding driver/host/encryption pairs survive."""
    from application_sdk.errors import redact_secrets

    dsn = (
        "DRIVER={ODBC Driver 18 for SQL Server};SERVER=host.example.com,1433;"
        "DATABASE=metadata;UID=sa;PWD={p@ss;w0rd};Encrypt=yes"
    )
    out = redact_secrets(dsn)
    assert "p@ss" not in out and "w0rd" not in out
    assert "UID=sa" in out and "Encrypt=yes" in out
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in out


def test_redact_secrets_escaped_closing_brace_leaves_no_usable_secret() -> None:
    """An escaped closing brace (`}}` per the ODBC spec) ends the match at the
    first `}`. The residue is a brace fragment, not usable secret material."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets("PWD={pa}}ss};Database=db")
    assert "PWD=***" in out
    assert "pa" not in out.split("PWD=***")[1]


def test_redact_secrets_keeps_correlation_ids() -> None:
    """A bare `uid` keyword has no word boundary in the alternation, so it
    would also match the tail of `run_guid=` and `correlation_uuid=` —
    redacting the exact IDs needed to trace a run. Guards against adding it."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets("run_guid=abc123 correlation_uuid=def456")
    assert "abc123" in out
    assert "def456" in out


def test_sanitize_cause_repr_redacts_odbc_dsn() -> None:
    """End to end: `cause_repr` is serialized into Temporal activity results
    and rendered on the Sage setup-UI card."""
    from application_sdk.errors import sanitize_cause_repr

    out = sanitize_cause_repr(Exception(f"connection failed: {_ODBC_DSN}"))
    assert "SyntheticValue123" not in out


def test_safe_traceback_formats_frames() -> None:
    from application_sdk.errors import safe_traceback

    try:
        raise ValueError("boom")
    except ValueError as exc:
        out = safe_traceback(exc)
    assert "ValueError: boom" in out
    assert "test_safe_traceback_formats_frames" in out  # a frame line
    assert 'raise ValueError("boom")' in out


def test_safe_traceback_redacts_userinfo_and_secret_params() -> None:
    from application_sdk.errors import safe_traceback

    try:
        raise ValueError(
            "connect failed for postgresql://user:s3cret@db.internal/prod api_key=abc123"
        )
    except ValueError as exc:
        out = safe_traceback(exc)
    assert "s3cret" not in out
    assert "abc123" not in out
    assert "postgresql://***@db.internal/prod" in out
    assert "api_key=***" in out


def test_safe_traceback_caps_length_with_ellipsis() -> None:
    from application_sdk.errors import safe_traceback

    try:
        raise ValueError("x" * 5000)
    except ValueError as exc:
        out = safe_traceback(exc, max_len=200)
    assert len(out) == 201  # 200 chars + the "…" marker
    assert out.endswith("…")


def test_safe_traceback_handles_none() -> None:
    from application_sdk.errors import safe_traceback

    assert safe_traceback(None) == ""


def test_safe_traceback_handles_exception_without_traceback() -> None:
    from application_sdk.errors import safe_traceback

    out = safe_traceback(ValueError("never raised"))
    assert "ValueError: never raised" in out


def test_redact_secrets_stops_at_the_path_and_keeps_a_query_email() -> None:
    """Deliberate reversal of an earlier deliberate pin. The userinfo match
    used to run to the last `@` in a whitespace-free run — "the safe failure
    direction for a secret redactor" — and a test here pinned that a trailing
    `@` after the host over-redacts. That was written for log strings. Once
    redaction moved onto the ``FailureDetails`` envelope it reached every
    message the Automation Engine shows a person, and the greedy form wiped
    ADLS container names and query-string e-mail addresses (next test). The
    match now ends at the first `/`, so an ``@`` in a path or query string is
    never userinfo. The password is still fully redacted here; nothing leaks."""
    from application_sdk.errors import redact_secrets

    # The `@b` in the query string is not taken as userinfo. The query value
    # is redacted by the separate query pass (FND-4149), not by this one.
    assert (
        redact_secrets("postgresql://u:p@host/db?to=a@b")
        == "postgresql://***@host/db?to=***"
    )
    # A whitespace boundary still protects the common "URL then prose" case.
    out = redact_secrets("postgresql://u:p@host/db connected as a@b")
    assert out == "postgresql://***@host/db connected as a@b"


def test_redact_secrets_keeps_the_azure_container_in_a_passwordless_blob_url() -> None:
    """``container@account`` in the Azure blob schemes is addressing, not a
    credential. Every other scheme's userinfo is redacted whatever its shape —
    see the bare-token test below — so the exemption is scoped to these four
    schemes, and only while no password is present."""
    from application_sdk.errors import redact_secrets

    for text in (
        "Cannot read abfss://raw@lakehouse01.dfs.core.windows.net/bronze/orders",
        "wasbs://landing@acct.blob.core.windows.net/2026/09/",
        # Glued to prose: the scheme is still recognised from its own start.
        "path=abfss://raw@lakehouse01.dfs.core.windows.net/x",
    ):
        assert redact_secrets(text) == text
    # A password in the same position is still a password.
    assert (
        redact_secrets("abfss://raw:s3cret@lakehouse01.dfs.core.windows.net/bronze")
        == "abfss://***@lakehouse01.dfs.core.windows.net/bronze"
    )


def test_redact_secrets_redacts_a_bare_token_used_as_username() -> None:
    """A token as the whole userinfo — git remotes, registries, webhook URLs —
    has no ``:`` and is exactly the shape a colon-based rule misses."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets(
            "https://ghp_16C7e42F292c6912E7710c838347Ae178B4a@github.com/org/x.git"
        )
        == "https://***@github.com/org/x.git"
    )
    assert (
        redact_secrets("git clone https://glpat-AbCdEf123456@gitlab.com/acme/repo.git")
        == "git clone https://***@gitlab.com/acme/repo.git"
    )


def test_redact_secrets_still_takes_the_whole_userinfo_when_the_password_has_an_at() -> (
    None
):
    from application_sdk.errors import redact_secrets

    assert redact_secrets("postgres://u:p@ss@h/db") == "postgres://***@h/db"


def test_redact_secrets_covers_an_empty_username_with_a_password() -> None:
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("redis://:s3cret@cache.internal:6379/0")
        == "redis://***@cache.internal:6379/0"
    )


def test_redact_secrets_leaves_a_port_and_query_email_alone() -> None:
    """A port and an ``@`` in the query are not userinfo, so host and path
    survive. The query value itself is redacted by the query pass (FND-4149)."""
    from application_sdk.errors import redact_secrets

    for text, expected in (
        (
            "https://host.internal:8080/api?owner=alice@corp.com",
            "https://host.internal:8080/api?owner=***",
        ),
        (
            "GET https://adb-123.azuredatabricks.net/api/2.0/workspace/list?path=/Users/alice@corp.com/etl failed 403",
            "GET https://adb-123.azuredatabricks.net/api/2.0/workspace/list?path=*** failed 403",
        ),
    ):
        assert redact_secrets(text) == expected


# Synthetic Azure connection strings: no real credential material.
_SB_CONN = (
    "Endpoint=sb://example-ns.servicebus.windows.net/;"
    "SharedAccessKeyName=ExamplePolicy;"
    "SharedAccessKey=FAKEsasKEY0123+/abc==;"
    "EntityPath=example-hub"
)
_STORAGE_CONN = (
    "DefaultEndpointsProtocol=https;AccountName=exampleacct;"
    "AccountKey=FAKEacctKEY456+/xyz==;EndpointSuffix=core.windows.net"
)


def test_redact_secrets_redacts_azure_shared_access_key() -> None:
    """Event Hubs / Service Bus SAS keys must be masked, including the
    trailing base64 padding."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets(_SB_CONN)
    assert "FAKEsasKEY0123" not in out
    assert "==" not in out.split("SharedAccessKey=")[1].split(";")[0]
    assert "SharedAccessKey=***;" in out


def test_redact_secrets_keeps_azure_shared_access_key_name() -> None:
    """`SharedAccessKeyName` is a policy name, not a secret; on-call needs it
    to tell which policy failed. The rest of the string survives too."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets(_SB_CONN)
    assert "SharedAccessKeyName=ExamplePolicy" in out
    assert "EntityPath=example-hub" in out
    # Equality on the Endpoint field (not a hostname `in` check) so CodeQL's
    # py/incomplete-url-substring-sanitization does not fire on a unit test.
    endpoint = next(part for part in out.split(";") if part.startswith("Endpoint="))
    assert endpoint == "Endpoint=sb://example-ns.servicebus.windows.net/"


def test_redact_secrets_redacts_azure_storage_account_key() -> None:
    from application_sdk.errors import redact_secrets

    out = redact_secrets(_STORAGE_CONN)
    assert "FAKEacctKEY456" not in out
    assert "AccountKey=***;" in out
    assert "AccountName=exampleacct" in out


def test_redact_secrets_azure_keys_are_case_insensitive() -> None:
    from application_sdk.errors import redact_secrets

    out = redact_secrets("sharedaccesskey=FAKElower1= ACCOUNTKEY=FAKEupper2=")
    assert "FAKElower1" not in out
    assert "FAKEupper2" not in out


def test_sanitize_cause_repr_redacts_azure_connection_string() -> None:
    from application_sdk.errors import sanitize_cause_repr

    out = sanitize_cause_repr(
        ValueError(f"{_SB_CONN} https://ns/?sr=x&sig=SIGFAKE&se=1")
    )
    assert "FAKEsasKEY0123" not in out
    assert "SIGFAKE" not in out
    assert "SharedAccessKeyName=ExamplePolicy" in out
    assert "sig=***" in out


def test_safe_traceback_redacts_azure_connection_string() -> None:
    from application_sdk.errors import safe_traceback

    try:
        raise ValueError(f"connect failed: {_SB_CONN}")
    except ValueError as exc:
        out = safe_traceback(exc)
    assert "FAKEsasKEY0123" not in out
    assert "SharedAccessKeyName=ExamplePolicy" in out


# --- FND-4149: every URL query value and fragment, plus common bare names ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A query param under a name no keyword list would know.
        (
            "GET https://api.example.com/v1/items?page=2&x_custom=FAKEVAL1 failed",
            "GET https://api.example.com/v1/items?page=2&x_custom=*** failed",
        ),
        # Params a client merged into the sent URL (``params={"apikey": ...}``).
        (
            "RuntimeError: transport refused https://api.example.com/q?limit=10&apikey=FAKEKEY2",
            "RuntimeError: transport refused https://api.example.com/q?limit=10&apikey=***",
        ),
        # A fragment is redacted whole, query or not.
        (
            "redirect to https://app.example.com/cb#access_token=FAKETOK3&state=s",
            "redirect to https://app.example.com/cb#***",
        ),
        (
            "https://api.example.com/p?a=1#token=FAKETOK4",
            "https://api.example.com/p?a=***#***",
        ),
        # Userinfo, query and fragment in one URL.
        (
            "https://svc:FAKEPW5@api.example.com/p?code=FAKECODE5#frag",
            "https://***@api.example.com/p?code=***#***",
        ),
        # A value-less param could itself be a bare token.
        ("https://h.example.com/hook?FAKEBARE6", "https://h.example.com/hook?***"),
        # Empty values and an empty fragment have nothing to hide.
        ("https://h.example.com/p?a=&b=1#", "https://h.example.com/p?a=&b=***#"),
        # Off the allowlist, a common-looking name is still redacted.
        (
            "https://h.example.com/p?state=FAKE12&cursor=FAKE13",
            "https://h.example.com/p?state=***&cursor=***",
        ),
    ],
)
def test_redact_secrets_redacts_every_url_query_value_and_fragment(
    text: str, expected: str
) -> None:
    from application_sdk.errors import redact_secrets

    assert redact_secrets(text) == expected


def test_redact_secrets_keeps_the_quote_that_closes_a_url() -> None:
    """httpx and tracebacks quote URLs; the closing quote must survive both the
    query pass and the bare ``token=`` pass that follows it."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("Client error for url 'https://h.example.com/p?token=FAKE7'")
        == "Client error for url 'https://h.example.com/p?token=***'"
    )
    assert (
        redact_secrets('client.get("https://h.example.com/p?q=FAKE8")')
        == 'client.get("https://h.example.com/p?q=***")'
    )


@pytest.mark.parametrize(
    "name",
    [
        "token",
        "apikey",
        "api-key",
        "refresh_token",
        "id_token",
        "client_secret",
        "auth",
    ],
)
def test_redact_secrets_redacts_common_bare_secret_names(name: str) -> None:
    """Bare ``key=value`` with no URL around it, under names the list missed."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets(f"login failed: {name}=FAKESECRET9 user=svc")
    assert "FAKESECRET9" not in out
    assert f"{name}=***" in out
    assert "user=svc" in out


def test_redact_secrets_bare_token_and_auth_keep_cursor_like_names() -> None:
    """``token`` / ``auth`` carry the ``sig`` lookbehind: a suffix is not a match."""
    from application_sdk.errors import redact_secrets

    for diagnostic in ("next_token=abc", "page_token=xyz", "oauth=enabled"):
        assert redact_secrets(diagnostic) == diagnostic


def test_safe_traceback_redacts_a_chained_cause_quoting_a_url() -> None:
    """``SourceUnavailableError(cause=exc)`` chains the raw exception; its
    message must come out redacted wherever the chain is formatted."""
    from application_sdk.errors import safe_traceback

    try:
        try:
            raise RuntimeError(
                "send failed: https://h.example.com/p?apikey=FAKE10#token=FAKE11"
            )
        except RuntimeError as inner:
            raise AuthError(message="source unavailable", cause=inner) from inner
    except AuthError as exc:
        out = safe_traceback(exc)
    assert "FAKE10" not in out and "FAKE11" not in out
    assert "?apikey=***#***" in out
    assert "source unavailable" in out


def test_redact_secrets_keeps_values_of_allowlisted_query_params() -> None:
    """Pagination and Azure SAS scope/expiry are kept: ``se`` is what tells an
    on-call the SAS expired. Matching is case-insensitive; the signature next
    to them still goes."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets(
            "https://a.blob.core.windows.net/c/k"
            "?sv=2021-08-06&sr=b&sp=r&se=2026-01-01T00%3A00Z&sig=FAKESIG14"
        )
        == "https://a.blob.core.windows.net/c/k"
        "?sv=2021-08-06&sr=b&sp=r&se=2026-01-01T00%3A00Z&sig=***"
    )
    assert (
        redact_secrets("https://h.example.com/p?LIMIT=10&Page=2&offset=40&q=FAKE15")
        == "https://h.example.com/p?LIMIT=10&Page=2&offset=40&q=***"
    )


def test_redact_secrets_sees_through_ansi_colour_codes() -> None:
    """loguru's DEBUG console wraps the message in a colour code ending in
    ``m``; glued to ``https://`` it defeated the scheme-boundary lookbehind,
    for the query pass and the userinfo pass alike."""
    from application_sdk.errors import redact_secrets

    out = redact_secrets("\x1b[31mhttps://h.example.com/p?x_custom=FAKE16\x1b[0m")
    assert "FAKE16" not in out
    assert out == "https://h.example.com/p?x_custom=***"

    out = redact_secrets("\x1b[1mhttps://svc:FAKEPW17@h.example.com/p\x1b[0m")
    assert "FAKEPW17" not in out


def test_redact_secrets_splits_query_params_on_semicolons() -> None:
    """``;`` is a separator too: an allowlisted param must not carry the next
    one's value through whole."""
    from application_sdk.errors import redact_secrets

    assert (
        redact_secrets("https://h.example.com/p?page=2;owner=FAKE18&limit=5;sig=FAKE19")
        == "https://h.example.com/p?page=2;owner=***&limit=5;sig=***"
    )


# ── _LegacyErrorCodeMixin: one error_code and one __str__ (FND-4917) ─────────

# Every module whose error classes adopt the mixin. Imported so that walking
# ``__subclasses__`` below sees all of them.
import application_sdk._context_errors  # noqa: E402, F401
import application_sdk.contracts.base  # noqa: E402, F401
import application_sdk.credentials.errors  # noqa: E402, F401
import application_sdk.discovery  # noqa: E402, F401
import application_sdk.infrastructure.bindings  # noqa: E402, F401
import application_sdk.infrastructure.credential_vault  # noqa: E402, F401
import application_sdk.infrastructure.pubsub  # noqa: E402, F401
import application_sdk.infrastructure.secrets  # noqa: E402, F401
import application_sdk.infrastructure.state  # noqa: E402, F401
import application_sdk.storage.errors  # noqa: E402, F401
from application_sdk.errors.base import _LegacyErrorCodeMixin  # noqa: E402


def _mixin_users() -> list[type]:
    found: list[type] = []
    stack = list(_LegacyErrorCodeMixin.__subclasses__())
    while stack:
        cls = stack.pop()
        if cls not in found:
            found.append(cls)
            stack.extend(cls.__subclasses__())
    return sorted(found, key=lambda c: f"{c.__module__}.{c.__qualname__}")


def test_mixin_has_users() -> None:
    names = {c.__name__ for c in _mixin_users()}
    assert {"StorageError", "CredentialError", "SecretStoreError"} <= names


@pytest.mark.parametrize("cls", _mixin_users(), ids=lambda c: c.__qualname__)
def test_mixin_users_do_not_redefine_error_code_or_str(cls: type) -> None:
    """A class that copies these drifts: most copies printed the cause raw."""
    assert "error_code" not in vars(cls)
    assert "__str__" not in vars(cls)


@pytest.mark.parametrize("cls", _mixin_users(), ids=lambda c: c.__qualname__)
def test_mixin_precedes_apperror_in_the_mro(cls: type) -> None:
    """Behind ``AppError`` the mixin's ``__str__`` would never run."""
    mro = cls.__mro__
    assert mro.index(_LegacyErrorCodeMixin) < mro.index(AppError)


def _redaction_cases() -> list[tuple[str, object]]:
    from application_sdk.discovery import DiscoveryError
    from application_sdk.infrastructure.bindings import BindingError
    from application_sdk.infrastructure.credential_vault import CredentialVaultError
    from application_sdk.infrastructure.pubsub import PubSubError
    from application_sdk.infrastructure.secrets import SecretStoreError
    from application_sdk.infrastructure.state import StateStoreError
    from application_sdk.storage.errors import (
        StorageBindingBrokenError,
        StorageBindingNotFoundError,
        StorageBucketRelocationError,
        StorageDiskFullError,
        StorageEmptyUploadError,
        StorageError,
        StorageHandoffIncompleteError,
        StorageIntegrityError,
        StorageNotFoundError,
    )

    # The classes whose own __str__ printed the cause unredacted.
    return [
        ("StorageError", lambda c: StorageError("m", cause=c)),
        ("StorageNotFoundError", lambda c: StorageNotFoundError("m", cause=c)),
        (
            "StorageBucketRelocationError",
            lambda c: StorageBucketRelocationError("m", cause=c),
        ),
        (
            "StorageBindingNotFoundError",
            lambda c: StorageBindingNotFoundError("m", cause=c),
        ),
        (
            "StorageBindingBrokenError",
            lambda c: StorageBindingBrokenError("m", cause=c),
        ),
        ("StorageEmptyUploadError", lambda c: StorageEmptyUploadError("m", cause=c)),
        ("StorageIntegrityError", lambda c: StorageIntegrityError("m", cause=c)),
        (
            "StorageHandoffIncompleteError",
            lambda c: StorageHandoffIncompleteError("m", cause=c),
        ),
        ("StorageDiskFullError", lambda c: StorageDiskFullError("m", cause=c)),
        ("SecretStoreError", lambda c: SecretStoreError("m", cause=c)),
        ("BindingError", lambda c: BindingError("m", cause=c)),
        ("CredentialVaultError", lambda c: CredentialVaultError("m", cause=c)),
        ("PubSubError", lambda c: PubSubError("m", cause=c)),
        ("StateStoreError", lambda c: StateStoreError("m", cause=c)),
        ("DiscoveryError", lambda c: DiscoveryError("m", cause=c)),
    ]


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
@pytest.mark.parametrize(
    "factory",
    [f for _, f in _redaction_cases()],
    ids=[n for n, _ in _redaction_cases()],
)
def test_str_redacts_the_cause(factory) -> None:
    cause = ConnectionError(
        "connect postgresql://svc:FAKE_PW_4917@db.internal/x failed"
    )
    text = str(factory(cause))
    assert "FAKE_PW_4917" not in text
    assert "caused_by=ConnectionError: connect postgresql://***@db.internal/x" in text


def test_str_layout_prints_labelled_truthy_fields_in_order() -> None:
    from application_sdk.storage.errors import StorageIntegrityError

    err = StorageIntegrityError(
        "digest mismatch",
        key="k",
        check="digest",
        expectation="aa",
        observed="bb",
    )
    # local_path is None, so it is left out; ``expectation`` prints as ``expected``.
    assert str(err) == (
        "[AAF-STR-007] digest mismatch | key=k | check=digest | expected=aa | observed=bb"
    )


def test_error_code_falls_back_to_the_class_default() -> None:
    from application_sdk.errors import STORAGE_CONFIG, STORAGE_OPERATION
    from application_sdk.storage.errors import StorageError

    assert StorageError("m").error_code is STORAGE_OPERATION
    assert StorageError("m", error_code=STORAGE_CONFIG).error_code is STORAGE_CONFIG


def test_error_code_is_not_wire_evidence() -> None:
    from application_sdk.errors import STORAGE_CONFIG
    from application_sdk.storage.errors import StorageError

    evidence = (
        StorageError("m", error_code=STORAGE_CONFIG).to_failure_details().evidence
    )
    assert "_error_code" not in evidence
    assert "error_code" not in evidence
