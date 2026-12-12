from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from types import TracebackType
from typing import Any, Self

from application_sdk.clients.sql_errors import AbstractClientLoadError


class ClientInterface(AbstractAsyncContextManager["ClientInterface"], ABC):
    """Base interface class for implementing client connections.

    This abstract class defines the required methods that any client implementation
    must provide for establishing and managing connections to data sources.

    A client is an async context manager: ``async with`` calls ``close()`` on
    exit, including when the block raises. Prefer it over calling ``close()``
    by hand::

        async with MyClient() as client:
            await client.load(credentials=credentials)
            ...
    """

    @abstractmethod
    async def load(
        self,
        credentials: dict[str, Any] | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Establish the client connection.

        ``credentials`` is the one argument a client's ``load()`` takes. Write
        an override with the same first parameter, falling back to the
        credentials given to the constructor when it is ``None``::

            async def load(self, credentials: dict[str, Any] | None = None) -> None:
                credentials = credentials if credentials is not None else self.credentials
                ...

        and call it with ``credentials`` alone::

            await client.load(credentials=credentials)

        ``AzureClient`` takes exactly this. ``BaseSQLClient`` and
        ``AsyncBaseSQLClient`` still require ``credentials``, and ``BaseClient``
        still declares ``load(self, **kwargs)`` and reads
        ``kwargs.get("credentials")``. Narrowing either now would make the
        connector overrides written against them fail a type check, so both
        follow in v4.0.0.

        ``*args`` and ``**kwargs`` are deprecated and will be removed in
        v4.0.0. They are kept only so that existing overrides written as
        ``load(self, **kwargs)``, or with extra parameters, stay compatible
        with this signature under a type checker. Pass connection settings
        inside ``credentials``, or to the constructor, instead.

        Args:
            credentials: Connection credentials. ``None`` means use the
                credentials given to the constructor.

        Raises:
            AbstractClientLoadError: If the subclass does not implement this method.
        """

        raise AbstractClientLoadError()

    async def close(self, *args: Any, **kwargs: Any) -> None:
        """Close the client connection.

        This method should properly terminate the connection and clean up
        any resources used by the client. By default, it does nothing.
        Subclasses should override this method if cleanup is needed, and
        call ``super().close()`` so the base class releases its resources.
        """
        return

    async def __aenter__(self) -> Self:
        """Return the client. ``load()`` is not called; it needs credentials."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close the client, whether or not the block raised."""
        await self.close()
