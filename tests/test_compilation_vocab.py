"""Unit tests (rung 1) for the vocabulary and label maps (compilation_vocab.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from coastal_crawler.compilations import vocab as v


def _fact(**kw) -> pd.DataFrame:
    row = dict(attribute="scoc_tou", measurement_group="Gr18", subfield="total_o2_uptake",
               units_raw="mmol O2 m-2 d-1")
    row.update(kw)
    return pd.DataFrame([row])


def test_declarations_self_consistent():
    v.check_attribute_decls()


def test_good_fact_passes_and_none_subfield_allowed():
    v.check_facts(_fact())
    v.check_facts(_fact(attribute="scoc_unspecified", subfield=None))


@pytest.mark.parametrize("kw,match", [
    (dict(attribute="not_declared"), "no declaration"),
    (dict(measurement_group="Gr3"), "measurement_group"),
    (dict(subfield="diffusive_o2_uptake"), "subfields"),
    (dict(subfield=None), "subfields"),
    (dict(units_raw="mmol O2 m-2 h-1"), "units_raw"),
])
def test_bad_facts_raise(kw, match):
    with pytest.raises(v.VocabError, match=match):
        v.check_facts(_fact(**kw))


def test_other_needs_note(monkeypatch):
    monkeypatch.setitem(v.ATTRIBUTES, "x", v.AttrDecl(v.OTHER, {None: None}, frozenset({"u"})))
    with pytest.raises(v.VocabError, match="needs a note"):
        v.check_attribute_decls()


def test_type_id_none_needs_note(monkeypatch):
    monkeypatch.setitem(v.ATTRIBUTES, "x", v.AttrDecl("Gr18", {"made_up": None}, frozenset({"u"})))
    with pytest.raises(v.VocabError, match="needs a note"):
        v.check_attribute_decls()


def test_malformed_type_id_raises(monkeypatch):
    monkeypatch.setitem(v.ATTRIBUTES, "x", v.AttrDecl("Gr18", {"made_up": "b99"}, frozenset({"u"})))
    with pytest.raises(v.VocabError, match="not a Sheet type ID"):
        v.check_attribute_decls()


def test_label_maps_load_and_cover_vocab():
    maps = v.load_label_maps()
    for src in ("smithsonian-coastal-carbon", "stratma-scoc", "foster-seagrass"):
        assert (src, "habitat_type", "habitat") in maps  # habitat declared for every source
    m = maps[("smithsonian-coastal-carbon", "habitat_type", "habitat")]
    assert m["marsh"] == "Tidal marsh" and m["swamp"] is None  # blank = no equivalent


def _loc(**cols) -> pd.DataFrame:
    base = dict(habitat_type=["marsh"], salinity_class=[None], geomorphic_setting=[None],
                modification_status=[[]])
    base.update(cols)
    return pd.DataFrame(base)


def test_derive_maps_and_bottom_type():
    maps = v.load_label_maps()
    d = v.derive_location_labels(
        _loc(habitat_type=["mangrove"], salinity_class=["brine"], modification_status=[["tidally restored", "ditched"]]),
        "smithsonian-coastal-carbon", maps)
    r = d.iloc[0]
    assert (r.habitat, r.bottom_type, r.salinity_zone) == ("Mangrove forest", "soft", "hyperhaline")
    assert r.modification_class == ["restored"] and r.setting is None


def test_unlisted_label_raises():
    maps = v.load_label_maps()
    with pytest.raises(v.VocabError, match="newlabel"):
        v.derive_location_labels(_loc(habitat_type=["newlabel"]), "smithsonian-coastal-carbon", maps)
    with pytest.raises(v.VocabError, match="newmod"):
        v.derive_location_labels(_loc(modification_status=[["newmod"]]), "smithsonian-coastal-carbon", maps)


def test_source_without_habitat_map_raises():
    with pytest.raises(v.VocabError, match="no habitat label map"):
        v.derive_location_labels(_loc(), "unknown-source", v.load_label_maps())


def test_label_map_rejects_bad_rows(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("source_key,raw_column,raw_label,mapped_column,mapped_label\ns,habitat_type,a,habitat,Not a habitat\n")
    with pytest.raises(v.VocabError, match="not a habitat label"):
        v.load_label_maps(p)
    p.write_text("source_key,raw_column,raw_label,mapped_column,mapped_label\ns,salinity_class,a,habitat,Coral reef\n")
    with pytest.raises(v.VocabError, match="cannot feed"):
        v.load_label_maps(p)


# ---------------------------------------------------------------- Sheet groups and type IDs


def test_groups_match_sheet_numbering_known_answer():
    # the Sheet's numbering: Gr10 = nitrogen transformations, Gr12 = greenhouse-gas fluxes, Gr18 = metabolism and production
    assert v.MEASUREMENT_GROUPS["Gr10"] == ("Nitrogen transformations", "chemical")
    assert v.MEASUREMENT_GROUPS["Gr12"] == ("Greenhouse-gas fluxes", "chemical")
    assert v.MEASUREMENT_GROUPS["Gr18"] == ("Metabolism and production", "biological")
    assert len(v.MEASUREMENT_GROUPS) == 24 and "J1" not in v.MEASUREMENT_GROUPS


def test_derive_type_ids_known_answer():
    f = pd.DataFrame([
        dict(attribute="scoc_dou", subfield="diffusive_o2_uptake"),
        dict(attribute="fraction_carbon", subfield="organic_carbon"),
        dict(attribute="fraction_carbon", subfield="total_carbon"),  # recorded under C01 (carbonates not removed)
        dict(attribute="usgs_productivity", subfield=None),  # unknown method: typed as NPP
        dict(attribute="usgs_productivity", subfield="litterfall"),
        dict(attribute="scoc_unspecified", subfield=None),  # None subfield with a type
        dict(attribute="water_nitrate", subfield="nitrate"),
    ])
    out = v.derive_type_ids(f)["type_id"].tolist()
    assert out == ["B21", "C01", "C01", "B23", "B28", "B21", "C15"]


def test_derive_type_ids_undeclared_subfield_raises():
    with pytest.raises(v.VocabError, match="not declared"):
        v.derive_type_ids(pd.DataFrame([dict(attribute="scoc_tou", subfield="diffusive_o2_uptake")]))


def test_water_covariates_are_c3_not_a_joined_group():
    for a, sub, tid in (("water_nitrate", "nitrate", "C15"), ("water_ammonium", "ammonium", "C12"),
                        ("water_o2", "dissolved_oxygen", "C07")):
        d = v.ATTRIBUTES[a]
        assert d.measurement_group == "Gr5" and dict(d.types) == {sub: tid}


def _wc_map(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text("source_key,raw_column,raw_label,mapped_column,mapped_label\n"
                 "s,habitat_type,water column,habitat,Water column\n"
                 "s,habitat_type,marsh,habitat,Tidal marsh\n")
    return v.load_label_maps(p)


def test_water_column_label_derives_null_bottom_type(tmp_path):
    d = v.derive_location_labels(_loc(habitat_type=["water column", "marsh"],
                                      salinity_class=[None, None], geomorphic_setting=[None, None],
                                      modification_status=[[], []]), "s", _wc_map(tmp_path))
    assert d["habitat"].tolist() == ["Water column", "Tidal marsh"]
    assert pd.isna(d["bottom_type"].iloc[0]) and d["bottom_type"].iloc[1] == "soft"
    assert v.HABITATS["Water column"] is None
    assert sum(b is None for b in v.HABITATS.values()) == 1  # Water column is the only one


def _labels(habitat, bottom) -> pd.DataFrame:
    return pd.DataFrame(dict(habitat=[habitat], bottom_type=[bottom], setting=[None],
                             salinity_zone=[None], modification_class=[[]]))


def test_null_bottom_type_accepted_for_water_column_only():
    v.check_location_labels(_labels("Water column", None))  # accepted
    with pytest.raises(v.VocabError, match="bottom_type"):
        v.check_location_labels(_labels("Water column", "soft"))
    with pytest.raises(v.VocabError, match="bottom_type"):
        v.check_location_labels(_labels("Tidal marsh", None))
    with pytest.raises(v.VocabError, match="bottom_type"):
        v.check_location_labels(_labels(None, "soft"))
    v.check_location_labels(_labels(None, None))  # no habitat, no bottom type (unchanged)


# ---------------------------------------------------------------- flag / skip-reason registries


def test_registries_known_answer():
    built = {"negative_value", "zero_value", "fraction_gt_1", "dbd_gt_max", "depth_missing",
             "depth_inverted", "duplicate_source_row", "carbon_type_unknown", "se_units_differ",
             "coords_missing", "coords_approximate", "lon_wrapped", "lat_lon_zero",
             "method_missing", "flux_type_missing", "study_marked_excluded", "year_missing",
             "total_ne_sum_of_parts", "lat_beyond_pole"}
    c2 = {"habitat_from_scope", "covariate_conflict", "reference_inferred", "reference_unresolved",
          "sd_converted_from_se", "converted_by_source", "potential_rate", "calculated_by_source"}
    assert (built | c2) <= set(v.FLAGS)
    assert {"depthseries_core_not_in_cores", "empty_row", "no_seagrass_measurement",
            "below_detection_limit", "not_measured", "units_missing", "no_density",
            "unparseable_value"} <= set(v.SKIP_REASONS)  # <=: each compilation adds its own reasons
    for name, doc in {**v.FLAGS, **v.SKIP_REASONS}.items():
        assert name.islower() and name.replace("_", "").isalnum() and doc.strip()


def _flagged(*lists) -> pd.DataFrame:
    return pd.DataFrame({"flags": list(lists)})


def test_check_flags():
    v.check_flags(_flagged([], ["habitat_from_scope", "zero_value"]))
    with pytest.raises(v.VocabError, match="made_up_flag"):
        v.check_flags(_flagged(["zero_value"], ["made_up_flag"]))


def test_check_skip_reasons():
    v.check_skip_reasons(["empty_row", "below_detection_limit"])
    v.check_skip_reasons([])
    with pytest.raises(v.VocabError, match="made_up_reason"):
        v.check_skip_reasons(["empty_row", "made_up_reason"])
