"""Common vocabulary for the compilations layer: measurement types and subfields,
habitat / setting / salinity-zone / modification-class labels, label maps, and the
checks that tie a compilation's own attributes and labels to them.

Raw attributes, raw labels and ``units_raw`` are never replaced, only mapped. Two
mechanisms, both fail-loud:

* **Attribute declarations** (``ATTRIBUTES``): every fact attribute is declared with
  its measurement type, the subfields it may carry and the unit strings it may carry.
  A fact outside its declaration raises. A quantity with no standard type is
  ``other`` and needs a ``note``.
* **Label maps** (``compilation_label_maps.csv`` next to this file): raw label ->
  standard label, per (source, raw column, mapped column). Within a declared triple
  every distinct raw label needs a row (blank ``mapped_label`` = no equivalent, never
  a guess); an unlisted label raises. ``habitat`` must be declared for every source.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


class VocabError(Exception):
    """A fact or label violates the common vocabulary."""


# ------------------------------------------------------------------ measurement types

# Measurement groups, as numbered in the shared Sheet's "Measurement Groups" tab (the Sheet is the
# source of truth; this table mirrors its ID, Group and Domain columns). code -> (name, domain).
# ``fact.measurement_group`` holds one of these codes (or ``other``).
MEASUREMENT_GROUPS: dict[str, tuple[str, str]] = {
    "Gr1": ("Sediment texture and physical properties", "geological"),
    "Gr2": ("Accretion and burial", "geological"),
    "Gr3": ("Sediment and soil composition", "chemical"),
    "Gr4": ("Sediment redox and sulfur cycling", "chemical"),
    "Gr5": ("Dissolved oxygen, nutrients and organic carbon", "chemical"),
    "Gr6": ("Salinity", "chemical"),
    "Gr7": ("Carbonate chemistry", "chemical"),
    "Gr8": ("Dissolved CH4 and N2O", "chemical"),
    "Gr9": ("Sediment-water fluxes", "chemical"),
    "Gr10": ("Nitrogen transformations", "chemical"),
    "Gr11": ("Sinking particle flux", "chemical"),
    "Gr12": ("Greenhouse-gas fluxes", "chemical"),
    "Gr13": ("Microalgal pigments", "biological"),
    "Gr14": ("Biomass and density", "biological"),
    "Gr15": ("Canopy and habitat structure", "biological"),
    "Gr16": ("Diversity and occurrence", "biological"),
    "Gr17": ("Habitat extent", "biological"),
    "Gr18": ("Metabolism and production", "biological"),
    "Gr19": ("Calcification", "biological"),
    "Gr20": ("Light and particles", "physical"),
    "Gr21": ("Site position", "physical"),
    "Gr22": ("Water temperature", "physical"),
    "Gr23": ("Tides and inundation", "physical"),
    "Gr24": ("Hydrodynamics and exposure", "physical"),
}
OTHER = "other"

# Sheet measurement-type IDs (the Sheet's "Measurement Types" tab, ``Measurement ID``) are declared per
# attribute below and checked against ``TYPE_ID_PATTERN``. Which group a type belongs to, and its name and
# definition, live in the Sheet only; ``vocab/`` is private and never imported, so a declared type is checked
# against the Sheet by hand when added.
TYPE_ID_PATTERN = re.compile(r"[GCBP][0-9]{2}")


@dataclass(frozen=True)
class AttrDecl:
    """How a compilation's own attribute maps onto the Sheet's groups and types."""

    measurement_group: str  # key of MEASUREMENT_GROUPS (a Sheet group), or OTHER
    # allowed values of fact.subfield -> Sheet type ID (a Sheet type ID), or None where the Sheet has no
    # type for that quantity (then ``note`` says why). A None subfield means "no qualifier".
    types: Mapping[str | None, str | None]
    units: frozenset[str]  # allowed fact.units_raw strings, exactly as the source reports
    note: str | None = None  # required for OTHER and wherever a type ID is None

    @property
    def subfields(self) -> frozenset[str | None]:
        return frozenset(self.types)


def _d(t: str, types: Mapping[str | None, str | None], units: set[str], note: str | None = None) -> AttrDecl:
    return AttrDecl(t, dict(types), frozenset(units), note)


# attribute -> declaration. Attribute names are global (compilation-prefixed where a name
# could clash); add one entry per attribute a new compilation emits. Each declares the Sheet group
# (``measurement_group``), and per allowed subfield the Sheet type ID (None = the Sheet has no type for it).
_C01_FORMS = ("per the Sheet, carbon measured without removing carbonates is recorded under C01 with the method: "
              "total_carbon and carbon_unspecified stay in their own subfields so they never mix with organic carbon "
              "(carbon_unspecified also carries the carbon_type_unknown flag)")
ATTRIBUTES: dict[str, AttrDecl] = {
    # Coastal Carbon Library
    "dry_bulk_density": _d("Gr1", {"dry_bulk_density": "G06"}, {"gramsPerCubicCentimeter"}),
    "fraction_organic_matter": _d("Gr3", {"loi_organic_matter": "C02"}, {"dimensionless"}),
    "fraction_carbon": _d(
        "Gr3", {"organic_carbon": "C01", "total_carbon": "C01", "carbon_unspecified": "C01"},
        {"dimensionless"}, _C01_FORMS,
    ),
    "pb210_cic_accretion_rate": _d("Gr2", {"vertical_accretion": "G09"}, {"centimeterPerYear"}),
    # SCOC: sediment community O2 consumption = the Sheet's dark O2 uptake (B21); the pathway (total,
    # diffusive, advective) stays in the subfield (the Sheet records it as condition K15)
    "scoc_tou": _d("Gr18", {"total_o2_uptake": "B21"}, {"mmol O2 m-2 d-1"}),
    "scoc_dou": _d("Gr18", {"diffusive_o2_uptake": "B21"}, {"mmol O2 m-2 d-1"}),
    "scoc_aou": _d("Gr18", {"advective_o2_uptake": "B21"}, {"mmol O2 m-2 d-1"}),
    "scoc_unspecified": _d("Gr18", {None: "B21"}, {"mmol O2 m-2 d-1"}),
    "scoc_median_grain_size": _d("Gr1", {"median_grain_size": "G01"}, {"um"}),
    # Foster seagrass (g DW m-2 ... spellings) and Strydom seagrass (PANGAEA spellings g/m**2 ...). The part
    # measured (above/below/total, leaf, shoot) stays in the subfield (the Sheet's condition K12).
    "seagrass_biomass_above": _d("Gr14", {"above_ground_biomass": "B03"}, {"g DW m-2", "g/m**2"}),
    "seagrass_biomass_below": _d("Gr14", {"below_ground_biomass": "B03"}, {"g DW m-2", "g/m**2"}),
    "seagrass_biomass_total": _d("Gr14", {"total_biomass": "B03"}, {"g DW m-2", "g/m**2"}),
    "seagrass_shoot_density": _d("Gr14", {"shoot_or_stem_density": "B05"}, {"shoots m-2", "#/m**2"}),
    "seagrass_leaf_density": _d("Gr14", {"leaf_density": "B05"}, {"leaves m-2", "#/m**2"}),
    "seagrass_percent_cover": _d("Gr15", {"percent_cover": "B06"}, {"%"}),
    "seagrass_production_above": _d("Gr18", {"above_ground_npp": "B23"}, {"g DW m-2 d-1", "g/m**2/day"}),
    "seagrass_production_below": _d("Gr18", {"below_ground_npp": "B23"}, {"g DW m-2 d-1", "g/m**2/day"}),
    "seagrass_production_total": _d("Gr18", {"total_npp": "B23"}, {"g DW m-2 d-1", "g/m**2/day"}),
    "seagrass_production_shoot": _d("Gr18", {"shoot_production": "B23"}, {"g DW m-2 d-1", "g/m**2/day"}),
    "seagrass_production_leaf": _d("Gr18", {"leaf_production": "B23"}, {"g DW m-2 d-1", "g/m**2/day"}),
    # BenBioDen (stratma-bio): total biomass (four unit spellings, one per source row) and total density.
    # The Sheet has no macrofauna group: biomass and density are B03 / B05 with the organism as condition K10.
    "benbio_biomass": _d("Gr14", {"total_biomass": "B03"}, {"g WM/ m2", "g DM/ m2", "g C/ m2", "g AFDM/ m2"}),
    "benden_density": _d("Gr14", {"total_density": "B05"}, {"ind/ m2"}),
    # USGS tidal saline wetlands (Feher et al.): one attribute per workbook sheet
    "usgs_canopy_height": _d("Gr15", {"canopy_height": "B07"}, {"m"}),
    "usgs_aboveground_biomass": _d("Gr14", {"above_ground_biomass": "B03"}, {"t/ha"}),
    "usgs_productivity": _d(
        "Gr18", {"litterfall": "B28", "above_ground_npp": "B23", None: "B23"}, {"t/ha/yr"},
        "13 rows state no method (subfield NULL, flagged method_missing); typed as NPP because the release defines the whole "
        "sheet as above-ground productivity, though 20% of the rows with a named method are litterfall",
    ),
    "usgs_soil_c_density": _d("Gr3", {"soil_carbon_density": "C01"}, {"g/cm3"}),
    "usgs_soil_c_accum": _d("Gr2", {"carbon_burial": "G12"}, {"g/m2/yr"}),
    # Rosentreter et al. coastal GHG database: estuary (water-air) vs vegetated-coast fluxes are separate
    # attributes because the exchange interface differs; units are the sheet header spellings
    "ghg_co2_estuary": _d("Gr12", {"co2_flux": "C51"}, {"g CO2 m2 d-1"}),
    "ghg_ch4_estuary": _d("Gr12", {"ch4_flux": "C49"}, {"mg CH4 m2 d-1"}),
    "ghg_n2o_estuary": _d("Gr12", {"n2o_flux": "C50"}, {"mg N2O m2 d-1"}),
    "ghg_co2_vegetation": _d("Gr12", {"co2_flux": "C51"}, {"g C m2 yr-1"}),
    "ghg_ch4_vegetation": _d("Gr12", {"ch4_flux": "C49"}, {"mg CH4 m2 d-1"}),
    "ghg_n2o_vegetation": _d("Gr12", {"n2o_flux": "C50"}, {"mg N2O m2 d-1"}),
    # Chang et al. benthic N loss (units: header spellings, thin/no-break spaces as plain spaces)
    "chang_denitrification": _d("Gr10", {"denitrification": "C35"}, {"μmol N m−2 h−1"}),
    "chang_anammox": _d("Gr10", {"anammox": "C37"}, {"μmol N m−2 h−1"}),
    "chang_total_n2_production": _d("Gr10", {"total_n2_production": "C64"}, {"μmol N m−2 h−1"}),
    "chang_organic_carbon": _d("Gr3", {"organic_carbon": "C01"}, {"%"}),
    "chang_c_n_ratio": _d("Gr3", {"c_n_ratio": "C04"}, {"mol:mol"}),
    "chang_o2_penetration_depth": _d("Gr4", {"o2_penetration_depth": "C09"}, {"mm"}),
    # Water-medium in-situ values reported beside a rate (Sheet group C3). The Sheet has no separate
    # "joined fields" group: the ``water_`` attribute prefix marks these as covariates.
    "water_nitrate": _d("Gr5", {"nitrate": "C15"}, {"μM"}),
    "water_ammonium": _d("Gr5", {"ammonium": "C12"}, {"μM"}),
    "water_o2": _d("Gr5", {"dissolved_oxygen": "C07"}, {"μM"}),
}

# Ray and Fulweiler oyster meta-analysis: one attribute per solute and per sheet. The workbook has no units; the paper
# (Nature Sustainability 4, 261-269, Methods) says the authors converted all sediment fluxes to umol m-2 h-1 and all
# oyster fluxes to umol per individual and hour (its Table 1 shows N2O and CH4 as nmol, ie x1000 of the file's values).
# N2 is the file's "denitrification" column (C35); its N2/Ar rows could also be read as the Sheet's net N2 flux (C36).
_RAY_TYPES = {  # solute -> (group, subfield, Sheet type ID)
    "n2": ("Gr10", "denitrification", "C35"), "nh4": ("Gr9", "ammonium_flux", "C27"),
    "n2o": ("Gr12", "n2o_flux", "C50"), "co2": ("Gr12", "co2_flux", "C51"),
    "po4": ("Gr9", "phosphate_flux", "C31"), "ch4": ("Gr12", "ch4_flux", "C49"),
    "si": ("Gr9", "silicate_flux", "C33"), "nox": ("Gr9", "nitrate_nitrite_flux", "C28"),
    "no3": ("Gr9", "nitrate_flux", "C29"), "no2": ("Gr9", "nitrite_flux", "C30"),
}
for _sol, (_t, _sub, _id) in _RAY_TYPES.items():
    ATTRIBUTES[f"ray_sediment_{_sol}"] = _d(_t, {_sub: _id}, {"µmol m−2 h−1"})
    if _sol not in ("co2", "si"):  # the oyster sheet has no CO2 or Si columns
        ATTRIBUTES[f"ray_oyster_{_sol}"] = _d(_t, {_sub: _id}, {"µmol ind−1 h−1"})

# --- water covariates (the ``water_*`` attributes) ---------------------------------------------------------
# Water concentrations measured beside a rate are typed as the Sheet types for those quantities. They are shared across
# compilations, and each adds its own verbatim unit strings: a later declaration of the same attribute MERGES its units into
# the existing one and must agree on group and types.
_WATER_TYPES = {  # subfield -> (group, Sheet type ID, note)
    "ammonium": ("Gr5", "C12", None), "nitrate": ("Gr5", "C15", None), "nitrite": ("Gr5", "C16", None),
    "nitrate_nitrite": ("Gr5", "C14", None), "phosphate": ("Gr5", "C17", None), "silicate": ("Gr5", "C18", None),
    "dissolved_oxygen": ("Gr5", "C07", None), "ph": ("Gr7", "C22", None), "chlorophyll_a": ("Gr13", "B01", None),
    "din": ("Gr5", "C63", None),
}


def _water(attr: str, subfield: str, *units: str) -> None:
    """Declare a water covariate, or add unit strings to it when another compilation declared it first."""
    group, tid, note = _WATER_TYPES[subfield]
    old = ATTRIBUTES.get(attr)
    if old is not None and (old.measurement_group != group or dict(old.types) != {subfield: tid}):
        raise VocabError(f"{attr}: already declared with a different group or type")
    ATTRIBUTES[attr] = _d(group, {subfield: tid}, (set(old.units) if old else set()) | set(units), note)


# Cloern et al. 2014 (Biogeosciences 11, Table S1): median annual phytoplankton primary production (APPP) per
# ecosystem and measure type. Unit = the column header "g C m-2 yr-1" with the PDF's soft hyphen / U+2010 artifacts removed.
ATTRIBUTES["cloern_appp_median"] = _d("Gr18", {"depth_integrated_primary_production": "B23"}, {"g C m-2 yr-1"})

# Boynton World Flux Data Set: units are the header spellings (ASCII "u"); the element basis of each flux is in Table 2
# of the workbook (O2, N, P, DSi), not in the header. pH has no header unit: "unitless" is Table 2's.
ATTRIBUTES["boynton_soc"] = _d("Gr18", {"total_o2_uptake": "B21"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_nh4_flux"] = _d("Gr9", {"ammonium_flux": "C27"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_po4_flux"] = _d("Gr9", {"phosphate_flux": "C31"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_no2_flux"] = _d("Gr9", {"nitrite_flux": "C30"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_no3_flux"] = _d("Gr9", {"nitrate_flux": "C29"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_no23_flux"] = _d("Gr9", {"nitrate_nitrite_flux": "C28"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_dsi_flux"] = _d("Gr9", {"silicate_flux": "C33"}, {"umol/m2/hr"})
ATTRIBUTES["boynton_water_respiration"] = _d("Gr18", {"community_respiration": "B21"}, {"gO2/m2/day"})
ATTRIBUTES["boynton_sediment_chl_a"] = _d("Gr13", {"sediment_chlorophyll_a": "B01"}, {"mg/m2"})
ATTRIBUTES["boynton_poc"] = _d("Gr3", {"organic_carbon": "C01"}, {"%DW"})
ATTRIBUTES["boynton_pon"] = _d("Gr3", {"particulate_organic_nitrogen": "C03"}, {"%DW"})
ATTRIBUTES["boynton_pp"] = _d("Gr3", {"particulate_phosphorus": "C52"}, {"%DW"})
_water("water_ammonium", "ammonium", "uM")
_water("water_phosphate", "phosphate", "uM")
_water("water_nitrate", "nitrate", "uM")
_water("water_nitrate_nitrite", "nitrate_nitrite", "uM")
_water("water_silicate", "silicate", "uM")
_water("water_ph", "ph", "unitless")

# Fulweiler et al. N2 fixation (EDI edi.1759.2): rates are the source's converted molar values (four unit spellings, the same
# for the water-column and benthic attributes); water-covariate units are the verbatim ancillary-file unit cells (all ASCII).
# Water-column and benthic N2 fixation are one Sheet type, told apart by the medium (the Sheet's condition K02).
_FULWEILER_RATE_UNITS = {"umol-n m-2 h-1", "umol-n l-1 h-1", "umol-n g-1 h-1", "umol-n m-3 h-1"}
ATTRIBUTES["fulweiler_n2fix_water"] = _d("Gr10", {"n2_fixation": "C43"}, _FULWEILER_RATE_UNITS)
ATTRIBUTES["fulweiler_n2fix_benthic"] = _d("Gr10", {"n2_fixation": "C43"}, _FULWEILER_RATE_UNITS)
_water("water_ammonium", "ammonium", "mg l-1", "mg-n l-1", "nh4-n mg l-1", "nmol l-1", "ug l-1", "ug-n l-1", "um", "umol l-1", "umol-n l-1")
_water("water_nitrate", "nitrate", "g-no3 m-3", "mg l-1", "mg-n l-1", "nmol l-1", "no3-n mg l-1", "ug l-1", "ug-n l-1", "um", "umol", "umol l-1", "umol-n l-1")
_water("water_nitrite", "nitrite", "um", "umol l-1", "umol-n l-1")
_water("water_nitrate_nitrite", "nitrate_nitrite", "mg l-1", "mg m-3", "mg-n l-1", "mmol m-2", "nm", "ug l-1", "ug-n l-1", "um", "umol kg-1", "umol l-1")
_water("water_din", "din", "ug l-1", "umol l-1")
_water("water_phosphate", "phosphate", "mg l-1", "mg m-3", "mg-p l-1", "mmol m-2", "nm", "ug l-1", "ug-p l-1", "um", "umol", "umol kg-1", "umol l-1", "umol-p l-1", "umol-po4 l-1")
_water("water_o2", "dissolved_oxygen", "%", "% sat", "mg l-1", "mg o2/l", "ml l-1", "um", "umol kg-1", "umol l-1")
_water("water_chl_a", "chlorophyll_a", "fluor mg m-3", "mg m-2", "mg m-3", "mg-chla m-3", "ug cm-2", "ug l-1", "ug ml-1", "ug-chla l-1")

# Pessarrodona et al. seaweed NPP: the source's harmonised value (column Avg_NPP_kg_C_m2_y); the unit is the header's.
ATTRIBUTES["pessarrodona_npp"] = _d("Gr18", {"seagrass_seaweed_npp": "B23"}, {"kg C m-2 y-1"})

# Davis et al. reef calcification and production (SEANOE 80022): units are the sheet's header spellings. The sheet does not say
# whether Pnet is on an O2 or a C basis. Coral and coralline cover are percent cover of a benthic category (the Sheet's condition K10).
ATTRIBUTES["davis_gnet"] = _d("Gr19", {"net_ecosystem_calcification": "B29"}, {"mmol m-2 d-1"})
ATTRIBUTES["davis_pnet"] = _d("Gr18", {"net_ecosystem_production": "B24"}, {"mmol m-2 d-1"})
ATTRIBUTES["davis_coral_cover"] = _d("Gr15", {"live_hard_coral_cover": "B06"}, {"%"})
ATTRIBUTES["davis_coralline_cover"] = _d("Gr15", {"turf_cca_invertebrate_cover": "B06"}, {"%"})


# --- group 4 (water-column sources: tang, shao, mouw, francesco, jorgensen) -----------------------------------
_water("water_nitrite", "nitrite", "μM")  # Tang (U+03BC, header spelling)
_water("water_ph", "ph", "unitless")  # Tang (no unit in the sheet); also declared by group 3 (union)
# Tang et al. volumetric nitrification rates (two sheets -> two attributes)
ATTRIBUTES["tang_ammonia_oxidation"] = _d("Gr10", {"ammonia_oxidation": "C41"}, {"nmol N L-1 d-1"})
ATTRIBUTES["tang_nitrite_oxidation"] = _d("Gr10", {"nitrite_oxidation": "C42"}, {"nmol N L-1 d-1"})
# Tang water covariates reuse water_ammonium / water_nitrate / water_o2 (same "μM" string as Chang)
# Mouw et al. global ocean POC flux compilation (sediment traps and 234Th): one attribute per analyte, all mg/m**2/day.
# The "caco3" analyte is the Sheet's carbonate flux (C48); the three silica analytes are its biogenic silica flux (C47).
_MOUW_SILICA = ("one of three silica analytes (PSi, PSiO2, PSi(OH)4) typed as the same biogenic silica flux with the same unit string; "
                "the mass basis differs by analyte (Si, SiO2, Si(OH)4) and no condition records it, so compare only within one attribute")
_MOUW_NOTES = {
    "caco3": "CaCO3 flux (the column's mass is CaCO3, not carbon) typed as the carbonate flux (PIC); not comparable with a carbon-mass PIC value",
    "psi": _MOUW_SILICA, "psio2": _MOUW_SILICA, "psioh4": _MOUW_SILICA,
}
for _a, _sub, _tid in (("poc", "poc_flux", "C44"), ("pon", "pon_flux", "C45"), ("total_mass", "total_mass_flux", "C46"),
                       ("caco3", "biogenic_silica_carbonate_flux", "C48"), ("psi", "biogenic_silica_carbonate_flux", "C47"),
                       ("psio2", "biogenic_silica_carbonate_flux", "C47"), ("psioh4", "biogenic_silica_carbonate_flux", "C47")):
    ATTRIBUTES[f"mouw_{_a}_flux"] = _d("Gr11", {_sub: _tid}, {"mg/m**2/day"}, _MOUW_NOTES.get(_a))
# Mattei and Scardi (Francesco) global marine phytoplankton production: depth-resolved and profile-level values
_water("water_chl_a", "chlorophyll_a", "mg m^-3")
# Shao et al. diazotroph database: U+00B5 'µM' (micro sign) is a different string from U+03BC 'μM'
_water("water_nitrate", "nitrate", "µM")
_water("water_phosphate", "phosphate", "µM")
_water("water_chl_a", "chlorophyll_a", "mg m-3")
_water("water_chl_a_integrated", "chlorophyll_a", "mg m^-2")
_water("water_chl_a_total", "chlorophyll_a", "mg m^-2")
# 14C production is the Sheet's NPP unless the source calls it gross
ATTRIBUTES["francesco_pp_volumetric"] = _d("Gr18", {"primary_production_per_volume": "B23"}, {"mg C m^-3 day^-1"})
ATTRIBUTES["francesco_pp_integrated"] = _d("Gr18", {"depth_integrated_primary_production": "B23"}, {"mg C m^-2 day^-1"})
ATTRIBUTES["francesco_pbopt"] = _d("Gr18", {"chlorophyll_specific_production": "B26"}, {"mg C mg Chla-1 h-1"})
# Jorgensen et al. benthic O2 uptake (units: the file's header spelling; DOU's unit cell is blank and is taken from the
# description text, see the extract's docstring). Dark O2 uptake is one Sheet type; the pathway stays in the subfield.
ATTRIBUTES["jorgensen_tou"] = _d("Gr18", {"total_o2_uptake": "B21"}, {"mmol m-2 d-1"})
ATTRIBUTES["jorgensen_dou"] = _d("Gr18", {"diffusive_o2_uptake": "B21"}, {"mmol m-2 d-1"})
ATTRIBUTES["jorgensen_opd"] = _d("Gr4", {"o2_penetration_depth": "C09"}, {"mm"})
# Shao et al. diazotroph database v2 (rates: units are the sheet headers' spellings, U+03BC in 'μmol')
for _f in ("total", "whole_seawater", "trichodesmium", "heterocyst", "lt10um", "gt10um", "light", "dark"):
    ATTRIBUTES[f"shao_n2fix_{_f}"] = _d("Gr10", {"n2_fixation": "C43"}, {"μmol N m-3 d-1", "μmol N m-3 h-1", "μmol N m-2 d-1", "μmol N m-2 h-1"})
ATTRIBUTES["shao_n2fix_per_cell"] = _d("Gr10", {"n2_fixation": "C43"}, {"fmol N cell-1 d-1"})
ATTRIBUTES["shao_n2fix_per_cellular_n"] = _d("Gr10", {"n2_fixation": "C43"}, {"fmol N fmol N-1 d-1"})


def check_attribute_decls() -> None:
    """Self-consistency of the declarations above (run by the tests)."""
    for attr, d in ATTRIBUTES.items():
        if d.measurement_group == OTHER:
            if not d.note:
                raise VocabError(f"{attr}: measurement_group 'other' needs a note")
            continue
        if d.measurement_group not in MEASUREMENT_GROUPS:
            raise VocabError(f"{attr}: unknown measurement group {d.measurement_group!r}")
        if not d.types:
            raise VocabError(f"{attr}: no subfield/type declared")
        for sub, tid in d.types.items():
            if tid is None:
                if not d.note:
                    raise VocabError(f"{attr}: subfield {sub!r} has no Sheet type ID, so the declaration needs a note")
            elif not TYPE_ID_PATTERN.fullmatch(tid):
                raise VocabError(f"{attr}: type ID {tid!r} is not a Sheet type ID (letter G/C/B/P and two digits)")
        if not d.units:
            raise VocabError(f"{attr}: no units declared")


# Fact columns derived from the declarations (an extract.py supplies measurement_group and subfield only).
DERIVED_FACT_COLUMNS = ["type_id"]


def derive_type_ids(fact: pd.DataFrame) -> pd.DataFrame:
    """The Sheet measurement-type ID of every fact, from its (attribute, subfield) declaration."""
    undeclared = set(fact["attribute"]) - set(ATTRIBUTES)
    if undeclared:
        raise VocabError(f"attributes with no declaration in ATTRIBUTES: {sorted(undeclared)}")
    ids: list[str | None] = []
    for attr, sub in zip(fact["attribute"], fact["subfield"], strict=True):
        key = None if pd.isna(sub) else sub
        types = ATTRIBUTES[str(attr)].types
        if key not in types:
            raise VocabError(f"{attr}: subfield {key!r} not declared (allowed {sorted(map(str, types))})")
        ids.append(types[key])
    return pd.DataFrame({"type_id": pd.Series(ids, index=fact.index, dtype=object)})


def check_facts(fact: pd.DataFrame) -> None:
    """Every fact's attribute, type, subfield and units must match its declaration."""
    undeclared = set(fact["attribute"]) - set(ATTRIBUTES)
    if undeclared:
        raise VocabError(f"attributes with no declaration in ATTRIBUTES: {sorted(undeclared)}")
    for attr, g in fact.groupby("attribute", sort=True):
        d = ATTRIBUTES[str(attr)]
        bad_t = set(g["measurement_group"]) - {d.measurement_group}
        if bad_t:
            raise VocabError(f"{attr}: measurement_group {sorted(bad_t)} != declared {d.measurement_group}")
        subs = {None if pd.isna(s) else s for s in g["subfield"]}
        if subs - d.subfields:
            raise VocabError(f"{attr}: subfields {sorted(map(str, subs - d.subfields))} not declared "
                             f"(allowed {sorted(map(str, d.subfields))})")
        bad_u = set(g["units_raw"]) - d.units
        if bad_u:
            raise VocabError(f"{attr}: units_raw {sorted(bad_u)} not declared (allowed {sorted(d.units)})")


