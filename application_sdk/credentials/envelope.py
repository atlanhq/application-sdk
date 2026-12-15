"""Sealed SDR agent configuration: the ``agent-json-envelope``.

An SDR worker's agent configuration (the ``agent_json`` workflow field) can
hold literal secrets, and every workflow input, activity input and result is
stored in the tenant's Temporal history. So Atlan seals the configuration for
the target worker before it enters Temporal, and the worker opens it only
inside the activity that connects to the source.

The worker derives an X25519 key pair from a secret it already holds: its
agent's OAuth client secret (``ATLAN_AUTH_CLIENT_SECRET``), or a customer-set
seed (``ATLAN_SDR_AGENT_JSON_KEY_SEED``) that takes its place. Every container
and replica of a deployment holds the same secret, so all of them derive the
same pair, before and after a restart, with nothing to store. The worker
reports only the public key (:meth:`AgentKeyPair.advert`, on ``worker_start``),
and Atlan seals with it. No Atlan service holds the private key.

Wire shape, in place of the plaintext ``agent_json``. The routing keys stay
readable, because Atlan routes on them and the SDK decides on them in workflow
code::

    {
        "agent-name": "...",
        "agent-type": "...",
        "agent-json-envelope": {
            "v": 1,
            "alg": "X25519-HKDF-SHA256-A256GCM",
            "kid": "<key id of the worker's public key>",
            "epk": "<ephemeral X25519 public key>",
            "iv": "<12-byte nonce>",
            "ct": "<AES-256-GCM ciphertext and tag>"
        }
    }

Binary values are unpadded base64url. Sealing generates an ephemeral X25519
key, takes ``ECDH(ephemeral, worker public)``, derives the content key with
HKDF-SHA256 (salt ``epk || worker public``, info ``atlan-sdr-agent-json/v1``)
and encrypts with AES-256-GCM, binding ``kid`` and ``agent-name`` as associated
data so an envelope cannot be moved to another agent's slot unnoticed. The
plaintext is the full ``agent_json`` object as JSON.

Heracles (Go) and Automation Engine implement :func:`seal` too; the test
vectors in ``tests/unit/credentials/data/agent_json_envelope_vectors.json``
pin the format across all three.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, TypeVar

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from application_sdk.credentials.errors import CredentialParseError
from application_sdk.credentials.spec import SEALED_KEY

if TYPE_CHECKING:
    from application_sdk.credentials.spec import AgentCredentialSpec

__all__ = [
    "ENVELOPE_ALG",
    "ENVELOPE_KEY",
    "ENVELOPE_VERSION",
    "KEY_SEED_ENV",
    "PUBLIC_KEY_FIELD",
    "AgentKeyPair",
    "derive_key_pair",
    "is_sealed",
    "key_id",
    "open_agent_spec",
    "open_envelope",
    "seal",
    "token_refresh_key_fields",
    "worker_key_pair",
    "worker_public_key_advert",
]

#: Key of the sealed configuration inside ``agent_json``.
ENVELOPE_KEY = SEALED_KEY

#: Field of ``worker_start`` carrying :meth:`AgentKeyPair.advert`; event-ingress
#: copies it into the agent's Heracles ``specs`` as ``agent_json_key_alg`` /
#: ``_kid`` / ``_pub``. ``token_refresh`` repeats the key in those three flat
#: fields (:func:`token_refresh_key_fields`).
PUBLIC_KEY_FIELD = "agent_json_public_key"

ENVELOPE_VERSION = 1
ENVELOPE_ALG = "X25519-HKDF-SHA256-A256GCM"

#: Optional customer-set seed. When set, it replaces the OAuth client secret as
#: the source of the worker's key pair, so not even the copy of that secret in
#: Atlan's identity provider can open history.
KEY_SEED_ENV = "ATLAN_SDR_AGENT_JSON_KEY_SEED"

_CLIENT_ID_ENV = "ATLAN_AUTH_CLIENT_ID"
_CLIENT_SECRET_ENV = "ATLAN_AUTH_CLIENT_SECRET"

_KEY_SALT = b"atlan-sdr-agent-json-key/v1"
_CONTENT_INFO = b"atlan-sdr-agent-json/v1"
_KEY_LEN = 32
_IV_LEN = 12
_KID_LEN = 16
_ENVELOPE_FIELDS = ("kid", "epk", "iv", "ct")

_S = TypeVar("_S", bound="AgentCredentialSpec")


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
    """The key id of a raw X25519 public key: a prefix of its SHA-256."""
    return _b64e(hashlib.sha256(public_raw).digest())[:_KID_LEN]


@dataclass(frozen=True)
class AgentKeyPair:
    """A worker's X25519 key pair. ``private_raw`` never leaves the worker."""

    private_raw: bytes
    public_raw: bytes
    kid: str

    def advert(self) -> dict[str, Any]:
        """The public half, as the worker reports it to Atlan."""
        return {
            "v": ENVELOPE_VERSION,
            "alg": ENVELOPE_ALG,
            "kid": self.kid,
            "pub": _b64e(self.public_raw),
        }


