# Research handoff: testing the expanded error categories

This guide is for whoever tests the system next. It covers what the five new checks do, which questions to ask to test them, what a pass or fail looks like, and where each check is known to be weak.

---

## 1. Setup (about 5 minutes)

From the repository root, in PowerShell (Python 3.11 or newer):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
copy .env.example .env      # then paste your OPENAI_API_KEY into .env
pytest                      # 38 tests should pass
```

The key is only needed for `ask` (generate SQL), `learn` (create checks from mistakes) and suggested repairs. Detection itself runs offline.

Two databases are included, both Spider 1.0 snapshots converted to DuckDB:

| `--database-id` | Tables | Why it is useful |
|---|---|---|
| `concert_singer` | 4 (stadium, singer, concert, singer_in_concert) | Small and easy to reason about. It has **no NULLs**, so NULL tests mostly belong on store_1. |
| `store_1` | 11 (customers, invoices, invoice_lines, tracks, genres, ...) | Real NULLs (customers.company 49, customers.state 29, tracks.composer 978, employees.reports_to 1). Long one-to-many chains: customers → invoices → invoice_lines. Invoices run from 2007-01-01 to 2011-12-22. |

## 2. Two ways to test

**Check one query.** Use this when you write your own wrong SQL:

```powershell
sql-check-memory verify --database-id store_1 --store data/memory/expanded_checks.jsonl `
  --question "How many customers live in Brazil?" `
  --sql "SELECT COUNT(*) FROM customers"
```

**Let the model write the SQL, then check it.** This finds errors the model actually makes:

```powershell
sql-check-memory ask --database-id store_1 --store data/memory/expanded_checks.jsonl `
  --question "What is the total amount of all invoices that include a Rock track?"
```

**Score everything at once:**

```powershell
python scripts/evaluate_expanded_detection.py
```

This prints caught, missed and false-alarm counts for each rule, and writes one line per query to `data/runs/expanded/detection_results.jsonl`, so every decision can be audited.

Reading the output: `"status": "issues_found"` means at least one check fired, and each finding has an `evidence` string you can verify by hand. `no_known_issue_detected` means **no check fired**. It does not mean the SQL is correct.

## 3. The five categories, and what to ask

### 3.1 Join double-counting (`join_fanout_aggregate`)

**The error:** a SUM, AVG or COUNT runs after a join to a "many" table. Each row of the aggregated table appears several times, so it is counted several times.

**How the check decides:** it re-runs the query's own FROM, JOIN, WHERE and GROUP BY, and counts joined rows against distinct rows of the aggregated table (DuckDB `rowid`). If any group has more joined rows than distinct rows, the check fires and reports both numbers.

**Questions to try:**

| Database | Question | Typical wrong SQL |
|---|---|---|
| store_1 | What is the total amount of invoices that include a Rock track? | `SUM(i.total)` after joining invoice_lines/tracks/genres |
| store_1 | How many customers bought at least one Jazz track? | `COUNT(*)` instead of `COUNT(DISTINCT c.id)` |
| store_1 | Total invoice amount per support rep? | joins invoice_lines although only invoices are needed |
| concert_singer | Total capacity of stadiums that hosted a concert? | `SUM(capacity)` after joining concert (stadium 2 hosted twice) |
| concert_singer | Average age of singers who performed in a concert? | `AVG(age)` after joining singer_in_concert |

**Should NOT fire:** sums over the many side (`SUM(l.unit_price * l.quantity)` by genre), `COUNT(DISTINCT ...)`, LEFT JOIN with `COUNT(c.id)` per stadium, `COUNT(*)` grouped by the counted entity ("invoices per customer").

**Known blind spots:** for `COUNT(*)` the check has to guess which entity is being counted, and it only guesses when the table name comes right after "how many" or "number of". An unusual noun, such as "orders" when the table is invoices, means no check.

### 3.2 Incorrect NULL handling (`incorrect_null_handling`)

**The error:** SQL's three-valued logic. Any comparison with NULL is UNKNOWN, and WHERE drops UNKNOWN rows.

**What the check looks for:**

1. `col = NULL` or `col <> NULL` (always wrong).
2. `x NOT IN (subquery)` where the subquery returns a NULL. The predicate is then never true, and the query returns nothing.
3. The question asks for *missing* values ("without", "no ... listed", "do not have"), but the SQL compares to `''`, `'NULL'` or `'None'`.
4. The question explicitly asks to *keep* missing values ("including customers with no state"), but `col <> 'X'` drops them.

**Questions to try (store_1):**
- List customers who do not have a company. *(wrong: `company = ''`)*
- Which customers have a fax number? *(wrong: `fax <> NULL`)*
- Which employees do not manage anyone? *(wrong: `id NOT IN (SELECT reports_to FROM employees)`. reports_to has one NULL, so this returns 0 rows)*
- How many tracks have no composer listed? *(wrong: `composer = 'NULL'`)*
- How many customers are not from CA, including customers with no state? *(wrong: `state <> 'CA'`)*

**Should NOT fire:** "customers in a state other than CA" with `state <> 'CA'`. The question does not ask to keep NULLs, so dropping them is acceptable.

