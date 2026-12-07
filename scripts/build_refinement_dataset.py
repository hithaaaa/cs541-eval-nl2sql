"""Build the labeled query set for the feedback-refinement experiment.

Run from the project root (no API key needed):

    python scripts/build_refinement_dataset.py

Every candidate is a (question, SQL) pair labeled correct or incorrect by
executing it and comparing with the gold answer, the same protocol the rest
of the project uses. Candidates come from four places:

  gold          verified gold SQL (repo gold where available, otherwise Spider)
  model         saved model outputs (data/runs/development_baseline, store_1_baseline)
  mutation      automatic variants of each gold query (sql_check_memory.refinement.mutations)
  previous_eval the hand-written pairs and probes from earlier evaluations

Two labels are stored for each candidate:

  correct         execution label: same result as the gold query (project protocol)
  strict_correct  also requires that the SQL was not produced by a
                  meaning-changing mutation. A query that drops "Martins"
                  from "Eduardo Martins" can still return the right row on
                  this snapshot; the execution label calls it correct, the
                  strict label calls it wrong.

Questions that share a gold query (Spider asks each query twice, in different
words) or share wording are put in one *group*. Groups are split half/half
into a feedback set and a test set per database, so the test set contains
only queries the refinement step has never seen. Groups that contain
previous-evaluation examples always go to feedback: they are the "previous
evaluations" the refinement learns from.

Output: data/refinement/candidates.jsonl
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402
import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from sql_check_memory.corpus import _queries_are_equivalent  # noqa: E402
from sql_check_memory.database import get_table_names, load_relationships  # noqa: E402
from sql_check_memory.refinement.features import normalize_text  # noqa: E402
from sql_check_memory.refinement.mutations import MEANING_PRESERVING, mutate  # noqa: E402
from sql_check_memory.retrieval import validate_read_only_select  # noqa: E402

DATABASES = ("concert_singer", "store_1")
OUTPUT = ROOT / "data" / "refinement" / "candidates.jsonl"


def main() -> None:
    """Collect, label, group and split all candidates, then write them out."""
    connections = {name: _connect(name) for name in DATABASES}
    questions = load_questions(connections)
    candidates = []

    for question in questions.values():
        connection = connections[question["database_id"]]
        context = MutationContext(connection, question["database_id"])
        candidates.append(_candidate(question, question["gold_sql"], "gold", None))
        tree = sqlglot.parse_one(question["gold_sql"], read="duckdb")
        for operator, mutated in mutate(tree, context):
            candidates.append(_candidate(question, mutated.sql(dialect="duckdb"), "mutation", operator))

    candidates += load_model_outputs(questions)
    candidates += load_previous_evaluations()

    labeled = label(candidates, connections)
    assign_groups_and_splits(labeled)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as handle:
        for index, candidate in enumerate(labeled):
            candidate["id"] = f"cand-{index:04d}"
            handle.write(json.dumps(candidate, ensure_ascii=False) + "\n")

    _print_summary(labeled)


# ----- questions and gold SQL -----------------------------------------------


def load_questions(connections: dict) -> dict[str, dict]:
    """Return one entry per distinct question, keyed by normalized text.

    Repo gold (already audited by the team) wins over the Spider conversion.
    """
    questions: dict[str, dict] = {}

    for path in ("data/examples/golden_verified.jsonl", "data/examples/store_1_golden_verified.jsonl"):
        for row in _read_jsonl(ROOT / path):
            database_id = row.get("database_id", "concert_singer")
            _add_question(questions, database_id, row["question"], row["reference_sql"], "repo_gold")

    for row in _read_jsonl(ROOT / "data/raw/spider_questions/concert_singer_store_1.jsonl"):
        sql = oracle_to_duckdb(row["oracle_sql"])
        if not _executes(connections[row["database_id"]], sql):
            sql = _cast_stadium_ids(sql)  # Spider compares BIGINT with VARCHAR ids
        if _executes(connections[row["database_id"]], sql):
            _add_question(questions, row["database_id"], row["question"], sql, "spider")
    return questions


def oracle_to_duckdb(sql: str) -> str:
    """Convert the Oracle-dialect Spider query and drop the schema prefix."""
    tree = sqlglot.parse_one(sql, read="oracle")
    for table in tree.find_all(exp.Table):
        table.set("db", None)
    return tree.sql(dialect="duckdb")


def _cast_stadium_ids(sql: str) -> str:
    """Fix the one Spider pattern that fails in DuckDB: BIGINT id NOT IN (VARCHAR ids)."""
    return sql.replace("WHERE STADIUM_ID NOT IN", "WHERE CAST(STADIUM_ID AS TEXT) NOT IN")


def _add_question(questions: dict, database_id: str, text: str, sql: str, source: str) -> None:
    """Add a question unless the same wording is already present."""
    key = f"{database_id}|{normalize_text(text).strip()}"
    if key not in questions:
        questions[key] = {
            "key": key,
            "database_id": database_id,
            "question": text.strip(),
            "gold_sql": sql.strip().rstrip(";"),
            "gold_source": source,
        }


# ----- other candidate sources ------------------------------------------------


def load_model_outputs(questions: dict) -> list[dict]:
    """Saved SQL written by gpt-6.1-sol in earlier baseline runs."""
    found = []
    for folder, database_id in (
        ("data/runs/development_baseline", "concert_singer"),
        ("data/runs/store_1_baseline", "store_1"),
    ):
        for path in sorted((ROOT / folder).glob("*.json")):
            run = json.loads(path.read_text(encoding="utf-8-sig"))
            key = f"{database_id}|{normalize_text(run['question']).strip()}"
            question = questions.get(key) or {
                "key": key,
                "database_id": database_id,
                "question": run["question"],
                "gold_sql": run["reference_sql"].strip().rstrip(";"),
            }
            sql = run["candidate_sql"].strip().rstrip(";")
            found.append(_candidate(question, sql, f"model:{run.get('model', 'unknown')}", None))
    return found


def load_previous_evaluations() -> list[dict]:
    """Hand-written pairs and probes from earlier milestones and the expanded checks."""
    found = []
    pair_files = (
        "data/examples/mistakes.jsonl",
        "data/splits/induction_mistakes.jsonl",
        "data/examples/expanded_mistakes.jsonl",
    )
    for path in pair_files:
        for row in _read_jsonl(ROOT / path):
            question = _question_from_row(row, row["correct_sql"])
            found.append(_candidate(question, row["incorrect_sql"], "previous_eval", None))
            found.append(_candidate(question, row["correct_sql"], "previous_eval", None))

    for row in _read_jsonl(ROOT / "data/examples/expanded_correct_queries.jsonl"):
        question = _question_from_row(row, row["sql"])
        found.append(_candidate(question, row["sql"], "previous_eval", None))
    return found


def _question_from_row(row: dict, gold_sql: str) -> dict:
    database_id = row.get("database_id", "concert_singer")
    return {
        "key": f"{database_id}|{normalize_text(row['question']).strip()}",
        "database_id": database_id,
        "question": row["question"],
        "gold_sql": gold_sql.strip().rstrip(";"),
    }


def _candidate(question: dict, sql: str, source: str, operator: str | None) -> dict:
    return {
        "question_key": question["key"],
        "database_id": question["database_id"],
        "question": question["question"],
        "sql": sql.strip().rstrip(";"),
        "gold_sql": question["gold_sql"],
        "source": source,
        "mutation": operator,
    }


# ----- labeling, grouping, splitting ------------------------------------------


def label(candidates: list[dict], connections: dict) -> list[dict]:
    """Keep runnable, sandbox-safe candidates and label them by execution."""
    labeled = []
    seen = set()
    for candidate in candidates:
        connection = connections[candidate["database_id"]]
        tables = get_table_names(connection)
        tree, error = validate_read_only_select(candidate["sql"], tables)
        if error or not _executes(connection, candidate["sql"]):
            continue

        fingerprint = (candidate["question_key"], tree.sql(dialect="duckdb"))
        if fingerprint in seen:
            continue
        seen.add(fingerprint)

        correct, _ = _queries_are_equivalent(connection, candidate["sql"], candidate["gold_sql"])
        meaning_changed = candidate["mutation"] is not None and candidate["mutation"] not in MEANING_PRESERVING
        candidate["correct"] = bool(correct)
        candidate["strict_correct"] = bool(correct) and not meaning_changed
        labeled.append(candidate)
    return labeled


def assign_groups_and_splits(candidates: list[dict]) -> None:
    """Group by shared question wording or gold SQL, then split groups per database."""
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(left: str, right: str) -> None:
        parent[find(left)] = find(right)

    for candidate in candidates:
        gold_key = "sql|" + candidate["database_id"] + "|" + _normalize_sql(candidate["gold_sql"])
        union("q|" + candidate["question_key"], gold_key)

    group_ids: dict[str, str] = {}
    for candidate in candidates:
        root = find("q|" + candidate["question_key"])
        group_ids.setdefault(root, "g-" + hashlib.sha1(root.encode()).hexdigest()[:8])
        candidate["group"] = group_ids[root]

    forced_feedback = {c["group"] for c in candidates if c["source"] == "previous_eval"}
    for database_id in DATABASES:
        groups = sorted({c["group"] for c in candidates if c["database_id"] == database_id})
        open_groups = [g for g in groups if g not in forced_feedback]
        random.Random(f"split-{database_id}").shuffle(open_groups)
        test_groups = set(open_groups[: len(open_groups) // 2])
        for candidate in candidates:
            if candidate["database_id"] == database_id:
                candidate["split"] = "test" if candidate["group"] in test_groups else "feedback"


def _normalize_sql(sql: str) -> str:
    try:
        return sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb").lower()
    except Exception:
        return sql.lower()


# ----- database helpers used by the mutation operators ------------------------


class MutationContext:
    """Answers the few schema/data questions the mutation operators ask."""

    def __init__(self, connection, database_id: str) -> None:
        self.connection = connection
        self.columns = defaultdict(list)
        for table, column in connection.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall():
            self.columns[table.lower()].append(column)
        relationships = load_relationships(ROOT / "data" / "duckdb" / f"{database_id}.duckdb")
        self.links = [_parse_relationship(text) for text in relationships]

    def other_value(self, column: exp.Column, value: str) -> str | None:
        """Another stored value of the column the literal is compared with."""
        for table, names in self.columns.items():
            if column.name.lower() in (name.lower() for name in names):
                rows = self.connection.execute(
                    f'SELECT DISTINCT CAST("{column.name}" AS VARCHAR) FROM "{table}" '
                    f'WHERE "{column.name}" IS NOT NULL ORDER BY 1 LIMIT 50'
                ).fetchall()
                others = [row[0] for row in rows if row[0] != value]
                if others:
                    return others[0]
        return None

    def other_column(self, tree: exp.Expression, column: exp.Column) -> str | None:
        """A different column of a table used in the query."""
        tables = [t.name.lower() for t in tree.find_all(exp.Table)]
        for table in tables:
            names = self.columns.get(table, [])
            if column.name.lower() in (n.lower() for n in names):
                others = [n for n in names if n.lower() != column.name.lower()]
                return others[0] if others else None
        return None

    def child_link(self, table: str) -> tuple[str, str, str] | None:
        """(child table, child column, parent column) for a table that others reference."""
        for child_table, child_column, parent_table, parent_column in self.links:
            if parent_table.lower() == table.lower() and child_table.lower() != table.lower():
                return child_table, child_column, parent_column
        return None

    def key_column(self, table: str) -> str | None:
        """The table's first column when it is never NULL (used as a stand-in key)."""
        names = self.columns.get(table.lower())
        if not names:
            return None
        nulls = self.connection.execute(
            f'SELECT COUNT(*) FROM "{table}" WHERE "{names[0]}" IS NULL'
        ).fetchone()[0]
        return names[0] if nulls == 0 else None


