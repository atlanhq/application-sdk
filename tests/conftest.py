"""Global test configuration."""

import os
import re
import sys

# Disable the Dapr observability sink globally for all unit tests.
# Without this, metrics flushing tries to connect to the Dapr sidecar
# (http://127.0.0.1:3500), which isn't running in unit test environments
# and causes 60-second timeouts per test.
os.environ.setdefault("ATLAN_ENABLE_OBSERVABILITY_DAPR_SINK", "false")

# Windows unit legs run under pytest-socket's --disable-socket like every other
# OS. ProactorEventLoop's self-pipe is an emulated loopback socketpair() that
# the guard would refuse, so build it from the socket class captured now, before
# any test is guarded. See tests/socket_guard.py (FND-4287).
if sys.platform == "win32":
    import socket

    from tests.socket_guard import loopback_socketpair

    socket.socketpair = loopback_socketpair

# Import pyatlan eagerly, at session start, before any `pytest.Pytester` fixture
# exists. Pytester snapshots `sys.modules` when it starts and restores it on
# teardown, deleting everything the inner pytest run imported. pyatlan cannot
# survive that: its models are pydantic-v1, and `pydantic.v1.class_validators`
# keeps a process-global `_FUNCS` registry that is never cleared, so re-executing
# a model module raises `ConfigError: duplicate validator function ...`. Being in
# sys.modules before the snapshot is taken is what keeps it out of the purge.
#
# Serially this was luck — no pytester test happened to run before the tests that
# touch pyatlan. Under xdist's default `--dist load`, worker assignment is
# dynamic, so a worker could draw that pairing and fail while its siblings passed.
# That is what made it look platform- and version-specific. See FND-961.
#
# `fluent_search` covers the asset models only. The async client is a second,
# disjoint graph: `pyatlan.client.aio` pulls in `pyatlan.model.open_lineage`,
# whose validators collide the same way, so it is preloaded too (FND-5669).
#
# The SDK itself imports pyatlan lazily (inside functions) and must keep doing so
# — this is a test-session concern only.
import pyatlan.client.aio  # noqa: E402, F401
import pyatlan.model.fluent_search  # noqa: E402, F401
import pytest  # noqa: E402


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    """Keep Hypothesis's storage out of the checkout.

    Its home defaults to ``./.hypothesis``: the repo, shared by every xdist
    worker. It is written before any fixture runs — the pytest plugin caches
    local constants in ``pytest_collection_modifyitems`` — and failure patches
    are saved by the xdist controller, which runs no tests and so no fixtures.
    A hook in this conftest runs in both, ahead of collection.

    Under pytest's basetemp (one per xdist worker), which pytest keeps for the
    last few runs, so a failure's ``git apply`` patch path stays readable.
    ``_tmp_path_factory`` is how xdist itself finds the basetemp. See FND-4237.
    """
    from hypothesis import configuration as hypothesis_configuration

    hypothesis_configuration.set_hypothesis_home_dir(
        config._tmp_path_factory.getbasetemp() / "hypothesis"
    )


#: A ticket key such as ``FND-1234``. An unconditional skip or strict xfail
#: must name the issue that will lift it, so it cannot become permanent
#: unnoticed. See FND-4286 (skip) and FND-5241 (strict xfail).
_TICKET_REFERENCE = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")


_UNTICKETED_MARK = pytest.StashKey[tuple[str, str]]()


def _is_unconditional_strict_xfail(marker: pytest.Mark, config: pytest.Config) -> bool:
    """A strict ``xfail`` with no condition: it pins a defect until someone lifts it.

    A conditional xfail (a platform, an optional dependency) is left alone, as
    ``skipif`` is. ``strict`` falls back to the ``xfail_strict`` ini option, the
    way pytest resolves it.
    """
    if marker.args or "condition" in marker.kwargs:
        return False
    return bool(marker.kwargs.get("strict", config.getini("xfail_strict")))


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Reject a ``skip``, or an unconditional strict ``xfail``, whose reason names no ticket.

    Covers the decorator, ``pytestmark`` and ``pytest.param(marks=...)``: each
    puts the marker on the item. ``skipif`` and a conditional ``xfail`` are left
    alone — the condition (a platform, a missing optional dependency) is what
    makes them temporary.

    The offending test fails rather than the session aborting: under xdist an
    exception here surfaces as a worker INTERNALERROR that hides the reason.
    """
    for item in items:
        for marker in item.iter_markers(name="skip"):
            reason = str(
                marker.kwargs.get("reason", marker.args[0] if marker.args else "")
            )
            if not _TICKET_REFERENCE.search(reason):
                item.stash[_UNTICKETED_MARK] = ("skip", reason)
                break
        if _UNTICKETED_MARK in item.stash:
            continue
        for marker in item.iter_markers(name="xfail"):
            if not _is_unconditional_strict_xfail(marker, config):
                continue
            reason = str(marker.kwargs.get("reason", ""))
            if not _TICKET_REFERENCE.search(reason):
                item.stash[_UNTICKETED_MARK] = ("strict xfail", reason)
                break


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Fail an unticketed mark before pytest's own setup hook skips or xfails it."""
    unticketed = item.stash.get(_UNTICKETED_MARK, None)
    if unticketed is not None:
        kind, reason = unticketed
        pytest.fail(
            f"{kind} reason {reason!r} names no ticket: an unconditional skip or "
            "strict xfail must name the issue that lifts it (e.g. reason='... "
            "FND-1234'), or the test must be fixed or deleted",
            pytrace=False,
        )