**Known blind spots:** pattern 4 needs explicit wording. A question that only implies NULL rows should be kept is not caught. Pattern 3 only knows a few fake-NULL strings.

### 3.3 Missing required filters (`missing_question_filter`)

**The error:** the question states a condition (a country, a genre, a threshold, a year) that the SQL never uses.

**How the check decides (it never looks at gold SQL):** it finds (a) database values written in the question, such as "France" (singer.Country) or "Rock" (genres.name), and (b) numbers, such as "older than 30" or "in 2010". Each one must appear somewhere in the SQL as a literal.

**Questions to try:**
- How many singers from France are older than 30? *(drop the country)*
- List concerts held in 2015. *(drop the year)*
- Average stadium capacity where the highest attendance is above 2000? *(drop the threshold)*
- How many customers live in Brazil? *(no WHERE at all)*
- Rock tracks longer than 300000 ms? *(keep the genre, drop the length)*
- Total of invoices billed to Germany in 2010? *(keep the country, drop the year)*

**Should NOT fire:** "top 5 ..." (5 goes in LIMIT), "how many concerts happened in 2014" written correctly.

**Known blind spots:**
- Numbers written as words ("five") are not seen.
- A value matched through an id instead of its name (`genre_id = 1` instead of `name = 'Rock'`) is wrongly flagged.
- Only columns with 300 distinct values or fewer count as "nameable", so album and track titles are not checked.
- One-word values must be capitalised and must not start the question (to avoid matching the song "Love").

### 3.4 Accepted values (`invalid_filter_value`)

**The error:** a filter on a text value that the column never holds, so the result is silently empty.

**How the check decides:** for each `col = 'text'` and `col IN ('a', ...)`, it checks whether the value exists. If not, it suggests the closest stored values, putting case-only differences and abbreviations first ('United States' → 'USA').

**Questions to try:**
- store_1: "customers from the United States" (stored as 'USA'), "hip hop tracks" (stored as 'Hip Hop/Rap'), "employees who are sales agents" (stored as 'Sales Support Agent').
- concert_singer: "singers from the USA" (stored as 'United States'), "theme free choice" (stored as 'Free choice').

**Known blind spots:** LIKE patterns and numeric columns are not checked.

### 3.5 Data freshness (`stale_time_reference`)

**The error:** the snapshot is frozen in the past, but the query measures time from today, or hard-codes an old year for a "most recent" question.

**What the check looks for:**
1. `CURRENT_DATE` or `NOW()` in a query over tables whose newest date is more than a year old.
2. A question with recency words ("most recent", "latest", "this year", "last 6 months"), and SQL that fixes a year different from the newest year in that column.

**Questions to try:**
- How many invoices were issued in the last 6 months? *(wrong: `CURRENT_DATE - INTERVAL 6 MONTH`; right: measure from `MAX(invoice_date)`)*
- Total sales in the most recent year? *(wrong: `LIKE '2010%'`; the newest year is 2011)*
- Concerts from the most recent year / this year? *(wrong: `Year = '2014'` or the current year; the newest year is 2015)*

**Known blind spots:** dates hidden inside unusual functions, or date-like columns whose names do not contain date, year or time.

## 4. Adding your own test cases

Add a line to `data/examples/expanded_mistakes.jsonl`:

```json
{"id": "s1-filter-004", "database_id": "store_1", "error_category": "missing_question_filter",
 "question": "...", "incorrect_sql": "...", "correct_sql": "...", "source": "who/why", "split": "prototype"}
```

Correct queries that should not fire go in `data/examples/expanded_correct_queries.jsonl` (fields `id`, `database_id`, `question`, `sql`). Then run `pytest` and the evaluation script. The tests also check that each pair really returns different results, so a "mistake" that happens to give the right answer is rejected.

To let the model create checks from your pairs (needs the API key):

```powershell
sql-check-memory learn --examples data/examples/expanded_mistakes.jsonl --store data/memory/checks.jsonl
```

The model never sees `error_category`. A proposed check is stored only if it fires on the wrong SQL and not on the correction.

## 5. Current results, and how to read them

| Test set | Result |
|---|---|
| 27 hand-written wrong queries (5 categories, both databases) | 27 caught |
| 27 matching corrections + 8 extra correct queries + 67 verified gold queries | 0 false alarms out of 102 correct queries |
| 25 real model outputs on store_1 (`data/runs/store_1_baseline`) | 7 wrong, 1 caught (a filter value 'California' that does not exist). The other 6 are outside these categories: extra columns selected, tie order. 0 of 18 correct outputs flagged. |

**Caveat:** the 27 wrong queries were written alongside the rules, so 27/27 shows the rules work as designed. It is not an estimate of real-world recall. The gold and baseline rows are a fairer test of false alarms. The most valuable next step is model-generated SQL via `ask` on new questions.

## 6. A known issue in the older rules

`order_direction_intent` (a rule from before this branch) treats "at least" as "least" and "highest attendance" as "highest", so it can fire on queries with no ORDER BY. It only runs when a stored check with matching terms is retrieved, so it is quiet with `expanded_checks.jsonl`. If you test with the milestone-3 checks, expect it.
