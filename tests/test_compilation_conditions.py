"""Unit tests for coastal_crawler.compilation_conditions on a hand-built global-table fixture."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from coastal_crawler.compilation_conditions import (
    MapError,
    MapRow,
    derive_source_conditions,
    load_condition_map,
    parse_field,
)
from coastal_crawler.conditions import TypeConditions

TC = TypeConditions(
    pairs={"T1": {"K01": True, "K05": False, "K09": False}, "T2": {"K07": False}},
    snapshot_hash="h", generated="d",
)

# 3 facts of source S. m1 (a1/T1): matched method, depth 0-5, temp 20. m2 (a1/T1): method join failed, no depth.
# m3 (a2/T2): method id null, no year.
GLOB = {
    "source": pd.DataFrame({"source_id": [1], "source_key": ["S"]}),
    "fact": pd.DataFrame({
        "measurement_id": [1, 2, 3], "source_id": [1, 1, 1], "sample_id": [1, 2, 3], "method_id": [1, 2, 3],
        "location_id": [1, 1, 1], "attribute": ["a1", "a1", "a2"], "subfield": [None, "part", None],
        "type_id": ["T1", "T1", "T2"],
    }),
    "sample": pd.DataFrame({
        "sample_id": [1, 2, 3], "source_id": 1, "depth_min_cm": [0.0, np.nan, np.nan],
        "depth_max_cm": [5.0, np.nan, np.nan], "sampling_year": pd.array([2010, pd.NA, pd.NA], dtype="Int64"),
    }),
    "method": pd.DataFrame({
        "method_id": [1, 2, 3], "source_id": 1, "technique": ["EA", None, None],
        "method_status": ["matched", "method_id_unmatched", "method_id_null"],
        "params": [json.dumps({"temp": 20, "note": "x"}), "{}", "{}"],
    }),
    "location": pd.DataFrame({"location_id": [1], "source_id": 1, "habitat": ["h"]}),
}
FULL = {
    ("S", "a1", "T1", "K01"): "col:method.technique",
    ("S", "a1", "T1", "K05"): "range:sample.depth_min_cm,depth_max_cm|cm",
    ("S", "a1", "T1", "K09"): "params:temp|C",
    ("S", "a2", "T2", "K07"): "col:sample.sampling_year",
}


def cmap(over: dict | None = None, reviewed: bool = True) -> dict:
    d = {**FULL, **(over or {})}
    return {k: MapRow(parse_field(v), reviewed) for k, v in d.items()}


def derive(**kw):
    return derive_source_conditions(GLOB, "S", kw.pop("cmap", None) or cmap(), TC, **kw)


def row(df, mid, k):
    (r,) = df[(df["measurement_id"] == mid) & (df["condition_id"] == k)].to_dict("records")
    return {c: (None if pd.isna(v) else v) for c, v in r.items()}


def test_every_fact_gets_every_condition_its_type_lists():
    df = derive()
    # m1,m2: K01,K05,K09 = 6 rows; m3: K07 = 1 row
    assert len(df) == 7
    assert df.groupby("measurement_id").size().to_dict() == {1: 3, 2: 3, 3: 1}
    assert not df.duplicated(["measurement_id", "condition_id"]).any()


def test_reported_values_come_through_as_given():
    df = derive()
    assert row(df, 1, "K01")["value_text"] == "EA" and row(df, 1, "K01")["origin"] == "row"
    k5 = row(df, 1, "K05")
    assert (k5["value_lo"], k5["value_hi"], k5["units_raw"], k5["status"]) == (0.0, 5.0, "cm", "reported")
    k9 = row(df, 1, "K09")
    assert (k9["value_num"], k9["units_raw"], k9["value_text"]) == (20.0, "C", None)


def test_blank_detail_follows_where_the_value_comes_from():
    df = derive()
    # technique blank on a method whose join failed: ours, not the source's
    assert row(df, 2, "K01")["detail"] == "unresolved_in_extraction"
    # params key absent on that same method: also unresolved
    assert row(df, 2, "K09")["detail"] == "unresolved_in_extraction"
    # depth comes from the sample table, blank there is the source's blank
    k5 = row(df, 2, "K05")
    assert (k5["status"], k5["detail"], k5["value_lo"]) == ("not_reported", "blank_in_source", None)
    # method_id_null is the source leaving it blank; the field here is a sample column anyway
    assert row(df, 3, "K07")["detail"] == "blank_in_source"


def test_method_id_null_blank_is_blank_in_source():
    g = {**GLOB, "method": GLOB["method"].assign(method_status=["matched", "method_id_null", "method_id_null"])}
    df = derive_source_conditions(g, "S", cmap(), TC)
    assert row(df, 2, "K01")["detail"] == "blank_in_source"


def test_none_const_and_subfield():
    df = derive(cmap=cmap({("S", "a1", "T1", "K01"): "none", ("S", "a1", "T1", "K09"): "const:dark",
                           ("S", "a1", "T1", "K05"): "subfield"}))
    assert (row(df, 1, "K01")["status"], row(df, 1, "K01")["detail"]) == ("not_reported", "no_field_in_source")
    assert (row(df, 1, "K09")["value_text"], row(df, 1, "K09")["origin"]) == ("dark", "attribute")
    assert row(df, 1, "K05")["status"] == "not_reported"  # subfield NULL on m1
    assert (row(df, 2, "K05")["value_text"], row(df, 2, "K05")["origin"]) == ("part", "subfield")


def test_output_is_ordered_and_deterministic():
    a, b = derive(), derive()
    assert a.equals(b)
    assert list(a["measurement_id"]) == sorted(a["measurement_id"])


def test_missing_extra_and_unreviewed_rows_raise():
    c = cmap()
    del c[("S", "a1", "T1", "K05")]
    with pytest.raises(MapError, match="1 map rows missing"):
        derive(cmap=c)
    with pytest.raises(MapError, match="match no fact/type condition"):
        derive(cmap=cmap({("S", "a9", "T1", "K01"): "none"}))
    with pytest.raises(MapError, match="not reviewed"):
        derive(cmap=cmap(reviewed=False))
    assert len(derive(cmap=cmap(reviewed=False), require_reviewed=False)) == 7  # dry runs only


def test_condition_not_on_the_type_is_a_missing_or_extra_map_row():
    with pytest.raises(MapError, match="match no fact/type condition"):
        derive(cmap=cmap({("S", "a2", "T2", "K01"): "none"}))  # K01 is not on T2


def test_one_sided_range_raises():
    g = {**GLOB, "sample": GLOB["sample"].assign(depth_max_cm=[5.0, 3.0, np.nan])}
    with pytest.raises(MapError, match="only one end of the range"):
        derive_source_conditions(g, "S", cmap(), TC)


def test_unknown_source_status_and_untyped_fact_raise():
    with pytest.raises(MapError, match="not in the build"):
        derive_source_conditions(GLOB, "Z", cmap(), TC)
    g = {**GLOB, "method": GLOB["method"].assign(method_status=["matched", "weird", "method_id_null"])}
    with pytest.raises(MapError, match="unknown method_status"):
        derive_source_conditions(g, "S", cmap(), TC)
    g = {**GLOB, "fact": GLOB["fact"].assign(type_id=["T1", "T1", None])}
    with pytest.raises(MapError, match="no Sheet type"):
        derive_source_conditions(g, "S", cmap(), TC)


@pytest.mark.parametrize("raw", ["", "nope", "col:method", "col:bogus.x", "col:method.a,b", "range:sample.a",
                                 "params:", "col:sample.x|", "const:"])
def test_parse_field_rejects(raw):
    with pytest.raises(MapError):
        parse_field(raw)


def test_load_condition_map_validates(tmp_path):
    p = tmp_path / "m.csv"
    head = "source_key,attribute,type_id,condition_id,field,reviewed\n"
    p.write_text(head + "S,a,T1,K01,none,1\nS,a,T1,K05,col:sample.depth_min_cm|cm,0\n")
    m = load_condition_map(p)
    assert m[("S", "a", "T1", "K05")].field.units == "cm" and not m[("S", "a", "T1", "K05")].reviewed
    for body, msg in [("S,a,T1,K01,none,1\nS,a,T1,K01,none,1\n", "duplicate"), ("S,a,T1,X1,none,1\n", "condition id"),
                      ("S,a,T1,K01,none,yes\n", "reviewed must be"), ("S,a,T1,K01,wat,1\n", "bad field"),
                      ("S,a,T1,K01,none\n", "expected 6 columns")]:
        p.write_text(head + body)
        with pytest.raises(MapError, match=msg):
            load_condition_map(p)
    p.write_text("wrong\n")
    with pytest.raises(MapError, match="header"):
        load_condition_map(p)
