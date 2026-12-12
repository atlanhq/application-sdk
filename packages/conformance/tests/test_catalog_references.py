"""Catalog tests: suppression licences and canonical references.

Split from ``test_catalog.py`` to keep each module under the line limit.
"""

from __future__ import annotations

import re
from pathlib import Path

import conformance
from conformance.suite.schema import load_catalog
from conformance.suite.schema.disposition import RuleScope


def test_rules_citing_a_suppression_as_compliant_license_it() -> None:
    """A rule whose compliant example IS a suppression must say so in ``terminal_state``.

    ``canonical_reference`` answers "what does correct look like here". When
    that answer is an inline ``ignore[<ID>]``, the rule is stating that a
    justified directive is the end state — but only ``terminal_state`` licenses
    one. A remediation lane reads ``terminal_state``, finds nothing, strips the
    directive and either re-opens settled work every cycle or applies a default
    edit the reference app deliberately rejected.

    E020 was exactly this: its reference named seven justified suppressions in
    ``atlan-metabase-app`` as the compliant example while declaring no
    ``terminal_state`` (FND-2547).
    """
    # Only a suppression of the rule's OWN id is a carve-out that needs a
    # licence. A directive for a different rule is just a site the reference
    # happens to show — F020 (directive hygiene) cites well-formed
    # ``ignore[P028]`` directives precisely as its compliant shape, and that says nothing
    # about when F020 itself may be suppressed.
    cites_suppression = re.compile(r"ignore\[([A-Z]\d+)\]")
    unlicensed = [
        r.id
        for r in load_catalog()
        if r.canonical_reference
        and r.id in cites_suppression.findall(r.canonical_reference)
        and not r.terminal_state
    ]
    assert not unlicensed, (
        "these rules name an inline suppression as their compliant example but "
        "declare no terminal_state to license it, so a remediation run cannot "
        f"tell a deliberate carve-out from an unfixed violation: {unlicensed}"
    )


#: The only repos a canonical reference may name.  Three maintained reference
#: apps (``docs/agents/canonical-apps.md``) plus the SDK itself for rules about
#: SDK-owned surfaces.  ``atlan-hello-world-app`` is deliberately absent: it is
#: the scaffold, too minimal to be what a fix is mirrored from (owner decision,
#: FND-2477).  An arbitrary connector is excluded on purpose: at any time some
#: are mid-migration and some carry patterns the SDK has deprecated, so copying
#: from one reproduces the fleet's median staleness.
_REFERENCE_REPOS = (
    "atlan-openapi-app",
    "atlan-mysql-app",
    "atlan-metabase-app",
    "application_sdk",
)

#: A reference has to point at something a reader can open.  Any of these is
#: evidence the value names a file or directory rather than describing one: a
#: slash-separated path (``app/handler.py``, ``tests/unit/``, ``contract/PklProject``),
#: a bare filename with a known extension, or one of the extensionless files a
#: repo root carries.  The bar is deliberately low — it only rules out prose.
_PATH_SHAPED = re.compile(
    r"(?:[\w.\-]+/[\w.\-]*)"
    r"|(?:\b[\w\-]+\.(?:py|pkl|ya?ml|json|toml|sql|lock|cfg|txt)\b)"
    r"|(?:\bDockerfile\b)"
    r"|(?:\.gitignore\b)"
)


def test_app_facing_rules_name_a_canonical_reference() -> None:
    """Every rule an app engineer can act on says what correct looks like.

    ``app``- and ``both``-scoped rules are the ones that reach a consumer repo.
    For those, "where is a version of this that is already right?" is the
    question the finding text cannot answer and the one that decides whether a
    fix converges or churns — so it is answered per rule, from a file in a
    maintained reference app, not left to whoever picks the finding up.
    """
    missing = [
        r.id
        for r in load_catalog()
        if r.scope in (RuleScope.APP, RuleScope.BOTH) and not r.canonical_reference
    ]
    assert not missing, (
        "app-facing rules with no canonical_reference — name a file in one of "
        f"{list(_REFERENCE_REPOS)} that already has the compliant shape: {missing}"
    )


def test_canonical_references_name_something_checkable() -> None:
    """A canonical reference has to be verifiable.

    Free-text encouragement is worse than nothing here, because it gets trusted.
    Require both a maintained reference repo *and* a path-shaped token, so a
    reader can open the file rather than infer which one was meant — a bare
    ``"atlan-mysql-app does this right"`` passes a substring check while
    answering nothing.
    """
    vague = [
        r.id
        for r in load_catalog()
        if r.canonical_reference
        and not (
            any(repo in r.canonical_reference for repo in _REFERENCE_REPOS)
            and _PATH_SHAPED.search(r.canonical_reference)
        )
    ]
    assert not vague, (
        f"canonical_reference must name a reference repo AND a concrete path: {vague}"
    )


#: The maintained reference apps alone — ``_REFERENCE_REPOS`` minus the SDK.
_REFERENCE_APPS = tuple(repo for repo in _REFERENCE_REPOS if repo != "application_sdk")

