"""Tests for .github/scripts/install_twingate.py (FND-6223).

The install makes three requests to packages.twingate.com. A short outage on
that host used to fail an app's Publish to Marketplace job, because each request
had about a minute of retries at most. These tests drive the retry loop against
a simulated outage on a fake clock: every command costs the time a real one
would, so the window and the delays are exercised as they run on a runner.
"""

from __future__ import annotations

from collections.abc import Sequence

import install_twingate
import pytest
from install_twingate import (
    DELAYS_S,
    KEYRING,
    REQUESTS,
    RETRY_WINDOW_S,
    SOURCE_LINE,
    WORST_CASE_S,
    install,
    main,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Host:
    """The package host, down until *down_until_s* on *clock*.

    While down, every network command fails after *fail_after_s*: about 1s for
    a refused connection or a 5xx, the command's own limit for a hang.
    """

    NETWORK = ("curl", "update", "install")

    def __init__(
        self, clock: Clock, down_until_s: float, fail_after_s: float = 1.0
    ) -> None:
        self.clock = clock
        self.down_until_s = down_until_s
        self.fail_after_s = fail_after_s
        self.calls: list[tuple[float, list[str]]] = []
        self.stdin: list[bytes | None] = []

    def __call__(
        self, argv: Sequence[str], stdin: bytes | None, limit_s: int
    ) -> tuple[int, bytes]:
        argv = list(argv)
        self.calls.append((self.clock.now, argv))
        self.stdin.append(stdin)
        network = any(word in argv for word in self.NETWORK)
        if network and self.clock.now < self.down_until_s:
            self.clock.now += min(self.fail_after_s, limit_s)
            return (22 if argv[0] == "curl" else 100), b""
        self.clock.now += 1
        return 0, b"-----BEGIN PGP PUBLIC KEY BLOCK-----" if argv[0] == "curl" else b""


def _run(host: Host, clock: Clock) -> int:
    return main(run=host, sleep=clock.sleep, clock=clock)


@pytest.mark.parametrize("fail_after_s", [1.0, 15.0], ids=["refused", "hang"])
def test_recovers_from_a_two_minute_outage(
    fail_after_s: float, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    host = Host(clock, down_until_s=120, fail_after_s=fail_after_s)

    assert _run(host, clock) == 0

    out = capsys.readouterr().out
    assert "::error::" not in out
    # Each failed attempt is logged with its number and the request.
    assert "attempt 1/6: signing key failed" in out
    assert out.count("::warning::") >= 3
    # The install finished: the package was installed after the outage.
    assert host.calls[-1][1][-1] == "twingate"
    assert host.calls[-1][0] >= 120


def test_a_failed_request_resumes_without_repeating_earlier_ones() -> None:
    clock = Clock()
    host = Host(clock, down_until_s=0)
    failures = {"update": 2}

    def flaky(
        argv: Sequence[str], stdin: bytes | None, limit_s: int
    ) -> tuple[int, bytes]:
        if "update" in argv and failures["update"]:
            failures["update"] -= 1
            host.calls.append((clock.now, list(argv)))
            return 100, b""
        return host(argv, stdin, limit_s)

    assert main(run=flaky, sleep=clock.sleep, clock=clock) == 0
    curls = [argv for _, argv in host.calls if argv[0] == "curl"]
    updates = [argv for _, argv in host.calls if "update" in argv]
    assert len(curls) == 1
    assert len(updates) == 3


@pytest.mark.parametrize("fail_after_s", [1.0, 15.0], ids=["refused", "hang"])
def test_fails_with_the_same_error_once_the_window_runs_out(
    fail_after_s: float, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    host = Host(clock, down_until_s=10_000, fail_after_s=fail_after_s)

    assert _run(host, clock) == 1

    out = capsys.readouterr().out
    assert out.rstrip().endswith("::error::could not fetch the Twingate signing key.")
    assert "retry window of 240s used up" in out
    # No attempt started after the window, and the whole run stayed in budget.
    starts = [t for t, argv in host.calls if argv[0] == "curl"]
    assert max(starts) <= RETRY_WINDOW_S
    assert clock.now <= WORST_CASE_S
    assert len(starts) <= len(DELAYS_S) + 1


@pytest.mark.parametrize(
    ("word", "error"),
    [
        ("update", "::error::apt-get update failed for the Twingate repo."),
        ("install", "::error::twingate package failed to install."),
    ],
)
def test_each_request_keeps_its_error_message(
    word: str, error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()

    def run(
        argv: Sequence[str], stdin: bytes | None, limit_s: int
    ) -> tuple[int, bytes]:
        clock.now += 1
        return (100 if word in argv else 0), b"key"

    assert install(run=run, sleep=clock.sleep, clock=clock) == 1
    assert capsys.readouterr().out.rstrip().endswith(error)


def test_an_unwritable_source_list_fails_before_any_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[list[str]] = []

    def run(
        argv: Sequence[str], stdin: bytes | None, limit_s: int
    ) -> tuple[int, bytes]:
        calls.append(list(argv))
        return 1, b""

    assert main(run=run, sleep=lambda _: None, clock=lambda: 0.0) == 1
    assert calls == [["sudo", "tee", install_twingate.SOURCE_LIST]]
    assert "could not write the Twingate apt source list" in capsys.readouterr().out


def test_the_key_is_piped_into_gpg_and_verified_by_signed_by() -> None:
    clock = Clock()
    host = Host(clock, down_until_s=0)
    assert _run(host, clock) == 0
    gpg = next(i for i, (_, argv) in enumerate(host.calls) if "gpg" in argv)
    assert host.stdin[gpg] == b"-----BEGIN PGP PUBLIC KEY BLOCK-----"
    assert host.calls[gpg][1][-2:] == ["-o", KEYRING]
    assert f"signed-by={KEYRING}" in SOURCE_LINE
    assert "trusted=yes" not in SOURCE_LINE


def test_every_command_is_bounded() -> None:
    """A hung request must not outlast its share of WORST_CASE_S."""
    for request in REQUESTS:
        for argv in request.commands:
            assert "--max-time" in argv or argv[1:3] == ("timeout", "-k"), argv