# ------------------------------------------------------------------ flags and skip reasons

# Fact flags (``fact.flags``) and skip-report reasons (``skip_report.jsonl``) are closed
# registries: a flag or reason not listed here raises (the builder checks every fact's flags;
# every extract.py checks its skip reasons). Add a name here, with its meaning, when a source
# needs it; the per-source README defines how that source applies it. Flags never change or
# drop a value.
# Paradis et al. MOSAIC v2.0 (paradis-mosaic): units are the dump's sample_analysis_units strings (middle dot U+00B7 in
# g·cm-3, micro sign U+00B5 in µm). Ratios have a blank unit in the source: _MOSAIC_BLANK marks that. clay_%_2microm is
# declared "%" although the source labels it µm (a percentage content; see paradis-mosaic/README.md).
_MOSAIC_BLANK = "(blank in source)"
_MOSAIC_C05_BASE = ("two attributes of the same type with the same '%' unit: CaCO3 as a percent of mass and inorganic carbon as a percent of mass; "
                    "they differ by 100/12 (about 8.3) and many CaCO3 values were themselves calculated from inorganic carbon; compare only within one attribute")
_MOSAIC_C05_TIC = _MOSAIC_C05_BASE + "; the source's calculated flag is 1 on 10525 of its 12300 facts"
_MOSAIC_C05_CACO3 = _MOSAIC_C05_BASE + "; the source's calculated flag is 1 on 789 of its 14880 facts"
_MOSAIC_CN_NOTE = "; the source's calculated flag is 1 on {} of its {} facts (a ratio computed by the compilers)"
_MOSAIC_TC_NOTE = ("; this is total carbon (includes the inorganic part), typed like organic carbon, and MOSAIC has a separate "
                   "total_organic_carbon_% column (mosaic_organic_carbon)")
