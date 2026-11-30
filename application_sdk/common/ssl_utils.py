"""SSL utilities for HTTP clients and object-store clients.

In ``common`` rather than ``clients``: the API host builds its object store with
these, and importing anything under ``application_sdk.clients`` runs that
package's ``__init__``, which loads the SQL client. ``application_sdk.clients.ssl_utils``
is the deprecated old path: it re-exports ``get_ssl_context`` and
``create_ssl_context_with_custom_certs``, and serves its other names with a
deprecation warning until v4.0.0.
"""

import functools
import os
import ssl

from application_sdk._logging import get_logger

__all__ = [
    "CERT_FILE_EXTENSIONS",
    "create_ssl_context_with_custom_certs",
    "get_certificate_files",
    "get_custom_ca_cert_bytes",
    "get_ssl_cert_dir",
    "get_ssl_context",
    "SSL_CERT_DIR",
]


logger = get_logger(__name__)

#: The directory of custom CA certificates, from the process environment.
#: Read here rather than from ``application_sdk.constants``: this module ships in
#: the api distribution, whose host serves many apps from one pod and has no
#: ``.env`` for ``constants`` to load. On the worker nothing changes: the
#: ``_logging`` import above loads the structured logger, which imports
#: ``constants`` (and so loads ``.env``) before this line reads the environment.
SSL_CERT_DIR = os.environ.get("SSL_CERT_DIR", "")

# Supported certificate file extensions
CERT_FILE_EXTENSIONS = (".pem", ".crt", ".cer", ".ca-bundle")


def get_ssl_cert_dir() -> str | None:
    """
    Get the SSL certificate directory from configuration.

    Returns:
        The SSL certificate directory path if SSL_CERT_DIR is set and the directory exists,
        None otherwise.
    """
    if SSL_CERT_DIR and os.path.isdir(SSL_CERT_DIR):
        logger.debug("Using SSL certificates from directory: %s", SSL_CERT_DIR)
        return SSL_CERT_DIR
    return None


def get_certificate_files(cert_dir: str) -> list[str]:
    """
    Get all certificate files from a directory.

    Args:
        cert_dir: Directory to search for certificate files

    Returns:
        List of full paths to certificate files
    """
    cert_files: list[str] = []
    for filename in os.listdir(cert_dir):
        if filename.lower().endswith(CERT_FILE_EXTENSIONS):
            cert_files.append(os.path.join(cert_dir, filename))
    return cert_files


def create_ssl_context_with_custom_certs(cert_dir: str) -> ssl.SSLContext:
    """
    Create an SSL context that includes both default system certificates and custom certificates.

    This ensures that connections to public services (using well-known CAs) continue to work,
    while also allowing connections to private services using custom/internal certificates.

    The function loads all .pem, .crt, .cer, and .ca-bundle files from the specified directory.

    Args:
        cert_dir: Directory containing additional certificate files (.pem, .crt, .cer, .ca-bundle)

    Returns:
        SSL context with both default and custom certificates loaded
    """
    ssl_context = ssl.create_default_context()

    cert_files = get_certificate_files(cert_dir)

    for cert_file in cert_files:
        try:
            ssl_context.load_verify_locations(cafile=cert_file)
            logger.debug("Loaded certificate from: %s", cert_file)
        except ssl.SSLError:
            logger.warning(
                "Failed to load certificate from %s", cert_file, exc_info=True
            )

    if cert_files:
        logger.debug(
            "Created SSL context with default certificates and %d custom certificate(s) from: %s",
            len(cert_files),
            cert_dir,
        )
    else:
        logger.debug(
            "Created SSL context with default certificates (no custom certificates found in %s)",
            cert_dir,
        )

    return ssl_context


@functools.lru_cache(maxsize=1)
def get_ssl_context() -> bool | ssl.SSLContext:
    """
    Get the SSL verification context for HTTP clients such as httpx.

    If SSL_CERT_DIR is set and points to a valid directory, returns an SSLContext
    that includes both default system certificates AND custom certificates from that directory.
    This allows connections to both public services and private services with custom CAs.

    Returns:
        An SSLContext with combined certificates if SSL_CERT_DIR is set,
        True otherwise for default SSL verification.

    Example:
        >>> import httpx
        >>> ssl_context = get_ssl_context()
        >>> async with httpx.AsyncClient(verify=ssl_context) as client:
        ...     response = await client.get("https://example.com")
    """
    ssl_cert_dir = get_ssl_cert_dir()
    if ssl_cert_dir:
        return create_ssl_context_with_custom_certs(ssl_cert_dir)
    return True


