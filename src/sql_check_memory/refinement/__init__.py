"""Feedback-based refinement of stored checks.

features.py   question and query features that conditions can refer to
mutations.py  automatic SQL variants used to build labeled evaluation data
feedback.py   run a check memory over labeled queries and record what fired
refine.py     add applicability conditions that remove observed false alarms
metrics.py    precision / recall / accuracy and bootstrap confidence intervals
"""
