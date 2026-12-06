import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cc", ROOT / "scripts" / "classify_complexity.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def feats(sql):
    f = cc.extract(sql)
    return f, *cc.score(f)


def test_flat_select_is_t1():
    f, pts, tier = feats("SELECT name FROM singer")
    assert f["join_count"] == 0 and f["nesting_depth"] == 0 and tier == "T1_simple"


def test_joins_counted():
    f, _, _ = feats("SELECT a.x FROM a JOIN b ON a.id=b.id LEFT JOIN c ON b.id=c.id")
    assert f["join_count"] == 2


def test_nested_scalar_subquery():
    f, _, _ = feats("SELECT n FROM s WHERE age > (SELECT AVG(age) FROM s)")
    assert f["nested_query_count"] == 1 and f["nesting_depth"] == 1
    assert f["aggregate_count"] == 1


def test_not_exists_counts_as_nested_and_subquery_expression():
    f, _, _ = feats("SELECT n FROM s WHERE NOT EXISTS (SELECT 1 FROM t WHERE t.i=s.i)")
    assert f["nested_query_count"] == 1 and f["subquery_expressions"] == 1


def test_cte_is_not_double_counted_as_nested():
    f, _, _ = feats("WITH c AS (SELECT a, COUNT(*) n FROM t GROUP BY a) SELECT AVG(n) FROM c")
    assert f["cte_count"] == 1 and f["nested_query_count"] == 0 and f["nesting_depth"] == 0


def test_two_level_nesting_depth():
    f, _, _ = feats("SELECT a FROM t WHERE b IN (SELECT b FROM u WHERE c IN (SELECT c FROM v))")
    assert f["nested_query_count"] == 2 and f["nesting_depth"] == 2


def test_set_operation_branches_are_not_nested():
    f, _, _ = feats("SELECT a FROM t EXCEPT SELECT a FROM u")
    assert f["set_op_count"] == 1 and f["nested_query_count"] == 0


def test_window_function_and_distinct_aggregate():
    f, _, _ = feats("SELECT ROW_NUMBER() OVER (PARTITION BY a ORDER BY b) r, COUNT(DISTINCT c) FROM t")
    assert f["window_fn_count"] == 1 and f["distinct_aggregate_count"] == 1


def test_group_by_having():
    f, _, _ = feats("SELECT a, COUNT(*) FROM t GROUP BY a HAVING COUNT(*) > 1")
    assert f["has_group_by"] == 1 and f["has_having"] == 1 and f["aggregate_count"] == 2


def test_tiers_are_monotonic_in_points():
    order = cc.TIERS
    tiers = [order.index(cc.score({**cc.extract("SELECT 1 FROM t"), "join_count": j})[1])
             for j in range(4)]
    assert tiers == sorted(tiers)


def test_all_golden_queries_parse_and_cover_67():
    n = 0
    for rel in cc.DEFAULT_INPUTS:
        for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
            if line.strip():
                cc.extract(json.loads(line)["reference_sql"])
                n += 1
    assert n == 67