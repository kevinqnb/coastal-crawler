"""Integration test: a --conditions build needs a current MAPPING.md and records its hashes (hand-built cloern fixture)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import duckdb
import pytest

from coastal_crawler.compilation_conditions import load_condition_map, map_hash
from coastal_crawler.compilations import ContractError, build_compilations, write_extracted
from coastal_crawler.conditions import load_type_conditions

_ROOT = Path(__file__).resolve().parents[1] / "scripts" / "reference" / "reviews"
sys.path.insert(0, str(_ROOT))
import compilation_vocab as cv  # noqa: E402

_spec = importlib.util.spec_from_file_location("cloern_extract_b", _ROOT / "cloern-phytoplankton" / "extract.py")
assert _spec and _spec.loader
cl = importlib.util.module_from_spec(_spec)
sys.modules["cloern_extract_b"] = cl
_spec.loader.exec_module(cl)
SRC = "cloern-phytoplankton"


SHY_HY = "-\xad‐"


def _raw(page, k, cells):
    return {"pdf_page": page, "page_row": k, "cells": cells}


RAW = [
    _raw(2, 0, ["Alpha Bay", "DENMARK/\nSWEDEN", "Baltic", "GPP", "14C", "100", "2", "(Smith and Jones, 1990)"]),
    _raw(2, 1, ["Alpha Bay", "DENMARK/\nSWEDEN", "Baltic", "U", "O2 &\n14C", "200", "1",
                "(Lee et al., 2001b) cited in (Park, 1980); Y. Lee, pers. comm. 01/02/2010"]),
    _raw(3, 0, [f"Beta{SHY_HY}Sound", "USA", "North America", "NPP", "13C", f"{SHY_HY}5", "3", "(Smith and Jones, 1990)"]),
]
PARAS = [
    "Smith, A. B., and Jones, C.: Title one, Journal, 1, 2-3, 1990.",
    "Lee, D., Roe, E., and Poe, F.: Title two, Doi: 10.1000/ABC-1, 2001b.",
    "Park, G.: Title three, Journal, 4, 5-6, 1980.",
    "Park, G.: Title four, 1985.",
]
EXPECT = {"rows": 3, "ecosystems": 2, "n_sum": 6, "caption_n_sum": 7, "ref_paragraphs": 4,
          "negative_rows": frozenset({("Beta-Sound", "NPP")})}


@pytest.fixture
def extracted(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "CROSSWALK", {})
    ex = tmp_path / "src" / "extracted"
    tables, _, _, _ = cl.build_tables(RAW, PARAS, "2026-11-15", EXPECT)
    write_extracted(tables, ex)
    return ex


def _record(ex: Path, **override: str) -> Path:
    tc = load_type_conditions()
    h = {"map-hash": map_hash(SRC, load_condition_map()), "type-conditions-hash": tc.snapshot_hash,
         "declarations-hash": cv.declarations_hash(SRC, {"cloern_appp_median"})}
    h.update(override)
    rec = ex.parent / "MAPPING.md"
    rec.write_text("# record\n" + "".join(f"{k}: {v}\n" for k, v in h.items()))
    return rec


def _build(ex: Path, out: Path, conditions: frozenset[str]):
    return build_compilations([ex], out, frozenset(), conditions)


def test_missing_record_raises_and_writes_nothing(extracted, tmp_path):
    out = tmp_path / "o.duckdb"
    with pytest.raises(ContractError, match="no mapping record"):
        _build(extracted, out, frozenset({SRC}))
    assert not out.exists()


@pytest.mark.parametrize("name", ["map-hash", "type-conditions-hash", "declarations-hash"])
def test_stale_record_raises(extracted, tmp_path, name):
    _record(extracted, **{name: "9" * 64})
    with pytest.raises(ContractError, match=f"stale: {name}"):
        _build(extracted, tmp_path / "o.duckdb", frozenset({SRC}))


def test_current_record_builds_and_hashes_are_recorded(extracted, tmp_path):
    rec = _record(extracted)
    out = tmp_path / "o.duckdb"
    counts = _build(extracted, out, frozenset({SRC}))
    # 3 facts x 6 conditions the B23 type lists
    assert counts["measurement_fact"] == 3 and counts["measurement_condition_fact"] == 18
    con = duckdb.connect(str(out), read_only=True)
    info = dict(con.execute("select key, value from build_info").fetchall())
    assert str(rec.read_text()).count("map-hash") == 1
    assert info["n_condition_rows"] == "18" and SRC in info["conditions_record_hashes"]
    assert map_hash(SRC, load_condition_map()) in info["conditions_record_hashes"]
    assert con.execute("select count(*) from type_condition_dim").fetchone()[0] == len(
        [1 for t in load_type_conditions().pairs.values() for _ in t])
    con.close()


def test_no_conditions_flag_means_no_rows_and_no_record_needed(extracted, tmp_path):
    out = tmp_path / "o.duckdb"
    counts = _build(extracted, out, frozenset())
    assert counts["measurement_condition_fact"] == 0
    assert duckdb.connect(str(out), read_only=True).execute(
        "select value from build_info where key='conditions_record_hashes'").fetchone()[0] == "{}"


def test_unknown_source_in_conditions_raises(extracted, tmp_path):
    with pytest.raises(ContractError, match="not being built"):
        _build(extracted, tmp_path / "o.duckdb", frozenset({"nope"}))
