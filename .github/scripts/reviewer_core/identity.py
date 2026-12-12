"""The names that tell one reviewer from the other, in one value.

The shared engine never names a reviewer itself: every log line, User-Agent,
prompt-cache key and gateway key it uses comes from the `Identity` its caller
passes. Each reviewer holds its own in its `identity.py`.
"""

from __future__ import annotations

from dataclasses import dataclass

_HOME = "https://github.com/atlanhq/application-sdk"


@dataclass(frozen=True)
class Identity:
    """One reviewer's names."""

    # The log, trace and comment prefix, the User-Agent product and the
    # prompt-cache key prefix: "lens" or "connector-reviewer".
    name: str
    # The environment variable that holds the Model Gateway key.
    gateway_key_env: str

    @property
    def user_agent(self) -> str:
        """Sent on every gateway request: Cloudflare in front of the gateway
        bans Python's default "Python-urllib/3.x" (error 1010)."""
        return f"{self.name}/1.0 (+{_HOME})"

    def cache_key(self, stage: str) -> str:
        """The prompt-cache key of one stage, e.g. `lens-approach`."""
        return f"{self.name}-{stage}"
