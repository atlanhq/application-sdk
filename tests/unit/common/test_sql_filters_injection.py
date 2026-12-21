"""SQL injection deny-list — covers raw-dict helper paths (BLDX-518).

The Pydantic-validated paths (``ExtractionInput`` / ``ExtractionTaskInput``)
are covered by ``tests/unit/templates/test_extraction_input_filters.py``.
This file pins the helper-level enforcement: ``prepare_query``,
``prepare_filters``, and ``get_database_names`` all run untyped
``workflow_args`` dicts through the same deny-list before any SQL
template substitution.

Why this matters: connector apps call these helpers directly with raw
``metadata`` payloads sourced from workflow input, which bypasses every
Pydantic guard upstream. A regression here would re-open the original
BLDX-518 vector even with the Pydantic validators in place.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from application_sdk.common.sql_filters import (
    get_database_names,
    normalize_legacy_filter_value,
    prepare_filters,
    prepare_query,
    strip_sql_block_comments,
    validate_filter_no_sql_injection,
)
from application_sdk.common.sql_filters_errors import (
    InvalidSqlFilterError,
    InvalidSqlFilterValueError,
)
from application_sdk.errors import Audience, FailureCategory

# ---------------------------------------------------------------------------
# validate_filter_no_sql_injection — the deny-list itself
# ---------------------------------------------------------------------------


class TestValidateFilterNoSqlInjection:
    @pytest.mark.parametrize(
        "value",
        [
            "prefix'injection",  # single quote
            'prefix"injection',  # double quote
            "name; DROP TABLE x",  # statement separator
            "name-- comment",  # SQL line comment
            "name/* block",  # block comment open
            "name */",  # block comment close
            "name\x00trailing",  # null byte
        ],
    )
    def test_string_with_forbidden_sequence_raises(self, value: str) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection(value)

    @pytest.mark.parametrize(
        "value",
        [
            "^prod_.*$",  # simple regex
            r"^(prod|stage)_db\.[a-z]+(\.bak)?$",  # full meta-char set
            "",  # empty
            "schema_name",  # plain identifier
        ],
    )
    def test_clean_string_passes(self, value: str) -> None:
        assert validate_filter_no_sql_injection(value) == value

    def test_dict_key_with_quote_raises(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection({"db'; DROP--": ["^public$"]})

    def test_dict_value_with_quote_raises(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection({"^db$": ["sch'; DROP--"]})

    def test_dict_value_as_string_with_quote_raises(self) -> None:
        # Some callers pass a string value instead of a list.
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection({"^db$": "sch';--"})

    def test_clean_dict_passes(self) -> None:
        v = {"^prod$": ["^analytics$", "^reporting$"]}
        assert validate_filter_no_sql_injection(v) == v

    def test_json_encoded_string_parses_and_validates(self) -> None:
        # Legacy AE payload shape: filter encoded as JSON string. Double
        # quotes belong to JSON syntax, not filter content — must pass.
        v = '{"^prod$": ["^analytics$"]}'
        assert validate_filter_no_sql_injection(v) == v

    def test_json_encoded_string_with_injected_quote_raises(self) -> None:
        # The JSON structural quotes are fine; the single quote inside
        # the actual filter value still fails.
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection('{"^prod$": ["sch\'; DROP TABLE x"]}')

    def test_brace_wrapped_non_json_falls_through_to_string_check(self) -> None:
        # Not valid JSON despite the braces — treated as raw regex; the
        # single quote in the value still trips the deny-list.
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            validate_filter_no_sql_injection("{ not really json ' }")

    def test_excessive_nested_filter_depth_raises(self) -> None:
        deeply_nested = {"a": {"b": {"c": {"d": {"e": {"f": {}}}}}}}
        with pytest.raises(ValueError, match=r"Filter nesting exceeds maximum depth"):
            validate_filter_no_sql_injection(deeply_nested)

    def test_max_nested_filter_depth_passes(self) -> None:
        at_limit = {"a": {"b": {"c": {"d": {}}}}}
        assert validate_filter_no_sql_injection(at_limit) == at_limit


# ---------------------------------------------------------------------------
# prepare_filters — string/dict inputs are gated before normalization
# ---------------------------------------------------------------------------


class TestPrepareFiltersInjectionGate:
    def test_quote_in_include_raises(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            prepare_filters("prefix'injection", "")

    def test_quote_in_exclude_raises(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            prepare_filters("", "name; DROP TABLE x")

    def test_clean_filters_pass(self) -> None:
        # ``prepare_filters`` calls ``parse_filter_input`` which JSON-decodes
        # the string, so the input must be a JSON-encoded filter map (the
        # shape AE actually emits). The deny-list runs on the parsed dict
        # contents, not the JSON syntax.
        include, exclude = prepare_filters(
            '{"^prod$": ["^analytics$"]}',
            '{"^temp$": ["^staging$"]}',
        )
        assert include
        assert exclude


# ---------------------------------------------------------------------------
# prepare_query — workflow_args dict is gated for temp-table-regex
# ---------------------------------------------------------------------------


class TestPrepareQueryInjectionGate:
    def test_quote_in_temp_table_regex_raises(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            prepare_query(
                "SELECT 1",
                {"metadata": {"temp-table-regex": "evil'; DROP TABLE--"}},
                temp_table_regex_sql="AND name NOT LIKE '{exclude_table_regex}'",
            )

    def test_quote_in_include_filter_raises(self) -> None:
        # ``prepare_query`` delegates filter validation to ``prepare_filters``;
        # the injection guard fires there.
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            prepare_query(
                "SELECT 1",
                {"metadata": {"include-filter": "name'; DROP TABLE x"}},
            )


# ---------------------------------------------------------------------------
# get_database_names — include-filter is gated before any return path
# ---------------------------------------------------------------------------


class TestGetDatabaseNamesInjectionGate:
    async def test_quote_in_include_filter_raises(self) -> None:
        sql_client = MagicMock()
        sql_client.get_results = AsyncMock()
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            await get_database_names(
                sql_client,
                {"metadata": {"include-filter": {"db'; DROP--": ["public"]}}},
                "SELECT name FROM information_schema.databases",
            )
        # SQL was never reached.
        sql_client.get_results.assert_not_called()


# ---------------------------------------------------------------------------
# normalize_legacy_filter_value — translates pre-v3 quoted-CSV to v3 regex
# alternation. Lets migration callers explicitly opt-in to the conversion
# without weakening the SAFE_FILTER_PATTERN deny-list. (HYP-1560)
# ---------------------------------------------------------------------------


class TestNormalizeLegacyFilterValue:
    @pytest.mark.parametrize(
        ("legacy", "expected"),
        [
            # Two items — the canonical migration shape this helper exists for.
            ('"PREFIX_A.","PREFIX_B."', "PREFIX_A.|PREFIX_B."),
            # Three items.
            ('"x","y","z"', "x|y|z"),
            # Single quoted item.
            ('"only"', "only"),
            # Items that look like proper regex fragments survive intact.
            ('"^foo$","^bar$"', "^foo$|^bar$"),
            # Stray empty item collapses cleanly so we don't emit an
            # alternation branch matching the empty string.
            ('"A",""', "A"),
            # A comma inside the quotes belongs to the item.
            ('"a,b","c"', "a,b|c"),
            ('"a,b"', "a,b"),
            # A trailing newline is not part of the last item.
            ('"a","b"\n', "a|b"),
        ],
    )
    def test_legacy_shape_is_rewritten(self, legacy: str, expected: str) -> None:
        assert normalize_legacy_filter_value(legacy) == expected

    @pytest.mark.parametrize(
        "value",
        [
            # Already-valid v3 single-regex values pass through unchanged.
            "^prod_.*$",
            r"^(prod|stage)_db\.[a-z]+$",
            "PREFIX_A.|PREFIX_B.",
            "schema_name",
            "",
            # Malformed legacy-ish shapes don't accidentally match.
            '"unterminated',
            'no-leading-quote"',
            '"A",unquoted',
        ],
    )
    def test_non_legacy_shape_passes_through(self, value: str) -> None:
        assert normalize_legacy_filter_value(value) == value

    def test_all_empty_items_returns_original(self) -> None:
        # A purely empty payload like ``""`` has no meaningful items to
        # promote; we return it as-is so the caller's validator surfaces
        # the SQL-unsafe quote it actually is.
        assert normalize_legacy_filter_value('""') == '""'

    @pytest.mark.parametrize(
        "legacy_with_forbidden_item",
        [
            # Items themselves carry deny-listed sequences. Even though
            # the wrapping shape is the legacy CSV, the unwrapped result
            # is still SQL-unsafe and must fail loudly rather than
            # silently round-trip through the helper.
            '"name;drop"',
            '"a--b","c"',
            '"a","b/*c"',
            '"a","b\x00c"',
        ],
    )
    def test_forbidden_item_after_unwrap_raises(
        self, legacy_with_forbidden_item: str
    ) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe sequence"):
            normalize_legacy_filter_value(legacy_with_forbidden_item)

    @pytest.mark.parametrize("value", [None, 42, ["A", "B"], {"A": "B"}])
    def test_non_string_input_passes_through(self, value: object) -> None:
        # The helper is string-typed but defensively returns non-strings
        # untouched so a caller threading dicts through doesn't blow up
        # before reaching its own type guard.
        assert normalize_legacy_filter_value(value) is value  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Raw-dict entry points must auto-normalise the legacy quoted-CSV shape
# before the deny-list runs (HYP-1560). These callers bypass the typed
# ``ExtractionInput`` BeforeValidator, so they each need their own
# normalise-then-validate sequence to keep migrated workflow specs from
# tripping the v3.13 SDK's stricter pattern.
# ---------------------------------------------------------------------------


class TestRawEntryPointLegacyNormalisation:
    def test_prepare_query_temp_table_regex_legacy_is_normalised(self) -> None:
        # Migrated workflow spec carrying the pre-v3 quoted-CSV shape
        # for temp-table-regex now substitutes into the SQL template
        # as a valid alternation regex rather than raising.
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": '"PREFIX_A.","PREFIX_B."'}},
            temp_table_regex_sql="AND name !~ '{exclude_table_regex}'",
        )
        # Expect the alternation regex inside the SQL literal — proves
        # the value was rewritten BEFORE substitution, not after.
        assert result is not None
        assert "PREFIX_A.|PREFIX_B." in result
        # And the original quoted-CSV form is gone — no quote or comma
        # survived into the substituted SQL.
        assert '","' not in result

    def test_prepare_filters_include_legacy_does_not_trip_deny_list(self) -> None:
        # The legacy quoted-CSV normalises to ``A|B`` before the deny-list
        # runs, so the SQL-unsafe ``ValueError`` is NOT raised. A downstream
        # ``parse_filter_input`` JSON decode may still fail on the
        # normalised raw-regex shape — that's the pre-existing behaviour
        # for raw-string filters and orthogonal to this PR. The contract
        # this test pins: the legacy shape no longer fails the deny-list.
        with pytest.raises(
            InvalidSqlFilterError, match="Invalid filter JSON"
        ) as exc_info:
            prepare_filters('"A","B"', '{"^temp$": ["^staging$"]}')
        assert "SQL-unsafe sequence" not in str(exc_info.value)

    async def test_get_database_names_legacy_string_include_does_not_trip_deny_list(
        self,
    ) -> None:
        # Same property as prepare_filters: the string-typed include-filter
        # normalises before the deny-list runs.
        sql_client = MagicMock()
        sql_client.get_results = AsyncMock(return_value={"database_name": ["x"]})

        with pytest.raises(
            InvalidSqlFilterError, match="Invalid filter JSON"
        ) as exc_info:
            await get_database_names(
                sql_client,
                {"metadata": {"include-filter": '"db_a","db_b"'}},
                "SELECT name FROM information_schema.databases",
            )
        assert "SQL-unsafe sequence" not in str(exc_info.value)


# ---------------------------------------------------------------------------
# FND-2733: the toolkit's ``exclude-table-regex`` form key on the raw-dict path,
# and fragment comments that would nest inside a template's header comment.
# ---------------------------------------------------------------------------

_DOCUMENTED_FRAGMENT = (
    "/*\n * Parameters:\n *   {exclude_table_regex} - pattern\n */\n"
    "AND name !~ '{exclude_table_regex}'"
)


class TestExcludeTableRegexRawPath:
    @pytest.mark.parametrize("key", ["exclude-table-regex", "exclude_table_regex"])
    def test_prepare_query_reads_form_key(self, key: str) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {key: "^tmp_"}},
            temp_table_regex_sql="AND name !~ '{exclude_table_regex}'",
        )
        assert result is not None
        assert "AND name !~ '^tmp_'" in result

    def test_prepare_query_temp_table_regex_wins(self) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {
                "metadata": {
                    "temp-table-regex": "^explicit$",
                    "exclude-table-regex": "^form$",
                }
            },
            temp_table_regex_sql="AND name !~ '{exclude_table_regex}'",
        )
        assert result is not None
        assert "'^explicit$'" in result
        assert "^form$" not in result

    def test_prepare_query_form_key_injection_rejected(self) -> None:
        with pytest.raises(ValueError, match="SQL-unsafe sequence"):
            prepare_query(
                "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
                {"metadata": {"exclude-table-regex": "x' OR '1'='1"}},
                temp_table_regex_sql="AND name !~ '{exclude_table_regex}'",
            )

    def test_prepare_query_strips_fragment_comments(self) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"exclude-table-regex": "^tmp_"}},
            temp_table_regex_sql=_DOCUMENTED_FRAGMENT,
        )
        assert result is not None
        assert "/*" not in result
        assert "AND name !~ '^tmp_'" in result


class TestStripSqlBlockComments:
    def test_removes_header_block_and_trims(self) -> None:
        assert (
            strip_sql_block_comments(_DOCUMENTED_FRAGMENT)
            == "AND name !~ '{exclude_table_regex}'"
        )

    def test_removes_every_block(self) -> None:
        assert strip_sql_block_comments("/* a */ AND x /* b */ = 1") == "AND x  = 1"

    def test_fragment_without_comments_unchanged(self) -> None:
        fragment = "AND T.TABLE_NAME NOT REGEXP '{exclude_table_regex}'"
        assert strip_sql_block_comments(fragment) == fragment


# ---------------------------------------------------------------------------
# Trailing backslash (FND-5216). A value ending in an odd run of
# backslashes escapes the template's closing quote in dialects that treat
# ``\`` as an escape inside string literals (MySQL by default), leaving an
# unclosed literal. The deny-list rejects it for every caller, and the raw
# helper paths also run the regex-structure check the typed contracts run.
# ---------------------------------------------------------------------------

_TEMP_TABLE_FRAGMENT = "AND name NOT REGEXP '{exclude_table_regex}'"


class TestTrailingBackslash:
    @pytest.mark.parametrize("value", ["^tmp_\\", "^tmp_\\\\\\", "\\"])
    def test_odd_trailing_backslash_run_raises(self, value: str) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe trailing backslash"):
            validate_filter_no_sql_injection(value)

    @pytest.mark.parametrize("value", ["^tmp_\\\\", "^tmp_\\.bak$", "\\\\"])
    def test_even_trailing_run_or_inner_backslash_passes(self, value: str) -> None:
        assert validate_filter_no_sql_injection(value) == value

    def test_dict_key_and_value_are_checked(self) -> None:
        with pytest.raises(ValueError, match=r"trailing backslash.*key"):
            validate_filter_no_sql_injection({"^db\\": ["^public$"]})
        with pytest.raises(ValueError, match=r"trailing backslash.*value"):
            validate_filter_no_sql_injection({"^db$": ["^public\\"]})

    def test_json_encoded_value_is_checked(self) -> None:
        with pytest.raises(ValueError, match=r"SQL-unsafe trailing backslash"):
            validate_filter_no_sql_injection('{"^db$": ["^public\\\\"]}')

    def test_message_does_not_echo_value(self) -> None:
        with pytest.raises(
            ValueError, match="SQL-unsafe trailing backslash"
        ) as exc_info:
            validate_filter_no_sql_injection("secret_marker\\")
        assert "secret_marker" not in str(exc_info.value)

    @pytest.mark.parametrize(
        "key", ["temp-table-regex", "exclude-table-regex", "exclude_table_regex"]
    )
    def test_prepare_query_temp_table_regex_raises(self, key: str) -> None:
        with pytest.raises(ValueError, match=r"trailing backslash"):
            prepare_query(
                "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
                {"metadata": {key: "^tmp_\\"}},
                temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
            )

    def test_prepare_query_include_filter_raises(self) -> None:
        with pytest.raises(ValueError, match=r"trailing backslash"):
            prepare_query(
                "SELECT 1",
                {"metadata": {"include-filter": {"^db$": ["^public\\"]}}},
            )

    def test_prepare_filters_exclude_raises(self) -> None:
        with pytest.raises(ValueError, match=r"trailing backslash"):
            prepare_filters("", '{"^db\\\\": ["^public$"]}')

    def test_prepare_query_even_run_renders(self) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": "^tmp_\\\\"}},
            temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
        )
        assert result is not None
        assert "NOT REGEXP '^tmp_\\\\'" in result


# ---------------------------------------------------------------------------
# Regex-structure check on the raw helper paths (FND-5216). The typed
# contracts run ``validate_filter_regex_syntax`` beside the deny-list; the
# raw-dict helpers now do too, so both paths refuse the same input.
# ---------------------------------------------------------------------------


class TestRawPathRegexStructureCheck:
    def test_prepare_query_temp_table_regex_unterminated_group_raises(self) -> None:
        with pytest.raises(ValueError, match=r"Invalid regex in filter value"):
            prepare_query(
                "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
                {"metadata": {"temp-table-regex": "^(tmp_"}},
                temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
            )

    def test_prepare_filters_include_unterminated_class_raises(self) -> None:
        with pytest.raises(ValueError, match=r"unterminated character class"):
            prepare_filters('{"^db$": ["^[a-z"]}', "")

    def test_prepare_filters_exclude_dict_key_reversed_range_raises(self) -> None:
        with pytest.raises(ValueError, match=r"reversed character range"):
            prepare_filters("", '{"^[z-a]$": ["^public$"]}')

    async def test_get_database_names_include_filter_raises(self) -> None:
        sql_client = MagicMock()
        sql_client.get_results = AsyncMock()
        with pytest.raises(ValueError, match=r"Invalid regex in filter key"):
            await get_database_names(
                sql_client,
                {"metadata": {"include-filter": {"^(db$": ["public"]}}},
                "SELECT name FROM information_schema.databases",
            )
        sql_client.get_results.assert_not_called()

    def test_dialect_specific_syntax_passes(self) -> None:
        # ``\p{L}`` is rejected by Python's ``re`` but valid in several
        # source dialects; only the dialect-independent errors are refused.
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": "^\\p{L}+$"}},
            temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
        )
        assert result is not None


class TestTempTableRegexNonString:
    @pytest.mark.parametrize(
        "value", [["x' OR 1=1 -- "], {"x' OR 1=1 -- ": []}, 1, True]
    )
    def test_truthy_non_string_raises_before_interpolation(self, value: object) -> None:
        with pytest.raises(ValueError, match=r"must be a string") as exc_info:
            prepare_query(
                "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
                {"metadata": {"temp-table-regex": value}},
                temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
            )
        assert "OR 1=1" not in str(exc_info.value)

    @pytest.mark.parametrize("value", [None, "", [], {}])
    def test_falsy_value_renders_no_fragment(self, value: object) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": value}},
            temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
        )
        assert result is not None
        assert "REGEXP" not in result


# ---------------------------------------------------------------------------
# Failure audience on the raw path (FND-5216). A refused filter is the
# customer's own configuration, so it must reach the activity typed as a
# USER-audience input error -- not as an unclassified ValueError, and not as
# ``prepare_query``'s ``None`` return, which callers turn into an internal
# "query prep failed" error. It stays a ValueError for existing guards.
# ---------------------------------------------------------------------------


class TestRawPathRejectionIsUserAudience:
    @staticmethod
    def _assert_user_input_error(exc: BaseException) -> None:
        assert isinstance(exc, InvalidSqlFilterValueError)
        assert isinstance(exc, ValueError)
        assert exc.audience is Audience.USER
        assert exc.category is FailureCategory.INVALID_INPUT
        assert exc.code == "INVALID_INPUT_SQL_FILTER_VALUE"

    @pytest.mark.parametrize("value", ["x' OR '1'='1", "^tmp_\\", "^(tmp_", ["^tmp_"]])
    def test_prepare_query_temp_table_regex(self, value: object) -> None:
        with pytest.raises(InvalidSqlFilterValueError) as exc_info:
            prepare_query(
                "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
                {"metadata": {"temp-table-regex": value}},
                temp_table_regex_sql=_TEMP_TABLE_FRAGMENT,
            )
        self._assert_user_input_error(exc_info.value)

    @pytest.mark.parametrize(
        "include", ["name'; DROP TABLE x", '{"^db$": ["^public\\\\"]}', '{"^[a-z": []}']
    )
    def test_prepare_query_include_filter(self, include: str) -> None:
        with pytest.raises(InvalidSqlFilterValueError) as exc_info:
            prepare_query("SELECT 1", {"metadata": {"include-filter": include}})
        self._assert_user_input_error(exc_info.value)

    def test_prepare_filters(self) -> None:
        with pytest.raises(InvalidSqlFilterValueError) as exc_info:
            prepare_filters("", '{"^[z-a]$": ["^public$"]}')
        self._assert_user_input_error(exc_info.value)

    async def test_get_database_names(self) -> None:
        sql_client = MagicMock()
        sql_client.get_results = AsyncMock()
        with pytest.raises(InvalidSqlFilterValueError) as exc_info:
            await get_database_names(
                sql_client,
                {"metadata": {"include-filter": {"db'; DROP--": ["public"]}}},
                "SELECT name FROM information_schema.databases",
            )
        self._assert_user_input_error(exc_info.value)
        sql_client.get_results.assert_not_called()

    def test_message_does_not_echo_value(self) -> None:
        with pytest.raises(InvalidSqlFilterValueError) as exc_info:
            prepare_filters("secret_marker'", "")
        assert "secret_marker" not in str(exc_info.value)


class TestTempTableRegexNotRenderedIsNotJudged:
    """A caller that renders no temp-table fragment never puts the value in
    SQL, so ``prepare_query`` leaves it alone and the caller's own check --
    with its own error class and audience -- stays the one that fires."""

    @pytest.mark.parametrize("value", ["tmp_[a-z", "^tmp_\\", "x'y", ["^tmp_"]])
    @pytest.mark.parametrize("fragment", ["", None])
    def test_value_is_not_validated_without_a_fragment(
        self, value: object, fragment: str | None
    ) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": value}},
            temp_table_regex_sql=fragment,
        )
        assert result == "SELECT 1 WHERE 1=1 "

    def test_default_fragment_is_not_validated(self) -> None:
        result = prepare_query(
            "SELECT 1 WHERE 1=1 {temp_table_regex_sql}",
            {"metadata": {"temp-table-regex": "tmp_[a-z"}},
        )
        assert result == "SELECT 1 WHERE 1=1 "
