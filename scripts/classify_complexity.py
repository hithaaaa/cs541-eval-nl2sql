#!/usr/bin/env python
"""Extract structural SQL features from the golden reference queries and assign a tier.

The tier rubric is team-defined (see docs/complexity_rubric.md); it is not Spider's
hardness score.

Run from the repo root:
    python scripts/classify_complexity.py
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

import sqlglot
from sqlglot import exp

RUBRIC_VERSION = "v1"
DEFAULT_INPUTS = [
    "data/examples/golden_verified.jsonl",
    "data/examples/store_1_golden_verified.jsonl",
]
AGG_TYPES = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)
SETOP_TYPES = (exp.Union, exp.Intersect, exp.Except)
TIERS = ["T1_simple", "T2_moderate", "T3_complex", "T4_very_complex"]

# Points per feature are applied in score(); tiers by total: 0-1, 2-3, 4-6, 7+.


def parse(sql: str) -> exp.Expression:
    last = None
    for dialect in ("duckdb", "sqlite"):
        try:
            return sqlglot.parse_one(sql, read=dialect)
        except Exception as e:
            last = e
    raise ValueError(f"unparseable SQL: {last}")


def _enclosing_select(node: exp.Expression) -> exp.Select | None:
    """Nearest enclosing SELECT, or None if a CTE is crossed first (CTE bodies are not nested)."""
    cur = node.parent
    while cur is not None:
        if isinstance(cur, exp.CTE):
            return None
        if isinstance(cur, exp.Select):
            return cur
        cur = cur.parent
    return None


def nesting_depths(tree: exp.Expression) -> list[int]:
    """Nesting depth of every SELECT; top level, CTE bodies and set-op branches are 0."""
    def depth(sel: exp.Select) -> int:
        parent = _enclosing_select(sel)
        return 0 if parent is None else 1 + depth(parent)

    return [depth(s) for s in tree.find_all(exp.Select)]


def extract(sql: str) -> dict:
    tree = parse(sql)
    joins = list(tree.find_all(exp.Join))
    tables = {t.name.lower() for t in tree.find_all(exp.Table)}
    aggs = list(tree.find_all(*AGG_TYPES))
    distinct_aggs = [a for a in aggs if isinstance(a.this, exp.Distinct)]
    subqueries = [s for s in tree.find_all(exp.Subquery)]
    in_selects = [i for i in tree.find_all(exp.In) if i.args.get("query") is not None]
    depths = nesting_depths(tree)
    nested_count = sum(1 for d in depths if d > 0)
    setops = list(tree.find_all(*SETOP_TYPES))
    where_preds = 0
    for w in tree.find_all(exp.Where):
        where_preds += 1 + len(list(w.find_all(exp.And))) + len(list(w.find_all(exp.Or)))
    return {
        "num_tables": len(tables),
        "join_count": len(joins),
        "nested_query_count": nested_count,
        "nesting_depth": max(depths, default=0),
        "subquery_expressions": len(subqueries) + len(in_selects) + len(list(tree.find_all(exp.Exists))),
        "aggregate_count": len(aggs),
        "distinct_aggregate_count": len(distinct_aggs),
        "has_group_by": int(tree.find(exp.Group) is not None),
        "has_having": int(tree.find(exp.Having) is not None),
        "has_order_by": int(tree.find(exp.Order) is not None),
        "has_limit": int(tree.find(exp.Limit) is not None),
        "set_op_count": len(setops),
        "window_fn_count": len(list(tree.find_all(exp.Window))),
        "cte_count": len(list(tree.find_all(exp.CTE))),
        "where_predicate_count": where_preds,
        "has_like": int(tree.find(exp.Like) is not None),
        "has_case": int(tree.find(exp.Case) is not None),
    }


def score(f: dict) -> tuple[int, str]:
    pts = (
        min(f["join_count"], 3)
        + 2 * min(f["nested_query_count"], 2)
        + 2 * min(f["set_op_count"], 2)
        + f["has_group_by"]
        + f["has_having"]
        + 2 * min(f["window_fn_count"], 1)
        + int(f["aggregate_count"] > 0)
        + int(f["distinct_aggregate_count"] > 0)
        + int(f["cte_count"] > 0)
    )
    tier = TIERS[0] if pts <= 1 else TIERS[1] if pts <= 3 else TIERS[2] if pts <= 6 else TIERS[3]
    return pts, tier


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", nargs="+", default=DEFAULT_INPUTS)
    ap.add_argument("--outdir", default="data/examples")
    args = ap.parse_args()

    rows = []
    for path in args.inputs:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            feats = extract(r["reference_sql"])
            pts, tier = score(feats)
            rows.append({
                "id": r["id"], "database_id": r["database_id"], "question": r["question"],
                "reference_sql": r["reference_sql"], "origin": r.get("source", ""),
                **feats, "rubric_points": pts, "tier": tier, "rubric_version": RUBRIC_VERSION,
            })

    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "complexity_features.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    with (out / "complexity_features.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    by_db: dict[str, Counter] = {}
    for r in rows:
        by_db.setdefault(r["database_id"], Counter())[r["tier"]] += 1
    feat_keys = [k for k in rows[0] if k not in
                 ("id", "database_id", "question", "reference_sql", "origin", "tier",
                  "rubric_version", "rubric_points")]
    summary = {
        "rubric_version": RUBRIC_VERSION,
        "total_queries": len(rows),
        "tier_counts": {t: sum(1 for r in rows if r["tier"] == t) for t in TIERS},
        "tier_counts_by_database": {d: {t: c.get(t, 0) for t in TIERS} for d, c in by_db.items()},
        "feature_totals": {k: sum(r[k] for r in rows) for k in feat_keys},
        "queries_with_feature": {k: sum(1 for r in rows if r[k] > 0) for k in feat_keys},
    }
    (out / "complexity_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Classified {len(rows)} queries -> {out}/complexity_features.(csv|jsonl)")
    print(json.dumps(summary["tier_counts"], indent=2))
    print(json.dumps(summary["tier_counts_by_database"], indent=2))


if __name__ == "__main__":
    main()