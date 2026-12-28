"""Sealed SDR agent configuration: the ``agent-json-envelope``.

An SDR worker's agent configuration (the ``agent_json`` workflow field) can
hold literal secrets, and every workflow input, activity input and result is
stored in the tenant's Temporal history. So Atlan seals the configuration for
the target worker before it enters Temporal, and the worker opens it only
inside the activity that connects to the source.

The worker derives its keys from a secret it already holds: its agent's OAuth
client secret (``ATLAN_AUTH_CLIENT_SECRET``), or a customer-set seed
(``ATLAN_SDR_AGENT_JSON_KEY_SEED``) that takes its place. Every container and
replica of a deployment holds the same secret, so all of them derive the same
keys, before and after a restart, with nothing to store. The worker reports
only the public halves (:func:`worker_public_key_advert`, on
``worker_start``; :func:`token_refresh_key_fields`, on every
``token_refresh``), and Atlan seals with them. No Atlan service holds a private
key.

Threat model: sealing protects the configuration from anyone who can read
Temporal history or the event payloads that carry it. It does not protect it
from someone with access to Atlan's identity provider, which holds the OAuth
client secret the keys derive from, unless the customer sets
``ATLAN_SDR_AGENT_JSON_KEY_SEED``.

Two suites, both opened by every worker that knows them:

* **v2** ``X25519-MLKEM768-HKDF-SHA256-A256GCM`` (hybrid, post-quantum): the
  content key is derived from an X25519 shared secret *and* an ML-KEM-768
  shared secret, so it stays secret unless both are broken.
* **v1** ``X25519-HKDF-SHA256-A256GCM``: X25519 only. Still opened, for
  senders that predate v2.

Wire shape, in place of the plaintext ``agent_json``. The routing keys stay
readable, because Atlan routes on them and the SDK decides on them in workflow
code::

    {
        "agent-name": "...",
        "agent-type": "...",
        "agent-json-envelope": {
            "v": 2,
            "alg": "X25519-MLKEM768-HKDF-SHA256-A256GCM",
            "kid": "<kem_kid of the worker's keys>",
            "epk": "<ephemeral X25519 public key>",
            "kem_ct": "<ML-KEM-768 ciphertext, 1088 bytes>",
            "iv": "<12-byte nonce>",
            "ct": "<AES-256-GCM ciphertext and tag>"
        }
    }

A v1 envelope is the same without ``kem_ct``, with ``v: 1``, the v1 ``alg``
and the v1 ``kid``. Binary values are unpadded base64url.

v1 sealing: ``ss = X25519(ephemeral, pub)``; content key
``HKDF-SHA256(ss, salt = epk || pub, info = "atlan-sdr-agent-json/v1")``.
v2 sealing: ``ss1 = X25519(ephemeral, pub)``, ``(ss2, kem_ct) =
ML-KEM-768.Encaps(kem_pub)``; content key ``HKDF-SHA256(ss1 || ss2, salt =
epk || pub, info = "atlan-sdr-agent-json/v2" || kem_ct)``. Both encrypt with
AES-256-GCM over the full ``agent_json`` object as JSON, with associated data
``info || 0x00 || kid || 0x00 || agent-name``, so an envelope cannot be moved
to another agent's slot unnoticed.

Rotation: set ``ATLAN_SDR_AGENT_JSON_PREVIOUS_KEY_SEED`` to the previous secret
(the old client secret, or the old seed) while rotating, so runs dispatched
before the rotation still open; remove it once they have finished. An envelope
whose ``kid`` matches none of this worker's keys raises the retryable
:class:`~application_sdk.credentials.errors.AgentJsonKeyMismatchError` (a
retry can land on a replica that holds the key); a damaged or malformed one
raises the non-retryable
:class:`~application_sdk.credentials.errors.CredentialParseError`.

Heracles (Go) and Automation Engine seal too; the test vectors in
``tests/unit/credentials/data/agent_json_envelope_vectors.json`` pin the format
across all three.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import time
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, TypeVar

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.mlkem import (
    MLKEM768PrivateKey,
    MLKEM768PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from opentelemetry import metrics as _otel_metrics

from application_sdk._logging import get_logger
from application_sdk.common.atomic import is_sdr_worker
from application_sdk.credentials.errors import (
    AgentJsonKeyMismatchError,
    CredentialParseError,
)
from application_sdk.credentials.spec import SEALED_KEY

if TYPE_CHECKING:
    from application_sdk.credentials.spec import AgentCredentialSpec

__all__ = [
    "ENVELOPE_ALG",
    "ENVELOPE_ALG_V2",
    "ENVELOPE_KEY",
    "ENVELOPE_VERSION",
    "ENVELOPE_VERSION_V2",
    "KEY_SEED_ENV",
    "PLAINTEXT_RECEIVED_METRIC",
    "PREVIOUS_KEY_SEED_ENV",
    "PUBLIC_KEY_FIELD",
    "AgentKeyPair",
    "derive_key_pair",
    "is_sealed",
    "kem_key_id",
    "key_id",
    "open_agent_spec",
    "open_envelope",
    "seal",
    "seal_v2",
    "token_refresh_key_fields",
    "worker_key_pair",
    "worker_key_ring",
    "worker_public_key_advert",
    "was_sealed",
]

logger = get_logger(__name__)

#: Key of the sealed configuration inside ``agent_json``.
ENVELOPE_KEY = SEALED_KEY

#: Field of ``worker_start`` carrying :func:`worker_public_key_advert`;
#: event-ingress copies it into the agent's Heracles ``specs``
#: (``agent_json_key_alg`` / ``_kid`` / ``_pub`` / ``_kem_kid`` / ``_kem_pub``
#: / ``_since``). ``token_refresh`` repeats the key in those six flat fields
#: (:func:`token_refresh_key_fields`).
PUBLIC_KEY_FIELD = "agent_json_public_key"

ENVELOPE_VERSION = 1
ENVELOPE_ALG = "X25519-HKDF-SHA256-A256GCM"
ENVELOPE_VERSION_V2 = 2
ENVELOPE_ALG_V2 = "X25519-MLKEM768-HKDF-SHA256-A256GCM"

#: Optional customer-set seed. When set, it replaces the OAuth client secret as
#: the source of the worker's keys, so not even the copy of that secret in
#: Atlan's identity provider can open history.
KEY_SEED_ENV = "ATLAN_SDR_AGENT_JSON_KEY_SEED"

#: Optional previous secret (the old client secret, or the old seed), set only
#: while rotating: the worker also derives the keys it held before the rotation
#: and opens envelopes sealed for them.
PREVIOUS_KEY_SEED_ENV = "ATLAN_SDR_AGENT_JSON_PREVIOUS_KEY_SEED"

#: Counter incremented when a worker that holds a key receives a populated
#: ``agent_json`` in the clear: the sender did not seal it.
PLAINTEXT_RECEIVED_METRIC = "sdr_agent_json_plaintext_received_total"

_METER_NAME = "application_sdk.credentials"

_CLIENT_ID_ENV = "ATLAN_AUTH_CLIENT_ID"
_CLIENT_SECRET_ENV = "ATLAN_AUTH_CLIENT_SECRET"

_KEY_SALT = b"atlan-sdr-agent-json-key/v1"
_KEM_KEY_SALT = b"atlan-sdr-agent-json-mlkem-key/v2"
_CONTENT_INFO = b"atlan-sdr-agent-json/v1"
_CONTENT_INFO_V2 = b"atlan-sdr-agent-json/v2"
_KEY_LEN = 32
_KEM_SEED_LEN = 64
_IV_LEN = 12
_KID_LEN = 16
#: A key id as :func:`key_id` / :func:`kem_key_id` write it: unpadded
#: URL-safe base64, :data:`_KID_LEN` characters.
_KID_RE = re.compile(rf"[A-Za-z0-9_-]{{{_KID_LEN}}}")
_ENVELOPE_FIELDS = ("kid", "epk", "iv", "ct")
_ENVELOPE_FIELDS_V2 = ("kid", "epk", "kem_ct", "iv", "ct")

#: When this process started holding its keys: the ``since`` it reports, which
#: lets event-ingress prefer the newest replica during a rolling rotation.
_KEY_SINCE = str(int(time.time()))

_S = TypeVar("_S", bound="AgentCredentialSpec")

#: Specs :func:`open_agent_spec` produced, by identity, so opening one again
#: (a resolver behind an activity that already opened it) is a no-op rather
#: than a plaintext receipt.
_OPENED: weakref.WeakValueDictionary[int, AgentCredentialSpec] = (
    weakref.WeakValueDictionary()
)

#: Plaintext specs already warned about and counted, by identity, so one
#: activity that passes the same spec through several readers (the SDR source,
#: then its secret-store probe) counts it once.
_NOTED: weakref.WeakValueDictionary[int, AgentCredentialSpec] = (
    weakref.WeakValueDictionary()
)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _raw(key: X25519PrivateKey | X25519PublicKey) -> bytes:
    if isinstance(key, X25519PrivateKey):
        return key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(public_raw: bytes) -> str:
    """The v1 key id of a raw X25519 public key: a prefix of its SHA-256."""
    return _b64e(hashlib.sha256(public_raw).digest())[:_KID_LEN]


def kem_key_id(public_raw: bytes, kem_public_raw: bytes) -> str:
    """The v2 key id: a prefix of SHA-256(X25519 public || ML-KEM public)."""
    return _b64e(hashlib.sha256(public_raw + kem_public_raw).digest())[:_KID_LEN]


@dataclass(frozen=True)
class AgentKeyPair:
    """A worker's keys: X25519 (v1 and v2) and ML-KEM-768 (v2).

    ``private_raw`` and ``kem_seed`` never leave the worker.
    """

    private_raw: bytes
    public_raw: bytes
    kid: str
    kem_seed: bytes = field(default=b"", repr=False)
    kem_public_raw: bytes = b""
    kem_kid: str = ""

    def advert(self, *, since: str = "") -> dict[str, Any]:
        """The public halves, as the worker reports them on ``worker_start``.

        ``v`` / ``alg`` name the newest suite this worker opens; ``kid`` /
        ``pub`` stay the v1 values, so a v1-only reader still finds them.
        """
        return {
            "v": ENVELOPE_VERSION_V2,
            "alg": ENVELOPE_ALG_V2,
            "kid": self.kid,
            "pub": _b64e(self.public_raw),
            "kem_kid": self.kem_kid,
            "kem_pub": _b64e(self.kem_public_raw),
            "since": since,
        }


def _hkdf(ikm: bytes, *, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(
        ikm
    )


def derive_key_pair(secret: str, *, client_id: str = "") -> AgentKeyPair:
    """Derive the worker keys from *secret*, bound to *client_id*.

    Deterministic: the same inputs always give the same keys, which is what
    lets every replica and every restart of a worker open the same envelopes.
    """
    if not secret:
        raise ValueError("cannot derive an agent key pair from an empty secret")
    ikm = secret.encode()
    info = client_id.encode()
    seed = _hkdf(ikm, salt=_KEY_SALT, info=info, length=_KEY_LEN)
    private = X25519PrivateKey.from_private_bytes(seed)
    public_raw = _raw(private.public_key())
    kem_seed = _hkdf(ikm, salt=_KEM_KEY_SALT, info=info, length=_KEM_SEED_LEN)
    kem_public_raw = (
        MLKEM768PrivateKey.from_seed_bytes(kem_seed).public_key().public_bytes_raw()
    )
    return AgentKeyPair(
        private_raw=_raw(private),
        public_raw=public_raw,
        kid=key_id(public_raw),
        kem_seed=kem_seed,
        kem_public_raw=kem_public_raw,
        kem_kid=kem_key_id(public_raw, kem_public_raw),
    )


@lru_cache(maxsize=4)
def _cached_key_pair(secret: str, client_id: str) -> AgentKeyPair:
    return derive_key_pair(secret, client_id=client_id)


def _client_id() -> str:
    return os.environ.get(_CLIENT_ID_ENV, "").strip()


def worker_key_pair() -> AgentKeyPair | None:
    """This worker's current keys, or ``None`` when it holds no secret.

    The seed (:data:`KEY_SEED_ENV`) wins over the OAuth client secret. A worker
    with neither reports no public key, so Atlan keeps sending it the plaintext
    configuration, as before.
    """
    secret = (
        os.environ.get(KEY_SEED_ENV, "").strip()
        or os.environ.get(_CLIENT_SECRET_ENV, "").strip()
    )
    if not secret:
        return None
    return _cached_key_pair(secret, _client_id())


def worker_key_ring() -> tuple[AgentKeyPair, ...]:
    """Every key this worker opens with: current first, then the previous one.

    The previous keys come from :data:`PREVIOUS_KEY_SEED_ENV`, set only during
    a rotation. Never advertised: senders always seal for the current keys.
    """
    current = worker_key_pair()
    ring = [current] if current is not None else []
    previous_secret = os.environ.get(PREVIOUS_KEY_SEED_ENV, "").strip()
    if previous_secret:
        previous = _cached_key_pair(previous_secret, _client_id())
        if current is None or previous.kid != current.kid:
            ring.append(previous)
    return tuple(ring)


def _is_sdr_agent() -> bool:
    """Whether this worker is an SDR agent, the only kind that reports a key.

    A hosted worker may hold the OAuth client secret too (for Temporal auth),
    but no sender seals for it, so it derives and reports nothing.
    """
    return is_sdr_worker()


_derivation_failure_logged = False


def _reported_key_pair() -> AgentKeyPair | None:
    """The key this worker reports to Atlan, or ``None`` when it reports none.

    ``None`` on a hosted worker, without a secret, or when derivation fails
    (a ``cryptography`` backend without ML-KEM, say). A worker that cannot
    derive its key cannot open an envelope either, so reporting none keeps
    it on plaintext instead of stopping it from starting or dropping its
    ``token_refresh`` heartbeat. Warned once per process.
    """
    global _derivation_failure_logged
    if not _is_sdr_agent():
        return None
    try:
        return worker_key_pair()
    except (ValueError, UnsupportedAlgorithm):
        if not _derivation_failure_logged:
            _derivation_failure_logged = True
            logger.warning(
                "Could not derive the agent_json key; this worker reports no "
                "key and receives agent_json unsealed",
                exc_info=True,
            )
        return None


def worker_public_key_advert() -> dict[str, Any] | None:
    """:meth:`AgentKeyPair.advert` for this worker, or ``None`` when it reports
    no key (see :func:`_reported_key_pair`)."""
    pair = _reported_key_pair()
    return pair.advert(since=_KEY_SINCE) if pair is not None else None


def token_refresh_key_fields() -> dict[str, str]:
    """This worker's key as the flat strings ``token_refresh`` carries.

    ``worker_start`` is sent once per boot and never retried; repeating the key
    on every ``token_refresh`` lets event-ingress heal a lost one (or a rotated
    secret, or a downgrade) within a refresh. All empty without a key, which
    tells event-ingress to drop any key it holds for this worker.
    ``agent_json_key_alg`` stays the v1 suite, which released senders check;
    ``agent_json_key_kem_kid`` / ``_kem_pub`` add the v2 keys. A hosted
    worker, or one whose derivation fails, sends them all empty
    (:func:`_reported_key_pair`).
    """
    pair = _reported_key_pair()
    if pair is None:
        return {
            "agent_json_key_alg": "",
            "agent_json_key_kid": "",
            "agent_json_key_pub": "",
            "agent_json_key_kem_kid": "",
            "agent_json_key_kem_pub": "",
            "agent_json_key_since": "",
        }
    return {
        "agent_json_key_alg": ENVELOPE_ALG,
        "agent_json_key_kid": pair.kid,
        "agent_json_key_pub": _b64e(pair.public_raw),
        "agent_json_key_kem_kid": pair.kem_kid,
        "agent_json_key_kem_pub": _b64e(pair.kem_public_raw),
        "agent_json_key_since": _KEY_SINCE,
    }


def _aad(info: bytes, kid: str, agent_name: str) -> bytes:
    return b"\x00".join((info, kid.encode(), agent_name.encode()))


def _content_key(shared: bytes, epk: bytes, recipient: bytes) -> bytes:
    return _hkdf(shared, salt=epk + recipient, info=_CONTENT_INFO, length=_KEY_LEN)


def _content_key_v2(
    ss1: bytes, ss2: bytes, epk: bytes, recipient: bytes, kem_ct: bytes
) -> bytes:
    return _hkdf(
        ss1 + ss2,
        salt=epk + recipient,
        info=_CONTENT_INFO_V2 + kem_ct,
        length=_KEY_LEN,
    )


def _ephemeral(private: bytes | None) -> X25519PrivateKey:
    if private is not None:
        return X25519PrivateKey.from_private_bytes(private)
    return X25519PrivateKey.generate()


def seal(
    plaintext: str | bytes,
    *,
    public_key: str,
    kid: str,
    agent_name: str,
    _ephemeral_private: bytes | None = None,
    _iv: bytes | None = None,
) -> dict[str, Any]:
    """Seal *plaintext* (the ``agent_json`` object as JSON) for a worker, v1.

    Args:
        plaintext: The configuration to seal.
        public_key: The worker's ``pub`` from :meth:`AgentKeyPair.advert`.
        kid: The worker's ``kid``; must match *public_key*.
        agent_name: The ``agent-name`` the envelope travels under.
        _ephemeral_private: Test vectors only: a fixed ephemeral key.
        _iv: Test vectors only: a fixed nonce.

    Returns:
        The envelope, the value of :data:`ENVELOPE_KEY`.
    """
    recipient = _b64d(public_key)
    if key_id(recipient) != kid:
        raise ValueError("kid does not match the public key")
    ephemeral = _ephemeral(_ephemeral_private)
    epk = _raw(ephemeral.public_key())
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    iv = _iv if _iv is not None else os.urandom(_IV_LEN)
    data = plaintext.encode() if isinstance(plaintext, str) else plaintext
    ct = AESGCM(_content_key(shared, epk, recipient)).encrypt(
        iv, data, _aad(_CONTENT_INFO, kid, agent_name)
    )
    return {
        "v": ENVELOPE_VERSION,
        "alg": ENVELOPE_ALG,
        "kid": kid,
        "epk": _b64e(epk),
        "iv": _b64e(iv),
        "ct": _b64e(ct),
    }


def seal_v2(
    plaintext: str | bytes,
    *,
    public_key: str,
    kem_public_key: str,
    kem_kid: str,
    agent_name: str,
    _ephemeral_private: bytes | None = None,
    _iv: bytes | None = None,
) -> dict[str, Any]:
    """Seal *plaintext* for a worker with the hybrid v2 suite.

    The SDK only opens; this is the reference senders are tested against.

    Args:
        plaintext: The configuration to seal.
        public_key: The worker's X25519 ``pub``.
        kem_public_key: The worker's ML-KEM-768 ``kem_pub``.
        kem_kid: The worker's ``kem_kid``; must match both public keys.
        agent_name: The ``agent-name`` the envelope travels under.
        _ephemeral_private: Test vectors only: a fixed ephemeral X25519 key.
        _iv: Test vectors only: a fixed nonce. (ML-KEM encapsulation always
            draws fresh randomness; the library offers no way to fix it.)

    Returns:
        The envelope, the value of :data:`ENVELOPE_KEY`.
    """
    recipient = _b64d(public_key)
    kem_recipient = _b64d(kem_public_key)
    if kem_key_id(recipient, kem_recipient) != kem_kid:
        raise ValueError("kem_kid does not match the public keys")
    ephemeral = _ephemeral(_ephemeral_private)
    epk = _raw(ephemeral.public_key())
    ss1 = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    ss2, kem_ct = MLKEM768PublicKey.from_public_bytes(kem_recipient).encapsulate()
    iv = _iv if _iv is not None else os.urandom(_IV_LEN)
    data = plaintext.encode() if isinstance(plaintext, str) else plaintext
    ct = AESGCM(_content_key_v2(ss1, ss2, epk, recipient, kem_ct)).encrypt(
        iv, data, _aad(_CONTENT_INFO_V2, kem_kid, agent_name)
    )
    return {
        "v": ENVELOPE_VERSION_V2,
        "alg": ENVELOPE_ALG_V2,
        "kid": kem_kid,
        "epk": _b64e(epk),
        "kem_ct": _b64e(kem_ct),
        "iv": _b64e(iv),
        "ct": _b64e(ct),
    }


def is_sealed(value: object) -> bool:
    """True for an ``agent_json`` dict that carries :data:`ENVELOPE_KEY`."""
    return isinstance(value, Mapping) and value.get(ENVELOPE_KEY) is not None


def _envelope_error(
    message: str, cause: Exception | None = None
) -> CredentialParseError:
    return CredentialParseError(message, cause=cause)


def _suite(envelope: Mapping[str, Any]) -> int:
    """The envelope's suite version, or raise for a malformed one."""
    version, alg = envelope.get("v"), envelope.get("alg")
    if version == ENVELOPE_VERSION and alg == ENVELOPE_ALG:
        fields = _ENVELOPE_FIELDS
    elif version == ENVELOPE_VERSION_V2 and alg == ENVELOPE_ALG_V2:
        fields = _ENVELOPE_FIELDS_V2
    else:
        raise _envelope_error(
            "agent_json is sealed in a form this SDK does not support "
            f"(v={version!r}, alg={alg!r})"
        )
    if not all(isinstance(envelope.get(f), str) for f in fields):
        raise _envelope_error(
            f"agent_json envelope (v={version}) is missing a field or carries "
            "one that is not a string"
        )
    if not _KID_RE.fullmatch(envelope["kid"]):
        # Not a rotation: no worker key has this id, on any replica.
        raise _envelope_error(
            f"agent_json envelope (v={version}) carries a malformed key id"
        )
    return version


