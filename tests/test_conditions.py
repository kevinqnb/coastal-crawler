"""Unit tests for coastal_crawler.conditions on hand-built fixtures (no DB, no Sheet)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coastal_crawler.conditions import (
    CONDITION_ID_PATTERN,
    TYPE_ID_PATTERN,
    ConditionError,
    ConditionRow,
    TypeConditions,
    load_type_conditions,
    validate_condition_rows,
)

# T1 lists K01 (required) and K05 (optional); T2 lists K07 (optional) only; T3 lists nothing.
TC = TypeConditions(
    pairs={"T1": {"K01": True, "K05": False}, "T2": {"K07": False}, "T3": {}},
    snapshot_hash="h",
    generated="2026-01-01",
)
# the fixture type ids above are not real Sheet ids; the validator only uses the mapping
FACTS = {"f1": "T1", "f2": "T2", "f3": "T3", "f4": None}


def rep(fid: str, k: str, **kw: object) -> ConditionRow:
    base: dict[str, object] = {"status": "reported", "origin": "row", "value_text": "x"}
    base.update(kw)
    return ConditionRow(fact_id=fid, condition_id=k, **base)  # type: ignore[arg-type]


def nrep(fid: str, k: str, detail: str = "no_field_in_source") -> ConditionRow:
    return ConditionRow(fact_id=fid, condition_id=k, status="not_reported", detail=detail)


def good_rows() -> list[ConditionRow]:
    return [rep("f1", "K01"), nrep("f1", "K05"), nrep("f2", "K07", "blank_in_source")]


def codes(rows: list[ConditionRow], facts: dict[str, str | None] | None = None) -> list[str]:
    return sorted(v.code for v in validate_condition_rows(facts or FACTS, rows, TC))


# ------------------------------------------------------------------ validate


def test_exact_rows_pass_including_untyped_and_conditionless_facts():
    assert codes(good_rows()) == []


def test_optional_condition_must_have_a_row_too():
    assert codes([rep("f1", "K01"), nrep("f2", "K07")]) == ["missing_condition"]  # f1 lacks K05


def test_missing_required_condition():
    assert codes([nrep("f1", "K05"), nrep("f2", "K07")]) == ["missing_condition"]  # f1 lacks K01


def test_every_fact_of_a_type_is_checked_not_only_those_with_rows():
    assert codes([]) == ["missing_condition"] * 3  # f1: K01, K05; f2: K07


def test_condition_not_listed_for_the_type():
    assert codes(good_rows() + [rep("f2", "K01")]) == ["condition_not_on_type"]  # K01 exists, not on T2


def test_unknown_condition_id():
    assert codes(good_rows() + [rep("f1", "K99")]) == ["unknown_condition"]  # K99 is on no type


def test_duplicate_row():
    assert codes(good_rows() + [rep("f1", "K01")]) == ["duplicate_row"]


def test_row_for_untyped_fact_and_for_unknown_fact():
    assert codes(good_rows() + [rep("f4", "K01")]) == ["row_for_untyped_fact"]
    assert codes(good_rows() + [rep("zz", "K01")]) == ["unknown_fact"]


def test_unknown_type_is_reported_not_raised():
    assert codes(good_rows(), {**FACTS, "f5": "T9"}) == ["unknown_type"]


def test_reported_row_rules():
    assert codes([rep("f1", "K01", value_text=None), nrep("f1", "K05"), nrep("f2", "K07")]) == ["reported_without_value"]
    assert codes([rep("f1", "K01", origin=None), nrep("f1", "K05"), nrep("f2", "K07")]) == ["bad_origin"]
    assert codes([rep("f1", "K01", detail="blank_in_source"), nrep("f1", "K05"), nrep("f2", "K07")]) == ["detail_on_reported"]


def test_not_reported_row_rules():
    base = [rep("f1", "K01"), nrep("f2", "K07")]
    assert codes(base + [ConditionRow("f1", "K05", "not_reported", detail="because")]) == ["bad_detail"]
    assert codes(base + [ConditionRow("f1", "K05", "not_reported", detail="model_omitted", value_text="v")]) == ["value_on_not_reported"]
    assert codes(base + [ConditionRow("f1", "K05", "not_reported", detail="model_omitted", origin="row")]) == ["origin_on_not_reported"]
    assert codes(base + [ConditionRow("f1", "K05", "maybe")]) == ["bad_status"]


def test_numeric_rules():
    def one(**kw: object) -> list[str]:
        return codes([rep("f1", "K01"), rep("f1", "K05", value_text=None, **kw), nrep("f2", "K07")])

    assert one(value_num=2.5, units_raw="cm") == []
    assert one(value_lo=0.0, value_hi=10.0, units_raw="cm") == []
    assert one(value_lo=10.0, value_hi=0.0) == ["inverted_range"]
    assert one(value_lo=1.0) == ["half_range"]
    assert one(value_num=float("nan")) == ["non_finite_value"]
    assert one(value_num=1.0, value_lo=0.0, value_hi=2.0) == ["num_and_range"]


def test_violations_name_the_fact_and_condition():
    (v,) = validate_condition_rows(FACTS, [rep("f1", "K01"), nrep("f2", "K07")], TC)
    assert (v.code, v.fact_id, v.condition_id) == ("missing_condition", "f1", "K05")


# ------------------------------------------------------------------ TypeConditions / loader


def test_lookup_and_required():
    assert TC.conditions_for("T1") == {"K01": True, "K05": False}
    assert TC.required_for("T1") == ("K01",)
    assert TC.required_for("T3") == ()
    assert TC.condition_ids == {"K01", "K05", "K07"}
    with pytest.raises(ConditionError, match="unknown measurement type"):
        TC.conditions_for("nope")


def write_files(tmp: Path, csv_text: str, meta: dict[str, object] | None = None) -> tuple[Path, Path]:
    c, m = tmp / "t.csv", tmp / "t.json"
    c.write_text(csv_text, encoding="utf-8")
    m.write_text(json.dumps(meta or {"measurement_types_hash": "h", "generated": "d", "type_ids": ["C01", "C02"], "n_pairs": 2}))
    return c, m


def test_loader_reads_a_valid_pair_of_files(tmp_path):
    c, m = write_files(tmp_path, "type_id,condition_id,required\nC01,K01,1\nC01,K05,0\n",
                       {"measurement_types_hash": "h", "generated": "d", "type_ids": ["C01", "C02"], "n_pairs": 2})
    tc = load_type_conditions(c, m)
    assert tc.pairs == {"C01": {"K01": True, "K05": False}, "C02": {}}  # C02 is a real type that lists none
    assert tc.snapshot_hash == "h"


@pytest.mark.parametrize("body,msg", [
    ("wrong,header,x\n", "header must be"),
    ("type_id,condition_id,required\nC09,K01,1\n", "not in the metadata"),
    ("type_id,condition_id,required\nC01,X1,1\n", "not a condition id"),
    ("type_id,condition_id,required\nC01,K01,yes\n", "required must be 0 or 1"),
    ("type_id,condition_id,required\nC01,K01,1\nC01,K01,0\n", "duplicate pair"),
    ("type_id,condition_id,required\nC01,K01\n", "expected 3 columns"),
    ("type_id,condition_id,required\nC01,K01,1\n", "metadata says"),  # n_pairs is 2 in the fixture meta
])
def test_loader_fails_loud(tmp_path, body, msg):
    c, m = write_files(tmp_path, body)
    with pytest.raises(ConditionError, match=msg):
        load_type_conditions(c, m)


def test_loader_rejects_bad_metadata(tmp_path):
    c, m = write_files(tmp_path, "type_id,condition_id,required\n", {"measurement_types_hash": "h"})
    with pytest.raises(ConditionError, match="unexpected keys"):
        load_type_conditions(c, m)
    c, m = write_files(tmp_path, "type_id,condition_id,required\n",
                       {"measurement_types_hash": "h", "generated": "d", "type_ids": ["C01", "C01"], "n_pairs": 0})
    with pytest.raises(ConditionError, match="without duplicates"):
        load_type_conditions(c, m)


def test_committed_files_load_and_are_self_consistent():
    tc = load_type_conditions()  # the real committed files; checks shape only, never pins Sheet content
    assert tc.type_ids
    assert all(TYPE_ID_PATTERN.fullmatch(t) for t in tc.type_ids)
    assert all(CONDITION_ID_PATTERN.fullmatch(k) for k in tc.condition_ids)
    assert any(tc.required_for(t) for t in tc.type_ids)


def test_not_applicable_is_a_valid_not_reported_detail():
    rows = [nrep("f1", "K01", "not_applicable"), nrep("f1", "K05")]
    assert validate_condition_rows({"f1": "T1"}, rows, TC) == []
    bad = [nrep("f1", "K01", "not_applicable_typo"), nrep("f1", "K05")]
    assert [v.code for v in validate_condition_rows({"f1": "T1"}, bad, TC)] == ["bad_detail"]
