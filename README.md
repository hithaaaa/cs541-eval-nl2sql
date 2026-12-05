# SQL Check Memory

Text-to-SQL models write SQL that runs fine and still answers the wrong question. A join quietly doubles a sum. `= NULL` silently returns nothing. A country named in the question never makes it into the WHERE clause. This project builds a **memory of checks**. Each time a model makes a verified mistake, an LLM picks a deterministic check that would have caught it. The check is stored with the conditions under which it applies, and it runs automatically against future queries, giving concrete evidence from the database ("this group has 835 joined rows but only 216 distinct invoices").

The research question ([research plan](docs/research_plan.md)): do executable checks catch recurring errors better than the natural-language "advice" memories used by systems like Tk-Boost?

## How it works

```
 question ──► candidate SQL ──► parse & sandbox ──► retrieve checks ──► run rules ──► findings + evidence
                (any model)       (one SELECT,        (by database,      (static SQL      (optional: LLM
                                   read-only,          tables, columns,   analysis +        suggests a fix)
                                   known tables)       question terms)    small probes
                                                                          of the data)

 learning:  wrong SQL + correct SQL ──► LLM picks a rule & conditions ──► kept only if it fires on
                                                                           the wrong SQL and NOT on
                                                                           the correct one ──► memory (JSONL)
```

The LLM never writes code that runs. It can only **choose** one rule from a fixed list and describe when the rule applies. The rules are ordinary Python functions over the parsed query (SQLGlot) and the database (DuckDB, opened read-only).

## Databases

Both are from Spider 1.0 (CC BY-SA 4.0; sources in `data/raw/`), copied from SQLite into DuckDB by `sql-check-memory init-db`. Foreign keys are saved next to each file (`*.relationships.json`), because the copied tables do not keep them.

| Database | Tables | What makes it interesting |
|---|---|---|
| `concert_singer` | 4: stadium, singer, concert, singer_in_concert | Small many-to-many schema; no NULLs. |
| `store_1` | 11: customers, invoices, invoice_lines, tracks, genres, ... | A music store (the Chinook data): real NULLs, one-to-many chains customers → invoices → invoice_lines, invoices dated 2007–2011. |

## What gets checked

| Rule | Error category | How it is detected |
|---|---|---|
| `order_direction_intent` | "youngest" sorted DESC | Question words vs. ORDER BY direction |
| `count_distinct_intent` | "how many different" without DISTINCT | Question words vs. COUNT |
| `count_nullable_column` | `COUNT(col)` skips NULL rows when rows are counted | Counts NULLs in that column |
| `cartesian_join` | Join with no ON/USING | Parse tree |
| **`join_fanout_aggregate`** | **Join double-counting**: SUM/AVG/COUNT after a one-to-many join | Re-runs the query's own FROM/WHERE/GROUP BY and compares joined rows with distinct `rowid`s of the aggregated table, per group |
| **`incorrect_null_handling`** | **NULL logic**: `= NULL`; `NOT IN` over a subquery that returns NULL (never true); `''` used for "missing"; `<>` dropping NULL rows the question wants kept | Parse tree + NULL counts; runs the NOT IN subquery to look for NULLs |
| **`missing_question_filter`** | **Missing required filter**: a value or number in the question is absent from the SQL | Finds stored values (e.g. 'France', 'Rock') and numbers in the question, then looks for them among the SQL literals. **No gold SQL is used.** |
| **`invalid_filter_value`** | **Accepted values**: `country = 'US'` when the data says 'USA' | Checks the literal against stored values and suggests the closest ones |
| **`stale_time_reference`** | **Data freshness**: CURRENT_DATE on a snapshot that ended in 2011; "most recent year" answered with a hard-coded older year | Compares against MAX of the date/year column |

Bold rows were added on the `feature/expand-system` branch.

### A finding looks like this

```text
sql-check-memory verify --database-id store_1 --store data/memory/expanded_checks.jsonl \
  --question "What is the total amount of all invoices that include a Rock track?" \
  --sql "SELECT SUM(i.total) FROM invoices i JOIN invoice_lines l ON l.invoice_id = i.id
         JOIN tracks t ON t.id = l.track_id JOIN genres g ON g.id = t.genre_id WHERE g.name = 'Rock'"

  rule_id:  join_fanout_aggregate
  evidence: SUM(i.total) is computed after a join that repeats rows of invoices: one result
            group has 835 joined rows but only 216 distinct invoices rows, so values are
            counted more than once.
  fix hint: Aggregate before joining, use COUNT(DISTINCT key), or filter with IN/EXISTS.
```