def _decrypt(
    envelope: Mapping[str, Any], version: int, pair: AgentKeyPair, agent_name: str
) -> bytes:
    epk = _b64d(envelope["epk"])
    iv = _b64d(envelope["iv"])
    ct = _b64d(envelope["ct"])
    private = X25519PrivateKey.from_private_bytes(pair.private_raw)
    ss1 = private.exchange(X25519PublicKey.from_public_bytes(epk))
    if version == ENVELOPE_VERSION:
        key = _content_key(ss1, epk, pair.public_raw)
        aad = _aad(_CONTENT_INFO, pair.kid, agent_name)
    else:
        kem_ct = _b64d(envelope["kem_ct"])
        ss2 = MLKEM768PrivateKey.from_seed_bytes(pair.kem_seed).decapsulate(kem_ct)
        key = _content_key_v2(ss1, ss2, epk, pair.public_raw, kem_ct)
        aad = _aad(_CONTENT_INFO_V2, pair.kem_kid, agent_name)
    return AESGCM(key).decrypt(iv, ct, aad)


def open_envelope(
    envelope: Mapping[str, Any],
    *,
    agent_name: str,
    key_pair: AgentKeyPair | Sequence[AgentKeyPair],
) -> bytes:
    """Open *envelope* (v1 or v2) with the matching key. Activity code only.

    Args:
        envelope: The value of :data:`ENVELOPE_KEY`.
        agent_name: The ``agent-name`` the envelope travelled under.
        key_pair: The key, or the keys to try (:func:`worker_key_ring`); the
            one whose ``kid`` (v1) or ``kem_kid`` (v2) matches opens it.

    Raises:
        AgentJsonKeyMismatchError: No key matches the envelope's ``kid``.
            Retryable: mid-rotation, another replica may hold the key.
        CredentialParseError: The envelope is malformed or fails
            authentication (tampered, or moved to a different
            ``agent-name``). Not retryable: the same envelope never opens on a
            retry.
    """
    version = _suite(envelope)
    pairs = (key_pair,) if isinstance(key_pair, AgentKeyPair) else tuple(key_pair)
    kid = envelope["kid"]
    pair = next(
        (
            p
            for p in pairs
            if kid == (p.kid if version == ENVELOPE_VERSION else p.kem_kid)
        ),
        None,
    )
    if pair is None:
        held = ", ".join(
            (p.kid if version == ENVELOPE_VERSION else p.kem_kid) for p in pairs
        )
        raise AgentJsonKeyMismatchError(
            f"agent_json was sealed for worker key {kid}, but this worker holds "
            f"{held or 'no v2 key'}. The agent's client secret or key seed has "
            "changed since the run was dispatched, or this replica has not "
            f"rotated yet. Set {PREVIOUS_KEY_SEED_ENV} to the previous secret "
            "during a rotation, or run it again."
        )
    try:
        return _decrypt(envelope, version, pair, agent_name)
    except (InvalidTag, ValueError, binascii.Error) as exc:
        raise _envelope_error(
            "agent_json could not be decrypted: the envelope is damaged or "
            "belongs to a different agent",
            cause=exc,
        ) from exc