for _a, _t, _sub, _tid, _u, _note in (
    ("mosaic_total_carbon", "Gr3", "total_carbon", "C01", "%", _C01_FORMS + _MOSAIC_TC_NOTE),
    ("mosaic_organic_carbon", "Gr3", "organic_carbon", "C01", "%", None),
    ("mosaic_loi_organic_matter", "Gr3", "loi_organic_matter", "C02", "%", None),
    ("mosaic_total_inorganic_carbon", "Gr3", "total_inorganic_carbon", "C05", "%", _MOSAIC_C05_TIC),
    ("mosaic_caco3", "Gr3", "carbonate", "C05", "%", _MOSAIC_C05_CACO3),
    ("mosaic_total_nitrogen", "Gr3", "total_nitrogen", "C03", "%", None),
    ("mosaic_oc_tn_ratio", "Gr3", "c_n_ratio", "C04", _MOSAIC_BLANK, "ratio" + _MOSAIC_CN_NOTE.format(3531, 9998)),
    ("mosaic_dry_bulk_density", "Gr1", "dry_bulk_density", "G06", "g·cm-3", None),
    ("mosaic_porosity", "Gr1", "porosity", "G07", "-", None),
    ("mosaic_water_content", "Gr1", "water_content", "G08", "%", None),
    ("mosaic_gravel_content", "Gr1", "gravel_content", "G04", "%", None),
    ("mosaic_sand_content", "Gr1", "sand_content", "G04", "%", None),
    ("mosaic_silt_content", "Gr1", "silt_content", "G04", "%", None),
    ("mosaic_clay_lt4um", "Gr1", "clay_content", "G04", "%", None),
    ("mosaic_clay_lt2um", "Gr1", "clay_content", "G04", "%", None),
    ("mosaic_mud_content", "Gr1", "mud_content", "G04", "%", None),
    ("mosaic_mean_grain_size", "Gr1", "mean_grain_size", "G02", "µm", None),
    ("mosaic_median_grain_size", "Gr1", "median_grain_size", "G01", "µm", None),
    ("mosaic_mode_grain_size", "Gr1", "mode_grain_size", "G13", "µm", None),
    ("mosaic_organic_nitrogen", "Gr3", "organic_nitrogen", "C03", "%", None),
    ("mosaic_inorganic_nitrogen", "Gr3", "inorganic_nitrogen", "C03", "%", None),
    ("mosaic_oc_on_ratio", "Gr3", "organic_c_organic_n_ratio", "C04", _MOSAIC_BLANK, "ratio" + _MOSAIC_CN_NOTE.format(433, 2289)),
    ("mosaic_biogenic_silica", "Gr3", None, "C53", "%", None),
    ("mosaic_total_phosphorus", "Gr3", None, "C52", "%", None),
    ("mosaic_organic_phosphorus", "Gr3", "organic_phosphorus", "C52", "%", None),
    ("mosaic_total_sulphur", "Gr3", None, "C62", "%", None),
):
    ATTRIBUTES[_a] = _d(_t, {_sub: _tid}, {_u}, _note)


