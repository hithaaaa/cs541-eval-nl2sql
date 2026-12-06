# Structural SQL complexity rubric (v1)

Team-defined and interpretable. **Not Spider's official hardness score.** It measures
SQL *structure* only; semantic difficulty (ambiguity, domain knowledge) is separate.
Always report the raw features alongside the tier.

Tool: `python scripts/classify_complexity.py` (sqlglot, already a project dependency).
Inputs: `data/examples/golden_verified.jsonl` + `store_1_golden_verified.jsonl` (67 queries).
Outputs: `data/examples/complexity_features.{csv,jsonl}`, `complexity_summary.json`.

## Raw features (per query)
num_tables, join_count (all JOIN nodes), nested_query_count, nesting_depth,
subquery_expressions, aggregate_count, distinct_aggregate_count, has_group_by, has_having,
has_order_by, has_limit, set_op_count, window_fn_count, cte_count, where_predicate_count,
has_like, has_case.

Definitions: a SELECT is "nested" if it sits inside another SELECT (subquery, IN/EXISTS,
derived table). CTE bodies and set-operation branches are NOT nested; CTEs are scored by
their own feature. join_count over a set operation sums both branches.

## Points
| Feature | Points |
|---|---|
| each join | 1 (cap 3) |
| each nested query | 2 (cap 2 -> 4 pts) |
| each set operation | 2 (cap 2 -> 4 pts) |
| GROUP BY | 1 |
| HAVING | 1 |
| window function | 2 |
| any aggregate | 1 |
| any COUNT(DISTINCT ...) | 1 |
| CTE | 1 |

## Tiers
T1_simple 0-1, T2_moderate 2-3, T3_complex 4-6, T4_very_complex 7+.

## Limitations
Thresholds are a judgment call, chosen before looking at model accuracy. T4 has very few
queries, so per-tier accuracy comparisons need T3+T4 merged or must be reported with small-N
caveats. Only 1 window function and 2 CTEs appear in the 67 queries.