"""Helpers for reading a parsed query: which table a column belongs to, which
literal values the query filters on, and similar small questions."""

from __future__ import annotations

import re

from sqlglot import exp

from .facts import DatabaseFacts


def tables_in_select(select: exp.Select) -> dict[str, str]:
    """Map each alias (or bare name) in this SELECT's FROM/JOIN to its table name.

    Only base tables of this SELECT are included, not tables inside subqueries.
    Keys and values are lower-case.
    """
    sources = []
    # sqlglot 28 stores FROM under "from_"; older versions used "from".
    from_clause = select.args.get("from_") or select.args.get("from")
    if from_clause is not None:
        sources.append(from_clause.this)
    for join in select.args.get("joins") or []:
        sources.append(join.this)

    aliases = {}
    for source in sources:
        if isinstance(source, exp.Table):
            aliases[source.alias_or_name.lower()] = source.name.lower()
    return aliases


def owning_select(node: exp.Expression) -> exp.Select | None:
    """Return the nearest SELECT that contains this node."""
    return node.find_ancestor(exp.Select)


def column_table(
    column: exp.Column,
    aliases: dict[str, str],
    facts: DatabaseFacts,
) -> str | None:
    """Return the table a column comes from, using its qualifier or the schema."""
    if column.table:
        return aliases.get(column.table.lower())

    # Unqualified column: pick the one joined table that has a column of that name.
    matches = [
        table for table in set(aliases.values())
        if facts.has_column(table, column.name)
    ]
    return matches[0] if len(matches) == 1 else None


def resolve_column(
    column: exp.Column,
    facts: DatabaseFacts,
) -> tuple[str, str] | None:
    """Return (table, column) for a column reference, or None if unclear."""
    select = owning_select(column)
    if select is None:
        return None
    table = column_table(column, tables_in_select(select), facts)
    if table is None or not facts.has_column(table, column.name):
        return None
    return table, column.name


def literal_values(tree: exp.Expression) -> list[str]:
    """Return every literal value the query uses, including LIMIT ("top 5")."""
    return [str(literal.this) for literal in tree.find_all(exp.Literal)]


def mentions_word(text: str, word: str) -> bool:
    """Return true when `word` appears in `text` as a whole word (any case)."""
    return re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE) is not None


def number_in_literal(number: str, literal: str) -> bool:
    """Return true when a literal holds this number, e.g. 30 in '30.0' or 2010 in '2010%'."""
    try:
        if float(number) == float(literal):
            return True
    except ValueError:
        pass
    return re.search(rf"(?<![\d.]){re.escape(number)}(?![\d])", literal) is not None
