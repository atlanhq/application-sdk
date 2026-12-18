"""Provision credentials for local development.

The app server serves ``POST /workflows/v1/dev/local-vault`` only when it was
started with ``ATLAN_ENABLE_DEV_LOCAL_VAULT=true`` (``run_dev_combined`` sets
it) and a local deployment name (``ATLAN_DEPLOYMENT_NAME`` unset or ``local``).

Usage:
    uv run poe provision-credentials --body '{"host": "localhost", ...}'
    uv run poe provision-credentials --from-file creds.json
"""

import argparse
import sys

import httpx
import msgspec

__all__ = [
    "main",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision credentials for local dev")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--body", help="JSON credential body as string")
    group.add_argument("--from-file", help="Path to JSON credential file")
    parser.add_argument("--port", default="8000", help="Handler port (default: 8000)")
    args = parser.parse_args()

    if args.body:
        body = msgspec.json.decode(args.body)
    else:
        with open(args.from_file, encoding="utf-8") as f:
            body = msgspec.json.decode(f.read())

    base_url = f"http://localhost:{args.port}"
    resp = httpx.post(
        f"{base_url}/workflows/v1/dev/local-vault",
        json=body,
        timeout=10,
        follow_redirects=True,
    )
    if resp.status_code in (403, 404):
        # A hint only: raise_for_status below still raises, as it always has.
        # conformance: ignore[L005] CLI tool; user-facing stderr hint for the developer, not a log record
        print(
            f"POST /workflows/v1/dev/local-vault returned HTTP {resp.status_code}: "
            "the app server does not serve the dev-only local-vault route. Start "
            "it with ATLAN_ENABLE_DEV_LOCAL_VAULT=true (run_dev_combined sets it) "
            "and ATLAN_DEPLOYMENT_NAME unset or 'local'.",
            file=sys.stderr,
        )
    resp.raise_for_status()
    result = resp.json()

    credential_guid = result.get("data", {}).get("credential_guid") or result.get(
        "credential_guid"
    )
    # conformance: ignore[L005] CLI tool; credential_guid is user-facing stdout meant to be copied into the /start call, not a log record
    print(
        msgspec.json.format(
            msgspec.json.encode(
                {"credential_guid": credential_guid},
            ),
            indent=2,
        ).decode()
    )
    # conformance: ignore[L005] CLI tool; user-facing stdout instruction for the developer, not a log record
    print(f'\nUse this in your /start call: "credential_guid": "{credential_guid}"')


if __name__ == "__main__":
    main()
