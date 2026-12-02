"""Words that make ``<word>_token`` an auth token, shared across check series.

L010 (a token in a log line) and S003 (a token on a task contract) both meet
source APIs that call a paging cursor or a resource id a token
(``next_page_token``, ``workspace_token``).  Both classify such a name the same
way, so the list lives here, outside either series.
"""

from __future__ import annotations

# Qualifiers that make ``<qualifier>_token`` an auth token, never a resource
# identifier.  This list is the "is this an auth token" guard; when unsure, add
# the word — it errs toward firing.
RESOURCE_TOKEN_AUTH_QUALIFIERS: frozenset[str] = frozenset(
    {
        "access",
        "api",
        "app",
        "auth",
        "bearer",
        "bot",
        "client",
        "confirm",
        "csrf",
        "device",
        "github",
        "hook",
        "id",
        "invite",
        "jwt",
        "magic",
        "oauth",
        "password",
        "pat",
        "personal",
        "refresh",
        "reset",
        "saml",
        "sas",
        "secret",
        "security",
        "service",
        "session",
        "signing",
        "slack",
        "sso",
        "user",
        "verification",
        "webhook",
    }
)
