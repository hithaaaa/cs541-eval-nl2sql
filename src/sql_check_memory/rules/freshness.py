"""Rule `stale_time_reference`: the query's notion of "now" does not match the data.

Benchmark databases are frozen snapshots: store_1 invoices end in December
2011 and concert_singer concerts end in 2015. Two mistakes follow from that:

1. The SQL uses CURRENT_DATE / NOW() ("invoices from the last 6 months").
   Measured from today, the window holds no data at all.
2. The question asks for the most recent period ("the latest year") but the
   SQL hard-codes a year that is older (or newer) than the newest data, so
   it answers with outdated or empty results. The fix is to compute the
   period from the data, e.g. `(SELECT MAX(year) FROM concert)`.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from sqlglot import exp

from .facts import DatabaseFacts
from .sql_helpers import resolve_column, tables_in_select

CURRENT_TIME_FUNCTIONS = ("now", "today", "get_current_timestamp", "current_localtimestamp")

RECENCY_PATTERN = re.compile(
    r"\b(this year|last year|current year|most recent|latest|recent|recently|newest|"
    r"last \d* ?(day|week|month|year)s?|past \d* ?(day|week|month|year)s?)\b",
    re.IGNORECASE,
)

YEAR_PATTERN = re.compile(r"\b(1[89]\d\d|2\d\d\d)\b")

# A snapshot older than this, compared with today's date, counts as stale.
STALE_AFTER_DAYS = 365


def check_freshness(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """Return evidence when the query measures time against the wrong 'now'."""
    return _uses_current_time(tree, facts) or _hard_coded_old_year(question, tree, facts)


def _uses_current_time(tree: exp.Expression, facts: DatabaseFacts) -> dict[str, Any] | None:
    """Mistake 1: CURRENT_DATE or NOW() against a snapshot that ended long ago."""
    if not _has_current_time_call(tree):
        return None

    latest = _latest_date_in_query_tables(tree, facts)
    if latest is None:
        return None
    table, column, latest_date = latest

    age_in_days = (date.today() - latest_date).days
    if age_in_days < STALE_AFTER_DAYS:
        return None

    return {
        "rule_id": "stale_time_reference",
        "kind": "current_time_on_snapshot",
        "table": table,
        "column": column,
        "latest_data": latest_date.isoformat(),
        "evidence": (
            f"The SQL measures time from today's date, but the newest {table}.{column} "
            f"value is {latest_date.isoformat()} ({age_in_days} days ago). Measure the "
            f"period from MAX({column}) instead."
        ),
    }


def _hard_coded_old_year(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
) -> dict[str, Any] | None:
    """Mistake 2: 'latest/recent' in the question, but a fixed year that is not the latest."""
    if not RECENCY_PATTERN.search(question):
        return None

    for comparison in tree.find_all(exp.Predicate):
        for column in comparison.find_all(exp.Column):
            resolved = resolve_column(column, facts)
            if resolved is None or not facts.is_date_like_column(*resolved):
                continue

            table, column_name = resolved
            latest_year = facts.latest_year(table, column_name)
            years = _years_in_literals(comparison)
            if latest_year is None or not years:
                continue

            year = max(years)
            if year == latest_year:
                continue

            problem = "older than" if year < latest_year else "newer than"
            return {
                "rule_id": "stale_time_reference",
                "kind": "hard_coded_year",
                "table": table,
                "column": column_name,
                "query_year": year,
                "latest_year": latest_year,
                "evidence": (
                    f"The question asks for the most recent data, but the SQL fixes the "
                    f"year {year}, which is {problem} the newest {table}.{column_name} "
                    f"value ({latest_year}). Compute it with MAX({column_name})."
                ),
            }
    return None


def _has_current_time_call(tree: exp.Expression) -> bool:
    """Return true when the query calls CURRENT_DATE, NOW() or a similar function."""
    time_nodes = (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime, exp.CurrentDatetime)
    if any(True for _ in tree.find_all(*time_nodes)):
        return True
    return any(
        node.name.lower() in CURRENT_TIME_FUNCTIONS for node in tree.find_all(exp.Anonymous)
    )


def _latest_date_in_query_tables(
    tree: exp.Expression,
    facts: DatabaseFacts,
) -> tuple[str, str, date] | None:
    """Return the newest date found in any date-like column of the query's tables."""
    newest = None
    for select in tree.find_all(exp.Select):
        for table in set(tables_in_select(select).values()):
            for column in facts.date_like_columns(table):
                latest = facts.latest_date(table, column)
                if latest is not None and (newest is None or latest > newest[2]):
                    newest = (table, column, latest)
    return newest


def _years_in_literals(node: exp.Expression) -> list[int]:
    """Return four-digit years written in the literals of a predicate."""
    years = []
    for literal in node.find_all(exp.Literal):
        years += [int(match) for match in YEAR_PATTERN.findall(str(literal.this))]
    return years
