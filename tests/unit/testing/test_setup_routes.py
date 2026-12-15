"""Proves the workflow-setup route check actually bites.

The check in :mod:`application_sdk.testing._setup_routes` only runs against a
tenant with the app installed, so on its own there is no way to know its central
assertion would fail on the regression it exists to catch. These tests pin that
offline, on every PR.

The fixtures below are real shapes, not invented ones:

* the passing card is what ``GET /api/service/marketplace/apps`` returns for a
  live connector today (``id: "clickhouse-crawler"``, ``name: "clickhouse"``,
  ``entrypoint: "crawler"``)
* the failing card carries ``id: "atlan-clickhouse"`` — the id the build with
  ``packageId`` set produced, observed as a 404'ing
  ``/workflows/setup/atlan-clickhouse`` in a tenant UI

A regression test that does not fail without the fix is not a regression test,
so :func:`test_bites_on_the_packageid_regression` and its miner twin are the
load-bearing ones here: stubbing ``route_mismatch`` to return ``None`` must red
this file.

This module covers the pure route and form checks. The artifact readers and the
served-form round trip live in ``test_setup_routes_artifacts.py``; ``verify()``
in ``test_setup_routes_verify.py``; tenant waiting and transport in
``test_setup_routes_transport.py``. Shared shapes are in
``_setup_routes_support.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from application_sdk.testing._setup_routes import (
    Card,
    Entrypoint,
    FormStep,
    ServedForm,
    SetupRouteError,
    declared_inputs,
    foreign_form,
    form_shortfall,
    locate_cards,
    read_app_identity,
    route_mismatch,
    served_form,
    verify,
)
from tests.unit.testing._setup_routes_support import (
    _card_payload,
    _configmap_response,
    _eps,
    _FakeRoutes,
    _form_schema,
    _id,
    _sole,
    _workflow_config,
    _write_flat,
)


def _ep(name: str, config_id: str, *, is_sole: bool = False) -> Entrypoint:
    """One entrypoint, for the pure checks that take it whole."""
    return Entrypoint(name=name, config_id=config_id, is_sole=is_sole)


# ---------------------------------------------------------------------------
# route_mismatch — the load-bearing check
# ---------------------------------------------------------------------------


class TestRouteMismatch:
    def test_passes_on_the_shipped_card_shape(self) -> None:
        """The real card and the real generated config agree, so nothing fires."""
        card = Card.from_payload(_card_payload("clickhouse-crawler"))
        assert route_mismatch(_ep("crawler", "clickhouse-crawler"), card) is None

    def test_bites_on_the_packageid_regression(self) -> None:
        """The FND-1593 shape must be reported, or the check is decoration.

        ``packageId = "@atlan/clickhouse"`` moved the card id to
        ``atlan-clickhouse`` while the workflow config stayed
        ``clickhouse-crawler``, and both setup pages 404'd. This is that exact
        divergence.
        """
        card = Card.from_payload(_card_payload("atlan-clickhouse"))

        reason = route_mismatch(_ep("crawler", "clickhouse-crawler"), card)

        assert reason is not None, (
            "route_mismatch accepted a card whose id does not match the "
            "generated workflow config id — the shape that 404'd both setup "
            "pages. The check built on it cannot catch that regression."
        )
        # Both sides, or whoever hits this in CI cannot act on it.
        assert "atlan-clickhouse" in reason
        assert "clickhouse-crawler" in reason
        # And the route the user would actually land on.
        assert "/workflows/setup/atlan-clickhouse" in reason

    def test_bites_on_the_miner_regression(self) -> None:
        """The second entrypoint regressed identically and must report identically."""
        card = Card.from_payload(
            _card_payload("atlan-clickhouse-miner", entrypoint="miner")
        )

        reason = route_mismatch(_ep("miner", "clickhouse-miner"), card)

        assert reason is not None
        assert "atlan-clickhouse-miner" in reason
        assert "clickhouse-miner" in reason

    def test_names_the_cause_so_the_reader_can_act(self) -> None:
        """The message must point at packageId, the known cause (FND-1659)."""
        card = Card.from_payload(_card_payload("atlan-clickhouse"))

        reason = route_mismatch(_ep("crawler", "clickhouse-crawler"), card)

        assert reason is not None
        assert "packageId" in reason

    def test_reports_a_card_with_no_id(self) -> None:
        """No id at all means the marketplace cannot build a setup link."""
        payload = _card_payload("clickhouse-crawler")
        del payload["id"]

        reason = route_mismatch(
            _ep("crawler", "clickhouse-crawler"), Card.from_payload(payload)
        )

        assert reason is not None
        assert "no id" in reason

    def test_reports_an_ungenerated_workflow_config(self) -> None:
        """An id-less config means the artifacts were never generated."""
        card = Card.from_payload(_card_payload("clickhouse-crawler"))

        reason = route_mismatch(_ep("crawler", ""), card)

        assert reason is not None
        assert "Regenerate the contract" in reason

    def test_a_sole_entrypoint_is_named_by_its_config_id(self) -> None:
        """Never an empty quote in prose, because the name is never empty.

        An earlier revision rendered a flat app as `''` and papered over it with
        a `<flat>` placeholder at every message site. The label is now a
        committed fact, so there is nothing to paper over.

        Driven through the id-less card rather than an id mismatch, because a
        sole contract no longer fails on a mismatch — see
        :class:`TestAppIdFallbackTolerance`.
        """
        payload = _card_payload("atlan-mysql", entrypoint="")
        del payload["id"]

        reason = route_mismatch(
            _ep("mysql", "mysql", is_sole=True), Card.from_payload(payload)
        )

        assert reason is not None
        assert "'mysql'" in reason
        assert "<flat>" not in reason


class TestAppIdFallbackTolerance:
    """FND-1680: a card id differing from the config id is not itself a break.

    The fleet's first live run failed openapi, metabase and mysql on exactly
    this — every one serves a card id of ``atlan-<name>`` against a generated
    config id of ``<name>``, and every one of those setup pages renders. The
    reason is in this repo: ``handler.service.get_configmap`` resolves an
    unmatched id through a documented default-entrypoint fallback, added
    because ``atlan-openapi`` really did 404 in production
    (``test_configmap_default_fallback_serves_flat_single_entrypoint_form``).

    The tolerance is gated on ``is_sole`` because that is where the fallback is
    safe by construction: it resolves to the app's *default* entry point, which
    for a sole contract is the only one. A bundle gets no tolerance — there the
    same fallback would hand every card the default entry point's form.
    """

    def test_a_sole_contract_tolerates_the_app_id_card(self) -> None:
        """The exact openapi / metabase / mysql shape, which is healthy."""
        card = Card.from_payload(_card_payload("atlan-openapi", entrypoint=""))

        assert route_mismatch(_ep("openapi", "openapi", is_sole=True), card) is None

    def test_a_bundle_still_bites_on_the_same_shape(self) -> None:
        """Same divergence, bundle layout: still a real, reportable break."""
        card = Card.from_payload(_card_payload("atlan-clickhouse"))

        reason = route_mismatch(_ep("crawler", "clickhouse-crawler"), card)

        assert reason is not None
        assert "atlan-clickhouse" in reason
        assert "clickhouse-crawler" in reason
        # It must say WHY a bundle is different, or the next reader "fixes" the
        # asymmetry by deleting it.
        assert "DEFAULT entry point" in reason

    def test_the_tolerance_is_not_a_free_pass(self, tmp_path: Path) -> None:
        """A tolerated id still has to actually serve this contract's form.

        Equality was only ever a proxy for "the card's id resolves to this
        entry point's form". Dropping it for a sole contract must not drop the
        assertion — `verify` still fetches the card id and still requires the
        served schema to carry every declared input.
        """
        _write_flat(tmp_path)
        catalog = [_card_payload("atlan-mysql", name="mysql", entrypoint="")]
        # Served under the card id, but one input short of the contract.
        stale = _form_schema("extraction-method", "credential-guid")
        routes = _FakeRoutes(
            [catalog],
            {"atlan-mysql": (200, _configmap_response(stale, "atlan-mysql"))},
        )

        with pytest.raises(SetupRouteError, match="connection"):
            verify(tmp_path, routes, wait_seconds=0)

    def test_a_tolerated_id_is_reported_not_silently_passed(
        self, tmp_path: Path
    ) -> None:
        """A green run must still say the fallback answered, not just "resolves".

        A tolerance nobody can see in the log is indistinguishable from a check
        that stopped looking.
        """
        _write_flat(tmp_path)
        catalog = [_card_payload("atlan-mysql", name="mysql", entrypoint="")]
        served = _form_schema("extraction-method", "credential-guid", "connection")
        routes = _FakeRoutes(
            [catalog],
            {"atlan-mysql": (200, _configmap_response(served, "atlan-mysql"))},
        )

        report = verify(tmp_path, routes, wait_seconds=0)

        assert len(report) == 1
        assert "/workflows/setup/atlan-mysql resolves" in report[0]
        assert "app-id fallback" in report[0]


# ---------------------------------------------------------------------------
# form_shortfall — does the contract's field actually reach a user
# ---------------------------------------------------------------------------


def _served(
    properties: set[str] | None = None,
    steps: dict[str, list[str]] | None = None,
) -> ServedForm:
    """A parsed served form, from field names and step-id -> field-names."""
    return ServedForm(
        properties=frozenset(properties or set()),
        steps=tuple(
            FormStep(id=step_id, properties=frozenset(names))
            for step_id, names in (steps or {}).items()
        ),
    )


def _declaring(*names: str) -> Entrypoint:
    """A sole entrypoint declaring exactly *names*."""
    return Entrypoint(
        name="crawler",
        config_id="clickhouse-crawler",
        is_sole=True,
        declared=frozenset(names),
    )


class TestFormShortfall:
    def test_extra_served_fields_are_not_a_failure(self) -> None:
        """A subset check: the platform may decorate the schema.

        Failing on platform-added fields buys no safety and would red the fleet
        the first time the platform grew one.
        """
        served = _served(
            {"credential-guid", "connection", "labFlag", "platform-injected"},
            {"credential": ["credential-guid"], "connection": ["connection"]},
        )

        assert (
            form_shortfall(_declaring("credential-guid", "connection"), served) is None
        )

    def test_bites_on_a_missing_declared_input(self) -> None:
        """A missing input is the signal — a stale image, or a change that never landed."""
        served = _served(
            {"credential-guid", "connection"},
            {"credential": ["credential-guid"], "connection": ["connection"]},
        )

        reason = form_shortfall(
            _declaring("credential-guid", "connection", "include-filter"), served
        )

        assert reason is not None
        assert "include-filter" in reason
        # The served set has to be in the message, or the reader cannot tell a
        # stale image from a renamed field.
        assert "credential-guid" in reason

    def test_a_respelled_field_is_not_reported_as_a_stale_image(self) -> None:
        """FND-1683: the field is present, spelled the way it was before a rename.

        The tenant serves a form frozen at install time by an unmanaged
        ConfigMap, and its pod is never asked — so "the tenant runs an older
        image" points the reader at a rollout that is entirely current. This
        is the exact shape that cost days: `extraction_method` served where
        `extraction-method` is declared, surviving the full wait window.
        """
        served = _served(
            {"extraction_method", "connection"},
            {"credential": ["extraction_method"], "connection": ["connection"]},
        )

        reason = form_shortfall(_declaring("extraction-method", "connection"), served)

        assert reason is not None
        # Both spellings, so the reader sees a rename rather than an absence.
        assert (
            "'extraction-method' is declared while 'extraction_method' is served"
            in reason
        )
        assert "spelled the way this contract spelled it BEFORE a rename" in reason
        assert "not missing at all" in reason
        # Name the real cause and the one-line way to confirm it.
        assert "FND-1683" in reason
        assert "GET /workflows/v1/configmap/" in reason
        # And do NOT send the reader to the image.
        assert "older image" not in reason

    def test_a_mix_of_respelled_and_absent_names_both_shapes(self) -> None:
        """One respelled field must not launder a genuinely undelivered one.

        A form can carry both at once, and they have opposite causes. Saying
        "not missing at all" because one name had a separator twin would deny
        the field that really never arrived, and send nobody to look for it.
        """
        served = _served(
            {"extraction_method", "connection"},
            {"credential": ["extraction_method"], "connection": ["connection"]},
        )

        reason = form_shortfall(
            _declaring("extraction-method", "connection", "include-filter"), served
        )

        assert reason is not None
        # The respelled one is named as respelled...
        assert (
            "'extraction-method' is declared while 'extraction_method' is served"
            in reason
        )
        assert "not missing but respelled" in reason
        # ...and the absent one is still called absent, with its own cause.
        assert "'include-filter', though, is absent outright" in reason
        assert "older image" in reason
        # The blanket claim must NOT appear when something really is missing.
        assert "not missing at all" not in reason
        # The frozen-copy pointer is still worth carrying in the mixed case.
        assert "FND-1683" in reason

    def test_a_genuinely_absent_field_still_names_both_causes(self) -> None:
        """No respelling twin: the old wording stands, plus the frozen-copy pointer."""
        served = _served(
            {"connection"},
            {"connection": ["connection"]},
        )

        reason = form_shortfall(_declaring("include-filter", "connection"), served)

        assert reason is not None
        assert "include-filter" in reason
        assert "older image" in reason
        # The frozen-copy case is still worth naming — it is invisible otherwise.
        assert "FND-1683" in reason

    def test_respelling_detection_ignores_a_field_served_under_its_own_name(
        self,
    ) -> None:
        """A twin must actually differ, or every match would report itself."""
        served = _served(
            {"extraction-method"},
            {"credential": ["extraction-method"]},
        )

        # 'connection' is absent outright; 'extraction-method' is served as-is.
        reason = form_shortfall(_declaring("extraction-method", "connection"), served)

        assert reason is not None
        assert "is declared while" not in reason
        assert "older image" in reason

    def test_a_contract_declaring_nothing_is_reported(self) -> None:
        """Zero declared inputs makes the check vacuous, so it must not pass."""
        reason = form_shortfall(_declaring(), _served({"anything"}))

        assert reason is not None
        assert "declares no inputs" in reason


class TestForeignForm:
    """FND-1680: `metadata.name` is a rewrite, not an identity.

    An earlier revision asserted `served_name == card.id` and failed all three
    mysql legs on a healthy app: it asked for `atlan-mysql` and the response
    carried `metadata.name: 'mysql'`. Both are right. Heracles resolves the
    marketplace app id to the configmap name *before* proxying, so the pod
    never saw `atlan-mysql` — while metabase's response carried
    `metadata.name: 'atlan-metabase'`, because there the app id reached the pod
    unrewritten and hit its default-entrypoint fallback.

    Two real payloads, two different rules, one field. So this speaks up only
    about a name it can attribute to one of THIS repo's committed entry points,
    and says nothing about a value produced by somebody else's rewrite.
    """

    @staticmethod
    def _bundle() -> list[Entrypoint]:
        return [
            _ep("crawler", "clickhouse-crawler"),
            _ep("miner", "clickhouse-miner"),
        ]

    def test_another_entrypoints_form_is_reported(self) -> None:
        """The failure the old assertion was actually reaching for."""
        siblings = self._bundle()

        reason = foreign_form(siblings[0], siblings, "clickhouse-miner")

        assert reason is not None
        assert "another entry point's form" in reason
        assert "'miner'" in reason

    def test_the_heracles_rewrite_is_not_a_failure(self) -> None:
        """The exact mysql shape: asked `atlan-mysql`, served `mysql`."""
        sole = [_ep("mysql", "mysql", is_sole=True)]

        assert foreign_form(sole[0], sole, "mysql") is None

    def test_an_unrewritten_app_id_is_not_a_failure(self) -> None:
        """The exact metabase shape: asked `atlan-metabase`, served the same."""
        sole = [_ep("metabase", "metabase", is_sole=True)]

        assert foreign_form(sole[0], sole, "atlan-metabase") is None

    def test_an_unattributable_name_says_nothing(self) -> None:
        """Silence, not a guess. Content is what covers this case.

        A name belonging to no declared entry point could be a rewrite, an
        alias, or a genuine fault, and this module cannot tell which without
        re-implementing Heracles. `form_shortfall` checks what the payload
        CONTAINS, which is immune to every rename in the chain.
        """
        siblings = self._bundle()

        assert foreign_form(siblings[0], siblings, "something-else") is None
        assert foreign_form(siblings[0], siblings, "") is None
        assert foreign_form(siblings[0], siblings, None) is None

    def test_its_own_config_id_is_never_foreign(self) -> None:
        siblings = self._bundle()

        assert foreign_form(siblings[0], siblings, "clickhouse-crawler") is None


class TestBlankFormDetection:
    """FND-1680: a 200 does not mean a user sees a form.

    The metabase setup page answered 200 for ``atlan-metabase`` and rendered
    blank. Its ``data.config`` was the app's ``artifact_schemas.json`` —
    ``{"version": 1, "schemas": {...}}`` — because the pod ran an SDK without
    the artifact-schemas exclusion and served the declaration file as the form.
    Every status-code assertion in the check passed.

    These pin the four ways a served payload fails to become a rendered form,
    each with its own diagnosis, because "the page is blank" has more than one
    cause and a single message for all of them sends the reader the wrong way.
    """

    def test_the_metabase_payload_is_reported_as_not_a_form(self) -> None:
        """The exact live payload, verbatim from the tenant."""
        body = _configmap_response(
            {
                "version": 1,
                "schemas": {"residual_failures": {"format": "ndjson", "fields": []}},
            },
            "atlan-metabase",
        )

        reason = form_shortfall(
            _declaring("credential-guid", "connection"), served_form(body)
        )

        assert reason is not None
        assert "is not a setup form" in reason
        assert "renders blank" in reason
        # Name the cause, or the reader chases a stale image that is not the problem.
        assert "artifact_schemas.json" in reason

    def test_fields_without_steps_are_reported(self) -> None:
        """A schema with fields and no panels draws nothing at all."""
        served = _served({"credential-guid", "connection"})

        reason = form_shortfall(_declaring("credential-guid", "connection"), served)

        assert reason is not None
        assert "no 'steps'" in reason
        assert "renders blank" in reason

    def test_a_field_no_step_names_is_reported(self) -> None:
        """Served but never drawn — invisible to the user filling the form in.

        This is the gap a properties-only check cannot see: every declared
        input is present in the schema, and one of them still never appears
        on screen.
        """
        served = _served(
            {"credential-guid", "connection", "include-filter"},
            {"credential": ["credential-guid"], "connection": ["connection"]},
        )

        reason = form_shortfall(
            _declaring("credential-guid", "connection", "include-filter"), served
        )

        assert reason is not None
        assert "include-filter" in reason
        assert "named by no step" in reason
        # The panels that DO exist, so the reader can see where it should have been.
        assert "credential" in reason

    def test_a_fully_rendered_form_passes(self) -> None:
        """Every declared field defined AND drawn is the only passing shape."""
        served = _served(
            {"extraction-method", "credential-guid", "connection"},
            {
                "credential": ["extraction-method", "credential-guid"],
                "connection": ["connection"],
            },
        )

        assert (
            form_shortfall(
                _declaring("extraction-method", "credential-guid", "connection"), served
            )
            is None
        )

    def test_the_causes_are_reported_in_cause_order(self) -> None:
        """A payload that is not a form must not be reported as a stale image.

        Both faults are true of the metabase payload — it is not a form, AND
        every declared field is missing from it. Reporting the second sends the
        reader to look for an image bump that would never have fixed it.
        """
        body = _configmap_response({"version": 1, "schemas": {}}, "atlan-metabase")

        reason = form_shortfall(_declaring("connection"), served_form(body))

        assert reason is not None
        assert "is not a setup form" in reason
        assert "older image" not in reason


# ---------------------------------------------------------------------------
# locate_cards — the bug that makes a wrong answer look plausible
# ---------------------------------------------------------------------------


class TestLocateCards:
    def test_entrypoint_alone_is_not_app_scoped(self) -> None:
        """Every connector's crawler card carries ``entrypoint: "crawler"``.

        Filtering on ``entrypoint`` alone matched a dozen unrelated apps when
        the prototype tried it, and the count was plausible enough to look like
        success. The match must AND with the app name.
        """
        # Ours FIRST, foreign cards after. Ordering is load-bearing: the cards
        # are collapsed into a dict keyed by entrypoint, so last-wins. With ours
        # last, a name-blind match would still happen to land on the right card
        # and this test would pass while asserting nothing.
        catalog = [_card_payload("clickhouse-crawler", name="clickhouse")]
        catalog += [
            _card_payload(f"{source}-crawler", name=source)
            for source in (
                "mssql",
                "bigquery",
                "snowflake",
                "postgres",
                "redshift",
                "databricks",
            )
        ]

        cards, reason = locate_cards(_id("clickhouse"), _eps("crawler"), catalog)

        assert reason is None
        assert set(cards) == {"crawler"}
        assert cards["crawler"].id == "clickhouse-crawler"

    def test_reports_an_app_absent_from_the_catalog(self) -> None:
        catalog = [_card_payload("mssql-crawler", name="mssql")]

        cards, reason = locate_cards(_id("clickhouse"), _eps("crawler"), catalog)

        assert cards == {}
        assert reason is not None
        assert "not installed on this tenant" in reason
        # The catalog size proves the read worked, which distinguishes "not
        # installed" from "token cannot read the catalog".
        assert "1 apps" in reason
        # And the names it DID carry, so a reader can confirm the absence from
        # the failure instead of from a follow-up investigation.
        assert "'mssql'" in reason

    def test_reports_an_entrypoint_with_no_card(self) -> None:
        """An entrypoint with no card has no setup page at all."""
        catalog = [_card_payload("clickhouse-crawler", name="clickhouse")]

        cards, reason = locate_cards(
            _id("clickhouse"), _eps("crawler", "miner"), catalog
        )

        assert set(cards) == {"crawler"}
        assert reason is not None
        assert "miner" in reason

    def test_a_sole_contract_card_keys_under_its_config_id(self) -> None:
        """No empty-string key anywhere, and the card matches by count.

        The card's own `entrypoint` takes no part in the match — there is one
        card and one form, so there is nothing to choose between.
        """
        catalog = [_card_payload("mysql", name="mysql", entrypoint="")]

        cards, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is None
        assert cards["mysql"].id == "mysql"


class TestAppIdentity:
    """FND-1680: the catalog is not consistent about which name a card carries.

    One live tenant, one run: openapi and metabase were listed under their wire
    ``name``, mysql under its ``display_name`` (``MySQL Assets``). A locator
    keyed on either field alone reports a healthy, installed app as absent —
    the most misleading message this check can emit — so it accepts both.
    """

    def test_locates_the_card_the_live_run_could_not(self, tmp_path: Path) -> None:
        """The exact mysql shape the fleet's first run failed on."""
        (tmp_path / "atlan.yaml").write_text(
            "name: mysql\ndisplay_name: MySQL Assets\n"
        )
        identity = read_app_identity(tmp_path)
        catalog = [_card_payload("atlan-mysql", name="MySQL Assets", entrypoint="")]

        cards, reason = locate_cards(identity, _sole("mysql"), catalog)

        assert reason is None
        assert cards["mysql"].id == "atlan-mysql"

    def test_the_wire_name_still_locates_it(self) -> None:
        """openapi and metabase matched on `name`, and must keep doing so."""
        catalog = [_card_payload("atlan-openapi", name="openapi", entrypoint="")]

        cards, reason = locate_cards(
            _id("openapi", "openapi spec loader"), _sole("openapi"), catalog
        )

        assert reason is None
        assert cards["openapi"].id == "atlan-openapi"

    def test_an_undeclared_display_name_yields_one_label(self, tmp_path: Path) -> None:
        (tmp_path / "atlan.yaml").write_text("name: openapi\n")

        assert read_app_identity(tmp_path).labels == ("openapi",)

    def test_a_display_name_equal_to_the_name_is_not_doubled(self) -> None:
        """Deduplicated, so a message never reads `['mysql', 'mysql']`."""
        assert _id("mysql", "mysql").labels == ("mysql",)

    def test_the_display_name_is_case_folded_too(self, tmp_path: Path) -> None:
        """Both sides normalised, or `MySQL Assets` never matches itself."""
        (tmp_path / "atlan.yaml").write_text(
            "name: mysql\ndisplay_name: MySQL Assets\n"
        )
        identity = read_app_identity(tmp_path)

        assert identity.labels == ("mysql", "mysql assets")
        assert identity.matches(Card(id="x", name="  MySQL Assets  "))

    def test_a_genuinely_different_app_is_still_not_matched(self) -> None:
        """Widening the locator must not make it match neighbours."""
        identity = _id("mysql", "mysql assets")

        assert not identity.matches(Card(id="x", name="mssql"))
        assert not identity.matches(Card(id="x", name="mysql assets extra"))