def derive_key_pair(secret: str, *, client_id: str = "") -> AgentKeyPair:
    """Derive the worker key pair from *secret*, bound to *client_id*.

    Deterministic: the same inputs always give the same pair, which is what
    lets every replica and every restart of a worker open the same envelopes.
    """
    if not secret:
        raise ValueError("cannot derive an agent key pair from an empty secret")
    seed = HKDF(
        algorithm=hashes.SHA256(),
        length=_KEY_LEN,
        salt=_KEY_SALT,
        info=client_id.encode(),
    ).derive(secret.encode())
    private = X25519PrivateKey.from_private_bytes(seed)
    public_raw = _raw(private.public_key())
    return AgentKeyPair(
        private_raw=_raw(private), public_raw=public_raw, kid=key_id(public_raw)
    )


@lru_cache(maxsize=4)
def _cached_key_pair(secret: str, client_id: str) -> AgentKeyPair:
    return derive_key_pair(secret, client_id=client_id)


def worker_key_pair() -> AgentKeyPair | None:
    """This worker's key pair, or ``None`` when it holds no secret to derive it.

    The seed (:data:`KEY_SEED_ENV`) wins over the OAuth client secret. A worker
    with neither reports no public key, so Atlan keeps sending it the plaintext
    configuration, as before.
    """
    client_id = os.environ.get(_CLIENT_ID_ENV, "").strip()
    secret = (
        os.environ.get(KEY_SEED_ENV, "").strip()
        or os.environ.get(_CLIENT_SECRET_ENV, "").strip()
    )
    if not secret:
        return None
    return _cached_key_pair(secret, client_id)


def worker_public_key_advert() -> dict[str, Any] | None:
    """:meth:`AgentKeyPair.advert` for this worker, or ``None`` without a key."""
    pair = worker_key_pair()
    return pair.advert() if pair is not None else None


def token_refresh_key_fields() -> dict[str, str]:
    """This worker's key as the flat strings ``token_refresh`` carries.

    ``worker_start`` is sent once per boot and never retried; repeating the key
    on every ``token_refresh`` lets event-ingress heal a lost one (or a rotated
    secret, or a downgrade) within a refresh. All empty without a key, which
    tells event-ingress to drop any key it holds for this worker.
    """
    pair = worker_key_pair()
    return {
        "agent_json_key_alg": ENVELOPE_ALG if pair is not None else "",
        "agent_json_key_kid": pair.kid if pair is not None else "",
        "agent_json_key_pub": _b64e(pair.public_raw) if pair is not None else "",
    }


def _aad(kid: str, agent_name: str) -> bytes:
    return b"\x00".join((_CONTENT_INFO, kid.encode(), agent_name.encode()))


def _content_key(shared: bytes, epk: bytes, recipient: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=_KEY_LEN,
        salt=epk + recipient,
        info=_CONTENT_INFO,
    ).derive(shared)


