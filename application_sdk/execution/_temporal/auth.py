"""Background token refresh for Temporal auth.

Manages OAuth token lifecycle for long-running Temporal worker connections:
1. Acquires an initial OAuth token via client credentials flow
2. Runs a background asyncio task that refreshes the token before expiry
3. Updates the Temporal client's api_key in-place when tokens are refreshed

Token exchange is delegated to ``credentials.oauth.OAuthTokenService``; this
module owns only the Temporal-specific lifecycle (background loop, client
api_key update, event emission).  Clock-offset calibration and drift
correction live in ``OAuthTokenService`` and are consumed here via the
``clock_offset_seconds`` property.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from application_sdk import _deprecation
from application_sdk._env import deployment_name as _deployment_name
from application_sdk.common.backoff import Backoff, Jitter
from application_sdk.constants import APPLICATION_NAME, APPLICATION_VERSION, COMMIT_SHA
from application_sdk.execution._temporal._activity_errors import (
    TemporalAuthConfigError,
    TemporalAuthTokenAcquireError,
)
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)


#: name -> (replacement, why). The shared sentence and the removal version live
#: in __getattr__ below.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "env_str": (
        "application_sdk.common._env.env_str",
        "it was only ever re-exported here as a side effect of an import",
    ),
}


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)

if TYPE_CHECKING:
    from temporalio.client import Client
    from temporalio.converter import DataConverter

    from application_sdk.credentials.oauth import OAuthTokenService
    from application_sdk.server.health import WorkerHealthServer

# Refresh timing constants
_MIN_REFRESH_INTERVAL_SECONDS = 30
_MAX_REFRESH_INTERVAL_SECONDS = 300
#: Mean wait before retrying a failed refresh (each wait is spread x0.5-1.5).
_RETRY_INTERVAL_SECONDS = 30


@dataclass
class TemporalAuthConfig:
    """Configuration for Temporal OAuth authentication."""

    client_id: str = ""
    """OAuth client ID."""

    client_secret: str = ""
    """OAuth client secret."""

    token_url: str = ""
    """OAuth token URL (optional — derived from base_url if empty)."""

    base_url: str = ""
    """Atlan base URL (used to derive token_url if not set)."""

    scopes: str = ""
    """Comma-separated OAuth scopes."""


@dataclass
class TemporalAuthManager:
    """Manages OAuth token lifecycle for Temporal client connections.

    Acquires initial tokens and runs background refresh to keep
    long-running workers connected.  Token exchange is handled by an
    internal ``OAuthTokenService``; this class owns the Temporal-specific
    concerns (background loop timing, ``client.api_key`` update).

    Clock-offset calibration is delegated to ``OAuthTokenService``.
    ``_calculate_sleep_seconds`` reads ``clock_offset_seconds`` from the
    service to correct for container clock drift without reinventing the
    calibration logic here.
    """

    config: TemporalAuthConfig
    _token_service: OAuthTokenService | None = field(default=None, repr=False)
    _refresh_task: asyncio.Task[None] | None = field(default=None, repr=False)
    _shutdown_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def acquire_initial_token(self) -> str:
        """Acquire the initial OAuth token via client credentials flow.

        Returns:
            The access_token string for Temporal client auth.

        Raises:
            TemporalAuthTokenAcquireError: If token acquisition fails.
        """
        token_url = self._resolve_token_url()

        logger.info(
            "Acquiring initial Temporal auth token: client_id=%s token_url=%s",
            self.config.client_id,
            token_url,
        )

        try:
            access_token = await self._get_token_service().get_token(force_refresh=True)
        # conformance: ignore[E004] re-raises immediately as typed TemporalAuthTokenAcquireError; no swallowing occurs
        except Exception as exc:
            raise TemporalAuthTokenAcquireError(cause=exc) from exc

        expires_at = self._get_token_service().current_expires_at
        logger.info(
            "Initial Temporal auth token acquired (expires_at=%s)",
            expires_at or "unknown",
        )
        return access_token

    def start_background_refresh(self, client: Client) -> None:
        """Start the background token refresh task.

        Safe to call again after ``shutdown``: a new shutdown event is created
        so the previous stop does not make the new loop exit immediately.

        Args:
            client: The Temporal client whose api_key to update on refresh.
        """
        if self._refresh_task is not None:
            logger.warning(
                "Background token refresh already running, not starting another"
            )
            return

        # shutdown() leaves the event set. A new generation needs a fresh one
        # or _refresh_loop sees the leftover and exits without refreshing.
        self._shutdown_event = asyncio.Event()
        self._refresh_task = asyncio.create_task(
            self._refresh_loop(client),
            name="temporal-auth-refresh",
        )
        logger.info("Background token refresh task started")

    async def restart_background_refresh(self, client: Client) -> None:
        """Stop the current refresh generation and start one on ``client``.

        Used after a successful Temporal reconnect. Distinct from process
        teardown: ``shutdown`` only stops; this starts the next generation.
        """
        await self.shutdown()
        self.start_background_refresh(client)

    async def shutdown(self) -> None:
        """Shut down the background refresh task."""
        self._shutdown_event.set()

        if self._refresh_task is not None:
            try:
                await asyncio.wait_for(self._refresh_task, timeout=5.0)
            except TimeoutError:
                logger.warning(
                    "Token refresh task did not stop in time, cancelling", exc_info=True
                )
                self._refresh_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._refresh_task
            self._refresh_task = None

        logger.info("Auth manager shut down")

    async def force_refresh(self, client: Client) -> None:
        """Force an immediate token refresh outside the background loop.

        The worker restart supervisor calls this before rebuilding a worker
        that exited on a poll auth failure, so the new worker starts with a
        freshly minted token. Safe to call alongside the background loop; the
        underlying token service serialises token fetches.
        """
        await self._do_refresh(client)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_token_service(self) -> OAuthTokenService:
        """Lazily construct the OAuthTokenService from TemporalAuthConfig."""
        if self._token_service is None:
            from application_sdk.credentials.oauth import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
                OAuthTokenService,
            )
            from application_sdk.credentials.types import (  # noqa: PLC0415 — circular: credentials/__init__.py loads sibling modules
                OAuthClientCredential,
            )

            cred = OAuthClientCredential(
                client_id=self.config.client_id,
                client_secret=self.config.client_secret,
                token_url=self._resolve_token_url(),
                scopes=tuple(
                    s.strip() for s in self.config.scopes.split(",") if s.strip()
                ),
            )
            self._token_service = OAuthTokenService(cred)
        return self._token_service

    def _resolve_token_url(self) -> str:
        """Derive token URL from config."""
        if self.config.token_url:
            return self.config.token_url
        if self.config.base_url:
            base = self.config.base_url.rstrip("/")
            return f"{base}/auth/realms/default/protocol/openid-connect/token"

        raise TemporalAuthConfigError(
            message="Either token_url or base_url must be set", field="token_url"
        )

    async def _refresh_loop(self, client: Client) -> None:
        """Background loop that refreshes tokens before expiry."""
        while not self._shutdown_event.is_set():
            sleep_seconds = self._calculate_sleep_seconds()

            expires_at = self._get_token_service().current_expires_at
            logger.debug(
                "Token refresh sleeping %.0fs, expires_at=%s",
                sleep_seconds,
                expires_at or "unknown",
            )

            try:
                await asyncio.wait_for(
                    self._shutdown_event.wait(),
                    timeout=sleep_seconds,
                )
                break
            except TimeoutError:  # conformance: ignore[E002,E014] wait_for timeout = sleep interval elapsed; loop continues
                pass

            try:
                await self._do_refresh(client)
            except Exception:
                # Spread around the fixed interval: every worker in the fleet
                # loses the token endpoint at the same moment, and a fixed
                # 30s would bring them all back in lockstep.
                retry_delay = Backoff(
                    base=float(_RETRY_INTERVAL_SECONDS),
                    factor=1.0,
                    jitter=Jitter.SPREAD,
                ).delay(1)
                logger.warning(
                    "Token refresh failed, will retry in %.0fs",
                    retry_delay,
                    exc_info=True,
                )
                try:
                    await asyncio.wait_for(
                        self._shutdown_event.wait(),
                        timeout=retry_delay,
                    )
                    break
                except TimeoutError:  # conformance: ignore[E002,E014] wait_for timeout = retry duration elapsed; loop continues
                    pass

        logger.info("Token refresh loop exiting")

    async def _do_refresh(self, client: Client) -> None:
        """Perform a single token refresh and update the Temporal client."""
        access_token = await self._get_token_service().get_token(force_refresh=True)
        expires_at = self._get_token_service().current_expires_at

        client.api_key = access_token

        logger.info(
            "Temporal auth token refreshed (expires_at=%s)", expires_at or "unknown"
        )

        await self._emit_token_refresh_event(expires_at)

    @staticmethod
    def _should_emit_health_event() -> bool:
        """True unless the poll-state observer has confirmed this worker parked.

        Fails closed: when the gate itself cannot be read, the worker cannot
        vouch for its own health, so it withholds the event and logs why. A
        health advertisement the worker cannot back up is exactly what lets a
        zombie look alive (ARUN-1127); a missed refresh event only delays the
        next one, which resumes once the gate reads again.
        """
        try:
            from application_sdk.execution._temporal.poll_state import (  # noqa: PLC0415 — deferred like this module's other intra-package imports
                worker_poll_state,
            )

            return worker_poll_state.should_emit_health_event()
        except Exception:
            logger.warning(
                "Could not read the worker poll-state gate; withholding the "
                "token_refresh health event",
                exc_info=True,
            )
            return False

    async def _emit_token_refresh_event(self, expires_at: datetime | None) -> None:
        """Emit a token_refresh lifecycle event via the event binding (best-effort).

        Withheld while the worker's poll loop is confirmed dead. The fleet agent
        registry stamps these events as the agent's last health update, so a
        parked worker that keeps emitting them stays indistinguishable from a
        healthy idle one — which is exactly how a zombie survives unnoticed
        (ARUN-1127). Token refresh itself is unaffected; only the advertisement
        stops, and it resumes as soon as polling does.
        """
        if not self._should_emit_health_event():
            return

        try:
            from application_sdk.contracts.events import (  # noqa: PLC0415 — circular: contracts.events imports execution.errors
                ApplicationEventNames,
                Event,
                EventTypes,
                WorkerTokenRefreshEventData,
            )
            from application_sdk.credentials.envelope import (  # noqa: PLC0415 — imported with the events contract below, where the event is built
                token_refresh_key_fields,
            )
            from application_sdk.credentials.secret_mode import (  # noqa: PLC0415 — imported with the events contract below, where the event is built
                reported_secret_mode,
            )
            from application_sdk.execution._temporal.interceptors.events import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
                _publish_event_via_binding,
            )

            app_name = APPLICATION_NAME
            deployment_name = _deployment_name()
            now = time.time()
            expires_at_ts = expires_at.timestamp() if expires_at else 0.0
            remaining = max(0.0, expires_at_ts - now)

            event_data = WorkerTokenRefreshEventData(
                application_name=app_name,
                deployment_name=deployment_name,
                force_refresh="true",
                token_expiry_time=str(expires_at_ts),
                time_until_expiry=str(remaining),
                refresh_timestamp=str(now),
                # Image identity, repeated on every refresh so the fleet
                # registry converges even if worker_start was missed.
                app_version=APPLICATION_VERSION,
                commit_sha=COMMIT_SHA,
                # The agent-config key, repeated so a lost worker_start heals.
                **token_refresh_key_fields(),
                # The declared secret mode, repeated like the key.
                secret_mode=reported_secret_mode(),
            )
            event = Event(
                event_type=EventTypes.APPLICATION_EVENT.value,
                event_name=ApplicationEventNames.TOKEN_REFRESH.value,
                data=event_data.model_dump(),
            )
            await _publish_event_via_binding(event)
        except Exception:
            logger.warning("Failed to emit token_refresh event", exc_info=True)

    def _calculate_sleep_seconds(self) -> float:
        """Calculate how long to sleep before next refresh.

        ``OAuthTokenService.current_expires_at`` stores the server-issued JWT
        exp claim (immune to container clock drift).
        ``OAuthTokenService.clock_offset_seconds`` is the iat-derived
        server–local offset calibrated on each exchange, so
        ``time.time() + offset ≈ server_now`` even after a host sleep/wake cycle.

        Negative remaining is clamped to ``_MIN_REFRESH_INTERVAL_SECONDS`` so
        the loop never spins against the token endpoint.
        """
        svc = self._get_token_service()
        expires_at = svc.current_expires_at
        if expires_at is None:
            return float(_MAX_REFRESH_INTERVAL_SECONDS)

        server_now = time.time() + svc.clock_offset_seconds
        remaining = expires_at.timestamp() - server_now

        if remaining <= 0:
            return float(_MIN_REFRESH_INTERVAL_SECONDS)

        sleep = remaining / 2
        return max(
            float(_MIN_REFRESH_INTERVAL_SECONDS),
            min(sleep, float(_MAX_REFRESH_INTERVAL_SECONDS)),
        )


async def reconnect_temporal_client(
    *,
    connect: Callable[[str | None], Awaitable[Any]],
    api_key: str | None,
    auth_manager: TemporalAuthManager | None = None,
    health_server: Any | None = None,
) -> tuple[Any, str | None]:
    """Connect a replacement Temporal client, then switch auth + health onto it.

    The existing refresh loop stays running until the new client is up, so a
    failed connect does not disable token refresh. On success the old loop is
    stopped and a new one is pointed at the replacement client.

    Args:
        connect: Builds a Temporal client from an optional API key.
        api_key: Token used when no auth manager is configured.
        auth_manager: Optional manager whose refresh loop is restarted.
        health_server: Optional health server to re-point at the new client.

    Returns:
        ``(new_client, key_used)``.

    Raises:
        Exception: Propagated from token acquire or ``connect``. The existing
            refresh loop and health client are left unchanged.
    """
    key = api_key
    if auth_manager is not None:
        key = await auth_manager.acquire_initial_token()
    client = await connect(key)
    if auth_manager is not None:
        await auth_manager.restart_background_refresh(client)
    if health_server is not None:
        health_server.set_temporal_client(client)
    return client, key


@dataclass(frozen=True)
class TemporalConnectionSettings:
    """Everything needed to open an authenticated Temporal client.

    One shape for every process that connects: the worker, combined mode and
    the handler's ``/workflows`` routes all build this and pass it to
    :func:`connect_temporal_with_auth`, so the three connect paths cannot drift.
    """

    host: str
    namespace: str
    data_converter: DataConverter | None = None
    tls_enabled: bool = False
    tls_server_root_ca_cert_path: str = ""
    tls_client_cert_path: str = ""
    tls_client_private_key_path: str = ""
    tls_domain: str = ""
    auth: TemporalAuthConfig | None = None
    """OAuth settings; ``None`` connects without an API key."""
    enable_prometheus: bool = True
    prometheus_bind_address: str = ""


@dataclass
class TemporalConnection:
    """A connected Temporal client and the auth lifecycle that keeps it valid.

    Built by :func:`connect_temporal_with_auth`. ``client`` is rebound by
    :meth:`reconnect`, so read it from here rather than keeping a copy.
    """

    settings: TemporalConnectionSettings
    client: Client
    api_key: str | None = None
    auth_manager: TemporalAuthManager | None = None

    async def reconnect(
        self, health_server: WorkerHealthServer | None = None
    ) -> Client:
        """Replace ``client`` with a fresh one; see :func:`reconnect_temporal_client`."""
        self.client, self.api_key = await reconnect_temporal_client(
            connect=lambda key: _open_client(self.settings, key),
            api_key=self.api_key,
            auth_manager=self.auth_manager,
            health_server=health_server,
        )
        return self.client

    async def shutdown(self) -> None:
        """Stop the token refresh loop, if there is one."""
        if self.auth_manager is not None:
            await self.auth_manager.shutdown()
            logger.info("Auth manager stopped")


async def _open_client(
    settings: TemporalConnectionSettings, api_key: str | None
) -> Client:
    # Resolved through the module at call time so a patch on
    # ``backend.create_temporal_client`` reaches every connect path.
    from application_sdk.execution._temporal import (  # noqa: PLC0415 — cold path: backend loads temporalio.runtime, only needed when connecting
        backend,
    )

    return await backend.create_temporal_client(
        settings.host,
        settings.namespace,
        data_converter=settings.data_converter,
        api_key=api_key,
        tls_enabled=settings.tls_enabled,
        tls_server_root_ca_cert_path=settings.tls_server_root_ca_cert_path,
        tls_client_cert_path=settings.tls_client_cert_path,
        tls_client_private_key_path=settings.tls_client_private_key_path,
        tls_domain=settings.tls_domain,
        enable_prometheus=settings.enable_prometheus,
        prometheus_bind_address=settings.prometheus_bind_address,
    )


async def connect_temporal_with_auth(
    settings: TemporalConnectionSettings,
) -> TemporalConnection:
    """Acquire a token when auth is on, connect, then start background refresh.

    Raises:
        TemporalAuthTokenAcquireError: The initial token could not be acquired.
        Exception: Propagated from the connect; no refresh loop is left running.
    """
    auth_manager: TemporalAuthManager | None = None
    api_key: str | None = None
    if settings.auth is not None:
        auth_manager = TemporalAuthManager(settings.auth)
        api_key = await auth_manager.acquire_initial_token()
        logger.info("Acquired initial auth token")

    logger.info(
        "Connecting to Temporal host=%s namespace=%s tls=%s auth=%s",
        settings.host,
        settings.namespace,
        settings.tls_enabled,
        auth_manager is not None,
    )
    client = await _open_client(settings, api_key)

    if auth_manager is not None:
        auth_manager.start_background_refresh(client)
        logger.info("Background token refresh started")

    return TemporalConnection(
        settings=settings,
        client=client,
        api_key=api_key,
        auth_manager=auth_manager,
    )
