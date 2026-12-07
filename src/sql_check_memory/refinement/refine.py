"""Refine checks from feedback by adding applicability conditions.

For each check, look at the correct queries it flagged (false alarms) and
the incorrect ones it flagged (detections) on the feedback set. Then
greedily add the condition that removes the most false alarms while giving
up as few detections as possible:

    exclude_term          skip the check when the question contains a phrase
    exclude_sql_feature   skip the check when the query has a feature (e.g. LIMIT)
    require_sql_feature   apply the check only when the query has a feature

A condition is accepted only if

    false alarms removed - DETECTION_COST * detections removed > 0

and the removed false alarms come from at least MIN_GROUPS different
question groups, so a condition must generalize beyond one question and
its paraphrase. Finally the check's confidence is set to its smoothed
precision on the feedback set; retrieval can then skip checks whose
confidence stays low (`min_confidence`).

Everything here is deterministic and model-free, and each added condition
is stored in the check's provenance with the evidence that justified it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from ..models import CheckRecord
from .feedback import Observation
from .features import has_term

MIN_GROUPS = 2
DETECTION_COST = 2.0


@dataclass(frozen=True)
class Condition:
    """One applicability condition a refinement can add."""

    kind: str  # exclude_term | exclude_sql_feature | require_sql_feature
    value: str

    def blocks(self, observation: Observation) -> bool:
        """Return true when this condition stops the check from running on the query."""
        if self.kind == "exclude_term":
            return has_term(observation.question, self.value)
        if self.kind == "exclude_sql_feature":
            return self.value in observation.shape
        return self.value not in observation.shape  # require_sql_feature

    def describe(self) -> str:
        labels = {
            "exclude_term": "skip if the question contains",
            "exclude_sql_feature": "skip if the SQL has",
            "require_sql_feature": "only if the SQL has",
        }
        return f"{labels[self.kind]} '{self.value}'"


APPLICABILITY_KEYS = {
    "exclude_term": "exclude_terms",
    "exclude_sql_feature": "exclude_sql_features",
    "require_sql_feature": "require_sql_features",
}


def refine_checks(
    checks: list[CheckRecord],
    feedback: list[Observation],
    min_groups: int = MIN_GROUPS,
    detection_cost: float = DETECTION_COST,
) -> tuple[list[CheckRecord], list[dict]]:
    """Return refined copies of the checks and a readable log of every change."""
    refined, log = [], []
    for check in checks:
        new_check, entry = _refine_one(check, feedback, min_groups, detection_cost)
        refined.append(new_check)
        log.append(entry)
    return refined, log


def _refine_one(
    check: CheckRecord,
    feedback: list[Observation],
    min_groups: int,
    detection_cost: float,
) -> tuple[CheckRecord, dict]:
    fired = [obs for obs in feedback if check.id in obs.fired]
    false_alarms = [obs for obs in fired if obs.correct]
    detections = [obs for obs in fired if not obs.correct]
    entry = {
        "check_id": check.id,
        "rule_id": check.rule_id,
        "feedback_before": {"detections": len(detections), "false_alarms": len(false_alarms)},
        "conditions": [],
    }

    new_check = copy.deepcopy(check)
    while false_alarms:
        choice = _best_condition(false_alarms, detections, min_groups, detection_cost)
        if choice is None:
            break
        condition, removed_alarms, removed_detections = choice

        key = APPLICABILITY_KEYS[condition.kind]
        new_check.applicability.setdefault(key, []).append(condition.value)
        removed_ids = {obs.candidate_id for obs in removed_alarms + removed_detections}
        false_alarms = [obs for obs in false_alarms if obs.candidate_id not in removed_ids]
        detections = [obs for obs in detections if obs.candidate_id not in removed_ids]
        entry["conditions"].append({
            "condition": condition.describe(),
            "kind": condition.kind,
            "value": condition.value,
            "false_alarms_removed": len(removed_alarms),
            "detections_lost": len(removed_detections),
            "groups": len({obs.group for obs in removed_alarms}),
            "example_questions": sorted({obs.question for obs in removed_alarms})[:3],
        })

    if fired:
        new_check.confidence = round((len(detections) + 1) / (len(detections) + len(false_alarms) + 2), 3)
    entry["feedback_after"] = {"detections": len(detections), "false_alarms": len(false_alarms)}
    entry["confidence"] = new_check.confidence

    if entry["conditions"] or fired:
        history = new_check.provenance.setdefault("refinement", [])
        history.append({
            "method": "feedback greedy conditions (refine.py)",
            "conditions": [item["condition"] for item in entry["conditions"]],
            "feedback_before": entry["feedback_before"],
            "feedback_after": entry["feedback_after"],
        })
    return new_check, entry


def _best_condition(
    false_alarms: list[Observation],
    detections: list[Observation],
    min_groups: int,
    detection_cost: float,
) -> tuple[Condition, list[Observation], list[Observation]] | None:
    """Pick the condition with the best false-alarm vs detection trade-off."""
    best = None
    best_key = None
    for condition in _candidate_conditions(false_alarms, detections):
        removed_alarms = [obs for obs in false_alarms if condition.blocks(obs)]
        groups = len({obs.group for obs in removed_alarms})
        if groups < min_groups:
            continue
        removed_detections = [obs for obs in detections if condition.blocks(obs)]
        gain = len(removed_alarms) - detection_cost * len(removed_detections)
        if gain <= 0:
            continue
        # Prefer: larger gain, more groups, fewer lost detections, then SQL
        # conditions before word conditions, then alphabetical (deterministic).
        key = (gain, groups, -len(removed_detections), condition.kind != "exclude_term", condition.value)
        if best_key is None or key > best_key:
            best, best_key = (condition, removed_alarms, removed_detections), key
    return best


def _candidate_conditions(
    false_alarms: list[Observation],
    detections: list[Observation],
) -> set[Condition]:
    """Conditions suggested by the false alarms themselves."""
    conditions = set()
    for obs in false_alarms:
        conditions |= {Condition("exclude_term", term) for term in obs.terms}
        conditions |= {Condition("exclude_sql_feature", feature) for feature in obs.shape}
    for obs in detections:
        conditions |= {Condition("require_sql_feature", feature) for feature in obs.shape}
    return conditions