def _record_plaintext_received() -> None:
    """Count one plaintext ``agent_json`` received by a key-holding worker.

    Recorded on the global OTel ``MeterProvider`` the SDK's metrics pipeline
    configures (Prometheus ``/metrics``, Pushgateway, object store), like the
    Temporal interceptor metrics. Best-effort: a missing or misconfigured
    metrics backend never fails the activity that received it.
    """
    try:
        _otel_metrics.get_meter(_METER_NAME).create_counter(
            PLAINTEXT_RECEIVED_METRIC,
            unit="1",
            description=(
                "agent_json received unsealed by a worker that holds a key: "
                "the sender did not seal it"
            ),
        ).add(1)
    # conformance: ignore[E004] metrics are best-effort telemetry; a backend failure must never fail credential resolution — logged at debug and swallowed
    except Exception:
        logger.debug(
            "Failed to record %s (best-effort)",
            PLAINTEXT_RECEIVED_METRIC,
            exc_info=True,
        )


def _note_plaintext(spec: AgentCredentialSpec) -> None:
    """Warn and count when a key-holding worker gets a populated plaintext spec."""
    if _OPENED.get(id(spec)) is spec or _NOTED.get(id(spec)) is spec:
        return
    if not spec.is_populated() or _reported_key_pair() is None:
        return
    _NOTED[id(spec)] = spec
    logger.warning(
        "agent_json for agent %s arrived unsealed, although this worker holds a "
        "key and reports it: the sender did not seal it, so the configuration "
        "is in Temporal history in the clear",
        spec.agent_name or "(unnamed)",
    )
    _record_plaintext_received()


