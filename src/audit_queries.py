
import csv
import json
import sqlite3
from pathlib import Path

# Project paths
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data/raw/concert_singer.sqlite"
QUESTIONS_PATH = ROOT / "data/examples/golden_verified.jsonl"
OUTPUT_PATH = ROOT / "data/examples/audit_verified.csv"


def load_questions():
    questions = []

    with open(QUESTIONS_PATH, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                questions.append(json.loads(line))

    return questions


def audit_queries():
    questions = load_questions()

    # Open database in read-only mode
    conn = sqlite3.connect(
        f"{DB_PATH.as_uri()}?mode=ro",
        uri=True
    )

    results = []
    successful = 0
    errors = 0
    empty_results = 0

    for item in questions:
        question_id = item["id"]
        question = item["question"]
        sql = item["reference_sql"]

        print(f"\n--- {question_id} ---")
        print(f"Question: {question}")
        print(f"SQL: {sql}")

        status = "success"
        error_message = ""
        row_count = 0
        preview = []

        try:
            # Reference queries should be read-only SELECT queries
            conn.set_authorizer(
                lambda action, arg1, arg2, db, source:
                sqlite3.SQLITE_DENY
                if action in (
                    sqlite3.SQLITE_INSERT,
                    sqlite3.SQLITE_UPDATE,
                    sqlite3.SQLITE_DELETE,
                    sqlite3.SQLITE_DROP_TABLE,
                    sqlite3.SQLITE_ALTER_TABLE
                )
                else sqlite3.SQLITE_OK
            )

            cursor = conn.execute(sql)
            rows = cursor.fetchall()

            row_count = len(rows)
            preview = rows[:5]

            if row_count == 0:
                status = "empty_result"
                empty_results += 1
            else:
                successful += 1

            print(f"Status: {status}")
            print(f"Rows returned: {row_count}")
            print(f"Preview: {preview}")

        except sqlite3.Error as e:
            status = "error"
            error_message = str(e)
            errors += 1

            print(f"ERROR: {error_message}")

        results.append({
            "id": question_id,
            "database_id": item["database_id"],
            "question": question,
            "reference_sql": sql,
            "source": item.get("source", ""),
            "split": item.get("split", ""),
            "execution_status": status,
            "row_count": row_count,
            "result_preview": repr(preview),
            "error_message": error_message,
            "verification_status": "pending_review",
            "notes": ""
        })

    conn.close()

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)

    print("\n========== AUDIT SUMMARY ==========")
    print(f"Total questions: {len(questions)}")
    print(f"Successful (nonempty): {successful}")
    print(f"Empty results: {empty_results}")
    print(f"Execution errors: {errors}")
    print(f"Audit saved to: {OUTPUT_PATH}")
    print("All questions still require logical verification.")


if __name__ == "__main__":
    audit_queries()
