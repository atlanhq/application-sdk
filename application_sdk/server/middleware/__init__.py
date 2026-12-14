"""Shared HTTP middleware for the v3 handler service.

Exports:
    LogMiddleware: Request/response logging middleware.
    BuildIdentityHeaderMiddleware: Stamps an e2e image's build identity on
        every response.
    EXCLUDED_LOG_PATHS: Paths skipped by LogMiddleware and the OTel
        FastAPI auto-instrumentor.
"""

from application_sdk.server.middleware._constants import EXCLUDED_LOG_PATHS
from application_sdk.server.middleware.build_identity import (
    BuildIdentityHeaderMiddleware,
)
from application_sdk.server.middleware.log import LogMiddleware

__all__ = ["BuildIdentityHeaderMiddleware", "LogMiddleware", "EXCLUDED_LOG_PATHS"]