FLAGS: dict[str, str] = {
    # used by the built compilations
    "negative_value": "value < 0 where the quantity cannot be negative",
    "zero_value": "value is exactly 0",
    "fraction_gt_1": "a fraction-valued quantity above 1",
    "dbd_gt_max": "dry bulk density above the extract's --max-dry-bulk-density",
    "depth_missing": "sediment/sample depth missing",
    "depth_inverted": "depth interval min > max",
    "duplicate_source_row": "row identical to another source row (per the source's own rule)",
    "carbon_type_unknown": "carbon type (organic vs total) not stated",
    "se_units_differ": "SE column is documented in a different unit from the value",
    "coords_missing": "no coordinates in the source",
    "coords_approximate": "source marks the position as approximated",
    "lon_wrapped": "longitude given on 0-360 and wrapped to [-180, 180]",
    "lat_lon_zero": "latitude and longitude both exactly 0",
    "method_missing": "no method information in the source row",
    "flux_type_missing": "flux type (TOU/DOU/AOU) not stated",
    "study_marked_excluded": "the source's own study list marks the study as not in the database",
    "year_missing": "sampling year missing",
    "total_ne_sum_of_parts": "total differs from the sum of its parts beyond tolerance",
    # D3: habitat label filled from a scope the source states for the whole dataset
    "habitat_missing": "added by the build: the source states no habitat for this measurement (habitat_raw and habitat_id are NULL)",
    "habitat_unclear": "added by the build: the source states a habitat (habitat_raw) that no single Sheet habitat fits, so habitat_id is NULL",
    "habitat_from_scope": "location habitat derived from the dataset's stated scope, not from a per-row label",
    # registered ahead of use, for compilations not yet built (defined in each source README)
    "covariate_conflict": "one sample carries two different values of one water covariate attribute (water_*)",
    "reference_inferred": "reference attached by inference (location/dates), not stated by the source",
    "reference_unresolved": "source gives no resolvable reference for this study id",
    "sd_converted_from_se": "the source converted a reported SE to an SD",
    "converted_by_source": "the source converted this value (or its unit) from the original",
    "calculated_by_source": "the source calculated this value from other information",
    "negative_sd": "the source's SD is negative (impossible); kept as reported",
    "assigned_by_source": "value assigned by the source from a rule or habitat class, not measured (USGS salt-flat zeros)",
    "potential_rate": "rate is a potential rate (e.g. acetylene block), not an ambient rate",
    "source_site_averaged": "source value is an average over sites",
    "source_time_averaged": "source value is an average over time",
    "source_average_row": "source row is itself an average of other rows",
    "source_median": "source value is a median",
    "salinity_units_missing": "salinity value has no unit in the source",
    "coords_integer_degree": "coordinates are whole degrees",
    "lat_beyond_pole": "latitude outside [-90, 90] in the source; the value is kept as reported",
    "pers_comm": "value is a personal communication",
    "secondary_source": "value was taken from a secondary compilation named by the source",
    "secondary_compilation": "reference is an aggregated database, not the original study",
    "cited_secondary": "source marks the citation as 'cited in' another paper",
    "error_type_other": "error column is neither SD nor SE",
    "error_propagated": "error is a propagated SE",
    "inequality": "the source prints the value as an inequality (e.g. '<0.02'); value is the printed number and "
                  "fact.value_comparator holds the sign ('<' or '>')",
    "source_mean_reported": "the source prints 'mean (sd)': value is the mean, sd the bracket number (an aggregate, not a single measurement)",
    "qc_rejected_by_source": "the source's own note says the value was REJECTED by its quality control; the value is loaded with this flag",
    "digitized_from_figure": "value was digitised from a figure",
    "replicate": "row is a replicate",
    "shallow_lt10m": "source selection code: in situ, depth < 10 m",
    "method_excluded": "source selection code: methodological exclusion",
    "low_o2_bottom_water": "source selection code: bottom-water O2 < 25 uM",
    "o2_units_ambiguous": "bottom-water O2 column mixes uM and % saturation",
    # paradis-mosaic
    "non_bulk_material": "analysis was on a sediment fraction or separate (size or density class, TOC ...), not bulk sediment",
    "error_type_missing": "source gives an error value but no error type",
    "outside_source_qc_range": "value outside the min/max the source's own QC (DatasetS1) lists for the variable",
}