class TestCatalogEvidence:
    """FND-1680: a card lookup that finds nothing has to say what it DID find.

    The first fleet-wide run reported ``no marketplace card has name='mysql'.
    The tenant listed 139 apps`` and then waited out the full reconcile poll —
    on a tenant the preceding step had already proven was running the app at
    the version under test. Two very different faults produce that line: the
    app really is absent, or ``name`` is not the field carrying it. The message
    named neither a single card nor a single field, so the log could not
    distinguish them and the next step was a manual catalog read.

    Nothing here changes what is matched. Deciding to match a different field
    needs the evidence these tests make the failure carry, and inventing a
    fallback field before seeing it would be the soften-the-check move this
    issue explicitly rules out.
    """

    def test_names_the_field_that_actually_carries_the_app_name(self) -> None:
        """A card matching on `id` says so, and contradicts "not installed"."""
        catalog = [
            _card_payload("mysql", name="MySQL Assets", entrypoint="crawler"),
            _card_payload("mssql-crawler", name="mssql"),
        ]

        _, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is not None
        assert "reading the wrong field" in reason
        assert "id='mysql'" in reason
        assert "name='MySQL Assets'" in reason
        assert "entrypoint='crawler'" in reason
        # The wrong conclusion must NOT also be offered alongside the right one.
        assert "not installed on this tenant" not in reason

    def test_an_entrypoint_field_match_is_reported_too(self) -> None:
        catalog = [
            _card_payload("atlan-mysql", name="MySQL Assets", entrypoint="mysql")
        ]

        _, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is not None
        assert "reading the wrong field" in reason
        assert "entrypoint='mysql'" in reason

    def test_a_decorated_identity_is_shown_rather_than_hidden_in_a_slice(
        self,
    ) -> None:
        """A near-miss card beats an alphabetical sample that may not reach it.

        The catalog runs to ~140 cards, so a bounded sorted sample has roughly
        a one-in-seven chance of containing the card that explains the miss.
        A substring hit is reported directly instead.
        """
        catalog = [
            _card_payload(f"app-{index:03d}-crawler", name=f"app-{index:03d}")
            for index in range(139)
        ]
        catalog.append(
            _card_payload(
                "atlan-mysql-crawler", name="Atlan MySQL", entrypoint="crawler"
            )
        )

        _, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is not None
        assert "as a substring" in reason
        assert "id='atlan-mysql-crawler'" in reason
        assert "name='Atlan MySQL'" in reason
        # The weaker conclusions must not be offered alongside it.
        assert "not installed on this tenant" not in reason
        assert "reading the wrong field" not in reason

    def test_a_genuine_absence_still_reads_as_not_installed(self) -> None:
        catalog = [
            _card_payload(f"app-{index}-crawler", name=f"app-{index}")
            for index in range(3)
        ]

        _, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is not None
        assert "not installed on this tenant" in reason
        assert "'app-0'" in reason

    def test_the_name_sample_is_bounded(self) -> None:
        """~140 cards is the live scale; the whole list would bury the finding.

        Bounded and *sorted*, so the sample is the same slice on every run
        rather than whatever order the catalog happened to serve.
        """
        catalog = [
            _card_payload(f"app-{index:03d}-crawler", name=f"app-{index:03d}")
            for index in range(139)
        ]

        _, reason = locate_cards(_id("mysql"), _sole("mysql"), catalog)

        assert reason is not None
        assert "139 apps" in reason
        assert "20 of 139" in reason
        assert "'app-000'" in reason
        assert "'app-019'" in reason
        assert "'app-020'" not in reason

    def test_the_evidence_survives_the_catalog_poll(self, tmp_path: Path) -> None:
        """`_await_cards` re-reads the catalog, and the sample must not vanish.

        The lookup consumed the payload list twice — once to filter, once to
        describe — so a streamed generator would leave the diagnostic with an
        exhausted iterator and an empty sample on exactly the failing path.
        """
        _write_flat(tmp_path)
        routes = _FakeRoutes([[_card_payload("mysql", name="MySQL Assets")]], {})

        with pytest.raises(SetupRouteError) as excinfo:
            verify(tmp_path, routes, wait_seconds=0)

        message = str(excinfo.value)
        assert "id='mysql'" in message
        assert "reading the wrong field" in message
        assert "Waited 0s" in message


