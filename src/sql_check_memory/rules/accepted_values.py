"""Rule `invalid_filter_value`: the SQL filters on a value the column never holds.

`WHERE country = 'US'` is valid SQL, but store_1 spells it 'USA', so the
query silently returns nothing. The rule checks each `column = 'text'` and
`column IN ('a', 'b')` against the stored values and suggests the closest
real spellings (a case-only difference is called out explicitly).
"""

from __future__ import annotations

import difflib
from typing import Any

from sqlglot import exp

from .facts import DatabaseFacts
from .sql_helpers import resolve_column


def check_accepted_values(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """Return evidence for the first filter value that does not exist in its column."""
    for column, value in _equality_filters(tree):
        resolved = resolve_column(column, facts)
        if resolved is None:
            continue
        table, column_name = resolved
        if not facts.is_text_column(table, column_name):
            continue
        if facts.value_exists(table, column_name, value):
            continue

        suggestions = _closest_values(value, facts.distinct_values(table, column_name))
        evidence = f"No row of {table}.{column_name} has the value '{value}'"
        if suggestions:
            evidence += "; stored values that look similar: " + ", ".join(
                f"'{suggestion}'" for suggestion in suggestions
            )
        evidence += "."

        return {
            "rule_id": "invalid_filter_value",
            "table": table,
            "column": column_name,
            "value": value,
            "suggested_values": suggestions,
            "evidence": evidence,
        }
    return None


def _equality_filters(tree: exp.Expression) -> list[tuple[exp.Column, str]]:
    """Return (column, text) pairs from `col = 'text'` and `col IN ('a', ...)`."""
    pairs = []
    for comparison in tree.find_all(exp.EQ):
        left, right = comparison.left, comparison.right
        if isinstance(left, exp.Literal):
            left, right = right, left
        if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_string:
            pairs.append((left, str(right.this)))

    for membership in tree.find_all(exp.In):
        if not isinstance(membership.this, exp.Column) or membership.args.get("query"):
            continue
        for item in membership.expressions:
            if isinstance(item, exp.Literal) and item.is_string:
                pairs.append((membership.this, str(item.this)))
    return pairs


def _closest_values(value: str, stored: list[str] | None) -> list[str]:
    """Suggest stored values: exact case-insensitive matches first, then look-alikes."""
    if not stored:
        return []

    same_letters = [item for item in stored if item.lower() == value.lower()]
    if same_letters:
        return same_letters

    abbreviations = [item for item in stored if _is_abbreviation_pair(value, item)]

    lower_to_original = {item.lower(): item for item in stored}
    close = difflib.get_close_matches(value.lower(), list(lower_to_original), n=3, cutoff=0.5)
    starts_alike = [
        item for item in stored
        if item.lower().startswith(value.lower()) and item.lower() not in close
    ]
    suggestions = abbreviations + [lower_to_original[item] for item in close] + starts_alike[:2]
    return list(dict.fromkeys(suggestions))[:3]


def _is_abbreviation_pair(left: str, right: str) -> bool:
    """Return true for pairs like 'USA' / 'United States' (initials match)."""
    short, long = sorted((left, right), key=len)
    words = long.split()
    if len(words) < 2 or not short.isupper() or " " in short:
        return False
    initials = "".join(word[0] for word in words).lower()
    return short.lower().startswith(initials) or initials.startswith(short.lower())
