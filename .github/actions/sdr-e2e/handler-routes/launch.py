"""Start the SDK with the handler routes on, for the SDR e2e stack only.

A Self-Deployed Runtime worker serves no handler route over HTTP, and the SDK
has no setting that changes that. This launcher replaces the check from outside
the SDK, so the override exists only on a CI runner that mounts this directory
(see ``docker-compose.handler-routes.yml``) and never in a published image.
"""

from __future__ import annotations

import os
import runpy
import sys


def main() -> None:
    # As ``python -m`` does: the app's directory leads the path, not this one.
    sys.path[0] = os.getcwd()

    from application_sdk import _env  # noqa: PLC0415 — needs the path set above

    # An SDK older than the check serves the routes anyway.
    if hasattr(_env, "sdr_handler_routes_enabled"):
        _env.sdr_handler_routes_enabled = lambda: True
    print("[sdr-e2e] handler routes on (CI-only override)", flush=True)
    runpy.run_module("application_sdk.main", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