SKIP_REASONS: dict[str, str] = {
    "depthseries_core_not_in_cores": "CCN depth row whose (study, site, core) matches no core",
    "empty_row": "source row with no content",
    "no_seagrass_measurement": "seagrass row with none of the measurement columns filled",
    "below_detection_limit": "value reported as below the detection limit (BDL); limit kept in the report",
    "not_measured": "value reported as not measured (NM)",
    "units_missing": "water covariate (water_*) value whose unit cell is blank (units are required)",
    "no_density": "density row with no density value",
    # paradis-mosaic
    "no_metadata_row": "value cell with no sample_metadata row on (sample, material, analysis, replicate): no article or method can be attached",
    "error_without_fact": "error cell whose value cell is blank or was itself skipped",
    "material_unit_unclear": "value measured on a material whose quantity or unit is unclear (MOSAIC material 'surface_area')",
    "unparseable_value": "value cell is text that is not a number (e.g. a decimal comma); kept in the skip report",
}


COMPARATORS: frozenset[str] = frozenset({"<", ">"})


def check_flags(fact: pd.DataFrame) -> None:
    """Every flag on every fact must be registered in FLAGS."""
    seen = {x for lst in fact["flags"] for x in lst}
    bad = seen - set(FLAGS)
    if bad:
        raise VocabError(f"flags not registered in FLAGS: {sorted(bad)}")
    # the inequality flag and the sign column go together, and only '<' / '>' are allowed
    comp = fact["value_comparator"] if "value_comparator" in fact.columns else pd.Series(
        [None] * len(fact), index=fact.index, dtype=object
    )
    has_sign = comp.notna()
    bad_sign = set(comp[has_sign]) - COMPARATORS
    if bad_sign:
        raise VocabError(f"value_comparator values {sorted(map(str, bad_sign))} not in {sorted(COMPARATORS)}")
    has_flag = pd.Series(["inequality" in lst for lst in fact["flags"]], index=fact.index)
    if (has_sign != has_flag).any():
        raise VocabError(
            f"inequality flag and value_comparator disagree on {int((has_sign != has_flag).sum())} facts "
            "(each must be present exactly when the other is)"
        )