## New feature developments after Milestone 3

- **Five new error categories** in `src/sql_check_memory/rules/`, one readable file per category, all with the same signature `rule(question, parsed_sql, database_facts, parameters)`. `rules/facts.py` answers cached questions about the data (NULL counts, distinct values, latest dates).
- **store_1 support.** The sandbox's table allowlist and the schema text sent to the model now come from whichever database is open, not a hard-coded list. The CLI has `--database-id`, and `learn` validates each example on its own database.
- **Learning knows the new rules.** The LLM prompt lists every rule with a one-line description, and the hand-assigned category is hidden from the model.
- **Data and evaluation:**
  - 27 verified wrong/correct pairs (`data/examples/expanded_mistakes.jsonl`)
  - 8 correct "should not fire" queries
  - five seed checks (`data/memory/expanded_checks.jsonl`), so detection runs without an API key
  - `scripts/evaluate_expanded_detection.py`
  - 38 pytest tests
- **Small fixes:** `.env` is loaded automatically and git-ignored, and the setup instructions now point at the right folder.

## Results so far

| Test set | Outcome |
|---|---|
| 27 wrong queries, 5 categories × 2 databases | 27 caught (each by its own category's rule) |
| 102 correct queries (27 corrections, 8 probes, 67 verified gold queries) | 0 false alarms |
| 25 real model outputs on store_1 | 7 wrong; 1 caught. The other 6 are column-choice and tie-order errors, outside these categories. 0 false alarms on the 18 correct outputs. |

The 27 wrong queries were written together with the rules. They show the rules behave as designed, not how often real models make these errors. The false-alarm rows are the fairer test. [research-handoff.md](research-handoff.md) explains how to extend the tests with model-generated SQL.

## Running it

Python 3.11+. From the repository root (PowerShell shown; use `source .venv/bin/activate` on macOS/Linux):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
copy .env.example .env          # add OPENAI_API_KEY (only needed for ask / learn / repair)

pytest                                           # 38 tests
python scripts/evaluate_expanded_detection.py    # per-rule caught / missed / false alarms

sql-check-memory verify --database-id store_1 --store data/memory/expanded_checks.jsonl --question "..." --sql "..."
sql-check-memory ask    --database-id store_1 --store data/memory/expanded_checks.jsonl --question "..."
sql-check-memory learn  --examples data/examples/expanded_mistakes.jsonl
```

- `verify` checks SQL you supply.
- `ask` has the model write the SQL first.
- `learn` turns mistake pairs into stored checks.
- `collect` asks the model to answer seed questions and keeps the answers that are wrong.
- `init-db --source X.sqlite --database data/duckdb/X.duckdb` adds a database.

The model defaults to `gpt-6.2-sol`. Override it with `OPENAI_MODEL` / `OPENAI_BASE_URL`. Questions, schema, SQL and findings are sent to the API.

## Safety model

- Candidate SQL must parse as exactly **one SELECT**, may only name tables of the open database, and may not call file or network table functions (`read_csv`, `sqlite_scan`, ...).
- DuckDB is opened **read-only**, and each candidate has a 5-second interrupt timeout.
- Diagnostic queries are assembled by the rules themselves from the parsed candidate. The LLM never writes code or SQL that runs. A suggested fix is returned for review and is never executed automatically.

## Limitations

- **A clean result is not proof of correctness.** It only means no known check fired.
- The checks are heuristics with deliberate blind spots. For example:
  - Numbers written as words are not seen.
  - Values matched through an id instead of their name are flagged anyway.
  - NULL rows are only flagged as "should be kept" when the question says so.

  Each limitation is listed in [research-handoff.md](research-handoff.md).
- The mistake pairs are controlled mutations, not a benchmark. Results across databases should be reported separately, as the research plan describes.

## Repository map

```
src/sql_check_memory/   cli, retrieval (sandbox + original 4 rules), verification, learning, llm, database
src/sql_check_memory/rules/   expanded rules: join_fanout, null_handling, missing_filter,
                              accepted_values, freshness, plus facts.py and sql_helpers.py
data/duckdb/            concert_singer.duckdb, store_1.duckdb (+ relationships.json)
data/examples/          questions, gold SQL, mistake pairs, correct-query probes
data/memory/            stored checks (expanded_checks.jsonl = seed checks)
data/runs/              baseline outputs and evaluation results
scripts/                evaluation and baseline runners
tests/                  pytest suite for the expanded rules
docs/                   research plan, check JSON schema
```
