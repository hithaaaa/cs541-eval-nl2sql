"""Rule `join_fanout_aggregate`: a join repeats rows before they are aggregated.

Example (store_1): "What is the total amount of all invoices for rock tracks?"

    SELECT SUM(i.total)
    FROM invoices i
    JOIN invoice_lines l ON l.invoice_id = i.id
    JOIN tracks t ON t.id = l.track_id ...

Each invoice appears once per invoice line, so its total is added several
times. The rule proves this from the data: it re-runs the query's own FROM,
JOIN, WHERE and GROUP BY and compares, per group, how many joined rows come
from the aggregated table with how many *distinct* rows of that table there
are (DuckDB's `rowid`). If some group has more joined rows than distinct
rows, the aggregate double-counts. NULL rows added by an outer join are not
counted, because SUM/AVG/COUNT(column) ignore them too.
"""

from __future__ import annotations

import re
from typing import Any

from sqlglot import exp

from .facts import DatabaseFacts
from .sql_helpers import column_table, tables_in_select

COUNT_PHRASES = ("how many", "number of", "count of", "count the", "total number")


def check_join_fanout(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """Return evidence when a SUM, AVG or COUNT is inflated by a one-to-many join."""
    for select in tree.find_all(exp.Select):
        if not select.args.get("joins"):
            continue

        aliases = tables_in_select(select)
        for aggregate in _aggregates_of(select):
            alias = _aggregated_alias(aggregate, aliases, question, facts)
            if alias is None:
                continue

            repeated = _find_repeated_rows(select, alias, facts)
            if repeated is None:
                continue

            joined_rows, distinct_rows = repeated
            table = aliases[alias]
            evidence = (
                f"{aggregate.sql()} is computed after a join that repeats rows of "
                f"{table}: one result group has {joined_rows} joined rows but only "
                f"{distinct_rows} distinct {table} rows, so values are counted "
                "more than once."
            )
            return {
                "rule_id": "join_fanout_aggregate",
                "aggregate": aggregate.sql(),
                "table": table,
                "joined_rows": joined_rows,
                "distinct_rows": distinct_rows,
                "evidence": evidence,
            }

    return None


def _aggregates_of(select: exp.Select) -> list[exp.Expression]:
    """Return SUM, AVG and COUNT calls that belong to this SELECT (not a subquery)."""
    found = []
    for aggregate in select.find_all(exp.Sum, exp.Avg, exp.Count):
        if aggregate.find_ancestor(exp.Select) is not select:
            continue
        if isinstance(aggregate.this, exp.Distinct):
            continue  # DISTINCT already removes the repeated rows
        found.append(aggregate)
    return found


def _aggregated_alias(
    aggregate: exp.Expression,
    aliases: dict[str, str],
    question: str,
    facts: DatabaseFacts,
) -> str | None:
    """Return the alias of the table whose rows the aggregate is meant to add up."""
    argument = aggregate.this

    if isinstance(argument, exp.Star):
        # COUNT(*): use the table the question asks to count ("how many customers").
        table = _counted_table_from_question(question, aliases)
        return _alias_for_table(table, aliases)

    tables = {
        column_table(column, aliases, facts)
        for column in argument.find_all(exp.Column)
    }
    if len(tables) != 1 or None in tables:
        return None  # expression mixes tables, or a column could not be resolved
    return _alias_for_table(tables.pop(), aliases)


def _counted_table_from_question(question: str, aliases: dict[str, str]) -> str | None:
    """Find the first joined table named right after "how many" / "number of"."""
    text = question.lower()
    phrase_ends = [text.find(phrase) + len(phrase) for phrase in COUNT_PHRASES if phrase in text]
    if not phrase_ends:
        return None

    # Look only at the few words right after the phrase: "how many [distinct] customers".
    words_after = re.findall(r"[a-z_]+", text[min(phrase_ends):])[:3]
    for word in words_after:
        for table in aliases.values():
            singular = table[:-1] if table.endswith("s") else table
            if word in (table, singular, singular + "s"):
                return table
    return None


def _alias_for_table(table: str | None, aliases: dict[str, str]) -> str | None:
    """Return the alias used for a table in this SELECT."""
    if table is None:
        return None
    for alias, name in aliases.items():
        if name == table:
            return alias
    return None


def _find_repeated_rows(
    select: exp.Select,
    alias: str,
    facts: DatabaseFacts,
) -> tuple[int, int] | None:
    """Re-run the query's FROM/WHERE/GROUP BY and look for a group with repeated rows."""
    probe = select.copy()
    group = probe.args.get("group")
    group_expressions = _group_expressions(select, group)

    for clause in ("having", "order", "limit", "offset", "distinct", "qualify"):
        probe.set(clause, None)
    probe.set(
        "expressions",
        group_expressions
        + [
            exp.alias_(exp.Count(this=exp.column("rowid", alias)), "joined_rows"),
            exp.alias_(
                exp.Count(this=exp.Distinct(expressions=[exp.column("rowid", alias)])),
                "distinct_rows",
            ),
        ],
    )

    sql = (
        "SELECT joined_rows, distinct_rows FROM ("
        + probe.sql(dialect="duckdb")
        + ") AS probe WHERE joined_rows > distinct_rows "
        "ORDER BY joined_rows - distinct_rows DESC LIMIT 1"
    )
    rows = facts.run(sql)
    if not rows:
        return None
    return int(rows[0][0]), int(rows[0][1])


def _group_expressions(
    select: exp.Select,
    group: exp.Group | None,
) -> list[exp.Expression]:
    """Return GROUP BY expressions, replacing positions like GROUP BY 1."""
    if group is None:
        return []

    select_list = select.expressions
    expressions = []
    for item in group.expressions:
        if isinstance(item, exp.Literal) and item.is_int:
            position = int(item.this) - 1
            if 0 <= position < len(select_list):
                item = select_list[position].unalias()
        expressions.append(item.copy())
    return expressions
