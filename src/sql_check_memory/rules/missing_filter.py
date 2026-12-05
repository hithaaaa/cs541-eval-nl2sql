"""Rule `missing_question_filter`: the question states a condition the SQL drops.

The rule does not look at the gold SQL. It reads the *question* for two kinds
of conditions and checks that the SQL uses each one somewhere (WHERE, HAVING,
JOIN ... ON, or a subquery):

* Named values that really exist in the database, such as "France"
  (singer.Country) or "Rock" (genres.name).
* Numbers, such as "older than 30" or "more than 10 tracks". A number used
  in LIMIT ("5 customers who bought most recently") also counts as used.

Example (concert_singer): "How many singers from France are older than 30?"

    SELECT COUNT(*) FROM singer WHERE age > 30      -- 'France' is missing
"""

from __future__ import annotations

import re
from typing import Any

from sqlglot import exp

from .facts import DatabaseFacts
from .sql_helpers import literal_values, number_in_literal

NUMBER_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\b")

# Words right before a number that make it a result size, not a filter.
RESULT_SIZE_WORDS = {"top", "first", "last", "best", "worst", "bottom"}

# Values shorter than this ("A", "U2") match too many questions by accident.
MIN_VALUE_LENGTH = 3


def check_missing_filter(
    question: str,
    tree: exp.Expression,
    facts: DatabaseFacts,
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """Return evidence when a value or number from the question is not used in the SQL."""
    sql_values = [value.lower() for value in literal_values(tree)]

    mentioned_values, covered_spans = _values_named_in_question(question, facts)
    missing_values = [
        (value, table, column)
        for value, table, column in mentioned_values
        if not any(value.lower() in sql_value for sql_value in sql_values)
    ]

    missing_numbers = [
        number
        for number in _filter_numbers_in_question(question, covered_spans)
        if not any(number_in_literal(number, sql_value) for sql_value in sql_values)
    ]

    if not missing_values and not missing_numbers:
        return None

    described = [f"'{value}' ({table}.{column})" for value, table, column in missing_values]
    described += [f"the number {number}" for number in missing_numbers]
    evidence = (
        "The question mentions "
        + ", ".join(described)
        + ", but the SQL never filters on "
        + ("it." if len(described) == 1 else "them.")
    )
    return {
        "rule_id": "missing_question_filter",
        "missing_values": [value for value, _, _ in missing_values],
        "missing_numbers": missing_numbers,
        "evidence": evidence,
    }


def _values_named_in_question(
    question: str,
    facts: DatabaseFacts,
) -> tuple[list[tuple[str, str, str]], list[tuple[int, int]]]:
    """Find database values written in the question, longest first.

    Returns the values (value, table, column) and the character spans they
    cover, so a shorter value inside a longer one ("Rock" in "Rock And Roll")
    is not reported twice.
    """
    candidates = sorted(
        {
            (value, table, column)
            for value, table, column in facts.category_values()
            if _is_nameable(value)
        },
        key=lambda item: -len(item[0]),
    )

    found: list[tuple[str, str, str]] = []
    covered: list[tuple[int, int]] = []
    seen_values: set[str] = set()

    for value, table, column in candidates:
        match = _find_value(question, value)
        if match is None:
            continue
        span = match.span()
        if any(start <= span[0] and span[1] <= end for start, end in covered):
            continue
        covered.append(span)
        if value.lower() not in seen_values:
            seen_values.add(value.lower())
            found.append((value, table, column))

    return found, covered


def _is_nameable(value: str) -> bool:
    """Skip tiny values and plain numbers; numbers are handled separately."""
    stripped = value.strip()
    return len(stripped) >= MIN_VALUE_LENGTH and not NUMBER_PATTERN.fullmatch(stripped)


def _find_value(question: str, value: str) -> re.Match | None:
    """Find a database value in the question as a whole word or phrase.

    A single word must keep its capital letter and must not start the
    question, so the song "Love" is not matched by "Love songs ..." or
    by the word "love" inside a sentence.
    """
    pattern = rf"(?<![\w]){re.escape(value)}(?![\w])"
    is_single_word = " " not in value.strip()

    if not is_single_word or value.islower():
        return re.search(pattern, question, re.IGNORECASE)

    for match in re.finditer(pattern, question):
        if match.start() > 0:
            return match
    return None


def _filter_numbers_in_question(
    question: str,
    covered_spans: list[tuple[int, int]],
) -> list[str]:
    """Return numbers that should appear as filter values in the SQL."""
    numbers = []
    for match in NUMBER_PATTERN.finditer(question):
        if any(start <= match.start() < end for start, end in covered_spans):
            continue  # part of a named value such as "Week 1"

        words_before = re.findall(r"[a-z]+", question[: match.start()].lower())
        if words_before and words_before[-1] in RESULT_SIZE_WORDS:
            continue
        numbers.append(match.group())
    return numbers
