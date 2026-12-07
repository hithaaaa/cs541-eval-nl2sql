"""Automatic variants of a gold query, used to build labeled test data.

Each operator mimics a common text-to-SQL mistake (dropping a condition,
reversing a sort, picking the wrong column, joining an extra table, ...).
Operators are applied blindly to every gold query; whether a variant is
actually wrong is decided afterwards by executing it against the database.
A variant that returns the same result as the gold query is labeled correct,
so the data also contains many valid queries that look like mistakes, which
is exactly what false-alarm testing needs.

Two operators are rewrites that should never change the result; they add
more valid-but-different SQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from sqlglot import exp

Mutation = tuple[str, exp.Expression]
Operator = Callable[[exp.Expression, Any], Iterator[exp.Expression]]


def mutate(tree: exp.Expression, context: Any) -> list[Mutation]:
    """Return (operator name, mutated tree) for every operator that applies."""
    results = []
    for name, operator in OPERATORS.items():
        for mutated in operator(tree, context):
            results.append((name, mutated))
    return results


# ----- mistakes ----------------------------------------------------------------


def drop_condition(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Remove one AND-ed condition from the outer WHERE (or the whole WHERE)."""
    where = tree.args.get("where")
    if where is None:
        return
    conditions = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
    for index in range(min(len(conditions), 2)):
        mutated = tree.copy()
        kept = [c.copy() for i, c in enumerate(conditions) if i != index]
        if kept:
            mutated.set("where", exp.Where(this=exp.and_(*kept)))
        else:
            mutated.set("where", None)
        yield mutated


