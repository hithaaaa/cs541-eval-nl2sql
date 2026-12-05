"""Tests for the expanded error categories. Run from the project root: `pytest`.

Each example pair must (1) really return different results, (2) trigger its
category's rule on the wrong SQL, and (3) trigger no new rule on the correct
SQL. The extra correct queries must trigger nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from sql_check_memory.corpus import _queries_are_equivalent
from sql_check_memory.database import get_table_names
from sql_check_memory.retrieval import run_rule, validate_read_only_select
from sql_check_memory.rules import EXPANDED_RULES
from sql_check_memory.rules.accepted_values import _closest_values
from sql_check_memory.rules.sql_helpers import number_in_literal

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "data" / "examples"


def _read_jsonl(name: str) -> list[dict]:
    lines = (EXAMPLES / name).read_text(encoding="utf-8-sig").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture(scope="module")
def connections():
    opened = {
        name: duckdb.connect(str(ROOT / "data" / "duckdb" / f"{name}.duckdb"), read_only=True)
        for name in ("concert_singer", "store_1")
    }
    yield opened
    for connection in opened.values():
        connection.close()


def _fired_rules(connection, question: str, sql: str) -> set[str]:
    """Run every expanded rule on one query and return the ids that fired."""
    tree, error = validate_read_only_select(sql, get_table_names(connection))
    assert error is None, error
    return {
        rule_id
        for rule_id in EXPANDED_RULES
        if run_rule(rule_id, question, tree, connection, {}) is not None
    }


MISTAKES = _read_jsonl("expanded_mistakes.jsonl")
CORRECT = _read_jsonl("expanded_correct_queries.jsonl")


@pytest.mark.parametrize("example", MISTAKES, ids=[e["id"] for e in MISTAKES])
def test_rule_catches_mistake_but_not_correction(example, connections):
    connection = connections[example["database_id"]]
    question = example["question"]

    same_results, _ = _queries_are_equivalent(
        connection, example["incorrect_sql"], example["correct_sql"]
    )
    assert not same_results, "the pair must be a real mistake (different results)"

    assert example["error_category"] in _fired_rules(connection, question, example["incorrect_sql"])
    assert _fired_rules(connection, question, example["correct_sql"]) == set()


@pytest.mark.parametrize("example", CORRECT, ids=[e["id"] for e in CORRECT])
def test_correct_query_is_not_flagged(example, connections):
    connection = connections[example["database_id"]]
    assert _fired_rules(connection, example["question"], example["sql"]) == set()


def test_left_join_count_is_not_double_counting(connections):
    sql = (
        "SELECT s.Name, COUNT(c.concert_ID) FROM stadium AS s "
        "LEFT JOIN concert AS c ON s.Stadium_ID = c.Stadium_ID GROUP BY s.Stadium_ID, s.Name"
    )
    question = "For every stadium, show the number of concerts, including stadiums with none."
    assert _fired_rules(connections["concert_singer"], question, sql) == set()


def test_number_in_literal():
    assert number_in_literal("30", "30.0")
    assert number_in_literal("2010", "2010%")
    assert not number_in_literal("201", "2010%")


def test_abbreviation_is_suggested_first():
    assert _closest_values("United States", ["USA", "United Kingdom", "Brazil"])[0] == "USA"
    assert _closest_values("USA", ["United States", "France"]) == ["United States"]
