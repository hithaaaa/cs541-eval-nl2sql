"""Does feedback-based refinement of checks reduce false alarms without losing detection?

Run from the project root (after build_refinement_dataset.py; no API key needed):

    python scripts/run_refinement_experiment.py

Steps
  1. Run the original check memory (data/memory/original_checks.jsonl) on
     every candidate in data/refinement/candidates.jsonl.
  2. Refine the checks using only the feedback split (refinement/refine.py).
  3. Compare original and refined checks on the held-out test split:
       original                 the memory before refinement
       refined                  + learned applicability conditions
       refined + deactivation   + skip checks whose feedback precision < 0.5
       refined (strict labels)  conditions learned from meaning-aware labels
     Each arm is scored under both labels (execution and strict).
  4. Paired bootstrap 95% intervals (resampling question groups).
  5. 5-fold cross-validation over question groups.
  6. Sensitivity of the two refinement settings.

Outputs in data/runs/refinement/:
  report.md            tables for the README / write-up
  results.json         every number in report.md
  refinement_log.json  each condition, why it was added, and example questions
and data/memory/refined_checks.jsonl (checks refined on the feedback split).
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402

from sql_check_memory.refinement.feedback import collect_feedback  # noqa: E402
from sql_check_memory.refinement.metrics import paired_bootstrap, summarize, verdicts_from  # noqa: E402
from sql_check_memory.refinement.refine import refine_checks  # noqa: E402
from sql_check_memory.store import CheckStore  # noqa: E402

CANDIDATES = ROOT / "data/refinement/candidates.jsonl"
ORIGINAL = ROOT / "data/memory/original_checks.jsonl"
REFINED = ROOT / "data/memory/refined_checks.jsonl"
OUT = ROOT / "data/runs/refinement"
DEACTIVATE_BELOW = 0.5
LABELS = {"execution": "correct", "strict": "strict_correct"}
METRICS = ("precision", "recall", "f1", "false_alarm_rate", "verdict_accuracy", "answer_accuracy")


def main() -> None:
    candidates = [json.loads(line) for line in CANDIDATES.read_text(encoding="utf-8").splitlines() if line.strip()]
    connections = {
        name: duckdb.connect(str(ROOT / "data" / "duckdb" / f"{name}.duckdb"), read_only=True)
        for name in ("concert_singer", "store_1")
    }
    original = CheckStore(ORIGINAL).load()
    feedback_set = [c for c in candidates if c["split"] == "feedback"]
    test_set = [c for c in candidates if c["split"] == "test"]

    rule_cache: dict = {}

    def run(checks, rows, label="execution", min_confidence=0.0):
        return collect_feedback(
            checks, rows, connections,
            label_key=LABELS[label], min_confidence=min_confidence, rule_cache=rule_cache,
        )

    # 1-2. Feedback, then refinement (execution labels, and strict labels as a contrast).
    refined, log = refine_checks(original, run(original, feedback_set, "execution"))
    refined_strict, log_strict = refine_checks(original, run(original, feedback_set, "strict"))

    arms = {
        "original": (original, 0.0),
        "refined": (refined, 0.0),
        "refined + deactivation": (refined, DEACTIVATE_BELOW),
        "refined (strict labels)": (refined_strict, 0.0),
    }

    # 3. Held-out comparison under both labels, plus in-sample (feedback) numbers.
    results = {"test": {}, "feedback": {}, "bootstrap": {}, "per_check": {}, "per_database": {}}
    test_runs = {}
    for label in LABELS:
        for arm, (checks, threshold) in arms.items():
            observations = run(checks, test_set, label, threshold)
            test_runs[(arm, label)] = observations
            results["test"].setdefault(label, {})[arm] = summarize(verdicts_from(observations))
            results["feedback"].setdefault(label, {})[arm] = summarize(
                verdicts_from(run(checks, feedback_set, label, threshold))
            )
            for database_id in ("concert_singer", "store_1"):
                subset = [o for o in observations if o.database_id == database_id]
                results["per_database"].setdefault(label, {}).setdefault(database_id, {})[arm] = summarize(
                    verdicts_from(subset)
                )

    # 4. Paired bootstrap: each refined arm minus the original, same test queries.
    for label in LABELS:
        base = verdicts_from(test_runs[("original", label)])
        for arm in list(arms)[1:]:
            other = verdicts_from(test_runs[(arm, label)])
            results["bootstrap"].setdefault(label, {})[arm] = {
                metric: paired_bootstrap(base, other, metric) for metric in METRICS
            }

    results["per_check"] = per_check_table(test_runs[("original", "execution")], test_runs[("refined", "execution")], original)
    results["false_alarm_analysis"] = false_alarm_analysis(
        test_runs[("original", "execution")], test_runs[("refined", "execution")], test_set
    )

    # 5. Cross-validation over question groups.
    results["cross_validation"] = cross_validate(candidates, original, run)

    # 6. Sensitivity of the refinement settings (execution labels, main split).
    results["sensitivity"] = sensitivity(original, run(original, feedback_set), test_set, run)

    results["dataset"] = dataset_summary(candidates)
    write_outputs(results, refined, log, log_strict)
    print((OUT / "report.md").read_text(encoding="utf-8"))


def per_check_table(before, after, checks) -> list[dict]:
    """Detections and false alarms of each check on the test split, before vs after."""
    rows = []
    for check in checks:
        row = {"check_id": check.id, "rule_id": check.rule_id}
        for name, observations in (("original", before), ("refined", after)):
            fired = [o for o in observations if check.id in o.fired]
            row[name] = {
                "detections": sum(1 for o in fired if not o.correct),
                "false_alarms": sum(1 for o in fired if o.correct),
            }
        if row["original"]["detections"] or row["original"]["false_alarms"]:
            rows.append(row)
    return rows


def false_alarm_analysis(before, after, test_set) -> dict:
    """Split test false alarms into lucky-but-wrong queries and genuinely valid ones.

    A "lucky" query returns the gold result on this snapshot even though it
    was made by a meaning-changing mutation (strict label = wrong). A check
    that flags it has found a real mistake the execution label cannot see.
    """
    strict = {c["id"]: c["strict_correct"] for c in test_set}
    analysis = {}
    for name, observations in (("original", before), ("refined", after)):
        alarms = [o for o in observations if o.flagged and o.correct]
        genuine = [o for o in alarms if strict[o.candidate_id]]
        by_check: dict[str, list[str]] = {}
        for obs in genuine:
            for check_id in obs.fired:
                by_check.setdefault(check_id, []).append(obs.question)
        analysis[name] = {
            "false_alarms": len(alarms),
            "lucky_but_wrong": len(alarms) - len(genuine),
            "genuinely_valid": len(genuine),
            "genuine_by_check": {k: {"count": len(v), "examples": sorted(set(v))[:4]} for k, v in sorted(by_check.items())},
        }
    return analysis


def cross_validate(candidates, original, run, folds: int = 5) -> dict:
    """Refine on k-1 folds of question groups, test on the held-out fold, k times."""
    forced = {c["group"] for c in candidates if c["source"] == "previous_eval"}
    groups = sorted({c["group"] for c in candidates if c["group"] not in forced})
    random.Random("cv").shuffle(groups)
    fold_of = {group: index % folds for index, group in enumerate(groups)}

    pooled = {label: {"original": [], "refined": []} for label in LABELS}
    per_fold = []
    for fold in range(folds):
        train = [c for c in candidates if fold_of.get(c["group"]) != fold]
        held_out = [c for c in candidates if fold_of.get(c["group"]) == fold]
        refined, _ = refine_checks(original, run(original, train, "execution"))
        fold_row = {"fold": fold, "test_queries": len(held_out)}
        for label in LABELS:
            before = verdicts_from(run(original, held_out, label))
            after = verdicts_from(run(refined, held_out, label))
            pooled[label]["original"] += before
            pooled[label]["refined"] += after
            fold_row[label] = {
                "original": {m: summarize(before)[m] for m in METRICS},
                "refined": {m: summarize(after)[m] for m in METRICS},
            }
        per_fold.append(fold_row)

    summary = {}
    for label in LABELS:
        summary[label] = {
            "original": summarize(pooled[label]["original"]),
            "refined": summarize(pooled[label]["refined"]),
            "bootstrap": {
                metric: paired_bootstrap(pooled[label]["original"], pooled[label]["refined"], metric)
                for metric in METRICS
            },
        }
    return {"folds": folds, "pooled": summary, "per_fold": per_fold}


def sensitivity(original, feedback_observations, test_set, run) -> list[dict]:
    """Test-set results for different MIN_GROUPS and DETECTION_COST settings."""
    rows = []
    for min_groups in (1, 2, 3):
        for cost in (1.0, 2.0, 4.0):
            refined, log = refine_checks(original, feedback_observations, min_groups=min_groups, detection_cost=cost)
            metrics = summarize(verdicts_from(run(refined, test_set)))
            rows.append({
                "min_groups": min_groups,
                "detection_cost": cost,
                "conditions": sum(len(entry["conditions"]) for entry in log),
                **{m: metrics[m] for m in METRICS},
            })
    return rows


def dataset_summary(candidates) -> dict:
    summary = {}
    for split in ("feedback", "test"):
        rows = [c for c in candidates if c["split"] == split]
        summary[split] = {
            "candidates": len(rows),
            "groups": len({c["group"] for c in rows}),
            "correct_execution": sum(c["correct"] for c in rows),
            "correct_strict": sum(c["strict_correct"] for c in rows),
        }
    return summary


# ----- output --------------------------------------------------------------------


def write_outputs(results, refined, log, log_strict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    (OUT / "refinement_log.json").write_text(
        json.dumps({"execution_labels": log, "strict_labels": log_strict}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with REFINED.open("w", encoding="utf-8", newline="\n") as handle:
        for check in refined:
            handle.write(json.dumps(check.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
    (OUT / "report.md").write_text(render_report(results, log), encoding="utf-8")


def _pct(value: float) -> str:
    return f"{100 * value:.1f}"


def _diff(entry: dict) -> str:
    return f"{100 * entry['difference']:+.1f} [{100 * entry['ci_low']:+.1f}, {100 * entry['ci_high']:+.1f}]"


def render_report(results: dict, log: list[dict]) -> str:
    lines = ["# Feedback-based refinement: results", ""]
    data = results["dataset"]
    lines += [
        f"Feedback split: {data['feedback']['candidates']} queries in {data['feedback']['groups']} question groups. "
        f"Test split: {data['test']['candidates']} queries in {data['test']['groups']} groups never seen during refinement.",
        "All numbers are percentages. Intervals are paired bootstrap 95% CIs over question groups (refined minus original).",
        "",
    ]
    for label in LABELS:
        lines += [f"## Held-out test, {label} labels", "", "| Arm | Precision | Recall | F1 | False-alarm rate | Verdict accuracy | Answer accuracy |", "|---|---|---|---|---|---|---|"]
        for arm, m in results["test"][label].items():
            lines.append(f"| {arm} | {_pct(m['precision'])} | {_pct(m['recall'])} | {_pct(m['f1'])} | {_pct(m['false_alarm_rate'])} | {_pct(m['verdict_accuracy'])} | {_pct(m['answer_accuracy'])} |")
        lines += ["", "| Change vs original | Precision | Recall | F1 | False-alarm rate | Answer accuracy |", "|---|---|---|---|---|---|"]
        for arm, b in results["bootstrap"][label].items():
            lines.append(f"| {arm} | {_diff(b['precision'])} | {_diff(b['recall'])} | {_diff(b['f1'])} | {_diff(b['false_alarm_rate'])} | {_diff(b['answer_accuracy'])} |")
        lines.append("")

    cv = results["cross_validation"]
    lines += [f"## {cv['folds']}-fold cross-validation (refined on execution labels)", "", "| Labels | Arm | Precision | Recall | F1 | False-alarm rate | Answer accuracy |", "|---|---|---|---|---|---|---|"]
    for label in LABELS:
        for arm in ("original", "refined"):
            m = cv["pooled"][label][arm]
            lines.append(f"| {label} | {arm} | {_pct(m['precision'])} | {_pct(m['recall'])} | {_pct(m['f1'])} | {_pct(m['false_alarm_rate'])} | {_pct(m['answer_accuracy'])} |")
        b = cv["pooled"][label]["bootstrap"]
        lines.append(f"| {label} | change | {_diff(b['precision'])} | {_diff(b['recall'])} | {_diff(b['f1'])} | {_diff(b['false_alarm_rate'])} | {_diff(b['answer_accuracy'])} |")
    lines.append("")

    lines += ["## Per-check results on the test split (execution labels)", "", "| Check | Rule | Detections before → after | False alarms before → after |", "|---|---|---|---|"]
    for row in results["per_check"]:
        lines.append(f"| {row['check_id']} | {row['rule_id']} | {row['original']['detections']} → {row['refined']['detections']} | {row['original']['false_alarms']} → {row['refined']['false_alarms']} |")
    lines.append("")

    fa = results["false_alarm_analysis"]
    lines += ["## What the remaining false alarms are (test split, execution labels)", "",
              "| Arm | False alarms | Lucky but wrong (check was right) | Genuinely valid |", "|---|---|---|---|"]
    for arm in ("original", "refined"):
        lines.append(f"| {arm} | {fa[arm]['false_alarms']} | {fa[arm]['lucky_but_wrong']} | {fa[arm]['genuinely_valid']} |")
    lines += ["", "Genuine false alarms left after refinement, by check:", ""]
    for check_id, item in fa["refined"]["genuine_by_check"].items():
        lines.append(f"- {check_id}: {item['count']} (e.g. \"{item['examples'][0]}\")")
    lines.append("")

    lines += ["## Conditions learned from the feedback split (execution labels)", ""]
    for entry in log:
        if not entry["conditions"]:
            continue
        lines.append(f"**{entry['check_id']}**: feedback false alarms {entry['feedback_before']['false_alarms']} → {entry['feedback_after']['false_alarms']}, detections {entry['feedback_before']['detections']} → {entry['feedback_after']['detections']}, confidence {entry['confidence']}")
        for item in entry["conditions"]:
            lines.append(f"- {item['condition']} (removes {item['false_alarms_removed']} false alarms from {item['groups']} groups, loses {item['detections_lost']} detections)")
        lines.append("")

    lines += ["## Sensitivity (test split, execution labels)", "", "| Min groups | Detection cost | Conditions | Precision | Recall | F1 | False-alarm rate |", "|---|---|---|---|---|---|---|"]
    for row in results["sensitivity"]:
        lines.append(f"| {row['min_groups']} | {row['detection_cost']:.0f} | {row['conditions']} | {_pct(row['precision'])} | {_pct(row['recall'])} | {_pct(row['f1'])} | {_pct(row['false_alarm_rate'])} |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