def check_skip_reasons(reasons: Iterable[str]) -> None:
    """Every skip-report reason must be registered in SKIP_REASONS."""
    bad = set(reasons) - set(SKIP_REASONS)
    if bad:
        raise VocabError(f"skip reasons not registered in SKIP_REASONS: {sorted(bad)}")


# ------------------------------------------------------------------ labels

# habitat -> bottom type, loaded from the global habitat list (src/coastal_crawler/habitat_types.csv), which is the one place
# habitat names and IDs are kept. "Water column" has no bottom (bottom_type NULL); it is the only label that may carry one.
HABITAT_FILE = Path(__file__).resolve().parents[3] / "src" / "coastal_crawler" / "habitat_types.csv"


def _load_habitat_list(path: Path = HABITAT_FILE) -> tuple[dict[str, str | None], dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise VocabError(f"{path.name}: no habitats")
    return ({r["name"]: (r["bottom_type"] or None) for r in rows}, {r["name"]: r["habitat_id"] for r in rows})


HABITATS, HABITAT_IDS = _load_habitat_list()
SETTINGS = frozenset({"estuary", "coastal lagoon", "fjord", "river delta", "embayment",
                      "open coast", "shelf", "open ocean"})
# Venice system classes
SALINITY_ZONES = frozenset({"limnetic", "oligohaline", "mesohaline", "polyhaline",
                            "euhaline", "hyperhaline"})
MODIFICATION_CLASSES = frozenset({"natural", "restored", "created", "artificial"})

_MAPPED_VOCAB: dict[str, frozenset[str]] = {
    "habitat": frozenset(HABITATS),
    "setting": SETTINGS,
    "salinity_zone": SALINITY_ZONES,
    "modification_class": MODIFICATION_CLASSES,
}
# raw location column each mapped column may be fed from
_FEEDERS: dict[str, frozenset[str]] = {
    "habitat": frozenset({"habitat_type"}),
    "setting": frozenset({"salinity_class", "geomorphic_setting", "habitat_type"}),
    "salinity_zone": frozenset({"salinity_class"}),
    "modification_class": frozenset({"modification_status"}),
}
DERIVED_LOCATION_COLUMNS = ["habitat", "bottom_type", "setting", "salinity_zone", "modification_class"]

LABEL_MAP_FILE = Path(__file__).with_name("compilation_label_maps.csv")
_MAP_COLUMNS = ["source_key", "raw_column", "raw_label", "mapped_column", "mapped_label"]

def declarations_hash(source_key: str, attributes: Iterable[str]) -> str:
    """Hash of what a source's MAPPING.md says about attributes and labels: the declarations (group, types, units, note)
    of the given attributes, and the source's rows of the label map. A change to either makes the record stale."""
    decl = {
        a: [d.measurement_group, sorted((str(k), v) for k, v in d.types.items()), sorted(d.units), d.note]
        for a in sorted(set(attributes)) for d in [ATTRIBUTES[a]]
    }
    with open(LABEL_MAP_FILE, newline="", encoding="utf-8") as f:
        labels = sorted(r for r in csv.reader(f) if r[0] == source_key)
    payload = json.dumps({"attributes": decl, "labels": labels}, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


LabelMaps = dict[tuple[str, str, str], dict[str, str | None]]


def load_label_maps(path: Path = LABEL_MAP_FILE) -> LabelMaps:
    """(source_key, raw_column, mapped_column) -> {raw_label: mapped_label | None}."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8")
    if list(df.columns) != _MAP_COLUMNS:
        raise VocabError(f"{path.name}: columns {list(df.columns)} != {_MAP_COLUMNS}")
    out: LabelMaps = {}
    for r in df.itertuples(index=False):
        if r.mapped_column not in _MAPPED_VOCAB:
            raise VocabError(f"{path.name}: unknown mapped_column {r.mapped_column!r}")
        if r.raw_column not in _FEEDERS[r.mapped_column]:
            raise VocabError(f"{path.name}: {r.raw_column!r} cannot feed {r.mapped_column!r}")
        if r.mapped_label != "" and r.mapped_label not in _MAPPED_VOCAB[r.mapped_column]:
            raise VocabError(f"{path.name}: {r.mapped_label!r} is not a {r.mapped_column} label")
        m = out.setdefault((r.source_key, r.raw_column, r.mapped_column), {})
        if r.raw_label in m:
            raise VocabError(f"{path.name}: duplicate row {tuple(r)}")
        m[r.raw_label] = r.mapped_label or None
    return out


def _map_scalar(raw: pd.Series, mapping: dict[str, str | None], what: str) -> pd.Series:
    missing = sorted(set(raw.dropna()) - set(mapping))
    if missing:
        raise VocabError(f"{what}: raw labels with no row in the label map: {missing}")
    return pd.Series([None if pd.isna(v) else mapping[v] for v in raw], index=raw.index, dtype=object)


def derive_location_labels(
    location: pd.DataFrame, source_key: str, maps: LabelMaps, allow_factless: bool = False
) -> pd.DataFrame:
    """The five derived label columns for a location table (aligned to its index).

    ``allow_factless`` (the build's explicit ``--allow-factless`` for this source) waives the
    "no habitat label map declared" error, and only when the location table is empty.
    """
    out = pd.DataFrame(index=location.index)
    feeders = {m: [k for k in maps if k[0] == source_key and k[2] == m] for m in _MAPPED_VOCAB}
    if not feeders["habitat"] and not (allow_factless and len(location) == 0):
        raise VocabError(f"{source_key}: no habitat label map declared")
    for mc in ("habitat", "setting", "salinity_zone"):
        col = pd.Series([None] * len(location), index=location.index, dtype=object)
        for (_, rc, _m) in feeders[mc]:
            mapped = _map_scalar(location[rc], maps[(source_key, rc, mc)], f"{source_key} {rc}->{mc}")
            clash = col.notna() & mapped.notna() & (col != mapped)
            if clash.any():
                raise VocabError(f"{source_key}: {mc} fed with conflicting labels by two raw columns")
            col = col.where(col.notna(), mapped)
        out[mc] = col
    out["bottom_type"] = out["habitat"].map(lambda h: None if h is None else HABITATS[h]).astype(object)
    mod_feeds = feeders["modification_class"]
    if len(mod_feeds) > 1:
        raise VocabError(f"{source_key}: modification_class has several feeders")
    if mod_feeds:
        mp = maps[(source_key, "modification_status", "modification_class")]
        seen = {x for lst in location["modification_status"] for x in lst}
        missing = sorted(seen - set(mp))
        if missing:
            raise VocabError(f"{source_key} modification_status->modification_class: raw labels "
                             f"with no row in the label map: {missing}")
        out["modification_class"] = [
            sorted({mp[x] for x in lst if mp[x] is not None}) for lst in location["modification_status"]
        ]
    else:
        out["modification_class"] = [[] for _ in range(len(location))]
    return out[DERIVED_LOCATION_COLUMNS]


def check_location_labels(location: pd.DataFrame) -> None:
    """Derived label columns must hold standard labels only, with bottom_type matching habitat."""
    for col, vocab in (("habitat", frozenset(HABITATS)), ("setting", SETTINGS),
                       ("salinity_zone", SALINITY_ZONES)):
        bad = set(location[col].dropna()) - vocab
        if bad:
            raise VocabError(f"location.{col}: {sorted(bad)} not standard labels")
    bad_m = {x for lst in location["modification_class"] for x in lst} - MODIFICATION_CLASSES
    if bad_m:
        raise VocabError(f"location.modification_class: {sorted(bad_m)} not standard labels")
    want = location["habitat"].map(lambda h: None if h is None or pd.isna(h) else HABITATS[h])
    same = (want.isna() & location["bottom_type"].isna()) | (want == location["bottom_type"])
    if not same.all():
        raise VocabError("location.bottom_type does not match habitat")
