"""Features of a question and a query that refinement conditions can refer to.

Retrieval and the refiner must agree exactly on these, so both import them
from here. Features are deliberately simple and human-readable, so a refined
check can be read and audited ("skip when the question contains 'at least'").
"""

from __future__ import annotations

import re

from sqlglot import exp

WORD_PATTERN = re.compile(r"[a-z0-9_]+", re.IGNORECASE)

# Single words too common to make a useful condition on their own.
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "each", "for",
    "from", "give", "has", "have", "how", "i", "in", "is", "it", "list", "me",
    "of", "on", "or", "show", "that", "the", "their", "them", "there", "these",
    "this", "to", "was", "were", "what", "which", "who", "with", "all", "find",
    "return", "name", "names", "many", "number",
}


def normalize_text(text: str) -> str:
    """Lower-case words separated by single spaces, padded so phrases match whole words."""
    return " " + " ".join(WORD_PATTERN.findall(text.lower())) + " "


def question_terms(question: str) -> set[str]:
    """Return the question's informative single words and all two-word phrases."""
    words = normalize_text(question).split()
    unigrams = {word for word in words if word not in STOPWORDS and not word.isdigit()}
    bigrams = {f"{left} {right}" for left, right in zip(words, words[1:])}
    return unigrams | bigrams


def has_term(question: str, term: str) -> bool:
    """Return true when a term (word or phrase) occurs in the question as whole words."""
    return f" {term} " in normalize_text(question)


def sql_features(tree: exp.Expression) -> set[str]:
    """Return clause, aggregate and table features of a parsed query."""
    features = set()

    clause_checks = {
        "where": exp.Where,
        "group_by": exp.Group,
        "having": exp.Having,
        "order_by": exp.Order,
        "limit": exp.Limit,
        "join": exp.Join,
        "like": exp.Like,
        "between": exp.Between,
        "set_operation": (exp.Union, exp.Intersect, exp.Except),
        "null_test": exp.Is,
    }
    for name, node_type in clause_checks.items():
        if tree.find(node_type) is not None:
            features.add(name)

    if any(select is not tree for select in tree.find_all(exp.Select)):
        features.add("subquery")
    if any(str(join.args.get("side") or "").upper() == "LEFT" for join in tree.find_all(exp.Join)):
        features.add("left_join")
    if any(select.args.get("distinct") for select in tree.find_all(exp.Select)):
        features.add("select_distinct")

    for count in tree.find_all(exp.Count):
        if isinstance(count.this, exp.Star):
            features.add("count_star")
        elif isinstance(count.this, exp.Distinct):
            features.add("count_distinct")
        else:
            features.add("count_column")
    for name, node_type in {"sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}.items():
        if tree.find(node_type) is not None:
            features.add(name)

    for table in tree.find_all(exp.Table):
        features.add(f"table:{table.name.lower()}")
    return features
