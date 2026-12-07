"""Run a check memory over labeled queries and record which checks fired.

The result is the "feedback" that refinement learns from: for every
candidate, which checks flagged it and whether the candidate was actually
correct. A check that flags a correct query has produced a false alarm.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import sqlglot

from ..database import get_table_names
from ..models import CheckRecord
from ..retrieval import retrieve, run_rule, validate_read_only_select
from .features import question_terms, sql_features


@dataclass
class Observation:
    """One labeled candidate and the checks that fired on it."""

    candidate_id: str
    group: str
    database_id: str
    question: str
    sql: str
    correct: bool
    fired: dict[str, str] = field(default_factory=dict)  # check id -> evidence
    terms: set[str] = field(default_factory=set)
    shape: set[str] = field(default_factory=set)

    @property
    def flagged(self) -> bool:
        return bool(self.fired)


def collect_feedback(
    checks: list[CheckRecord],
    candidates: list[dict[str, Any]],
    connections: dict[str, Any],
    top_k: int = 50,
    min_confidence: float = 0.0,
    label_key: str = "correct",
    rule_cache: dict | None = None,
) -> list[Observation]:
    """Run retrieval + rules exactly as `verify` does, for every candidate.

    `label_key` chooses which label counts as ground truth ("correct" for
    the execution label, "strict_correct" for the meaning-aware label).

    Refinement only changes which checks are retrieved, never what a rule
    finds on a query, so experiments can pass a shared `rule_cache` dict to
    run each (query, rule, parameters) combination once.
    """
    observations = []
    for candidate in candidates:
        connection = connections[candidate["database_id"]]
        prepared = _prepare(candidate, connection, rule_cache)
        if prepared is None:
            continue
        tree, terms, shape = prepared

        observation = Observation(
            candidate_id=candidate["id"],
            group=candidate["group"],
            database_id=candidate["database_id"],
            question=candidate["question"],
            sql=candidate["sql"],
            correct=candidate[label_key],
            terms=terms,
            shape=shape,
        )
        retrieved = retrieve(
            candidate["question"],
            candidate["sql"],
            candidate["database_id"],
            checks,
            top_k=top_k,
            min_confidence=min_confidence,
        )
        for check in retrieved:
            parameters = check.diagnostic.get("parameters", {})
            cache_key = (candidate["id"], check.rule_id, json.dumps(parameters, sort_keys=True))
            if rule_cache is not None and cache_key in rule_cache:
                finding = rule_cache[cache_key]
            else:
                finding = run_rule(check.rule_id, candidate["question"], tree, connection, parameters)
                if rule_cache is not None:
                    rule_cache[cache_key] = finding
            if finding is not None:
                observation.fired[check.id] = finding.get("evidence", "")
        observations.append(observation)
    return observations


def _prepare(candidate: dict[str, Any], connection: Any, cache: dict | None):
    """Validate and parse a candidate once; return (tree, terms, shape) or None."""
    key = ("prepared", candidate["id"])
    if cache is not None and key in cache:
        return cache[key]
    tree, error = validate_read_only_select(candidate["sql"], get_table_names(connection))
    prepared = None
    if not error:
        shape = sql_features(sqlglot.parse_one(candidate["sql"], read="duckdb"))
        prepared = (tree, question_terms(candidate["question"]), shape)
    if cache is not None:
        cache[key] = prepared
    return prepared
