"""Measure how well the expanded checks detect their error categories.

Run from the project root:

    python scripts/evaluate_expanded_detection.py
    python scripts/evaluate_expanded_detection.py --store data/memory/checks.jsonl

Inputs
  data/examples/expanded_mistakes.jsonl         wrong/correct SQL pairs, one category each
  data/examples/expanded_correct_queries.jsonl  extra correct queries (false-positive probes)
  data/examples/golden_verified.jsonl           verified gold SQL for concert_singer  } also used
  data/examples/store_1_golden_verified.jsonl   verified gold SQL for store_1         } as probes

Every query goes through the same path as `sql-check-memory verify`:
validate -> retrieve checks from memory -> run their rules. No API key is needed.

Output
  A per-category table on screen, and one auditable JSON line per query in
  data/runs/expanded/detection_results.jsonl.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402

from sql_check_memory.corpus import _queries_are_equivalent  # noqa: E402
from sql_check_memory.database import get_table_names  # noqa: E402
from sql_check_memory.retrieval import retrieve, run_rule, validate_read_only_select  # noqa: E402
from sql_check_memory.store import CheckStore  # noqa: E402


def main() -> None:
    """Score every example and print precision/recall per error category."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", default="data/memory/expanded_checks.jsonl")
    parser.add_argument("--mistakes", default="data/examples/expanded_mistakes.jsonl")
    parser.add_argument("--correct", default="data/examples/expanded_correct_queries.jsonl")
    parser.add_argument(
        "--gold",
        nargs="*",
        default=["data/examples/golden_verified.jsonl", "data/examples/store_1_golden_verified.jsonl"],
        help="Files of verified reference SQL; every reference is treated as a correct query.",
    )
    parser.add_argument("--output", default="data/runs/expanded/detection_results.jsonl")
    parser.add_argument("--top-k", type=int, default=10)
    args = parser.parse_args()

    checks = CheckStore(ROOT / args.store).load()
    connections: dict[str, duckdb.DuckDBPyConnection] = {}
    records = []

    def detect(database_id: str, question: str, sql: str) -> list[dict]:
        connection = _connection(database_id, connections)
        tree, error = validate_read_only_select(sql, get_table_names(connection))
        if error:
            return [{"rule_id": "read_only_guard", "evidence": error}]
        findings = []
        for check in retrieve(question, sql, database_id, checks, args.top_k):
            finding = run_rule(check.rule_id, question, tree, connection, check.diagnostic["parameters"])
            if finding:
                findings.append(finding)
        return findings

    for example in _read_jsonl(ROOT / args.mistakes):
        database_id = example["database_id"]
        connection = _connection(database_id, connections)
        differs = not _queries_are_equivalent(
            connection, example["incorrect_sql"], example["correct_sql"]
        )[0]
        for label, sql in (("incorrect", example["incorrect_sql"]), ("correct", example["correct_sql"])):
            records.append({
                "id": example["id"],
                "database_id": database_id,
                "category": example["error_category"],
                "label": label,
                "results_differ_from_correction": differs,
                "question": example["question"],
                "sql": sql,
                "findings": detect(database_id, example["question"], sql),
            })

    for example in _read_jsonl(ROOT / args.correct):
        records.append({
            "id": example["id"],
            "database_id": example["database_id"],
            "category": None,
            "label": "correct",
            "question": example["question"],
            "sql": example["sql"],
            "findings": detect(example["database_id"], example["question"], example["sql"]),
        })

    for gold_file in args.gold:
        for example in _read_jsonl(ROOT / gold_file):
            database_id = example.get("database_id", "concert_singer")
            sql = example["reference_sql"].strip().rstrip(";")
            records.append({
                "id": example["id"],
                "database_id": database_id,
                "category": None,
                "label": "correct",
                "question": example["question"],
                "sql": sql,
                "findings": detect(database_id, example["question"], sql),
            })

    for connection in connections.values():
        connection.close()

    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    _print_summary(records)
    print(f"\nPer-query details: {output.relative_to(ROOT)}")


def _print_summary(records: list[dict]) -> None:
    """Print true/false positives per rule and query-level detection rates."""
    rules = sorted({r["category"] for r in records if r["category"]})
    counts = {rule: defaultdict(int) for rule in rules}

    for record in records:
        fired = {finding["rule_id"] for finding in record["findings"]}
        for rule in rules:
            if record["label"] == "incorrect" and record["category"] == rule:
                counts[rule]["tp" if rule in fired else "fn"] += 1
            elif record["label"] == "correct" and rule in fired:
                counts[rule]["fp"] += 1

    print(f"{'rule':28} {'caught':>7} {'missed':>7} {'false+':>7} {'precision':>10} {'recall':>7}")
    for rule in rules:
        tp, fn, fp = counts[rule]["tp"], counts[rule]["fn"], counts[rule]["fp"]
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        print(f"{rule:28} {tp:7} {fn:7} {fp:7} {precision:10.2f} {recall:7.2f}")

    incorrect = [r for r in records if r["label"] == "incorrect"]
    correct = [r for r in records if r["label"] == "correct"]
    flagged_incorrect = sum(bool(r["findings"]) for r in incorrect)
    flagged_correct = sum(bool(r["findings"]) for r in correct)
    print(
        f"\nWrong queries flagged by any check:   {flagged_incorrect}/{len(incorrect)}"
        f"\nCorrect queries flagged (false alarm): {flagged_correct}/{len(correct)}"
    )


def _connection(database_id: str, cache: dict) -> duckdb.DuckDBPyConnection:
    """Open each database once, read-only."""
    if database_id not in cache:
        path = ROOT / "data" / "duckdb" / f"{database_id}.duckdb"
        cache[database_id] = duckdb.connect(str(path), read_only=True)
    return cache[database_id]


def _read_jsonl(path: Path) -> list[dict]:
    """Read non-empty JSON lines."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


if __name__ == "__main__":
    main()
