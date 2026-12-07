import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vsp", ROOT / "scripts" / "validate_stress_prompts.py")
vsp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vsp)


def test_all_stress_prompts_validate(monkeypatch):
    monkeypatch.chdir(ROOT)
    rows, results = vsp.validate()
    assert all(not p for p in results.values()), {k: v for k, v in results.items() if v}
    assert len(rows) == 15


def test_mix_of_answerable_and_underspecified(monkeypatch):
    monkeypatch.chdir(ROOT)
    rows, _ = vsp.validate()
    kinds = [r["kind"] for r in rows]
    assert 8 <= kinds.count("answerable") <= 10
    assert 4 <= kinds.count("underspecified") <= 5
    assert {r["database_id"] for r in rows} == {"store_1", "concert_singer"}


def test_underspecified_prompts_have_no_gold_sql(monkeypatch):
    monkeypatch.chdir(ROOT)
    rows, _ = vsp.validate()
    assert all(r["reference_sql"] is None for r in rows if r["kind"] == "underspecified")


def test_validator_detects_a_wrong_expected_result(monkeypatch):
    monkeypatch.chdir(ROOT)
    row = next(r for r in vsp.load(vsp.DEFAULT_FILE) if r["id"] == "stress-04")
    row["expected_rows"] = [[111]]
    assert any("differs" in p for p in vsp.check_answerable(row))


def test_validator_detects_wrong_sql_that_matches_reference(monkeypatch):
    monkeypatch.chdir(ROOT)
    row = next(r for r in vsp.load(vsp.DEFAULT_FILE) if r["id"] == "stress-08")
    row["common_wrong_sql"] = row["reference_sql"]
    assert any("same result" in p for p in vsp.check_answerable(row))