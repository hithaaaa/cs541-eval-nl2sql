"""Verification metrics and paired bootstrap confidence intervals.

A query is "flagged" when at least one check fires on it.

    precision        flagged queries that really are wrong
    recall           wrong queries that get flagged (error detection)
    f1               harmonic mean of the two
    false_alarm_rate correct queries that get flagged
    verdict_accuracy queries where flagged == wrong
    answer_accuracy  correct answers among the queries the verifier lets
                     through: what a user sees if flagged answers are held back
    coverage         share of queries let through
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from typing import Any

Verdict = tuple[str, bool, bool]  # (group, flagged, actually_wrong)


def summarize(verdicts: Sequence[Verdict]) -> dict[str, float]:
    """Compute all metrics for a list of (group, flagged, wrong) verdicts."""
    tp = sum(1 for _, flagged, wrong in verdicts if flagged and wrong)
    fp = sum(1 for _, flagged, wrong in verdicts if flagged and not wrong)
    fn = sum(1 for _, flagged, wrong in verdicts if not flagged and wrong)
    tn = sum(1 for _, flagged, wrong in verdicts if not flagged and not wrong)
    n = tp + fp + fn + tn

    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    return {
        "queries": n,
        "wrong": tp + fn,
        "flagged": tp + fp,
        "true_positives": tp,
        "false_positives": fp,
        "precision": precision,
        "recall": recall,
        "f1": _ratio(2 * precision * recall, precision + recall),
        "false_alarm_rate": _ratio(fp, fp + tn),
        "verdict_accuracy": _ratio(tp + tn, n),
        "answer_accuracy": _ratio(tn, tn + fn),
        "coverage": _ratio(tn + fn, n),
    }


def paired_bootstrap(
    verdicts_a: Sequence[Verdict],
    verdicts_b: Sequence[Verdict],
    metric: str,
    samples: int = 1000,
    seed: int = 7,
) -> dict[str, float]:
    """95% interval for metric(B) - metric(A), resampling whole question groups.

    A and B must be verdicts for the same queries in the same order.
    Resampling groups (not single queries) respects that paraphrases and
    variants of one question are not independent.
    """
    by_group: dict[str, list[int]] = {}
    for index, (group, _, _) in enumerate(verdicts_a):
        by_group.setdefault(group, []).append(index)
    groups = sorted(by_group)
    rng = random.Random(seed)

    differences = []
    for _ in range(samples):
        indices = [i for g in (rng.choice(groups) for _ in groups) for i in by_group[g]]
        a = summarize([verdicts_a[i] for i in indices])[metric]
        b = summarize([verdicts_b[i] for i in indices])[metric]
        differences.append(b - a)
    differences.sort()

    observed = summarize(verdicts_b)[metric] - summarize(verdicts_a)[metric]
    return {
        "difference": observed,
        "ci_low": differences[int(0.025 * samples)],
        "ci_high": differences[int(0.975 * samples) - 1],
    }


def verdicts_from(observations: Sequence[Any], flagged: Callable[[Any], bool] | None = None) -> list[Verdict]:
    """Turn feedback observations into verdict tuples."""
    rule = flagged or (lambda obs: obs.flagged)
    return [(obs.group, rule(obs), not obs.correct) for obs in observations]


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0
