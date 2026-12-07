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

## Extra credit: refining checks from feedback

A check that fires on correct SQL costs trust. This branch (`extra-credit`) adds a feedback loop. It runs the check memory over labeled queries, sees which checks raised false alarms, and narrows those checks' applicability conditions. The refined checks are then tested on questions they have never seen.

**What was added**

- **Refinable applicability.** Besides database, tables, columns and terms, a check can now carry three conditions. Retrieval honours them, and can also skip checks below a confidence threshold.
  - `exclude_terms`: skip when the question contains a phrase, e.g. "at least".
  - `exclude_sql_features`: skip when the SQL has a feature, e.g. a subquery.
  - `require_sql_features`: apply only when the SQL has a feature, e.g. ORDER BY.
- **A deterministic refiner** (`src/sql_check_memory/refinement/refine.py`, CLI `sql-check-memory refine`). It greedily adds the condition that removes the most false alarms. A condition is accepted only if it removes false alarms from at least two different questions and loses fewer than half as many detections as the false alarms it removes. Each condition is recorded in the check's provenance, with the evidence that justified it. The check's confidence becomes its measured precision.
- **A labeled query set** (`scripts/build_refinement_dataset.py`, 1,036 queries). It covers all 157 Spider questions for both databases plus the repo's own questions. Queries come from gold SQL, saved model outputs, earlier evaluations, and 13 automatic mutation operators (`refinement/mutations.py`). Each query has two labels: by execution, and a stricter one that also marks meaning-changing edits wrong when they happen to return the right rows. Questions that share a gold query stay together, and the groups are split into feedback and test.
- **The experiment** (`scripts/run_refinement_experiment.py`). Original vs refined vs refined-plus-deactivation, scored under both labels on held-out questions. It reports paired bootstrap 95% intervals, 5-fold cross-validation and a sensitivity grid. Results are in `data/runs/refinement/report.md`, and the refined memory in `data/memory/refined_checks.jsonl`.

**What we found** (details in [docs/refinement_findings.md](docs/refinement_findings.md))

| Held-out questions | Precision | Recall | F1 | False-alarm rate | Answer accuracy* |
|---|---|---|---|---|---|
| Original checks | 68.0 | 51.1 | 58.4 | 27.4 | 56.6 |
| Refined checks | 71.5 | 50.8 | 59.4 | 23.0 | 57.8 |
| Change (95% CI) | +3.5 [+0.4, +8.9] | −0.4 [−1.4, 0.0] | +1.0 [−0.2, +2.8] | −4.3 [−10.9, −0.5] | +1.2 [+0.1, +3.4] |

*Correct answers among the queries the verifier lets through.

- **Refinement helps, modestly.** False alarms drop and detection barely changes, and 5-fold cross-validation agrees. F1 is flat: refinement trades a little recall for precision.
- **Structural conditions generalize; wording conditions don't.** The gain on new questions came from one condition: the sort-direction check now skips queries with a subquery, because it only reads the outer ORDER BY. Conditions on words memorized names, such as one customer's surname, and changed from fold to fold.
- **Most "false alarms" were right.** Execution labels call a query correct whenever it returns the gold rows, even when it dropped a stated condition that happened not to matter on this snapshot. 41 of the 53 remaining false alarms are such lucky-but-wrong queries. Refining on these labels teaches checks to ignore real mistakes, so feedback needs meaning-aware labels or human review first.

The OpenAI API was unreachable from this environment, so no new checks were learned by the model. The refiner itself does not use a model, and it applies unchanged to model-learned checks.

## Running it

Python 3.11+. From the repository root (PowerShell shown; use `source .venv/bin/activate` on macOS/Linux):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
copy .env.example .env          # add OPENAI_API_KEY (only needed for ask / learn / repair)

pytest                                           # 49 tests
python scripts/evaluate_expanded_detection.py    # per-rule caught / missed / false alarms
python scripts/build_refinement_dataset.py       # labeled queries for the refinement study
python scripts/run_refinement_experiment.py      # original vs refined checks (about 1 minute)

sql-check-memory verify --database-id store_1 --store data/memory/expanded_checks.jsonl --question "..." --sql "..."
sql-check-memory ask    --database-id store_1 --store data/memory/expanded_checks.jsonl --question "..."
sql-check-memory learn  --examples data/examples/expanded_mistakes.jsonl
```

- `verify` checks SQL you supply.
- `ask` has the model write the SQL first.
- `learn` turns mistake pairs into stored checks.
- `refine --store X --feedback data/refinement/candidates.jsonl --output Y` narrows checks using labeled feedback (no API).
- `collect` asks the model to answer seed questions and keeps the answers that are wrong.
- `init-db --source X.sqlite --database data/duckdb/X.duckdb` adds a database.

The model defaults to `gpt-6.2-sol`. Override it with `OPENAI_MODEL` / `OPENAI_BASE_URL`. Questions, schema, SQL and findings are sent to the API.

## Safety model

- Candidate SQL must parse as exactly **one SELECT**, may only name tables of the open database, and may not call file or network table functions (`read_csv`, `sqlite_scan`, ...).
- DuckDB is opened **read-only**, and each candidate has a 5-second interrupt timeout.
- Diagnostic queries are assembled by the rules themselves from the parsed candidate. The LLM never writes code or SQL that runs. A suggested fix is returned for review and is never executed automatically.


## Repository map

```
src/sql_check_memory/   cli, retrieval (sandbox + original 4 rules), verification, learning, llm, database
src/sql_check_memory/rules/   expanded rules: join_fanout, null_handling, missing_filter,
                              accepted_values, freshness, plus facts.py and sql_helpers.py
src/sql_check_memory/refinement/   feedback refinement: features, mutations, feedback, refine, metrics
data/duckdb/            concert_singer.duckdb, store_1.duckdb (+ relationships.json)
data/examples/          questions, gold SQL, mistake pairs, correct-query probes
data/memory/            stored checks (expanded_checks.jsonl = seed checks;
                        original_checks.jsonl / refined_checks.jsonl = refinement study)
data/refinement/        labeled query set for the refinement study
data/raw/spider_questions/   Spider questions for both databases (with attribution)
data/runs/              baseline outputs and evaluation results
scripts/                evaluation and baseline runners
tests/                  pytest suite for the expanded rules and refinement
docs/                   research plan, check JSON schema, refinement findings
```
