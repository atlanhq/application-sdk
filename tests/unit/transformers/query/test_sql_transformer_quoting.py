"""Column-name quoting in the SQL the QueryBasedTransformer generates.

Covers source columns named after DuckDB reserved keywords (FND-51) and
column names SQL cannot parse as bare identifiers (digit-prefixed, hyphenated,
Unicode, embedded quotes). The tests execute the generated SQL, not only its
text. The ``sql_transformer`` fixture comes from this directory's conftest.py.
"""

import pyarrow as pa
import pytest

from application_sdk.common.yaml_templates import flatten_yaml_columns
from tests.unit.transformers.query._sql_transformer_support import _execute

# ---------------------------------------------------------------------------
# Reserved keywords in the SELECT expression slot (FND-51)
# ---------------------------------------------------------------------------
#
# DuckDB restricts the expression slot but not the alias slot -- verified on the
# pinned 1.5.5: ``SELECT column AS column`` raises ParserException while
# ``SELECT x AS column`` parses.  ``source_query`` lands in the expression slot,
# so a template whose source column is named after a reserved keyword failed
# every transform of that entity type at runtime.  These tests execute the
# generated SQL rather than only asserting on its text, so they fail if DuckDB's
# behaviour ever diverges from the assumption the fix rests on.


@pytest.fixture
def keyword_dataframe():
    """A table whose columns are DuckDB reserved keywords."""
    return pa.Table.from_pydict(
        {
            "column": ["c1", "c2"],
            "order": [1, 2],
            "qualify": ["q1", "q2"],
            "normal": ["n1", "n2"],
        }
    )


