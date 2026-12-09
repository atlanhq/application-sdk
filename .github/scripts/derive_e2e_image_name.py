#!/usr/bin/env python3
"""Name the e2e test image after the repo that builds it, never after an input.

The bug this exists to make impossible
--------------------------------------
The e2e image was ``ghcr.io/atlanhq/<app-image-name>``, where ``app-image-name``
was free text the calling repo chose. ``e2e_tenant_app.py install`` then checks
the repo it reads off the image name against ``--repo-url``, which the workflow
takes from ``github.repository``, and refuses to publish a ``ghcr.io`` image
when they disagree: publishing with the wrong repo would repoint the app's
``source_repo`` in Global Marketplace and break its publish gating.

So a caller whose ``app-image-name`` differed from its own repo name failed every
install at publish, minutes into the run, on every cloud. The template repo did
exactly that by passing its placeholder app's name (FND-6109). The guard was
right; the name was wrong.

What this does instead
----------------------
The image repository is ``ghcr.io/<owner>/<repo>``, both from
``github.repository`` and lowercased (GHCR rejects upper case). The guard's
"image name == repo name" then holds by construction for every caller, and no
input can make the two disagree.

``app-image-name`` is still accepted so existing callers parse. It no longer
names anything. A value that differs from the repo name draws a warning that
names the image actually used, so the caller knows to drop the input.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

#: The registry every e2e image is pushed to. The install guard fails closed
#: only for this registry, which is why the name here must be exact.
REGISTRY = "ghcr.io"

#: ``owner/name`` as GitHub spells ``github.repository``. Anchored and narrow on
#: purpose: the result is interpolated into a docker tag and a shell variable,
#: so anything else fails the build instead of being passed along.
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")


def image_repository(repository: str) -> str:
    """Return the GHCR image repository for *repository* (``owner/name``).

    Raises:
        ValueError: when *repository* is not ``owner/name``.
    """
    repository = repository.strip()
    if not _REPOSITORY_RE.fullmatch(repository):
        raise ValueError(
            f"cannot name the e2e image: {repository!r} is not an owner/name "
            "repository. Pass --repository ${{ github.repository }}."
        )
    return f"{REGISTRY}/{repository.lower()}"


def ignored_name_warning(repository: str, requested: str) -> str:
    """Return the warning for an ``app-image-name`` that differs, else "".

    An empty input, or one equal to the repo name (case-insensitively, as GHCR
    lowercases), needs no warning: the image is named what the caller asked.
    """
    requested = requested.strip()
    repo_name = repository.strip().rsplit("/", 1)[-1]
    if not requested or requested.lower() == repo_name.lower():
        return ""
    return (
        f"app-image-name {requested!r} is ignored: the e2e image is named after "
        f"the repo, {image_repository(repository)}. The input is deprecated and "
        "no longer names the image."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Name the e2e test image after the calling repo."
    )
    parser.add_argument(
        "--repository", required=True, help="github.repository (owner/name)"
    )
    parser.add_argument(
        "--requested",
        default="",
        help="the caller's deprecated app-image-name input; never used as the name",
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="file to append repository=<image repository> to (default: $GITHUB_OUTPUT)",
    )
    args = parser.parse_args(argv)
    try:
        name = image_repository(args.repository)
        warning = ignored_name_warning(args.repository, args.requested)
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr, flush=True)
        return 1
    if warning:
        # stdout: the runner reads workflow commands from it.
        print(f"::warning title=app-image-name ignored::{warning}", flush=True)
    print(f"e2e image repository: {name}", flush=True)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write(f"repository={name}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
