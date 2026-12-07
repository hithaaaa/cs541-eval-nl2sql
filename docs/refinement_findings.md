# Can verification checks be improved with feedback from earlier evaluations?

**Short answer: yes, but only a little.** Refining check conditions from feedback lowered false alarms on unseen questions:

- precision went from 68.0% to 71.5%
- the false-alarm rate went from 27.4% to 23.0%
- answer accuracy rose by 1.2 points
- detection fell by under one point (recall 51.1% to 50.8%)

Five-fold cross-validation agrees. F1 did not change significantly: refinement trades a little recall for precision rather than improving both.

The more important finding is about the feedback itself. **Most of the "false alarms" were not false.** Execution-based labels count a query as correct whenever it happens to return the gold rows. Among the test-set false alarms that remain after refinement, 41 of 53 are queries that are wrong in meaning but lucky on this database. Refinement driven by those labels learns to silence real catches.

---

## 1. Setup

### Data: 1,036 labeled (question, SQL) pairs on concert_singer and store_1

| Source | Correct | Wrong | What it is |
|---|---|---|---|
| Gold SQL | 195 | 0 | One per distinct question: repo-verified gold, otherwise Spider |
| Model outputs | 42 | 12 | gpt-6.1-sol answers from the earlier baseline runs |
| Mutations | 204 | 514 | 13 automatic edits of each gold query (drop a condition, reverse a sort, wrong value, wrong column, extra join, ...) |
| Previous evaluations | 36 | 33 | Hand-written pairs and probes from milestone 3 and the expanded checks |