def test_reserved_keyword_source_query_renders_valid_sql(
    sql_transformer, keyword_dataframe
):
    """A bare reserved keyword resolved as a column reference is quoted."""
    template = {
        "columns": flatten_yaml_columns(
            {"attributes": {"name": {"source_query": "column"}}}
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(
        template, keyword_dataframe, {}
    )

    assert columns == ['"column" AS "attributes.name"']
    assert _execute(f"SELECT {columns[0]} FROM dataframe", keyword_dataframe) == [
        ("c1",),
        ("c2",),
    ]


def test_reserved_keyword_source_query_is_a_parse_error_unquoted(keyword_dataframe):
    """The premise: the same expression unquoted does not parse.

    Pins the behaviour the fix exists for, so this suite fails loudly rather than
    quietly over-quoting if DuckDB ever starts accepting the bare form.
    """
    duckdb = pytest.importorskip("duckdb")
    with pytest.raises(duckdb.ParserException):
        _execute('SELECT column AS "attributes.name" FROM dataframe', keyword_dataframe)


def test_already_quoted_source_query_is_not_double_wrapped(
    sql_transformer, keyword_dataframe
):
    """Templates remediated by hand against P040 now resolve, and are not re-wrapped.

    ``source_query: '"order"'`` carries the quotes in the value.  Two things have
    to hold for that spelling:

    * it must match the column ``order`` -- matching the raw quoted text instead
      is why such a template resolved to nothing and had its attribute dropped
      from published output entirely, trading a loud ParserException for a
      silent missing attribute;
    * it must not be re-wrapped -- that emits a quoted identifier literally named
      ``"order"``, which DuckDB rejects with a BinderException.

    Both spellings therefore render the same SQL.
    """
    template = {
        "columns": flatten_yaml_columns(
            {"attributes": {"name": {"source_query": '"order"'}}}
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(
        template, keyword_dataframe, {}
    )

    assert columns == ['"order" AS "attributes.name"']
    assert _execute(f"SELECT {columns[0]} FROM dataframe", keyword_dataframe) == [
        (1,),
        (2,),
    ]


def test_source_columns_expression_is_never_quoted(sql_transformer, keyword_dataframe):
    """The source_columns route passes arbitrary SQL and must not be touched.

    A bare identifier is legal there too -- ``current_date`` is a zero-argument
    SQL keyword, and quoting it would turn a working expression into a lookup for
    a column that does not exist.
    """
    template = {
        "columns": flatten_yaml_columns(
            {
                "attributes": {
                    "asOf": {
                        "source_query": "current_date",
                        "source_columns": ["normal"],
                    },
                    "combined": {
                        "source_query": "concat(\"column\", '/', normal)",
                        "source_columns": ["column", "normal"],
                    },
                }
            }
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(
        template, keyword_dataframe, {}
    )

    assert columns == [
        'current_date AS "attributes.asOf"',
        'concat("column", \'/\', normal) AS "attributes.combined"',
    ]
    assert _execute(f"SELECT {','.join(columns)} FROM dataframe", keyword_dataframe)


def test_literal_column_named_after_a_keyword_renders_valid_sql(
    sql_transformer, keyword_dataframe
):
    """The literal branch puts ``name`` in the expression slot, so it is quoted too.

    ``prepare_template_and_attributes`` appends a real column for each literal, so
    that expression is a reference to the appended column -- and a
    reserved-keyword name breaks it in exactly the same way.
    """
    template = {
        "columns": flatten_yaml_columns({"select": {"source_query": "'Database'"}})
    }

    columns, literal_columns = sql_transformer.get_sql_column_expressions(
        template, keyword_dataframe, {}
    )

    assert columns == ['"select" AS select']
    assert literal_columns == [{"name": "select", "source_query": "'Database'"}]
    # The literal's own column is appended before the SQL runs; emulate that.
    with_literal = keyword_dataframe.append_column(
        "select", pa.array(["Database"] * len(keyword_dataframe))
    )
    assert _execute(f"SELECT {columns[0]} FROM dataframe", with_literal) == [
        ("Database",),
        ("Database",),
    ]


def test_plain_column_reference_quoting_is_behaviour_neutral(
    sql_transformer, keyword_dataframe
):
    """An ordinary column name is quoted too, and resolves identically.

    DuckDB keeps quoted identifiers case-insensitive, so quoting every plain
    reference -- rather than only the ones matching a keyword list -- needs no
    list to stay current with DuckDB's grammar.
    """
    template = {
        "columns": flatten_yaml_columns(
            {"attributes": {"name": {"source_query": "normal"}}}
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(
        template, keyword_dataframe, {}
    )

    assert columns == ['"normal" AS "attributes.name"']
    assert _execute(f"SELECT {columns[0]} FROM dataframe", keyword_dataframe) == [
        ("n1",),
        ("n2",),
    ]


# ---------------------------------------------------------------------------
# Non-bare-identifier column names (digit-prefixed, hyphenated, Unicode)
# ---------------------------------------------------------------------------
#
# A resolved column reference is quoted for the expression slot whatever its
# shape: ``_resolution_key`` matching accepts *any* string equal to an available
# column name, and pyarrow places no grammar on names.  Gating the quoting on an
# ASCII identifier shape left exactly the names SQL cannot parse bare -- a
# digit-prefixed name reads as arithmetic (``2024_total`` -> ``2024 - total``),
# a hyphenated name as subtraction, a Unicode name as a syntax error -- broken
# at runtime on every transform of that entity type.


@pytest.fixture
def awkward_dataframe():
    """A table whose column names SQL cannot parse as bare identifiers."""
    return pa.Table.from_pydict(
        {
            "2024_total": [10, 20],
            "a-b": ["h1", "h2"],
            "café": ["u1", "u2"],
        }
    )


@pytest.mark.parametrize(
    "column_name, expected_rows",
    [
        ("2024_total", [(10,), (20,)]),
        ("a-b", [("h1",), ("h2",)]),
        ("café", [("u1",), ("u2",)]),
    ],
)
def test_non_bare_identifier_source_query_is_quoted(
    sql_transformer, awkward_dataframe, column_name, expected_rows
):
    """A digit-prefixed, hyphenated, or Unicode column resolves and is quoted.

    Unquoted, DuckDB parses ``SELECT 2024_total FROM t`` as the literal
    expression ``2024 - total`` rather than the column -- verified live: the
    unquoted form returns ``(2024,)`` for every row instead of the column
    values.
    """
    template = {
        "columns": flatten_yaml_columns(
            {"attributes": {"name": {"source_query": column_name}}}
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(
        template, awkward_dataframe, {}
    )

    assert columns == [f'"{column_name}" AS "attributes.name"']
    assert _execute(f"SELECT {columns[0]} FROM dataframe", awkward_dataframe) == (
        expected_rows
    )


def test_digit_prefixed_source_query_is_not_a_column_unquoted(awkward_dataframe):
    """The premise: unquoted, a digit-prefixed name never resolves the column.

    In the full rendered shape the bare form is a hard ``ParserException``
    (``2024_total AS ...`` parses ``2024_total`` as the arithmetic expression
    ``2024 - total``, after which ``AS`` is a syntax error); without the alias,
    DuckDB accepts it and silently returns the literal ``2024`` for every row.
    Either way the column value is unreachable, which is what the quoting
    exists to prevent -- and if DuckDB's grammar ever changes here, this test
    says so.
    """
    duckdb = pytest.importorskip("duckdb")
    with pytest.raises(duckdb.ParserException):
        _execute(
            'SELECT 2024_total AS "attributes.name" FROM dataframe',
            awkward_dataframe,
        )
    assert _execute("SELECT 2024_total FROM dataframe", awkward_dataframe) == [
        (2024,),
        (2024,),
    ]


def test_column_name_with_embedded_quote_is_escaped(sql_transformer):
    """A column name containing ``"`` resolves with the quote doubled.

    The SQL escaping rule denotes a literal quote inside a quoted identifier by
    doubling it (``"a""b"`` is the column ``a"b``); wrapping without escaping
    would render a syntax error.
    """
    table = pa.Table.from_pydict({'a"b': [1]})
    template = {
        "columns": flatten_yaml_columns(
            {"attributes": {"name": {"source_query": 'a"b'}}}
        )
    }

    columns, _ = sql_transformer.get_sql_column_expressions(template, table, {})

    assert columns == ['"a""b" AS "attributes.name"']
    assert _execute(f"SELECT {columns[0]} FROM dataframe", table) == [(1,)]
