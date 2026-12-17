"""Habitat list and the build-time habitat_id / habitat_missing / habitat_unclear derivation (hand-built fixtures)."""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from coastal_crawler.compilations import ContractError, derive_habitat, habitat_dim_frame
from coastal_crawler.habitats import (
    HabitatError,
    classify,
    load_habitats,
    name_to_id,
)

_ROOT = Path(__file__).resolve().parents[1] / "scripts" / "reference" / "reviews"
sys.path.insert(0, str(_ROOT))
import compilation_vocab as cv  # noqa: E402


def test_habitat_list_is_h01_to_h11_in_order():
    hs = load_habitats()
    assert list(hs) == [f"H{i:02d}" for i in range(1, 12)]
    assert hs["H01"].name == "Tidal marsh" and hs["H10"].name == "Coral reef"
    assert hs["H11"].name == "Water column" and hs["H11"].bottom_type is None
    assert sum(h.bottom_type is None for h in hs.values()) == 1


def test_vocab_habitats_come_from_the_same_file():
    assert cv.HABITATS == {h.name: h.bottom_type for h in load_habitats().values()}
    assert cv.HABITAT_IDS == name_to_id()


def test_every_label_map_target_has_an_id():
    maps = cv.load_label_maps()
    targets = {v for (_, _, mc), m in maps.items() if mc == "habitat" for v in m.values() if v}
    assert targets <= set(name_to_id())


def test_flags_registered():
    assert {"habitat_missing", "habitat_unclear"} <= set(cv.FLAGS)


@pytest.mark.parametrize(
    "raw, hid, want",
    [("saltmarsh", "H01", None), (None, None, "habitat_missing"), (float("nan"), None, "habitat_missing"),
     ("", None, "habitat_missing"), ("swamp", None, "habitat_unclear"), ("swamp", pd.NA, "habitat_unclear")],
)
def test_classify(raw, hid, want):
    assert classify(raw, hid) == want


def test_classify_rejects_id_without_raw():
    with pytest.raises(HabitatError):
        classify(None, "H01")


def _glob(loc_rows, fact_flags_by_loc):
    loc = pd.DataFrame(loc_rows, columns=["location_id", "habitat_type", "habitat"])
    fact = pd.DataFrame(
        {"measurement_id": range(1, len(fact_flags_by_loc) + 1),
         "location_id": [l for l, _ in fact_flags_by_loc], "flags": [f for _, f in fact_flags_by_loc]}
    )
    return {"location": loc, "fact": fact}


def test_derive_habitat_known_answer():
    glob = _glob(
        [(1, "saltmarsh", "Tidal marsh"),      # labelled and mapped
         (2, "water column", "Water column"),  # from scope, still mapped
         (3, None, None),                      # nothing stated
         (4, "swamp", None)],                  # stated, no Sheet habitat fits
        [(1, []), (1, ["zero_value"]), (2, ["habitat_from_scope"]), (3, []), (4, ["x"]), (4, [])],
    )
    out = derive_habitat(glob)
    nn = lambda col: [None if pd.isna(x) else x for x in col]  # noqa: E731
    assert nn(out["location"]["habitat_id"]) == ["H01", "H11", None, None]
    f = out["fact"]
    assert nn(f["habitat_id"]) == ["H01", "H01", "H11", None, None, None]
    assert nn(f["habitat_raw"]) == ["saltmarsh", "saltmarsh", "water column", None, "swamp", "swamp"]
    assert [list(x) for x in f["flags"]] == [
        [], ["zero_value"], ["habitat_from_scope"], ["habitat_missing"], ["x", "habitat_unclear"], ["habitat_unclear"]
    ]
    assert list(f["measurement_id"]) == [1, 2, 3, 4, 5, 6]  # order and count kept
    assert "habitat_id" not in glob["location"].columns  # input untouched
    # the standard label and raw label stay exactly as they were
    assert nn(out["location"]["habitat"]) == ["Tidal marsh", "Water column", None, None]


def test_derive_habitat_rejects_prior_flag_and_unknown_label():
    with pytest.raises(ContractError, match="already carries"):
        derive_habitat(_glob([(1, "marsh", "Tidal marsh")], [(1, ["habitat_missing"])]))
    with pytest.raises(ContractError, match="not in the habitat list"):
        derive_habitat(_glob([(1, "marsh", "Salt pond")], [(1, [])]))


def test_habitat_dim_frame():
    d = habitat_dim_frame()
    assert list(d.columns) == ["habitat_id", "name", "bottom_type"] and len(d) == 11


def test_duckdb_accepts_fk_columns(tmp_path):
    """The DDL the build uses (habitat_dim first, then FKs on habitat_id) runs in DuckDB."""
    from coastal_crawler.compilations import global_ddl

    con = duckdb.connect(str(tmp_path / "x.duckdb"))
    for stmt in global_ddl():
        con.execute(stmt)
    cols = {r[0] for r in con.execute("DESCRIBE measurement_fact").fetchall()}
    assert {"habitat_raw", "habitat_id"} <= cols
    assert "habitat_id" in {r[0] for r in con.execute("DESCRIBE location_dim").fetchall()}
