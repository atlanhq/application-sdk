"""Tests for .github/scripts/twingate_await_online.py (FND-6539).

A full e2e run connects up to 19 legs at once on one shared Twingate service
account. The controller throttles the burst, and a throttled client reports
``online`` some seconds later. The action used to probe right after ``twingate
start`` and give up after six 3s attempts, so legs failed while their tunnel
was seconds from coming up. These tests drive the waits on an injected clock
that only moves when the script sleeps or a command runs, with each command
costing the time a real one would; no assertion reads the wall clock.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
import twingate_await_online as tao


class Clock:
    """A clock that moves only when something sleeps on it."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Fake:
    """A client that reports *states* in turn, and a target that answers *codes*.

    The last state and the last code repeat. Each call costs *cost_s*.
    """

    def __init__(
        self,
        states: Sequence[str],
        codes: Sequence[str],
        clock: Clock,
        cost_s: float = 0.1,
    ) -> None:
        self.clock = clock
        self.states = list(states)
        self.codes = list(codes)
        self.cost_s = cost_s
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], limit_s: int) -> str:
        self.calls.append(list(args))
        self.clock.sleep(min(self.cost_s, limit_s))
        if args[0] == "twingate":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return f"{state}\n"
        code = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        return code

    def count(self, tool: str) -> int:
        return sum(1 for c in self.calls if c[0] == tool)


@pytest.fixture
def outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], str]:
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    return out.read_text


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(tao, "time", c)
    return c


def install(monkeypatch: pytest.MonkeyPatch, fake: Fake) -> Fake:
    monkeypatch.setattr(tao, "run", fake)
    return fake


def test_waits_for_online_before_the_first_probe(
    monkeypatch: pytest.MonkeyPatch, outputs: Callable[[], str], clock: Clock
) -> None:
    """The run that prompted this: authenticating for ~14s, then online, and
    the target answers 200 once the tunnel is up."""
    fake = install(
        monkeypatch, Fake(["authenticating"] * 7 + ["online"], ["200"], clock)
    )

    assert tao.main(["await", "--url", "https://tenant.example"]) == 0

    first_probe = next(i for i, c in enumerate(fake.calls) if c[0] == "curl")
    assert all(c[0] == "twingate" for c in fake.calls[:first_probe])
    assert fake.count("twingate") == 8
    assert fake.count("curl") == 1
    assert "connected=true" in outputs()


def test_rides_out_403s_after_online_within_the_budget(
    monkeypatch: pytest.MonkeyPatch, outputs: Callable[[], str], clock: Clock
) -> None:
    """Online, but resources still authorising: a few 403s, then 200. Six
    attempts used to be the limit; the budget is time, not attempts."""
    fake = install(monkeypatch, Fake(["online"], ["403"] * 8 + ["200"], clock))

    assert tao.main(["await", "--url", "https://tenant.example/"]) == 0

    assert fake.count("curl") == 9
    assert "connected=true" in outputs()
    url = next(c for c in fake.calls if c[0] == "curl")[-1]
    assert url == "https://tenant.example/health"


def test_probes_anyway_when_the_client_never_reports_online(
    monkeypatch: pytest.MonkeyPatch,
    outputs: Callable[[], str],
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
) -> None:
    fake = install(monkeypatch, Fake(["something-new"], ["200"], clock))

    assert tao.main(["await", "--url", "https://tenant.example"]) == 0

    assert "::warning::" in capsys.readouterr().out
    assert fake.count("curl") == 1
    assert "connected=true" in outputs()


def test_fails_after_the_budget_with_connected_false(
    monkeypatch: pytest.MonkeyPatch,
    outputs: Callable[[], str],
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
) -> None:
    fake = install(monkeypatch, Fake(["online"], ["403"], clock))

    assert tao.main(["await", "--url", "https://tenant.example"]) == 1

    # The injected clock starts at 0, so its reading is the time the waits took.
    assert tao.PROBE_BUDGET_S - tao.PROBE_POLL_S <= clock.now
    assert clock.now <= (
        tao.PROBE_BUDGET_S
        + tao.PROBE_CALL_LIMIT_S
        + len(tao.DIAGNOSTICS) * tao.DIAGNOSTIC_CALL_LIMIT_S
    )
    assert "connected=false" in outputs()
    out = capsys.readouterr().out
    assert "::error::" in out
    # The diagnostics the action used to print inline: status, then journal.
    assert out.index("::group::Diagnostics") < out.index("::endgroup::")
    assert [c[:2] for c in fake.calls[-2:]] == [
        ["twingate", "status"],
        ["sudo", "journalctl"],
    ]


def test_worst_case_holds_when_every_call_hangs(
    monkeypatch: pytest.MonkeyPatch, outputs: Callable[[], str], clock: Clock
) -> None:
    """Every call runs to its own limit: the waits still end inside
    WORST_CASE_S, which the step-limit test counts against timeout-minutes."""
    install(monkeypatch, Fake([""], ["000"], clock, cost_s=10_000))
    monkeypatch.setattr(tao.random, "uniform", lambda lo, hi: hi)

    tao.main(["jitter"])
    assert tao.main(["await", "--url", "https://tenant.example"]) == 1

    assert clock.now <= tao.WORST_CASE_S


def test_a_hung_or_missing_command_reads_as_no_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise tao.subprocess.TimeoutExpired("twingate", 10)

    monkeypatch.setattr(tao.subprocess, "run", boom)
    assert tao.client_state() == ""
    assert tao.probe("https://tenant.example") == "000"


@pytest.mark.parametrize("requested", [0, 5, 1_000])
def test_jitter_stays_within_its_cap(
    monkeypatch: pytest.MonkeyPatch, requested: float, clock: Clock
) -> None:
    seen: list[tuple[float, float]] = []

    def uniform(lo: float, hi: float) -> float:
        seen.append((lo, hi))
        return hi

    monkeypatch.setattr(tao.random, "uniform", uniform)

    assert tao.main(["jitter", "--max-seconds", str(requested)]) == 0

    assert seen == [(0, min(requested, tao.JITTER_MAX_S))]
    assert clock.now == min(requested, tao.JITTER_MAX_S)


def test_the_action_calls_both_subcommands_in_order() -> None:
    action = (
        Path(__file__).resolve().parents[2]
        / "actions"
        / "twingate-connect"
        / "action.yml"
    ).read_text()
    jitter = action.index('twingate_await_online.py" jitter')
    start = action.index("twingate start")
    wait = action.index('twingate_await_online.py" await')
    assert jitter < start < wait
    # The old fixed six-attempt loop and its inline diagnostics are gone.
    assert "PROBE_ATTEMPTS" not in action
    assert "journalctl" not in action