def seal(
    plaintext: str | bytes,
    *,
    public_key: str,
    kid: str,
    agent_name: str,
    _ephemeral_private: bytes | None = None,
    _iv: bytes | None = None,
) -> dict[str, Any]:
    """Seal *plaintext* (the ``agent_json`` object as JSON) for a worker.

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
    ephemeral = (
        X25519PrivateKey.from_private_bytes(_ephemeral_private)
        if _ephemeral_private is not None
        else X25519PrivateKey.generate()
    )
    epk = _raw(ephemeral.public_key())
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    iv = _iv if _iv is not None else os.urandom(_IV_LEN)
    data = plaintext.encode() if isinstance(plaintext, str) else plaintext
    ct = AESGCM(_content_key(shared, epk, recipient)).encrypt(
        iv, data, _aad(kid, agent_name)
    )
    return {
        "v": ENVELOPE_VERSION,
        "alg": ENVELOPE_ALG,
        "kid": kid,
        "epk": _b64e(epk),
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


def open_envelope(
    envelope: Mapping[str, Any], *, agent_name: str, key_pair: AgentKeyPair
) -> bytes:
    """Open *envelope* with *key_pair*. Activity code only.

    Raises:
        CredentialParseError: The envelope is malformed, was sealed for
            another key, or fails authentication (tampered, or moved to a
            different ``agent-name``). Not retryable: the same envelope never
            opens on a retry.
    """
    if (
        envelope.get("v") != ENVELOPE_VERSION
        or envelope.get("alg") != ENVELOPE_ALG
        or not all(isinstance(envelope.get(f), str) for f in _ENVELOPE_FIELDS)
    ):
        raise _envelope_error(
            "agent_json is sealed in a form this SDK does not support "
            f"(v={envelope.get('v')!r}, alg={envelope.get('alg')!r})"
        )
    kid = envelope["kid"]
    if kid != key_pair.kid:
        raise _envelope_error(
            f"agent_json was sealed for worker key {kid}, but this worker's key "
            f"is {key_pair.kid}. The agent's client secret or key seed has "
            "changed since the run was dispatched; run it again."
        )
    try:
        epk = _b64d(envelope["epk"])
        iv = _b64d(envelope["iv"])
        ct = _b64d(envelope["ct"])
        private = X25519PrivateKey.from_private_bytes(key_pair.private_raw)
        shared = private.exchange(X25519PublicKey.from_public_bytes(epk))
        return AESGCM(_content_key(shared, epk, key_pair.public_raw)).decrypt(
            iv, ct, _aad(kid, agent_name)
        )
    except (InvalidTag, ValueError, binascii.Error) as exc:
        raise _envelope_error(
            "agent_json could not be decrypted: the envelope is damaged or "
            "belongs to a different agent",
            cause=exc,
        ) from exc


def open_agent_spec(spec: _S) -> _S:
    """*spec* with its envelope opened, or *spec* itself when not sealed.

    Activity code only: the opened spec holds the configuration in the clear
    and must stay in memory, never in an activity result. Parses into
    ``type(spec)``, so an app's own spec subclass validates the opened
    configuration as it validates a plaintext one.

    Raises:
        CredentialParseError: The worker has no key, the envelope does not
            open, or it holds something other than this agent's configuration.
    """
    envelope = spec.sealed
    if envelope is None:
        return spec
    pair = worker_key_pair()
    if pair is None:
        raise _envelope_error(
            "agent_json arrived sealed, but this worker has no key to open it: "
            f"neither {KEY_SEED_ENV} nor {_CLIENT_SECRET_ENV} is set"
        )
    plaintext = open_envelope(envelope, agent_name=spec.agent_name, key_pair=pair)
    opened = type(spec).model_validate(plaintext.decode())
    if opened.sealed is not None:
        raise _envelope_error("agent_json envelope holds another envelope")
    if opened.agent_name and opened.agent_name != spec.agent_name:
        raise _envelope_error(
            "agent_json envelope holds the configuration of a different agent"
        )
    return opened