- **Questions:** all 157 Spider questions for the two databases (45 dev + 112 train), plus the repo's custom questions. The Spider text comes from Oracle's public copy (`data/raw/spider_questions/`), converted back to DuckDB; 155 of 157 converted directly.
- **Two labels per query:**
  - *execution label* (the project's protocol): the query returns the same rows as the gold query.
  - *strict label*: additionally, the query was not produced by a meaning-changing mutation. 120 queries are correct by execution but wrong by meaning. For example, "Eduardo Martins" with the surname filter dropped still finds the right person, because the store has only one Eduardo.
- **Split:** questions that share a gold query (Spider asks each query twice, in different words) form one group.
  - Groups are split half and half per database: 102 groups and 544 queries for **feedback**, 60 groups and 492 queries for **test**.
  - The test questions are never seen during refinement.
  - Earlier evaluation examples always go to feedback, since they are the "previous evaluations".

### Starting check memory (`data/memory/original_checks.jsonl`, 11 checks)

- the 2 checks the LLM learned in milestone 3
- the 5 seed checks for the expanded categories
- general versions of the 4 original rules, with no narrowing conditions

The LLM could not be called in this session, because the OpenAI API is blocked by the network allowlist. So the memory is mostly hand-written, and no new checks were learned. The refinement method itself does not use a model.

### Refinement (`src/sql_check_memory/refinement/refine.py`)

For each check, the refiner gathers the correct queries it flagged (false alarms) and the wrong ones it flagged (detections) on the feedback split. It then greedily adds one of three readable conditions to the check's applicability:

- skip the check if the question contains a phrase
- skip the check if the SQL has a feature (subquery, LIMIT, a given table, ...)
- apply the check only if the SQL has a feature

A condition is accepted only when two tests pass:

1. *false alarms removed − 2 × detections lost > 0*
2. the removed false alarms come from **at least 2 different question groups**, so the condition must generalize beyond one question and its paraphrase.

The check's confidence is then set to its smoothed precision on feedback. Every condition is stored in the check's provenance, together with the false alarms that justified it.

### Metrics (per query; "flagged" means any check fired)

- precision, recall, F1
- false-alarm rate: share of correct queries flagged
- verdict accuracy: share of queries where flagged = wrong
- **answer accuracy**: share of correct answers among the queries the verifier lets through, i.e. what a user sees if flagged answers are held back

Intervals are paired bootstrap 95% confidence intervals, resampling whole question groups. Full tables are in `data/runs/refinement/report.md`.

## 2. Results

### Held-out test split (60 unseen question groups, 492 queries)

| Labels | Arm | Precision | Recall | F1 | False alarms | Answer accuracy |
|---|---|---|---|---|---|---|
| execution | original | 68.0 | 51.1 | 58.4 | 27.4 | 56.6 |
| execution | **refined** | **71.5** | 50.8 | 59.4 | **23.0** | **57.8** |
| strict | original | 89.8 | 53.3 | 66.9 | 12.5 | 47.5 |
| strict | **refined** | **93.5** | 52.4 | 67.2 | **7.5** | **48.4** |

Change after refinement, with 95% CIs:

| Labels | Precision | Recall | F1 | False-alarm rate | Answer accuracy |
|---|---|---|---|---|---|
| execution | +3.5 [+0.4, +8.9] | −0.4 [−1.4, 0.0] | +1.0 [−0.2, +2.8] | −4.3 [−10.9, −0.5] | +1.2 [+0.1, +3.4] |
| strict | +3.7 [+0.5, +8.5] | −0.9 [−2.5, 0.0] | +0.3 [−0.3, +0.8] | −5.0 [−11.3, −0.6] | +0.9 [+0.2, +2.1] |

### Five-fold cross-validation over question groups (pooled)

| Labels | Precision | Recall | F1 | False-alarm rate | Answer accuracy |
|---|---|---|---|---|---|
| execution | 70.1 → 73.1 (+3.0 [+0.8, +6.2]) | 48.6 → 47.8 (−0.8 [−1.7, −0.2]) | 57.4 → 57.8 | 24.8 → 21.0 | 55.1 → 55.9 |
| strict | 90.6 → 93.7 (+3.1 [+0.9, +5.8]) | 51.3 → 50.0 (−1.3 [−2.5, −0.3]) | 65.5 → 65.2 | 10.6 → 6.8 | 47.8 → 48.2 |

## 3. Findings

1. **Refinement reduces false alarms reliably, but modestly.** Precision rose by 3–4 points and the false-alarm rate fell by 4–5 points, both with intervals that exclude zero, on the held-out split and in cross-validation. Recall dropped by at most about one point, and F1 is flat. In the sensitivity grid, F1 stays between 59.4 and 60.1 across all nine settings. Refinement moves the checks along the precision/recall trade-off; it does not make them more accurate overall.

2. **The gain comes from structural conditions, not wording.**
   - On the test split, the whole improvement came from one learned condition: `order_direction_intent` now skips queries with a subquery. Test false alarms fell from 15 to 5, and detections from 17 to 16.
   - The condition works because the rule only reads the outer ORDER BY. "The stadium with the largest capacity" is answered correctly with `ORDER BY` inside a subquery, and the rule complained.
   - store_1 barely moved: precision went from 68.1% to 68.6%. Concert_singer went from 67.9% to 80.4%.

3. **Wording conditions memorize names and don't transfer.** Across the five folds, the refiner also learned conditions like:
   - skip `missing_question_filter` when the question contains "mancini" (a customer's surname), "customer" or "2014 or"
   - skip `join_fanout_aggregate` on "orders"
   - skip `invalid_filter_value` when the SQL uses the playlists table

   These change from fold to fold and had no effect on the held-out split. Requiring two question groups stops one-off conditions, but not ones tied to particular entities.

4. **Execution labels make feedback misleading.**
   - Under strict labels, `missing_question_filter` has no false alarms at all on the feedback split. Every one it was "corrected" for under execution labels was a lucky-but-wrong query.
   - Of the 53 test false alarms left after refinement, 41 are lucky-but-wrong; only 12 are genuinely valid queries. Before refinement it was 43 of 63.
   - Refining on execution labels therefore teaches the checks to ignore real mistakes. Its two wording conditions for `missing_question_filter` only did no harm because no test question contained those words.
   - In cross-validation, the strict view shows the larger recall loss (−1.3 vs −0.8 points), because some of the "false alarms" removed were real errors.

5. **Deactivating low-confidence checks did nothing here.** The lowest feedback precision of any check was 0.68, so a 0.5 threshold switched nothing off. It would matter for a memory with genuinely bad learned checks.

6. **The remaining genuine false alarms need rule fixes, not conditions.** After refinement, 12 genuine false alarms remain:
   - 8 from `join_fanout_aggregate`, on Spider-style counts such as `COUNT(T1.id)` over a parent-to-child join that intends to count the child rows ("How many orders does Lucas Mancini have?", "How many customers does Steve Johnson support?")
   - 4 from `order_direction_intent` on "at least" ("Which countries have at least two singers?") and on superlatives answered without ORDER BY

   Applicability conditions can only switch a check off. Fixing what the rule looks at would remove these without losing detections.

## 4. Answer to the expected outcome

Feedback-based refinement **does improve verification precision and answer accuracy without significantly reducing error detection**: −0.4 recall points on the test split, −0.8 in cross-validation. The improvement is small, comes from a few structural conditions, and depends on the quality of the labels.

Recommendations:

- Review or strictly label the feedback before refining.
- Allow structural conditions freely, but treat wording conditions that name specific entities with suspicion.
- Fix rules directly where the false-alarm pattern is clear.

## 5. Limitations

- **No new LLM-learned checks.** The API was blocked, so the memory is mostly hand-written general checks. Checks learned by an LLM with narrower conditions may behave differently.
- **Mostly synthetic data.** 718 of the 1,036 queries are automatic mutations, and only 54 are real model outputs. Mutations are applied blindly, but their error mix is not the mix a real model produces.
- **Labels from one database snapshot.** The strict label is a construction-based approximation of "wrong in meaning". It treats every non-rewrite mutation as wrong, which is right in the cases inspected but not proven for all.
- **Small test split.** 60 groups give wide intervals; the precision gain is anywhere from +0.4 to +8.9 points.

## 6. Reproduce

```powershell
python scripts/build_refinement_dataset.py      # data/refinement/candidates.jsonl
python scripts/run_refinement_experiment.py     # data/runs/refinement/{report.md, results.json, refinement_log.json}
sql-check-memory refine --store data/memory/original_checks.jsonl `
  --feedback data/refinement/candidates.jsonl --output data/memory/refined_checks.jsonl
pytest
```

Everything is deterministic and runs offline in about a minute.