# ---------------------------------------------------------------------------
# served_form — the one-level nesting difference, and both rendered parts
# ---------------------------------------------------------------------------


class TestServedForm:
    def test_unwraps_the_json_string_config(self) -> None:
        response = _configmap_response(
            {"properties": {"credential-guid": {}, "connection": {}}}
        )

        assert served_form(response).properties == frozenset(
            {"credential-guid", "connection"}
        )

    def test_reads_the_steps_the_wizard_draws_from(self) -> None:
        """The real mysql shape: step ids and the fields each panel carries."""
        response = _configmap_response(
            {
                "properties": {
                    "extraction-method": {},
                    "credential-guid": {},
                    "connection": {},
                },
                "steps": [
                    {
                        "title": "Credential",
                        "id": "credential",
                        "properties": ["extraction-method", "credential-guid"],
                    },
                    {
                        "title": "Connection",
                        "id": "connection",
                        "properties": ["connection"],
                    },
                ],
            }
        )

        form = served_form(response)

        assert [step.id for step in form.steps] == ["credential", "connection"]
        assert form.rendered == frozenset(
            {"extraction-method", "credential-guid", "connection"}
        )

    def test_rendered_is_the_union_over_steps_not_over_properties(self) -> None:
        """The whole point: a defined-but-undrawn field is not rendered."""
        response = _configmap_response(
            {
                "properties": {"connection": {}, "orphan": {}},
                "steps": [{"id": "connection", "properties": ["connection"]}],
            }
        )

        form = served_form(response)

        assert form.properties == frozenset({"connection", "orphan"})
        assert form.rendered == frozenset({"connection"})

    def test_a_form_with_no_steps_renders_nothing(self) -> None:
        """`rendered` must be empty, not raise, when there are no panels."""
        form = served_form(_configmap_response({"properties": {"connection": {}}}))

        assert form.steps == ()
        assert form.rendered == frozenset()

    def test_malformed_steps_are_skipped_not_fatal(self) -> None:
        """A junk entry is dropped; the good panels still report.

        Degrading here rather than raising is what lets `form_shortfall` report
        the shortfall WITH the evidence instead of the parser crashing on it.
        """
        response = _configmap_response(
            {
                "properties": {"connection": {}},
                "steps": [
                    "not-a-step",
                    {"id": "connection", "properties": ["connection"]},
                    {"id": "broken", "properties": "not-a-list"},
                ],
            }
        )

        form = served_form(response)

        assert [step.id for step in form.steps] == ["connection", "broken"]
        assert form.rendered == frozenset({"connection"})

    def test_a_step_with_no_id_gets_a_positional_label(self) -> None:
        """Messages name the panel, so an id-less step still needs a label."""
        response = _configmap_response(
            {"properties": {"a": {}}, "steps": [{"properties": ["a"]}]}
        )

        assert served_form(response).steps[0].id == "<step 0>"

    def test_rejects_a_non_string_config(self) -> None:
        """A nested object instead of a string means the shape changed.

        Silently coping would make the subset check read an empty served set
        and report every declared input as missing.
        """
        response = _configmap_response({"properties": {}})
        response["data"] = {"config": {"properties": {}}}

        with pytest.raises(SetupRouteError, match=r"no string data\.config"):
            served_form(response)

    def test_rejects_a_response_with_no_data(self) -> None:
        with pytest.raises(SetupRouteError, match="no 'data' object"):
            served_form({"metadata": {"name": "x"}})

    def test_rejects_unparseable_config(self) -> None:
        response = _configmap_response({"properties": {}})
        response["data"] = {"config": "{not json"}

        with pytest.raises(SetupRouteError, match="not valid JSON"):
            served_form(response)

    def test_a_schema_with_no_properties_serves_nothing(self) -> None:
        """Empty, not an error — ``form_shortfall`` is what reports the gap."""
        assert served_form(_configmap_response({"steps": []})).properties == frozenset()


class TestDeclaredInputs:
    def test_reads_only_config_properties(self) -> None:
        """``steps`` and ``anyOf`` are the wizard and the visibility rules."""
        assert declared_inputs(_workflow_config()) == frozenset(
            {"extraction-method", "credential-guid", "connection"}
        )

    def test_a_config_less_payload_declares_nothing(self) -> None:
        assert declared_inputs({"id": "x"}) == frozenset()


# ---------------------------------------------------------------------------
# Entrypoint dataclass
# ---------------------------------------------------------------------------


def test_entrypoint_defaults_are_inert() -> None:
    """A bare Entrypoint declares nothing and names no source."""
    entrypoint = Entrypoint(name="crawler", config_id="clickhouse-crawler")

    assert entrypoint.declared == frozenset()
    assert entrypoint.source is None