#: Auto-fixable rules allowed an SDK-only reference, each with the reason no
#: reference app can supply one. An entry is a claim about all three apps, so
#: it must be re-checked (and removed) the moment an app gains a real site.
_SDK_ONLY_REFERENCE_EXEMPT = {
    "E008": (
        "no reference app has an `except ImportError` in the code E008 scans "
        "(app/, main.py — tests/ is excluded); verified FND-2702"
    ),
    "P057": (
        "no reference app overrides close() on a BaseClient subclass and chains to "
        "super(); atlan-metabase-app's MetabaseApiClient.close() is the violation "
        "the rule was written for, so the SDK's BaseClient.close() is the only "
        "compliant shape to cite (FND-3778)"
    ),
}

#: A positive citation: a reference-app name immediately followed by a path in
#: it (``atlan-mysql-app app/handler.py``, ``atlan-openapi-app pyproject.toml``).
#: A bare mention does not count — T025 once named all three apps only to say
#: none of them has the shape, and a substring check accepted that.
_POSITIVE_APP_CITATION = re.compile(
    r"(?:" + "|".join(re.escape(app) for app in _REFERENCE_APPS) + r")\s+"
    r"(?:[\w.\-]+/[\w.\-/]*"
    r"|[\w.\-]+\.(?:py|pkl|ya?ml|json|toml|sql|lock|cfg|txt|md)\b"
    r"|Dockerfile\b|\.gitignore\b)"
)


def test_autofixable_app_facing_rules_cite_a_reference_app() -> None:
    """An auto-fixable rule's fix is mirrored from an app, so it must cite one.

    ``test_canonical_references_name_something_checkable`` accepts
    ``application_sdk`` as a reference repo, which is right for a rule whose fix
    is an SDK seam — but an auto-fixable rule is applied by the remediation lane
    by mirroring how a reference app already does it, and an SDK-only reference
    gives the lane nothing to mirror. L012 and P003 both passed the substring
    check this way while citing no app at all (FND-2702). The citation must be
    positive — an app name followed by a path in it — so naming the apps as
    counter-examples does not satisfy it.
    """
    uncited = [
        r.id
        for r in load_catalog()
        if r.autofixable
        and r.scope in (RuleScope.APP, RuleScope.BOTH)
        and r.canonical_reference
        and not _POSITIVE_APP_CITATION.search(r.canonical_reference)
        and r.id not in _SDK_ONLY_REFERENCE_EXEMPT
    ]
    assert not uncited, (
        "auto-fixable app-facing rules whose canonical_reference cites no file "
        f"in a reference app — cite one in {list(_REFERENCE_APPS)}: {uncited}"
    )
    catalog = {r.id: r for r in load_catalog()}
    stale = [
        rule_id
        for rule_id in _SDK_ONLY_REFERENCE_EXEMPT
        if rule_id not in catalog
        or not catalog[rule_id].autofixable
        or _POSITIVE_APP_CITATION.search(catalog[rule_id].canonical_reference)
    ]
    assert not stale, (
        f"_SDK_ONLY_REFERENCE_EXEMPT entries no longer needed — remove them: {stale}"
    )


#: A count of things inside a reference app ("eleven leaves", "seven such
#: sites", "five modules"). The apps change weekly and nothing re-counts, so a
#: number in a reference is a claim that silently goes false — E012's said
#: "six leaves" while the app had eleven. Describe the shape, not the tally.
_HARD_CODED_COUNT = re.compile(
    r"\b(?:two|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
    r"fourteen|fifteen|sixteen|twenty|\d{1,3})\b(?:\s+\w+){0,2}\s+"
    r"(?:leaves|sites|modules|templates|tests|scenarios|checks|classes|"
    r"subclasses|entries|widgets|files|shims|keys|fields|categories|steps|"
    r"nodes|types|directives|calls|records|findings|entrypoints|suites|jobs)\b",
    re.IGNORECASE,
)


def test_canonical_references_do_not_hard_code_counts() -> None:
    """A reference describes a shape; it must not assert how many of it exist."""
    counted = {
        r.id: m.group(0)
        for r in load_catalog()
        if r.canonical_reference
        and (m := _HARD_CODED_COUNT.search(r.canonical_reference))
    }
    assert not counted, (
        "canonical_reference hard-codes a count that will drift as the app "
        f"changes — describe the shape instead: {counted}"
    )


def test_positive_app_citation_pattern() -> None:
    """A citation needs a path after the app name; a bare mention is not one."""
    assert _POSITIVE_APP_CITATION.search("atlan-mysql-app app/handler.py — …")
    assert _POSITIVE_APP_CITATION.search("atlan-openapi-app pyproject.toml — …")
    assert _POSITIVE_APP_CITATION.search("atlan-metabase-app Dockerfile — …")
    assert not _POSITIVE_APP_CITATION.search(
        "atlan-openapi-app, atlan-mysql-app and atlan-metabase-app each emit …"
    )
    assert not _POSITIVE_APP_CITATION.search("none of the three reference apps")