def reverse_sort(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Flip the direction of the first ORDER BY key."""
    order = tree.args.get("order")
    if order is None or not order.expressions:
        return
    mutated = tree.copy()
    first = mutated.args["order"].expressions[0]
    first.set("desc", not first.args.get("desc"))
    yield mutated


def drop_distinct(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Turn COUNT(DISTINCT x) into COUNT(x), or SELECT DISTINCT into SELECT."""
    mutated = tree.copy()
    for count in mutated.find_all(exp.Count):
        if isinstance(count.this, exp.Distinct) and len(count.this.expressions) == 1:
            count.set("this", count.this.expressions[0])
            yield mutated
            return
    if mutated.args.get("distinct"):
        mutated.set("distinct", None)
        yield mutated


def shift_comparison(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Off-by-one comparison: > becomes >=, < becomes <=, and the reverse."""
    swaps = {exp.GT: exp.GTE, exp.GTE: exp.GT, exp.LT: exp.LTE, exp.LTE: exp.LT}
    mutated = tree.copy()
    for node in mutated.find_all(*swaps):
        node.replace(swaps[type(node)](this=node.this.copy(), expression=node.expression.copy()))
        yield mutated
        return


def wrong_value(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Replace a filter value with a wrongly cased spelling and with another stored value."""
    for comparison in tree.find_all(exp.EQ):
        literal = comparison.expression
        column = comparison.this
        if not (isinstance(literal, exp.Literal) and literal.is_string and isinstance(column, exp.Column)):
            continue
        value = str(literal.this)

        if value.lower() != value:
            yield _replace_literal(tree, comparison, value.lower())

        other = context.other_value(column, value)
        if other is not None:
            yield _replace_literal(tree, comparison, other)
        return


def swap_aggregate(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Use the wrong aggregate: MAX/MIN swapped, SUM/AVG swapped."""
    swaps = {exp.Max: exp.Min, exp.Min: exp.Max, exp.Sum: exp.Avg, exp.Avg: exp.Sum}
    mutated = tree.copy()
    for node in mutated.find_all(*swaps):
        node.replace(swaps[type(node)](this=node.this.copy()))
        yield mutated
        return


def drop_limit(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Forget the LIMIT ("top 5" returns every row)."""
    if tree.args.get("limit") is not None:
        mutated = tree.copy()
        mutated.set("limit", None)
        yield mutated


def wrong_column(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Select a different column of the same table."""
    for item in tree.expressions:
        column = item.unalias() if isinstance(item, exp.Alias) else item
        if not isinstance(column, exp.Column):
            continue
        replacement = context.other_column(tree, column)
        if replacement is None:
            continue
        mutated = tree.copy()
        position = tree.expressions.index(item)
        new_column = exp.column(replacement, table=column.table or None)
        mutated.expressions[position].replace(new_column)
        yield mutated
        return


def drop_having(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Forget the HAVING condition on groups."""
    if tree.args.get("having") is not None:
        mutated = tree.copy()
        mutated.set("having", None)
        yield mutated


def extra_join(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Join a child table before aggregating, so parent rows repeat (fan-out)."""
    if tree.find(exp.Sum, exp.Avg, exp.Count) is None:
        return
    from_clause = tree.args.get("from_") or tree.args.get("from")
    if from_clause is None or not isinstance(from_clause.this, exp.Table):
        return
    base = from_clause.this
    link = context.child_link(base.name)
    if link is None:
        return
    child_table, child_column, parent_column = link
    mutated = tree.copy()
    on = exp.EQ(
        this=exp.column(child_column, table="fanout"),
        expression=exp.column(parent_column, table=base.alias_or_name),
    )
    mutated.append("joins", exp.Join(this=exp.to_table(child_table).as_("fanout"), on=on))
    yield mutated


def equals_null(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Write `col = NULL` instead of `col IS NULL`."""
    mutated = tree.copy()
    for test in mutated.find_all(exp.Is):
        if isinstance(test.expression, exp.Null):
            test.replace(exp.EQ(this=test.this.copy(), expression=exp.Null()))
            yield mutated
            return


# ----- rewrites that should keep the result ------------------------------------


def reorder_conditions(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """Swap the first two AND-ed conditions (same meaning)."""
    where = tree.args.get("where")
    if where is None or not isinstance(where.this, exp.And):
        return
    conditions = [c.copy() for c in where.this.flatten()]
    if len(conditions) < 2:
        return
    conditions[0], conditions[1] = conditions[1], conditions[0]
    mutated = tree.copy()
    mutated.set("where", exp.Where(this=exp.and_(*conditions)))
    yield mutated


def count_key_instead_of_star(tree: exp.Expression, context: Any) -> Iterator[exp.Expression]:
    """COUNT(*) written as COUNT(<key column>); same result when the key is never NULL."""
    from_clause = tree.args.get("from_") or tree.args.get("from")
    if from_clause is None or not isinstance(from_clause.this, exp.Table):
        return
    key = context.key_column(from_clause.this.name)
    if key is None:
        return
    mutated = tree.copy()
    for count in mutated.find_all(exp.Count):
        if isinstance(count.this, exp.Star):
            count.set("this", exp.column(key, table=from_clause.this.alias_or_name))
            yield mutated
            return


def _replace_literal(tree: exp.Expression, comparison: exp.Expression, value: str) -> exp.Expression:
    """Copy the tree and put a new string literal into one comparison."""
    path = list(tree.find_all(exp.EQ)).index(comparison)
    mutated = tree.copy()
    target = list(mutated.find_all(exp.EQ))[path]
    target.set("expression", exp.Literal.string(value))
    return mutated


# Rewrites that keep the meaning. Every other operator changes what the query
# asks for, even when the result happens to match on this database snapshot.
MEANING_PRESERVING = {"reorder_conditions", "count_key_instead_of_star"}

OPERATORS: dict[str, Operator] = {
    "drop_condition": drop_condition,
    "reverse_sort": reverse_sort,
    "drop_distinct": drop_distinct,
    "shift_comparison": shift_comparison,
    "wrong_value": wrong_value,
    "swap_aggregate": swap_aggregate,
    "drop_limit": drop_limit,
    "wrong_column": wrong_column,
    "drop_having": drop_having,
    "extra_join": extra_join,
    "equals_null": equals_null,
    "reorder_conditions": reorder_conditions,
    "count_key_instead_of_star": count_key_instead_of_star,
}