def _get_default_ca_bundle_path() -> str | None:
    """
    Get the path to the default CA certificate bundle.

    Tries multiple sources in order:
    1. certifi package (if available) - provides Mozilla CA bundle
    2. SSL default verify paths from the system

    Returns:
        Path to the default CA bundle file, or None if not found.
    """
    try:
        import certifi  # noqa: PLC0415 — optional dep: certifi

        certifi_path = certifi.where()
        if certifi_path and os.path.isfile(certifi_path):
            logger.debug("Using certifi CA bundle: %s", certifi_path)
            return certifi_path
    except ImportError:
        logger.debug("certifi not available, falling back to system CA paths")

    default_paths = ssl.get_default_verify_paths()

    if default_paths.cafile and os.path.isfile(default_paths.cafile):
        logger.debug("Using system CA file: %s", default_paths.cafile)
        return default_paths.cafile

    if default_paths.openssl_cafile and os.path.isfile(default_paths.openssl_cafile):
        logger.debug("Using OpenSSL CA file: %s", default_paths.openssl_cafile)
        return default_paths.openssl_cafile

    logger.debug("No default CA bundle found")
    return None


def _read_default_ca_certs() -> bytes | None:
    """
    Read the default system CA certificates as bytes.

    Returns:
        The default CA certificates as bytes, or None if not available.
    """
    ca_bundle_path = _get_default_ca_bundle_path()
    if not ca_bundle_path:
        return None

    try:
        with open(ca_bundle_path, "rb") as f:
            ca_bytes = f.read()
            if ca_bytes:
                logger.debug(
                    "Read default CA certificates (%d bytes) from: %s",
                    len(ca_bytes),
                    ca_bundle_path,
                )
                return ca_bytes
    except OSError:
        logger.warning(
            "Failed to read default CA bundle from %s", ca_bundle_path, exc_info=True
        )

    return None


def get_custom_ca_cert_bytes() -> bytes | None:
    """
    Get CA certificate bytes combining default system certificates AND custom certificates.

    This is useful for clients like Temporal that use their own TLS implementation
    and require certificate data as bytes rather than an ssl.SSLContext.

    If SSL_CERT_DIR is set and points to a valid directory containing certificate files,
    this function reads all certificate files and concatenates them with the default
    system CA certificates. This ensures that both public services (using well-known CAs)
    and private services (using custom CAs) are trusted.

    Returns:
        Combined certificate bytes (default + custom) if SSL_CERT_DIR is set
        and contains valid certificate files, None otherwise.

    Example:
        >>> from temporalio.service import TLSConfig
        >>> ca_cert_bytes = get_custom_ca_cert_bytes()
        >>> if ca_cert_bytes:
        ...     tls_config = TLSConfig(server_root_ca_cert=ca_cert_bytes)
    """
    ssl_cert_dir = get_ssl_cert_dir()
    if not ssl_cert_dir:
        return None

    cert_files = get_certificate_files(ssl_cert_dir)
    if not cert_files:
        logger.debug("No certificate files found in %s", ssl_cert_dir)
        return None

    cert_bytes_list: list[bytes] = []

    default_ca_bytes = _read_default_ca_certs()
    if default_ca_bytes:
        cert_bytes_list.append(default_ca_bytes)
        logger.debug("Added default system CA certificates to trust store")

    custom_cert_count = 0
    for cert_file in cert_files:
        try:
            with open(cert_file, "rb") as f:
                cert_data = f.read()
                if cert_data:
                    cert_bytes_list.append(cert_data)
                    custom_cert_count += 1
                    logger.debug("Read custom certificate from: %s", cert_file)
        except OSError:
            logger.warning(
                "Failed to read certificate from %s", cert_file, exc_info=True
            )

    if not cert_bytes_list:
        return None

    combined_certs = b"\n".join(cert_bytes_list)
    logger.debug(
        "Combined default CA certificates and %d custom certificate(s) from %s (%d bytes total)",
        custom_cert_count,
        ssl_cert_dir,
        len(combined_certs),
    )
    return combined_certs