def open_agent_spec(spec: _S) -> _S:
    """*spec* with its envelope opened, or *spec* itself when not sealed.

    Activity code only: the opened spec holds the configuration in the clear
    and must stay in memory, never in an activity result. Parses into
    ``type(spec)``, so an app's own spec subclass validates the opened
    configuration as it validates a plaintext one. Opening a spec this
    function returned is a no-op. A populated plaintext spec reaching a worker
    that holds a key logs a warning (never the values) and counts
    :data:`PLAINTEXT_RECEIVED_METRIC`.

    Raises:
        AgentJsonKeyMismatchError: Sealed for a key this worker does not hold
            (retryable).
        CredentialParseError: The worker has no key, the envelope does not
            open, or it holds something other than this agent's configuration.
    """
    envelope = spec.sealed
    if envelope is None:
        _note_plaintext(spec)
        return spec
    ring = worker_key_ring()
    if not ring:
        raise _envelope_error(
            "agent_json arrived sealed, but this worker has no key to open it: "
            f"neither {KEY_SEED_ENV} nor {_CLIENT_SECRET_ENV} is set"
        )
    plaintext = open_envelope(envelope, agent_name=spec.agent_name, key_pair=ring)
    opened = type(spec).model_validate(plaintext.decode())
    if opened.sealed is not None:
        raise _envelope_error("agent_json envelope holds another envelope")
    if opened.agent_name and opened.agent_name != spec.agent_name:
        raise _envelope_error(
            "agent_json envelope holds the configuration of a different agent"
        )
    _OPENED[id(opened)] = opened
    return opened


def was_sealed(spec: AgentCredentialSpec) -> bool:
    """Whether *spec* arrived sealed: it still is, or :func:`open_agent_spec` opened it.

    Lets a reader behind the one that opened the envelope (a resolver handed
    an opened spec) tell a sealed delivery from a plaintext one.
    """
    if spec.sealed is not None:
        return True
    return _OPENED.get(id(spec)) is spec
