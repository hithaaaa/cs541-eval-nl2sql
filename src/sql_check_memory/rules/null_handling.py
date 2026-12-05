"""Rule `incorrect_null_handling`: NULL is compared or filtered the wrong way.

SQL uses three-valued logic: any comparison with NULL is UNKNOWN, and WHERE
keeps only TRUE rows. The rule looks for four common mistakes:

1. `col = NULL` or `col <> NULL`   -> always UNKNOWN; use IS [NOT] NULL.
2. `x NOT IN (subquery)` where the subquery returns a NULL
                                    -> the whole predicate is never TRUE,
                                       so the query returns no rows.
3. The question asks for *missing* values ("customers without a company"),
   but the SQL compares to '' or 'NULL' instead of using IS NULL.
4. The question says rows with missing values should be kept ("not in CA,
   including customers with no state"), but `col <> 'CA'` silently drops
   the NULL rows.

Every finding is backed by row counts from the database.
"""

from __future__ import annotations

import re
from typing import Any

from sqlglot import exp

from .facts import DatabaseFacts
from .sql_helpers import resolve_column

# Wording that asks for rows where a value is missing.
ABSENCE_PATTERN = re.compile(
    r"\b(without|missing|unknown|blank|empty|no \w+ (listed|recorded|given)|"
    r"(do|does|did) not have|(don't|doesn't|didn't) have|has no|have no|"
    r"not (listed|recorded|provided|given))\b",
    re.IGNORECASE,
)

# Wording that asks to keep rows whose value is missing.
KEEP_MISSING_PATTERN = re.compile(
    r"\b(including (those|ones|customers|rows|people)? ?(with|without) (no|missing|unknown)|"
    r"including missing|or (no|missing|unknown|blank)|or without)\b",
    re.IGNORECASE,
)

# Text that people use by mistake to mean "no value".
FAKE_NULL_STRINGS = {"", "null", "none", "n/a", "na", "nan", "nil"}


def check_null_handling(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """Return evidence for the first NULL-handling mistake found."""
    return (
        _compare_with_null(tree)
        or _not_in_with_null(tree, facts)
        or _fake_null_literal(question, tree, facts)
        or _negation_drops_nulls(question, tree, facts)
    )


def _finding(kind: str, evidence: str, **details: Any) -> dict[str, Any]:
    """Build one finding in the shared format."""
    return {"rule_id": "incorrect_null_handling", "kind": kind, "evidence": evidence, **details}


def _compare_with_null(tree: exp.Expression) -> dict[str, Any] | None:
    """Mistake 1: `= NULL` or `<> NULL`."""
    for comparison in tree.find_all(exp.EQ, exp.NEQ):
        if isinstance(comparison.left, exp.Null) or isinstance(comparison.right, exp.Null):
            operator = "IS NULL" if isinstance(comparison, exp.EQ) else "IS NOT NULL"
            return _finding(
                "comparison_with_null",
                f"`{comparison.sql()}` is never true in SQL; use {operator}.",
                expression=comparison.sql(),
            )
    return None


def _not_in_with_null(tree: exp.Expression, facts: DatabaseFacts) -> dict[str, Any] | None:
    """Mistake 2: NOT IN over a subquery whose result contains NULL."""
    for negation in tree.find_all(exp.Not):
        membership = negation.this
        if not isinstance(membership, exp.In):
            continue
        subquery = membership.args.get("query")
        if subquery is None:
            continue

        inner_sql = subquery.this.sql(dialect="duckdb") if isinstance(
            subquery, exp.Subquery
        ) else subquery.sql(dialect="duckdb")
        rows = facts.run(f"SELECT COUNT(*) - COUNT(v) FROM ({inner_sql}) AS t(v)")
        if not rows or not rows[0][0]:
            continue

        null_rows = int(rows[0][0])
        return _finding(
            "not_in_with_null",
            f"The NOT IN subquery returns {null_rows} NULL value(s), so "
            f"`{negation.sql()}` is never true and the query returns no rows. "
            "Filter NULLs inside the subquery or use NOT EXISTS.",
            null_rows=null_rows,
        )
    return None


def _fake_null_literal(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
) -> dict[str, Any] | None:
    """Mistake 3: the question asks for missing values, the SQL compares to ''."""
    if not ABSENCE_PATTERN.search(question):
        return None

    for comparison in tree.find_all(exp.EQ, exp.NEQ):
        column, literal = _column_and_string(comparison)
        if column is None or literal.lower() not in FAKE_NULL_STRINGS:
            continue

        resolved = resolve_column(column, facts)
        if resolved is None:
            continue
        table, column_name = resolved
        null_rows = facts.null_count(table, column_name)
        if null_rows == 0:
            continue

        return _finding(
            "string_instead_of_null",
            f"The question asks about missing values, and {table}.{column_name} "
            f"has {null_rows} NULL rows, but the SQL compares it to '{literal}'. "
            f"Use {column_name} IS NULL.",
            table=table,
            column=column_name,
            null_rows=null_rows,
        )
    return None


def _negation_drops_nulls(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
) -> dict[str, Any] | None:
    """Mistake 4: `col <> value` drops NULL rows the question wants to keep."""
    if not KEEP_MISSING_PATTERN.search(question):
        return None

    null_checked = {
        column.name.lower()
        for null_test in tree.find_all(exp.Is)
        for column in null_test.find_all(exp.Column)
    }

    for comparison in _negated_comparisons(tree):
        column = next(comparison.find_all(exp.Column), None)
        if column is None or column.name.lower() in null_checked:
            continue

        resolved = resolve_column(column, facts)
        if resolved is None:
            continue
        table, column_name = resolved
        null_rows = facts.null_count(table, column_name)
        if null_rows == 0:
            continue

        return _finding(
            "negation_drops_null_rows",
            f"`{comparison.sql()}` is UNKNOWN for the {null_rows} rows where "
            f"{table}.{column_name} is NULL, so they are dropped, but the "
            f"question asks to keep them. Add `OR {column_name} IS NULL`.",
            table=table,
            column=column_name,
            null_rows=null_rows,
        )
    return None


def _negated_comparisons(tree: exp.Expression) -> list[exp.Expression]:
    """Return `<>`, `NOT =`, `NOT IN (...)` and `NOT LIKE` predicates."""
    found: list[exp.Expression] = list(tree.find_all(exp.NEQ))
    for negation in tree.find_all(exp.Not):
        if isinstance(negation.this, (exp.EQ, exp.In, exp.Like, exp.ILike)):
            found.append(negation)
    return found


def _column_and_string(
    comparison: exp.Expression,
) -> tuple[exp.Column | None, str]:
    """Return (column, string literal) when a comparison has exactly that shape."""
    left, right = comparison.left, comparison.right
    if isinstance(left, exp.Literal) and isinstance(right, exp.Column):
        left, right = right, left
    if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_string:
        return left, str(right.this)
    return None, ""
