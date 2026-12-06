#!/usr/bin/env python
"""Re-run and check the team-authored stress prompts in data/examples/stress_prompts.jsonl.

For every answerable prompt: the reference SQL must run on DuckDB, return the stored
expected rows, agree with the original SQLite file, and the listed common wrong SQL must
return something different. Underspecified prompts must not carry a gold SQL.

Run from the repo root:
    python scripts/validate_stress_prompts.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import duckdb

DEFAULT_FILE = "data/examples/stress_prompts.jsonl"
DUCKDB = {"store_1": "data/duckdb/store_1.duckdb", "concert_singer": "data/duckdb/concert_singer.duckdb"}
SQLITE = {"store_1": "data/raw/store_1/store_1.sqlite", "concert_singer": "data/raw/concert_singer.sqlite"}
BEHAVIORS = {"clarify_or_state_assumption", "unsupported_or_clarify"}
GOLDEN = ["data/examples/golden_verified.jsonl", "data/examples/store_1_golden_verified.jsonl"]


def norm(rows, ordered=True):
    out = [[round(v, 2) if isinstance(v, float) else v for v in r] for r in rows]
    return out if ordered else sorted(out, key=repr)


def load(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def run_duckdb(db, sql):
    con = duckdb.connect(DUCKDB[db], read_only=True)
    try:
        return [list(r) for r in con.execute(sql).fetchall()]
    finally:
        con.close()


def run_sqlite(db, sql):
    con = sqlite3.connect(f"file:{SQLITE[db]}?mode=ro", uri=True)
    try:
        return [list(r) for r in con.execute(sql).fetchall()]
    finally:
        con.close()


def check_answerable(r):
    problems = []
    ordered = r["order_matters"]
    expected = norm(r["expected_rows"], ordered)
    if not expected:
        problems.append("expected result is empty")
    got = norm(run_duckdb(r["database_id"], r["reference_sql"]), ordered)
    if got != expected:
        problems.append("DuckDB result differs from expected_rows")
    if Path(SQLITE[r["database_id"]]).exists():
        if norm(run_sqlite(r["database_id"], r["reference_sql"]), ordered) != expected:
            problems.append("SQLite result differs from expected_rows")
    wrong = r.get("common_wrong_sql")
    if wrong and norm(run_duckdb(r["database_id"], wrong), ordered) == expected:
        problems.append("common_wrong_sql returns the same result as the reference")
    return problems


def check_underspecified(r):
    problems = []
    if r.get("reference_sql"):
        problems.append("underspecified prompt must not have a gold SQL")
    if r.get("expected_behavior") not in BEHAVIORS:
        problems.append(f"expected_behavior must be one of {sorted(BEHAVIORS)}")
    if not r.get("acceptance_criteria"):
        problems.append("missing acceptance_criteria")
    return problems


def validate(path=DEFAULT_FILE):
    rows = load(path)
    results = {}
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)):
        results["_file"] = ["duplicate ids"]
    golden_ids = {g["id"] for f in GOLDEN if Path(f).exists() for g in load(f)}
    for r in rows:
        problems = []
        if r["id"] in golden_ids:
            problems.append("id collides with a golden pair")
        if "not from Spider" not in r.get("source", ""):
            problems.append("source must mark the prompt as team-authored")
        if r["database_id"] not in DUCKDB:
            problems.append("unknown database_id")
        elif r["kind"] == "answerable":
            problems += check_answerable(r)
        elif r["kind"] == "underspecified":
            problems += check_underspecified(r)
        else:
            problems.append("kind must be answerable or underspecified")
        results[r["id"]] = problems
    return rows, results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=DEFAULT_FILE)
    args = ap.parse_args()
    rows, results = validate(args.file)
    for r in rows:
        problems = results[r["id"]]
        tier = r.get("complexity_tier", "-")
        print(f"{r['id']:10} {r['database_id']:15} {r['kind']:14} {tier:16} {'OK' if not problems else 'FAIL'}")
        for p in problems:
            print("    -", p)
    answerable = sum(r["kind"] == "answerable" for r in rows)
    failed = [k for k, v in results.items() if v]
    print(f"\n{len(rows)} prompts ({answerable} answerable, {len(rows) - answerable} underspecified); {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()