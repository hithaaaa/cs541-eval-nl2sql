"""Expanded error categories for SQL Check Memory.

Each rule is a plain function with the same signature:

    rule(question, parsed_sql, database_facts, parameters) -> finding | None

A finding is a dict with at least `rule_id` and a human-readable `evidence`
string. Rules never change data and never run model-written SQL; their
diagnostic queries are built here from the parsed candidate query.
"""

from .accepted_values import check_accepted_values
from .facts import DatabaseFacts
from .freshness import check_freshness
from .join_fanout import check_join_fanout
from .missing_filter import check_missing_filter
from .null_handling import check_null_handling

EXPANDED_RULES = {
    "join_fanout_aggregate": check_join_fanout,
    "incorrect_null_handling": check_null_handling,
    "missing_question_filter": check_missing_filter,
    "invalid_filter_value": check_accepted_values,
    "stale_time_reference": check_freshness,
}

# One-line descriptions shown to the LLM when it chooses a rule for a mistake.
RULE_DESCRIPTIONS = {
    "order_direction_intent": "Sort direction contradicts words like youngest/oldest.",
    "count_distinct_intent": "Question asks for different/unique values but COUNT lacks DISTINCT.",
    "count_nullable_column": "COUNT(column) skips NULL rows when the question counts rows.",
    "cartesian_join": "A join has no ON/USING condition and multiplies rows.",
    "join_fanout_aggregate": (
        "SUM/AVG/COUNT is computed after a one-to-many join, so rows of the "
        "aggregated table are counted more than once."
    ),
    "incorrect_null_handling": (
        "NULL compared with = or <>, NOT IN over a subquery containing NULL, "
        "'' used instead of IS NULL, or a negation that silently drops NULL rows."
    ),
    "missing_question_filter": (
        "A value or number stated in the question (e.g. a country, an age "
        "threshold) is not used anywhere in the SQL."
    ),
    "invalid_filter_value": (
        "The SQL filters on a text value that never occurs in that column "
        "(wrong spelling or case)."
    ),
    "stale_time_reference": (
        "The SQL uses today's date on a frozen snapshot, or hard-codes a year "
        "that is not the latest one when the question asks for recent data."
    ),
}

__all__ = ["DatabaseFacts", "EXPANDED_RULES", "RULE_DESCRIPTIONS"]
