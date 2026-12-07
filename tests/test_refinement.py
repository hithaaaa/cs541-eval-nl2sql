"""Tests for feedback-based refinement. Run from the project root: `pytest`."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
import sqlglot

from sql_check_memory.corpus import _queries_are_equivalent
from sql_check_memory.models import CheckRecord
from sql_check_memory.refinement.feedback import Observation
from sql_check_memory.refinement.features import question_terms, sql_features
from sql_check_memory.refinement.metrics import paired_bootstrap, summarize
from sql_check_memory.refinement.mutations import drop_condition, reorder_conditions, reverse_sort
from sql_check_memory.refinement.refine import Condition, refine_checks
from sql_check_memory.retrieval import retrieve

ROOT = Path(__file__).resolve().parents[1]


def _check(**applicability) -> CheckRecord:
    base = {"description": "", "database_ids": [], "terms": [], "tables": [], "columns": []}
    base.update(applicability)
    return CheckRecord(
        id="check-x", version=1, check_type="static_rule", rule_id="order_direction_intent",
        dialect="duckdb", applicability=base, diagnostic={"procedure": "x", "parameters": {}},
        explanation="", suggested_correction="", confidence=0.8, provenance={},
    )


def _obs(candidate_id, group, question, sql, correct, fired=True) -> Observation:
    tree = sqlglot.parse_one(sql, read="duckdb")
    return Observation(
        candidate_id=candidate_id, group=group, database_id="concert_singer",
        question=question, sql=sql, correct=correct,
        fired={"check-x": "evidence"} if fired else {},
        terms=question_terms(question), shape=sql_features(tree),
    )


# ----- retrieval honours refinement conditions -------------------------------------


def test_retrieve_skips_excluded_terms_and_features():
    question = "Which countries have at least two singers?"
    sql = "SELECT country FROM singer GROUP BY country HAVING COUNT(*) >= 2"
    assert retrieve(question, sql, "concert_singer", [_check()]) != []
    assert retrieve(question, sql, "concert_singer", [_check(exclude_terms=["at least"])]) == []
    assert retrieve(question, sql, "concert_singer", [_check(exclude_sql_features=["having"])]) == []
    assert retrieve(question, sql, "concert_singer", [_check(require_sql_features=["order_by"])]) == []


def test_retrieve_min_confidence():
    check = _check()
    check.confidence = 0.3
    assert retrieve("q", "SELECT 1 FROM singer", "concert_singer", [check], min_confidence=0.5) == []


# ----- the refiner ------------------------------------------------------------------


def test_condition_from_two_groups_is_learned():
    feedback = [
        _obs("a", "g1", "Which countries have at least two singers?", "SELECT country FROM singer GROUP BY country HAVING COUNT(*) >= 2", True),
        _obs("b", "g2", "List singers in at least one concert.", "SELECT name FROM singer WHERE singer_id IN (SELECT singer_id FROM singer_in_concert)", True),
        _obs("c", "g3", "Who is the youngest singer?", "SELECT name FROM singer ORDER BY age DESC LIMIT 1", False),
    ]
    refined, log = refine_checks([_check()], feedback)
    # One condition removes both false alarms and keeps the detection. Ties are
    # broken in favour of SQL features ("only if the SQL has order_by").
    assert len(log[0]["conditions"]) == 1
    assert log[0]["feedback_after"] == {"detections": 1, "false_alarms": 0}
    assert refined[0].applicability != _check().applicability


def test_condition_from_one_group_is_not_learned():
    feedback = [
        _obs("a", "g1", "Which countries have at least two singers?", "SELECT country FROM singer GROUP BY country HAVING COUNT(*) >= 2", True),
        _obs("b", "g1", "Countries with at least two singers?", "SELECT country FROM singer GROUP BY country HAVING COUNT(*) > 1", True),
    ]
    refined, log = refine_checks([_check()], feedback)
    assert log[0]["conditions"] == []


def test_condition_that_costs_detections_is_rejected():
    feedback = [
        _obs("a", "g1", "Singers at least 30?", "SELECT name FROM singer WHERE age >= 30", True),
        _obs("b", "g2", "Stadiums at least 2000?", "SELECT name FROM stadium WHERE capacity >= 2000", True),
        _obs("c", "g3", "Youngest singer at least 20?", "SELECT name FROM singer WHERE age >= 20 ORDER BY age DESC", False),
        _obs("d", "g4", "Oldest at least 30?", "SELECT name FROM singer WHERE age >= 30 ORDER BY age", False),
    ]
    refined, log = refine_checks([_check()], feedback)
    added = [c["value"] for c in log[0]["conditions"]]
    assert "at least" not in added  # would lose 2 detections for 2 false alarms


def test_condition_blocks():
    obs = _obs("a", "g1", "Show the oldest singer", "SELECT name FROM singer ORDER BY age DESC LIMIT 1", True)
    assert Condition("exclude_term", "oldest").blocks(obs)
    assert Condition("exclude_sql_feature", "limit").blocks(obs)
    assert not Condition("require_sql_feature", "order_by").blocks(obs)


# ----- metrics ----------------------------------------------------------------------


def test_summarize():
    verdicts = [("g1", True, True), ("g1", True, False), ("g2", False, True), ("g2", False, False)]
    m = summarize(verdicts)
    assert m["precision"] == 0.5 and m["recall"] == 0.5
    assert m["false_alarm_rate"] == 0.5 and m["answer_accuracy"] == 0.5


def test_bootstrap_identical_arms_is_zero():
    verdicts = [("g1", True, True), ("g2", False, False), ("g3", True, False)]
    result = paired_bootstrap(verdicts, verdicts, "precision", samples=50)
    assert result == {"difference": 0.0, "ci_low": 0.0, "ci_high": 0.0}


# ----- mutations and dataset ---------------------------------------------------------


def test_mutations():
    tree = sqlglot.parse_one("SELECT name FROM singer WHERE country = 'France' AND age > 30 ORDER BY age", read="duckdb")
    flipped = next(reverse_sort(tree, None)).sql()
    assert "DESC" in flipped
    dropped = [t.sql() for t in drop_condition(tree, None)]
    assert any("France" not in sql for sql in dropped)


def test_reorder_keeps_result():
    connection = duckdb.connect(str(ROOT / "data/duckdb/concert_singer.duckdb"), read_only=True)
    sql = "SELECT name FROM singer WHERE country = 'France' AND age > 30"
    rewritten = next(reorder_conditions(sqlglot.parse_one(sql, read="duckdb"), None)).sql(dialect="duckdb")
    assert _queries_are_equivalent(connection, sql, rewritten)[0]
    connection.close()


@pytest.mark.skipif(not (ROOT / "data/refinement/candidates.jsonl").exists(), reason="dataset not built")
def test_feedback_and_test_groups_are_disjoint():
    rows = [json.loads(line) for line in (ROOT / "data/refinement/candidates.jsonl").read_text().splitlines()]
    feedback = {r["group"] for r in rows if r["split"] == "feedback"}
    test = {r["group"] for r in rows if r["split"] == "test"}
    assert feedback and test and not feedback & test
