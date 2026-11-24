
"""Verify store_1 SQL against SQLite and DuckDB."""

import csv
import json
import sqlite3
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQLITE_DB = ROOT / "data/raw/store_1/store_1.sqlite"
GOLDEN = ROOT / "data/examples/store_1_golden_reviewed.jsonl"
REPORT = ROOT / "data/examples/store_1_duckdb_audit.csv"

DEBUG_ID = "store_1_spider_train_00008"


def quote_identifier(s):
    return '"' + s.replace('"', '""') + '"'


def type_for_duckdb(sqlite_type):
    t = (sqlite_type or "").upper()

    if "INT" in t:
        return "BIGINT"
    if "DATE" in t or "TIME" in t:
        return "VARCHAR"
    if "NUMERIC" in t or "DECIMAL" in t:
        return "DOUBLE"
    if "REAL" in t or "FLOAT" in t:
        return "DOUBLE"

    return "VARCHAR"


def normalize_value(x):
    if isinstance(x, (float, Decimal)):
        return ("number", round(float(x), 5))
    if isinstance(x, int):
        return ("number", x)

    return ("value", x)


def normalize_rows(rows):
    return Counter(
        repr(tuple(normalize_value(v) for v in row))
        for row in rows
    )


def main():
    try:
        import duckdb
    except ImportError as e:
        raise SystemExit(
            "DuckDB is not installed. Run: python -m pip install duckdb"
        ) from e

    if not SQLITE_DB.exists() or not GOLDEN.exists():
        raise SystemExit(
            "Missing store_1.sqlite or store_1_golden_reviewed.jsonl."
        )

    # Open SQLite and create an in-memory DuckDB database
    src = sqlite3.connect(
        f"{SQLITE_DB.as_uri()}?mode=ro",
        uri=True
    )
    dst = duckdb.connect(database=":memory:")

    tables = [
        r[0]
        for r in src.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]

    # Copy SQLite tables into DuckDB
    for table in tables:
        cols = src.execute(
            f"PRAGMA table_info({quote_identifier(table)})"
        ).fetchall()

        declaration = ", ".join(
            f"{quote_identifier(c[1])} {type_for_duckdb(c[2])}"
            for c in cols
        )

        dst.execute(
            f"CREATE TABLE {quote_identifier(table)} ({declaration})"
        )

        data = src.execute(
            f"SELECT * FROM {quote_identifier(table)}"
        ).fetchall()

        if data:
            placeholders = ", ".join("?" for _ in cols)
            dst.executemany(
                f"INSERT INTO {quote_identifier(table)} "
                f"VALUES ({placeholders})",
                data
            )

        print(f"Loaded {table}: {len(data)} rows")

    # Load golden SQL pairs
    records = [
        json.loads(s)
        for s in GOLDEN.read_text(
            encoding="utf-8-sig"
        ).splitlines()
        if s.strip()
    ]

    results = []

    for r in records:
        try:
            sqlite_rows = src.execute(
                r["reference_sql"]
            ).fetchall()

            duckdb_rows = dst.execute(
                r["reference_sql"]
            ).fetchall()

            match = (
                normalize_rows(sqlite_rows)
                == normalize_rows(duckdb_rows)
            )

            status = "pass" if match else "different_result"
            error = ""

            # Debug the remaining mismatched query
            if r["id"] == DEBUG_ID:
                print("\n" + "=" * 60)
                print("DEBUGGING:", DEBUG_ID)
                print("=" * 60)

                print("\nQuestion:")
                print(r["question"])

                print("\nSQL:")
                print(r["reference_sql"])

                print("\nSQLite results:")
                for row in sqlite_rows:
                    print(row)

                print("\nDuckDB results:")
                for row in duckdb_rows:
                    print(row)

                print("\nRows only in SQLite:")
                print(
                    list(
                        normalize_rows(sqlite_rows)
                        - normalize_rows(duckdb_rows)
                    )
                )

                print("\nRows only in DuckDB:")
                print(
                    list(
                        normalize_rows(duckdb_rows)
                        - normalize_rows(sqlite_rows)
                    )
                )

                print("\nMatch:", match)
                print("=" * 60)

        except Exception as exc:
            status = "execution_error"
            match = False
            error = str(exc)
            sqlite_rows = []
            duckdb_rows = []

        results.append({
            "id": r["id"],
            "status": status,
            "sqlite_rows": len(sqlite_rows),
            "duckdb_rows": len(duckdb_rows),
            "same_result": match,
            "error": error
        })

        print(r["id"], status)

    # Save audit report
    REPORT.parent.mkdir(parents=True, exist_ok=True)

    with REPORT.open(
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=results[0].keys()
        )
        writer.writeheader()
        writer.writerows(results)

    print("\n========== VERIFICATION SUMMARY ==========")
    print(
        f"Passed: "
        f"{sum(x['status'] == 'pass' for x in results)}"
        f"/{len(results)}"
    )
    print("Report:", REPORT)

    src.close()
    dst.close()


if __name__ == "__main__":
    main()
