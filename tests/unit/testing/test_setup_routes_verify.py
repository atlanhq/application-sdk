"""Workflow-setup route check: the ``verify()`` verdict over catalog and card shapes.

Covers the end-to-end ``verify()`` negative control and bounded poll, cardless
entrypoints, catalog truncation, card-name casing, sole-contract card matching
and unlabelled bundle cards: the shapes that would otherwise report a healthy
app as broken or a broken one as healthy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from application_sdk.testing._setup_routes import (
    RouteCheckSkipped,
    SetupRouteError,
    locate_cards,
    read_entrypoint_names,
    read_entrypoints,
    verify,
)
from tests.unit.testing._setup_routes_support import (
    _both_cards,
    _card_payload,
    _configmap_response,
    _eps,
    _FakeRoutes,
    _form_schema,
    _id,
    _sole,
    _write_bundle,
    _write_flat,
)


def _healthy_configmaps() -> dict[str, tuple[int, dict[str, Any]]]:
    schema = _form_schema(
        "extraction-method",
        "credential-guid",
        "connection",
        # A platform-added field the contract never named and no step draws, so
        # the subset tolerance is exercised on the happy path too.
        extra=("labFlag",),
    )
    return {
        "clickhouse-crawler": (200, _configmap_response(schema, "clickhouse-crawler")),
        "clickhouse-miner": (200, _configmap_response(schema, "clickhouse-miner")),
    }


class TestVerify:
    def test_passes_end_to_end_on_a_healthy_tenant(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        routes = _FakeRoutes([_both_cards()], _healthy_configmaps())

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 2
        assert all("resolves" in line for line in report)

    def test_the_negative_control_runs_before_anything_is_trusted(
        self, tmp_path: Path
    ) -> None:
        """The bogus probe must be the FIRST configmap asked for.

        Every 200 the check trusts is worthless if the endpoint answers 200 for
        unknown names, so the discrimination has to be proven before the first
        real fetch — not after, where a vacuous pass has already been reported.
        """
        _write_bundle(tmp_path)
        routes = _FakeRoutes([_both_cards()], _healthy_configmaps())

        verify(tmp_path, routes, wait_seconds=0)

        assert routes.asked[0] == "clickhouse-nonexistent-setup-route-check"

    def test_fails_when_unknown_names_are_not_rejected(self, tmp_path: Path) -> None:
        """A 200 for a name that cannot exist makes every assertion vacuous."""
        _write_bundle(tmp_path)
        routes = _FakeRoutes([_both_cards()], _healthy_configmaps(), unknown_status=200)

        with pytest.raises(SetupRouteError, match="proves anything"):
            verify(tmp_path, routes, wait_seconds=0)

    def test_reports_the_packageid_regression_against_a_tenant(
        self, tmp_path: Path
    ) -> None:
        """The whole point, exercised through verify() rather than the helper.

        The card ids are the ones the FND-1593 build produced. Note the
        configmaps for the CORRECT names still answer 200 — which is exactly why
        a check asserting ``configmaps/clickhouse-crawler == 200`` would have
        passed straight through this.
        """
        _write_bundle(tmp_path)
        catalog = [
            _card_payload("atlan-clickhouse", entrypoint="crawler"),
            _card_payload("atlan-clickhouse-miner", entrypoint="miner"),
        ]
        routes = _FakeRoutes([catalog], _healthy_configmaps())

        with pytest.raises(SetupRouteError) as caught:
            verify(tmp_path, routes, wait_seconds=0)

        message = str(caught.value)
        # Both entrypoints broke, so both must be reported — not just the first.
        assert "atlan-clickhouse" in message
        assert "atlan-clickhouse-miner" in message
        assert "clickhouse-crawler" in message
        assert "clickhouse-miner" in message

    def test_fails_when_the_card_id_resolves_to_a_404(self, tmp_path: Path) -> None:
        """Card and config agree, but the tenant serves no form for the name."""
        _write_bundle(tmp_path)
        configmaps = _healthy_configmaps()
        del configmaps["clickhouse-miner"]
        routes = _FakeRoutes([_both_cards()], configmaps)

        with pytest.raises(SetupRouteError, match="404'd setup page"):
            verify(tmp_path, routes, wait_seconds=0)

    def test_fails_when_the_endpoint_serves_a_different_name(
        self, tmp_path: Path
    ) -> None:
        """Asked for one form, served another — the page renders the wrong one."""
        _write_bundle(tmp_path)
        configmaps = _healthy_configmaps()
        # The crawler's route serves a response identifying itself as the
        # MINER's form — a name this repo can attribute, which is the only
        # kind `foreign_form` speaks up about.
        schema = _form_schema("extraction-method", "credential-guid", "connection")
        configmaps["clickhouse-crawler"] = (
            200,
            _configmap_response(schema, "clickhouse-miner"),
        )
        routes = _FakeRoutes([_both_cards()], configmaps)

        with pytest.raises(SetupRouteError, match="another entry point's form"):
            verify(tmp_path, routes, wait_seconds=0)

    def test_polls_until_the_catalog_reconciles(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A card absent on the first read but present later must pass.

        ``install()`` polling the DEPLOYMENT to SUCCEEDED is not evidence that
        LM's catalog snapshot has caught up, and the prototype this generalises
        never exercised the immediately-post-install path — so a single read
        would be flaky-by-construction on exactly the path CI takes.
        """
        from application_sdk.testing import _setup_routes as module

        _write_bundle(tmp_path)
        both = _both_cards()
        # First read: only the crawler card has appeared. Second: both.
        routes = _FakeRoutes([both[:1], both], _healthy_configmaps())

        # 0 so the test does not actually sleep. The interval is not what is
        # under test — that a second read HAPPENS is.
        monkeypatch.setattr(module, "_CATALOG_POLL_SECONDS", 0)
        progress: list[str] = []

        report = module.verify(
            tmp_path,
            routes,
            wait_seconds=60,
            on_progress=progress.append,
        )

        assert len(report) == 2
        assert routes.catalog_reads == 2
        # The wait has to be visible in the log, or a patient step looks hung.
        assert progress and "catalog not ready" in progress[0]

    def test_gives_up_with_the_latest_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A card that never appears fails, naming what was last seen.

        The LAST reason, not the first: an early read that saw no card at all is
        less informative than a late one that saw all but one.
        """
        from application_sdk.testing import _setup_routes as module

        _write_bundle(tmp_path)
        routes = _FakeRoutes(
            [[_card_payload("clickhouse-crawler", entrypoint="crawler")]],
            _healthy_configmaps(),
        )
        monkeypatch.setattr(module, "_CATALOG_POLL_SECONDS", 0)

        with pytest.raises(SetupRouteError) as caught:
            module.verify(tmp_path, routes, wait_seconds=0)

        message = str(caught.value)
        assert "miner" in message
        assert "Waited 0s" in message

    def test_skips_an_app_with_no_generated_contract(self, tmp_path: Path) -> None:
        """Skip-not-fail, or this is a fleet-wide false positive on day one."""
        (tmp_path / "atlan.yaml").write_text("name: behind-the-scenes\n")
        routes = _FakeRoutes([[]], {})

        with pytest.raises(RouteCheckSkipped):
            verify(tmp_path, routes, wait_seconds=0)

        # And it must skip BEFORE touching the tenant: an app with no setup page
        # should cost no tenant calls at all.
        assert routes.catalog_reads == 0
        assert routes.asked == []


# ---------------------------------------------------------------------------
# The two silent-wrong-answer shapes
# ---------------------------------------------------------------------------


class TestCardlessEntrypoints:
    """`marketplace_card: false` is the behind-the-scenes pattern.

    An entry point the DAG invokes with no card for a user to click has no setup
    page, so asserting one exists is a false positive rather than a finding.
    """

    @staticmethod
    def _bundle_with_cardless_miner(root: Path) -> None:
        _write_bundle(root)
        (root / "atlan.yaml").write_text(
            "name: clickhouse\n"
            "entrypoints:\n"
            "- name: crawler\n"
            "  type: connector\n"
            "- name: miner\n"
            "  type: miner\n"
            "  marketplace_card: false\n"
        )

    def test_a_cardless_entrypoint_is_not_checked(self, tmp_path: Path) -> None:
        self._bundle_with_cardless_miner(tmp_path)

        found = read_entrypoints(tmp_path)

        assert [e.name for e in found] == ["crawler"]

    def test_a_cardless_entrypoint_does_not_fail_the_run(self, tmp_path: Path) -> None:
        """The tenant lists no miner card, and that must be fine."""
        self._bundle_with_cardless_miner(tmp_path)
        catalog = [_card_payload("clickhouse-crawler", entrypoint="crawler")]
        routes = _FakeRoutes([catalog], _healthy_configmaps())

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 1

    def test_absent_means_a_card_is_expected(self, tmp_path: Path) -> None:
        """Absence must NOT be read as "no card".

        Live connectors are marketplace cards today while emitting neither
        `marketplace_card` nor `package_id` — the key only appears once
        `packageId` is set. Keying on absence would skip the entire fleet and
        this check would assert nothing at all, which is strictly worse than
        having no check.
        """
        _write_bundle(tmp_path)  # no marketplace_card key anywhere

        assert read_entrypoint_names(tmp_path) == ["crawler", "miner"]

    def test_true_is_also_checked(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        (tmp_path / "atlan.yaml").write_text(
            "name: clickhouse\n"
            "entrypoints:\n"
            "- name: crawler\n"
            "  marketplace_card: true\n"
        )

        assert read_entrypoint_names(tmp_path) == ["crawler"]

    def test_all_cardless_is_a_skip_not_a_failure(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        (tmp_path / "atlan.yaml").write_text(
            "name: behind-the-scenes\n"
            "entrypoints:\n"
            "- name: crawler\n"
            "  marketplace_card: false\n"
            "- name: miner\n"
            "  marketplace_card: false\n"
        )

        with pytest.raises(RouteCheckSkipped, match="marketplace_card: false"):
            read_entrypoints(tmp_path)

    def test_a_bundle_declaring_no_entrypoints_still_fails(
        self, tmp_path: Path
    ) -> None:
        """Skip and fail must not be conflated.

        `read_entrypoint_names` returns an empty list both for "all opted out"
        and for "declares none", but only the first is a legitimate skip — the
        second is a nested tree whose cards cannot be located, which is
        incoherent committed state.
        """
        _write_bundle(tmp_path)
        (tmp_path / "atlan.yaml").write_text("name: clickhouse\n")

        with pytest.raises(SetupRouteError, match="declares no entrypoints"):
            read_entrypoints(tmp_path)


class TestCardlessSoleContract:
    """A single generated contract whose only entrypoint opts out of a card.

    The shape of a UI-only app (atlan-launchpad-app): one contract at the
    generated root, and an `atlan.yaml` entrypoint with `marketplace_card: false`.
    """

    @staticmethod
    def _flat_with_entrypoint(root: Path, card: str) -> None:
        _write_flat(root)
        (root / "atlan.yaml").write_text(
            f"name: mysql\nentrypoints:\n- name: mysql\n  type: app\n{card}"
        )

    def test_all_cardless_is_a_skip_not_a_failure(self, tmp_path: Path) -> None:
        self._flat_with_entrypoint(tmp_path, "  marketplace_card: false\n")
        routes = _FakeRoutes([[]], {})

        with pytest.raises(RouteCheckSkipped, match="marketplace_card: false"):
            verify(tmp_path, routes, wait_seconds=0)

        assert routes.catalog_reads == 0

    def test_a_carded_entrypoint_is_still_checked(self, tmp_path: Path) -> None:
        self._flat_with_entrypoint(tmp_path, "  marketplace_card: true\n")

        assert [(e.name, e.is_sole) for e in read_entrypoints(tmp_path)] == [
            ("mysql", True)
        ]

    def test_absent_key_is_still_checked(self, tmp_path: Path) -> None:
        self._flat_with_entrypoint(tmp_path, "")

        assert [(e.name, e.is_sole) for e in read_entrypoints(tmp_path)] == [
            ("mysql", True)
        ]


class TestCatalogTruncation:
    """A truncated catalog read reports "not installed" — a silent wrong answer.

    It is the worst failure available to a check whose entire value is that it
    does not false-positive, so it must be loud instead.
    """

    class _TruncatingRoutes(_FakeRoutes):
        def __init__(self, apps: list[dict[str, Any]], total: int) -> None:
            super().__init__([apps], _healthy_configmaps())
            self._total = total

        # Re-implements the real `catalog()` guard path rather than the fake's
        # shortcut, so the assertion is against the shipped code.
        def catalog(self) -> list[dict[str, Any]]:
            from application_sdk.testing._setup_routes import TenantRoutes

            self.catalog_reads += 1
            body = {"total": self._total, "apps": self._catalogs[0]}
            # Calling the real guard as an unbound method with a stub self:
            # `_StubGet` supplies only `get`, which is all `catalog` touches.
            return TenantRoutes.catalog(_StubGet(body))  # type: ignore[arg-type] — stub supplies the only attribute `catalog` reads

    def test_a_short_page_fails_loudly(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        routes = self._TruncatingRoutes(
            [_card_payload("clickhouse-crawler", entrypoint="crawler")], total=137
        )

        with pytest.raises(SetupRouteError, match="paginated"):
            verify(tmp_path, routes, wait_seconds=0)

    def test_a_complete_page_is_accepted(self, tmp_path: Path) -> None:
        """`total` equal to the page length is the normal, unpaginated case."""
        _write_bundle(tmp_path)
        both = _both_cards()
        routes = self._TruncatingRoutes(both, total=len(both))

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 2


class _StubGet:
    """Feeds one canned body to the real ``TenantRoutes.catalog`` guard.

    Constructed rather than instantiating ``TenantRoutes`` so no URL validation
    or network setup is involved; ``catalog()`` only calls ``self.get``.
    """

    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def get(self, path: str) -> tuple[int, object]:
        return 200, self._body


# ---------------------------------------------------------------------------
# Review findings — three shapes that each reported a healthy app as broken
# ---------------------------------------------------------------------------


class TestCardNameCasing:
    """`read_app_identity` lowercases atlan.yaml; a card's name is the catalog's.

    Comparing them verbatim reports a mixed-case card as "not installed on this
    tenant" — a false negative wearing the most misleading message this check
    can emit, since it points the reader at the deploy rather than at the match.
    """

    def test_a_mixed_case_card_still_matches(self) -> None:
        catalog = [_card_payload("clickhouse-crawler", name="ClickHouse")]

        cards, reason = locate_cards(_id("clickhouse"), _eps("crawler"), catalog)

        assert reason is None
        assert cards["crawler"].id == "clickhouse-crawler"

    def test_a_padded_card_name_still_matches(self) -> None:
        """Neither side is a value whose formatting we control."""
        catalog = [_card_payload("clickhouse-crawler", name="  clickhouse  ")]

        cards, reason = locate_cards(_id("clickhouse"), _eps("crawler"), catalog)

        assert reason is None
        assert cards["crawler"].id == "clickhouse-crawler"

    def test_a_genuinely_different_app_still_does_not_match(self) -> None:
        """Case-folding must not widen the match to a different app."""
        catalog = [_card_payload("clickhouse-crawler", name="clickhouse-legacy")]

        cards, reason = locate_cards(_id("clickhouse"), _eps("crawler"), catalog)

        assert cards == {}
        assert reason is not None


class TestSoleContractCardMatching:
    """An app's single card, whatever `entrypoint` the catalog gave it.

    A route/card-split app (BLDX-1342) has several `@entrypoint`s behind ONE
    card and therefore one flat generated tree. That card is served carrying a
    real entrypoint name — and an earlier revision keyed such an app under `""`
    and matched on that key, so a perfectly healthy single-card app reported as
    having no card at all.

    Two things fix it, and neither is a guess. Entrypoints never carry an empty
    name: a sole contract is labelled by its committed config id. And a sole
    contract's card is matched by COUNT — one form, one card, nothing to choose
    between — so the card's own `entrypoint` takes no part in the match.

    That is also why no default entrypoint is calculated: every case that might
    have needed one is answered by a fact instead. `@entrypoint(default=True)`
    is a runtime `AppRegistry` flag absent from both `atlan.yaml` and
    `manifest.json`, so a default computed here could only ever be a
    presumption.
    """

    def test_a_sole_card_with_a_named_entrypoint_matches(self, tmp_path: Path) -> None:
        catalog = [_card_payload("mysql", name="mysql", entrypoint="crawler")]

        cards, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is None
        assert cards["mysql"].id == "mysql"

    def test_a_sole_card_with_no_entrypoint_still_matches(self) -> None:
        """The case that already worked must keep working."""
        catalog = [_card_payload("mysql", name="mysql", entrypoint="")]

        cards, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is None
        assert cards["mysql"].id == "mysql"

    def test_a_sole_contract_verifies_end_to_end_against_a_named_card(
        self, tmp_path: Path
    ) -> None:
        """The whole check, on the shape that used to report "no card"."""
        _write_flat(tmp_path)
        schema = _form_schema("extraction-method", "credential-guid", "connection")
        routes = _FakeRoutes(
            [[_card_payload("mysql", name="mysql", entrypoint="crawler")]],
            {"mysql": (200, _configmap_response(schema, "mysql"))},
        )

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 1

    def test_two_cards_for_a_sole_contract_is_reported_not_guessed(self) -> None:
        """One form, two cards: the two disagree about the app's shape.

        Picking either would be a coin toss that reports as a pass or as a
        contract break depending on which way it landed, so this names the
        disagreement instead.
        """
        catalog = [
            _card_payload("mysql", name="mysql", entrypoint="crawler"),
            _card_payload("mysql-miner", name="mysql", entrypoint="miner"),
        ]

        cards, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert cards == {}
        assert reason is not None
        assert "ambiguous" in reason
        assert "crawler" in reason and "miner" in reason

    def test_a_bundle_still_matches_on_entrypoint(self) -> None:
        """The count-match is scoped to a sole contract only.

        A bundle must keep matching card to entrypoint by name, or one entry
        point's form could be checked against another's card.
        """
        catalog = [
            _card_payload("clickhouse-crawler", entrypoint="crawler"),
            _card_payload("clickhouse-miner", entrypoint="miner"),
        ]

        cards, reason = locate_cards(
            _id("clickhouse"), _eps("crawler", "miner"), catalog
        )

        assert reason is None
        assert cards["crawler"].id == "clickhouse-crawler"
        assert cards["miner"].id == "clickhouse-miner"


class TestUnlabelledBundleCard:
    """A bundle's card carrying no entrypoint is reported, never attributed.

    This is the case a calculated default was considered for and rejected. An
    unlabelled card cannot be assigned to a named entrypoint without presuming
    one, and presuming wrong produces "the card points at the wrong form" —
    which reads exactly like a real contract break, sending the reader after a
    regression that does not exist.

    Reporting it is also the more useful answer: the usual cause is an installed
    build that predates the entrypoint split, serving one card where this branch
    generates several. That is a genuine finding, and naming it beats silently
    checking one arbitrary entrypoint against it.
    """

    def test_an_unlabelled_card_is_reported(self) -> None:
        catalog = [_card_payload("clickhouse", name="clickhouse", entrypoint="")]

        cards, reason = locate_cards(
            _id("clickhouse"), _eps("crawler", "miner"), catalog
        )

        assert reason is not None
        assert "cannot be attributed" in reason
        assert "predates the entrypoint split" in reason
        # It must not have been silently assigned to either entrypoint.
        assert cards == {}

    def test_no_default_is_calculated_anywhere(self) -> None:
        """No alphabetical-first fallback survived the redesign.

        A default computed from committed artifacts is wrong for any app that
        marks a non-alphabetical `@entrypoint(default=True)` — invisible from
        `atlan.yaml` and `manifest.json` alike — so the module must contain no
        such computation to drift back into use.
        """
        import application_sdk.testing._setup_routes as module

        source = Path(module.__file__).read_text(encoding="utf-8")

        assert "calculated_default" not in source
        assert "sorted(names)[0]" not in source


class TestBundleCardResolvedByEntrypoint:
    """FND-5759: a bundle card id that differs from its config id.

    Heracles forwards the card's ``entrypoint`` to the pod, and an SDK that
    honours it serves that entry point's form under its real id. Only that
    proof lets the mismatch through; an older pod echoes the card id back.
    """

    _CARDS = (("clickhouse app-crawler", "crawler"), ("clickhouse app-miner", "miner"))

    def _routes(self, served_name: dict[str, str]) -> _FakeRoutes:
        schema = _form_schema("extraction-method", "credential-guid", "connection")
        catalog = [_card_payload(card_id, entrypoint=ep) for card_id, ep in self._CARDS]
        configmaps = {
            card_id: (200, _configmap_response(schema, served_name[card_id]))
            for card_id, _ in self._CARDS
        }
        return _FakeRoutes([catalog], configmaps)

    def test_passes_when_the_pod_serves_the_entrypoint_form(
        self, tmp_path: Path
    ) -> None:
        _write_bundle(tmp_path)
        routes = self._routes(
            {
                "clickhouse app-crawler": "clickhouse-crawler",
                "clickhouse app-miner": "clickhouse-miner",
            }
        )

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 2
        assert all("resolved the card's entrypoint" in line for line in report)

    def test_fails_when_the_pod_echoes_the_card_id(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        routes = self._routes({card_id: card_id for card_id, _ in self._CARDS})

        with pytest.raises(SetupRouteError) as caught:
            verify(tmp_path, routes, wait_seconds=0)

        message = str(caught.value)
        assert "DEFAULT entry point" in message
        assert "clickhouse app-crawler" in message
        assert "clickhouse app-miner" in message
        assert "answered 200 with metadata.name 'clickhouse app-crawler'" in message

    def test_reports_the_status_when_the_pod_fails(self, tmp_path: Path) -> None:
        _write_bundle(tmp_path)
        catalog = [_card_payload(card_id, entrypoint=ep) for card_id, ep in self._CARDS]
        routes = _FakeRoutes(
            [catalog], {card_id: (503, {}) for card_id, _ in self._CARDS}
        )

        with pytest.raises(SetupRouteError, match="answered 503"):
            verify(tmp_path, routes, wait_seconds=0)
