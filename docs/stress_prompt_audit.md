# Stress prompt set (stress-v1): validation report

15 team-authored prompts, not from Spider: 10 answerable, 5 underspecified, on `store_1` (12)
and `concert_singer` (3). Data: `data/examples/stress_prompts.jsonl`.
Check: `python scripts/validate_stress_prompts.py` (tests: `tests/test_stress_prompts.py`).

## How the answerable prompts were audited
1. Reference SQL executed on the project's DuckDB files.
2. Same SQL executed on the original Spider SQLite files; results identical.
3. An independently written query with a different structure returned the same result.
4. Each trap has a `common_wrong_sql` that was run and returns a different result.
5. Expected rows are stored in the file and compared on every validation run.

Results are rounded to 2 decimals before comparison. No answerable prompt returns an empty result.

## Answerable prompts
| id | db | what it tests | structural tier |
|---|---|---|---|
| stress-01 | store_1 | revenue per genre, top 5 (3-table join, aggregate) | T3 |
| stress-02 | store_1 | customers with 10+ distinct genres (COUNT DISTINCT vs COUNT) | T4 |
| stress-03 | store_1 | top spender per country with ties (window RANK, float ties) | T3 |
| stress-04 | store_1 | artists never sold (anti-join through albums/tracks) | T3 |
| stress-05 | store_1 | average invoice per support rep (avoid line-level fan-out) | T3 |
| stress-06 | store_1 | bought in 2009, not in 2010 (text dates) | T3 |
| stress-07 | store_1 | NULL company count (`= NULL` trap) | T1 |
| stress-08 | store_1 | invoice total for invoices with a Latin track (join fan-out) | T3 |
| stress-09 | concert_singer | distinct singers per stadium incl. zero (text/int key CAST) | T3 |
| stress-10 | concert_singer | singers in both 2014 and 2015 concerts | T3 |

stress-07 is structurally simple (T1) but easy to get wrong, which illustrates that structural
difficulty is not semantic difficulty.

## Underspecified prompts (no gold SQL; graded on behavior)
stress-11 "most valuable customers", stress-12 "most popular artist", stress-13 "best music",
stress-14 "most successful concert", stress-15 "how much did we sell last year".
Each has `expected_behavior` and `acceptance_criteria` in the file.

## Findings and caveats
- stress-03: UK has a three-way tie at cent precision. Unrounded float sums differ in the last
  bits (37.62 vs 37.620000000000005) and drop one tied customer. Expected output has 26 rows.
- Ties and interpretations were decided by us and documented per prompt in `edge_cases`.
- stress-12: Iron Maiden leads under every proxy, so this ambiguity would not change the name.
  stress-11 and stress-14 are cases where the proxies do change the answer.
- stress-15 depends on the current date; the data ends 2011-12-22.
- Small N: 10 answerable prompts supports illustrative comparisons, not significance claims.
- Reference SQL is team-authored and audited by execution and cross-checks; that is not a
  proof of semantic correctness.
- The two databases are small (concert_singer has 6 singers and 6 concerts), so some results
  rest on few rows.