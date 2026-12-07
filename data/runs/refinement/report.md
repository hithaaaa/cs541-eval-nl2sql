# Feedback-based refinement: results

Feedback split: 544 queries in 102 question groups. Test split: 492 queries in 60 groups never seen during refinement.
All numbers are percentages. Intervals are paired bootstrap 95% CIs over question groups (refined minus original).

## Held-out test, execution labels

| Arm | Precision | Recall | F1 | False-alarm rate | Verdict accuracy | Answer accuracy |
|---|---|---|---|---|---|---|
| original | 68.0 | 51.1 | 58.4 | 27.4 | 61.2 | 56.6 |
| refined | 71.5 | 50.8 | 59.4 | 23.0 | 63.0 | 57.8 |
| refined + deactivation | 71.5 | 50.8 | 59.4 | 23.0 | 63.0 | 57.8 |
| refined (strict labels) | 71.5 | 50.8 | 59.4 | 23.0 | 63.0 | 57.8 |

| Change vs original | Precision | Recall | F1 | False-alarm rate | Answer accuracy |
|---|---|---|---|---|---|
| refined | +3.5 [+0.4, +8.9] | -0.4 [-1.4, +0.0] | +1.0 [-0.2, +2.8] | -4.3 [-10.9, -0.5] | +1.2 [+0.1, +3.4] |
| refined + deactivation | +3.5 [+0.4, +8.9] | -0.4 [-1.4, +0.0] | +1.0 [-0.2, +2.8] | -4.3 [-10.9, -0.5] | +1.2 [+0.1, +3.4] |
| refined (strict labels) | +3.5 [+0.4, +8.9] | -0.4 [-1.4, +0.0] | +1.0 [-0.2, +2.8] | -4.3 [-10.9, -0.5] | +1.2 [+0.1, +3.4] |

## Held-out test, strict labels

| Arm | Precision | Recall | F1 | False-alarm rate | Verdict accuracy | Answer accuracy |
|---|---|---|---|---|---|---|
| original | 89.8 | 53.3 | 66.9 | 12.5 | 64.4 | 47.5 |
| refined | 93.5 | 52.4 | 67.2 | 7.5 | 65.4 | 48.4 |
| refined + deactivation | 93.5 | 52.4 | 67.2 | 7.5 | 65.4 | 48.4 |
| refined (strict labels) | 93.5 | 52.4 | 67.2 | 7.5 | 65.4 | 48.4 |

| Change vs original | Precision | Recall | F1 | False-alarm rate | Answer accuracy |
|---|---|---|---|---|---|
| refined | +3.7 [+0.5, +8.5] | -0.9 [-2.5, +0.0] | +0.3 [-0.3, +0.8] | -5.0 [-11.3, -0.6] | +0.9 [+0.2, +2.1] |
| refined + deactivation | +3.7 [+0.5, +8.5] | -0.9 [-2.5, +0.0] | +0.3 [-0.3, +0.8] | -5.0 [-11.3, -0.6] | +0.9 [+0.2, +2.1] |
| refined (strict labels) | +3.7 [+0.5, +8.5] | -0.9 [-2.5, +0.0] | +0.3 [-0.3, +0.8] | -5.0 [-11.3, -0.6] | +0.9 [+0.2, +2.1] |

## 5-fold cross-validation (refined on execution labels)

| Labels | Arm | Precision | Recall | F1 | False-alarm rate | Answer accuracy |
|---|---|---|---|---|---|---|
| execution | original | 70.1 | 48.6 | 57.4 | 24.8 | 55.1 |
| execution | refined | 73.1 | 47.8 | 57.8 | 21.0 | 55.9 |
| execution | change | +3.0 [+0.8, +6.2] | -0.8 [-1.7, -0.2] | +0.4 [-0.6, +1.6] | -3.8 [-7.2, -1.2] | +0.8 [-0.1, +1.9] |
| strict | original | 90.6 | 51.3 | 65.5 | 10.6 | 47.8 |
| strict | refined | 93.7 | 50.0 | 65.2 | 6.8 | 48.2 |
| strict | change | +3.1 [+0.9, +5.8] | -1.3 [-2.5, -0.3] | -0.3 [-1.3, +0.5] | -3.9 [-7.3, -1.3] | +0.4 [-0.3, +1.2] |

## Per-check results on the test split (execution labels)

| Check | Rule | Detections before → after | False alarms before → after |
|---|---|---|---|
| seed-count_distinct_intent | count_distinct_intent | 0 → 0 | 1 → 1 |
| seed-invalid_filter_value | invalid_filter_value | 49 → 49 | 8 → 8 |
| seed-join_fanout_aggregate | join_fanout_aggregate | 30 → 30 | 9 → 9 |
| seed-missing_question_filter | missing_question_filter | 47 → 47 | 34 → 34 |
| seed-order_direction_intent | order_direction_intent | 17 → 16 | 15 → 5 |

## What the remaining false alarms are (test split, execution labels)

| Arm | False alarms | Lucky but wrong (check was right) | Genuinely valid |
|---|---|---|---|
| original | 63 | 43 | 20 |
| refined | 53 | 41 | 12 |

Genuine false alarms left after refinement, by check:

- seed-join_fanout_aggregate: 8 (e.g. "Find out the top 10 customers by total number of orders. List customers' first and last name and the number of total orders.")
- seed-order_direction_intent: 4 (e.g. "List the names of singers who performed in at least one concert.")

## Conditions learned from the feedback split (execution labels)

**seed-missing_question_filter**: feedback false alarms 27 → 17, detections 45 → 42, confidence 0.705
- skip if the question contains '2014 or' (removes 3 false alarms from 2 groups, loses 0 detections)
- skip if the question contains 'customer' (removes 7 false alarms from 3 groups, loses 3 detections)

**seed-order_direction_intent**: feedback false alarms 15 → 11, detections 25 → 25, confidence 0.684
- skip if the SQL has 'subquery' (removes 4 false alarms from 3 groups, loses 0 detections)

## Sensitivity (test split, execution labels)

| Min groups | Detection cost | Conditions | Precision | Recall | F1 | False-alarm rate |
|---|---|---|---|---|---|---|
| 1 | 1 | 11 | 78.0 | 48.9 | 60.1 | 15.7 |
| 1 | 2 | 11 | 74.2 | 50.4 | 60.0 | 20.0 |
| 1 | 4 | 11 | 74.2 | 50.4 | 60.0 | 20.0 |
| 2 | 1 | 4 | 75.0 | 49.2 | 59.4 | 18.7 |
| 2 | 2 | 3 | 71.5 | 50.8 | 59.4 | 23.0 |
| 2 | 4 | 2 | 71.5 | 50.8 | 59.4 | 23.0 |
| 3 | 1 | 2 | 75.0 | 49.2 | 59.4 | 18.7 |
| 3 | 2 | 2 | 71.5 | 50.8 | 59.4 | 23.0 |
| 3 | 4 | 1 | 71.5 | 50.8 | 59.4 | 23.0 |