def test_hard_coded_count_pattern() -> None:
    """The guard fires on real tallies and ignores the reference-app count."""
    assert _HARD_CODED_COUNT.search("app/failures.py — eleven leaves, each …")
    assert _HARD_CODED_COUNT.search("Seven such sites exist across app/extracts/")
    assert _HARD_CODED_COUNT.search("the 15 categorical leaves")
    assert not _HARD_CODED_COUNT.search("none of the three reference apps")
    assert not _HARD_CODED_COUNT.search("every leaf subclasses an SDK category")


def test_canonical_references_never_name_the_scaffold() -> None:
    """``atlan-hello-world-app`` is not a reference app (FND-2477).

    The path check above cannot catch it: a reference naming hello-world *and*
    one of the three apps passes the substring match. Guidance that sends the
    lane to the scaffold is the same defect wherever the lane reads it — every
    prose field of the rule, and the remediation programs (T010's pointer lived
    in ``areas/tests.prose.md`` as well as in the rule).
    """
    scaffold = "atlan-hello-world-app"
    offenders = [
        r.id
        for r in load_catalog()
        if any(
            scaffold in (text or "")
            for text in (
                r.canonical_reference,
                r.full_description,
                r.rationale,
                r.rule_interactions,
                r.terminal_state,
            )
        )
    ]
    programs = Path(conformance.__file__).parent / "programs"
    offenders += [
        str(path.relative_to(programs))
        for path in sorted(programs.rglob("*.prose.md"))
        if scaffold in path.read_text(encoding="utf-8")
    ]
    assert not offenders, (
        f"rules / programs that point at {scaffold}, which is not a reference "
        f"app: {offenders}"
    )


#: A ``canonical_reference`` that presents an inline suppression as the
#: compliant shape ("… carries an inline ignore[D003] saying …").
_REFERENCE_IS_A_SUPPRESSION = re.compile(
    r"carr(?:y|ies|ied)\s+an\s+inline\s+(?:`?#?\s*conformance:\s*)?ignore\[",
    re.IGNORECASE,
)


def test_reference_that_is_a_suppression_declares_a_terminal_state() -> None:
    """If the compliant example IS a suppression, the rule must say so in the field.

    A ``canonical_reference`` reading "… carries an inline ignore[X] explaining
    why …" tells a reader that the directive is the end state. But the field
    that a remediation lane actually consults for that is ``terminal_state``,
    and when it is empty the lane sees a rule with findings and no declared
    resting point — so it re-opens settled work every cycle, and a reviewer
    cannot tell a deliberate carve-out from an unfixed violation.

    Worse, prose is not load-bearing: the app that hosted the suppression can
    delete it the moment the checker improves, and the reference then describes
    a file state that no longer exists. D003 and S002 both hit this — D003's
    reference described an ``ignore[D003]`` on ``aiomysql`` that the dialect-
    string checker made unnecessary, and S002's described two directives an app
    removed once the missing seam was reported.

    So: cite a suppression as the compliant shape only alongside a
    ``terminal_state`` that states the condition under which it is correct.
    Better still, point the reference at code that needs no suppression.
    """
    offenders = [
        r.id
        for r in load_catalog()
        if r.canonical_reference
        and _REFERENCE_IS_A_SUPPRESSION.search(r.canonical_reference)
        and not r.terminal_state
    ]
    assert not offenders, (
        "canonical_reference presents an inline suppression as the compliant "
        f"shape but no terminal_state says when that is correct: {offenders} — "
        "either declare terminal_state, or point the reference at code that "
        "needs no suppression"
    )


def test_reference_suppression_pattern_does_not_over_match() -> None:
    """The guard must fire on the real shape and not on a passing mention."""
    assert _REFERENCE_IS_A_SUPPRESSION.search(
        "atlan-mysql-app pyproject.toml — aiomysql ... carries an inline "
        "ignore[D003] saying SQLAlchemy loads it dynamically"
    )
    assert _REFERENCE_IS_A_SUPPRESSION.search(
        "the two os.environ writes carry an inline ignore[S002] explaining that"
    )
    # A reference that merely says no suppression is needed must not trip it.
    assert not _REFERENCE_IS_A_SUPPRESSION.search(
        "app/handler.py preflight_check returns a typed row, which the rule "
        "detects — no suppression needed"
    )
    assert not _REFERENCE_IS_A_SUPPRESSION.search(
        "aiomysql is declared with no Python import and carries no suppression"
    )


def test_canonical_references_are_not_shared() -> None:
    """No two rules may point at the same place.

    A reference reused verbatim across a family is a description of the family,
    not of the rule — nine contract rules once shared one line naming the whole
    generated tree, which cannot tell a reader which of the nine they tripped.
    Uniqueness is the cheapest available proof that each was read from the file
    it names.
    """
    seen: dict[str, list[str]] = {}
    for rule in load_catalog():
        if rule.canonical_reference:
            seen.setdefault(rule.canonical_reference, []).append(rule.id)
    shared = {ref: ids for ref, ids in seen.items() if len(ids) > 1}
    assert not shared, (
        "canonical_reference is shared by several rules, so it is too coarse to "
        f"have been read from either: { {ref[:60]: ids for ref, ids in shared.items()} }"
    )