def _parse_relationship(text: str) -> tuple[str, str, str, str]:
    left, right = (side.strip() for side in text.split("="))
    child_table, child_column = left.split(".")
    parent_table, parent_column = right.split(".")
    return child_table, child_column, parent_table, parent_column


# ----- small helpers -----------------------------------------------------------


def _connect(name: str):
    connection = duckdb.connect(str(ROOT / "data" / "duckdb" / f"{name}.duckdb"), read_only=True)
    connection.execute("SET threads=1")  # deterministic row order for ties
    return connection


def _executes(connection, sql: str) -> bool:
    try:
        connection.execute(sql).fetchmany(1)
        return True
    except Exception:
        return False


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def _print_summary(candidates: list[dict]) -> None:
    counts = Counter((c["split"], c["database_id"], c["correct"]) for c in candidates)
    groups = Counter((c["split"], c["database_id"]) for c in {(c["group"], c["split"], c["database_id"]): c for c in candidates}.values())
    print(f"{len(candidates)} candidates written to {OUTPUT.relative_to(ROOT)}")
    for split in ("feedback", "test"):
        for database_id in DATABASES:
            print(
                f"  {split:8} {database_id:15} groups={groups[(split, database_id)]:3} "
                f"correct={counts[(split, database_id, True)]:3} incorrect={counts[(split, database_id, False)]:3}"
            )
    by_source = Counter((c["source"].split(":")[0], c["correct"]) for c in candidates)
    print("  by source:", dict(sorted(by_source.items())))
    lucky = sum(1 for c in candidates if c["correct"] and not c["strict_correct"])
    print(f"  correct by execution but meaning changed (lucky): {lucky}")


if __name__ == "__main__":
    main()
