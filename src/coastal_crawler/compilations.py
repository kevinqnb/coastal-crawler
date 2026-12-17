"""Shared contract + central builder for the compilations DuckDB star schema.

Each raw compilation under ``data/reference/reviews/<name>/`` (its extract.py in ``scripts/reference/reviews/<name>/``) has its own
``extract.py`` that writes one parquet file per table below into
``<name>/extracted/``, using compilation-LOCAL string keys (``*_key``). This
module owns everything shared: the table contract (``TABLES``), validation of
what an extract.py produced, assignment of global integer surrogate keys (in
sorted natural-key order, so a rebuild from the same inputs gives identical
table contents), and the atomic write of ``compilations.duckdb``.

Distinct from the literature warehouse (``warehouse.py``): compilation values
are curated source values, not model output, and are never mixed into
``warehouse.duckdb``. Joining the two is a deliberate downstream step.

Fail loud: every violation of the contract raises ``ContractError``. There is
no skip-and-log path here; exclusions happen (and are reported) in each
compilation's extract.py, and the builder only sees what survived.

Pure transforms + DuckDB I/O only. pandas is used for the key assignment;
parquet is read/written through DuckDB (no pyarrow dependency).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd

# The vocabulary and label maps live with the extract scripts (scripts/reference/reviews/).
# The extract.py scripts import the same module name, so there is one instance.
COMPILATIONS_DIR = Path(__file__).resolve().parents[2] / "scripts" / "reference" / "reviews"
sys.path.insert(0, str(COMPILATIONS_DIR))
import compilation_vocab as vocab  # noqa: E402

from coastal_crawler.compilation_conditions import (  # noqa: E402
    OUT_COLUMNS as CONDITION_COLUMNS,
    MAPPING_RECORD,
    MapError,
    check_mapping_record,
    derive_source_conditions,
    load_condition_map,
    map_hash,
)
from coastal_crawler.conditions import TypeConditions, load_type_conditions  # noqa: E402
from coastal_crawler.habitats import (  # noqa: E402
    HABITAT_FLAGS,
    HabitatError,
    check_ids as check_habitat_ids,
    classify as classify_habitat,
    load_habitats,
    name_to_id as habitat_name_to_id,
)


class ContractError(Exception):
    """An extract.py output (or the build) violates the table contract."""


@dataclass(frozen=True)
class Col:
    name: str
    type: str  # DuckDB type string
    required: bool = False  # NOT NULL


@dataclass(frozen=True)
class FK:
    """(columns of this table) reference a parent table's natural key."""

    columns: tuple[str, ...]
    parent: str
    # nullable: a child row may leave the FK columns NULL (no parent). Only
    # rows with every FK column non-null are checked / resolved to a parent id.
    nullable: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    cols: tuple[Col, ...]
    natural_key: tuple[str, ...]  # unique within an extract output
    fks: tuple[FK, ...] = ()

    @property
    def col_names(self) -> list[str]:
        return [c.name for c in self.cols]


def _s(name: str, required: bool = False) -> Col:
    return Col(name, "VARCHAR", required)


def _d(name: str, required: bool = False) -> Col:
    return Col(name, "DOUBLE", required)


def _i(name: str, required: bool = False) -> Col:
    return Col(name, "INTEGER", required)


def _ls(name: str, required: bool = False) -> Col:
    return Col(name, "VARCHAR[]", required)


# Load order = dependency order (parents first).
TABLES: dict[str, Table] = {
    "source": Table(
        "source",
        (
            _s("source_key", True),
            _s("name", True),
            _s("version", True),
            _s("doi"),
            _s("access_date", True),
            _s("license"),
            _s("notes"),
        ),
        ("source_key",),
    ),
    "reference": Table(
        "reference",
        (_s("source_key", True), _s("reference_key", True)),
        ("source_key", "reference_key"),
        (FK(("source_key",), "source"),),
    ),
    "citation": Table(
        "citation",
        (
            _s("source_key", True),
            _s("citation_key", True),
            _s("reference_key", True),
            _s("bibliography_id"),
            _s("publication_type"),
            _s("doi"),
            _s("title"),
            _s("authors"),
            _i("year"),
            _s("url"),
            # filled by a later DOI-resolution job (OpenAlex); NULL from every extract.py
            _s("openalex_id"),
            _s("doi_resolved"),
            _s("doi_resolution_source"),  # "source" | "openalex" | NULL
        ),
        ("source_key", "citation_key"),
        (FK(("source_key", "reference_key"), "reference"),),
    ),
    "study_screening": Table(
        "study_screening",
        (
            _s("source_key", True),
            _s("study_key", True),
            _s("study_citation", True),
            _s("screening_phase"),
            _s("eligibility_phase"),
            _s("database_status"),
            _s("reference_key"),  # NULL when the study contributed no facts
        ),
        ("source_key", "study_key"),
        (
            FK(("source_key",), "source"),
            FK(("source_key", "reference_key"), "reference", nullable=True),
        ),
    ),
    "location": Table(
        "location",
        (
            _s("source_key", True),
            _s("location_key", True),
            _s("site_name"),
            _s("source_site_id"),
            _s("source_core_id", True),
            _d("latitude"),
            _d("longitude"),
            _d("position_accuracy"),
            _s("position_accuracy_units"),
            _s("position_method"),
            _s("country"),
            _s("admin_division"),
            _s("water_body"),  # ocean / sea (open-water compilations)
            _s("habitat_type"),
            _s("geomorphic_setting"),
            _s("bioregion"),  # biogeographic region label, raw (e.g. Short et al. 2007)
            _s("marine_ecoregion"),  # marine ecoregion label, raw
            _s("salinity_class"),
            _s("salinity_class_level"),
            _s("vegetation_class"),
            _s("vegetation_class_level"),
            _s("tidal_position"),
            _s("tidal_position_level"),
            _ls("modification_status", True),
            _ls("dominant_species", True),
            _d("elevation"),
            _s("elevation_units"),
            _s("elevation_datum"),
            _s("elevation_method"),
            _d("water_depth_m"),  # positive down
            _d("distance_to_shore_km"),
            # derived from the raw columns by the label maps (write_extracted adds them;
            # an extract.py must not supply them)
            _s("habitat"),
            _s("bottom_type"),
            _s("setting"),
            _s("salinity_zone"),
            _ls("modification_class", True),
        ),
        ("source_key", "location_key"),
        (FK(("source_key",), "source"),),
    ),
    "sample": Table(
        "sample",
        (
            _s("source_key", True),
            _s("sample_key", True),
            _s("source_sample_id"),
            _d("depth_min_cm"),
            _d("depth_max_cm"),
            _d("representative_depth_min_cm"),
            _d("representative_depth_max_cm"),
            _s("depth_notes"),
            _i("sampling_year"),
            _i("sampling_month"),
            _s("taxon"),  # what was sampled/measured (raw label, e.g. a seagrass genus)
            _s("taxon_rank"),  # rank of `taxon` as stated or derived by the extract.py
            _s("vegetated_or_bare"),
            _s("marsh_zone"),
            _s("sediment_type"),  # raw label
            _s("photosynthetic_sediment"),  # raw label (microphytobenthos present?)
            _d("sample_depth_m"),  # water-column sample depth
            _d("water_temperature_c"),
            _d("water_salinity"),
            _s("water_salinity_units"),
            _d("bottom_water_o2"),
            _s("bottom_water_o2_units"),
        ),
        ("source_key", "sample_key"),
        (FK(("source_key",), "source"),),
    ),
    "method": Table(
        "method",
        (
            _s("source_key", True),
            _s("method_key", True),
            _s("source_method_id"),
            _s("attribute", True),
            _s("method_status", True),
            _s("technique"),
            _s("coring_method"),
            _s("carbon_type"),
            _s("carbon_measured_or_modeled"),
            _s("fraction_carbon_method"),
            _s("carbonates_removed"),
            _s("carbonate_removal_method"),
            _s("conversion_applied"),
            _s("in_situ_ex_situ"),
            _s("light_dark"),
            _s("incubation_type"),  # raw: intact core / in situ chamber / slurry ...
            _s("experimental_status"),  # raw: control / treatment / natural ...
            _s("params"),  # JSON text: structured method details and original values
            _s("notes"),  # free text: the source's own comments about this method / these rows, verbatim
        ),
        ("source_key", "method_key"),
        (FK(("source_key",), "source"),),
    ),
    "fact": Table(
        "fact",
        (
            _s("source_key", True),
            _s("fact_key", True),
            _s("reference_key", True),
            _s("location_key", True),
            _s("sample_key", True),
            _s("method_key", True),
            _s("attribute", True),
            _s("measurement_group", True),  # Sheet measurement group (Gr1..Gr24) or "other"
            _s("subfield"),  # qualifier within the type (part, pathway); NULL = none
            _s("type_id"),  # Sheet measurement type (C35, B03, ...), derived from (attribute, subfield); NULL = none
            _d("value", True),
            _s("value_comparator"),  # "<" or ">" when the source prints an inequality (value = the printed number); flag "inequality"
            _s("units_raw", True),
            _d("sd"),
            _d("se"),
            _i("n"),
            _ls("flags", True),
            _s("source_row_ref", True),
        ),
        ("source_key", "fact_key"),
        (
            FK(("source_key", "reference_key"), "reference"),
            FK(("source_key", "location_key"), "location"),
            FK(("source_key", "sample_key"), "sample"),
            FK(("source_key", "method_key"), "method"),
        ),
    ),
}

# Global table name for each contract table, and its surrogate-id column.
GLOBAL_NAMES = {
    "source": "source_dim",
    "reference": "reference_dim",
    "citation": "citation_dim",
    "study_screening": "study_screening_dim",
    "location": "location_dim",
    "sample": "sample_dim",
    "method": "method_dim",
    "fact": "measurement_fact",
}
ID_COLS = {
    "source": "source_id",
    "reference": "reference_id",
    "citation": "citation_id",
    "study_screening": "study_screening_id",
    "location": "location_id",
    "sample": "sample_id",
    "method": "method_id",
    "fact": "measurement_id",
}

_LIST_COLS = {
    (t.name, c.name) for t in TABLES.values() for c in t.cols if c.type.endswith("[]")
}


# --------------------------------------------------------------------------
# extract.py output: write / read / validate
# --------------------------------------------------------------------------


# Columns added to the contract after the first compilations were written. An extract.py that does not
# supply one gets NULL in ``write_extracted`` (and only there: ``validate_tables`` and ``read_extracted``
# still demand the full column set). Extend this list, with a reason, only for a nullable column.
OPTIONAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "fact": ("value_comparator",),  # inequality sign of a censored value (e.g. "<0.02")
    "method": ("notes",),  # the source's free-text comments, verbatim (params stays structured)
}


def fill_optional_columns(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Return ``tables`` with every column of ``OPTIONAL_COLUMNS`` the extract.py did not supply set to NULL."""
    out = dict(tables)
    for name, cols in OPTIONAL_COLUMNS.items():
        df = out[name]
        missing = [c for c in cols if c not in df.columns]
        if missing:
            df = df.copy()
            for c in missing:
                df[c] = pd.Series([None] * len(df), index=df.index, dtype=object)
            out[name] = df
    return out


def empty_table(name: str) -> pd.DataFrame:
    """A zero-row table with the contract's columns (for compilations with no rows)."""
    return pd.DataFrame({c: pd.Series(dtype=object) for c in TABLES[name].col_names})


def write_extracted(
    tables: dict[str, pd.DataFrame], out_dir: Path, allow_factless: frozenset[str] = frozenset()
) -> None:
    """Add the derived labels, validate, then write one parquet per table.

    ``allow_factless``: see :func:`validate_tables`.
    """
    tables = add_derived_labels(fill_optional_columns(tables), allow_factless)
    validate_tables(tables, allow_factless)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, spec in TABLES.items():
        df = tables[name][spec.col_names]
        con = duckdb.connect()
        _create_typed(con, "t", spec)
        _insert_df(con, "t", df, spec)
        tmp = out_dir / f".{name}.parquet.tmp"
        con.execute(f"COPY t TO '{tmp}' (FORMAT parquet)")
        con.close()
        os.replace(tmp, out_dir / f"{name}.parquet")


def add_derived_labels(
    tables: dict[str, pd.DataFrame], allow_factless: frozenset[str] = frozenset()
) -> dict[str, pd.DataFrame]:
    """Return ``tables`` with location's label columns derived from the label maps.

    An extract.py supplies the raw labels only; supplying a derived column raises.
    """
    loc = tables["location"]
    already = [c for c in vocab.DERIVED_LOCATION_COLUMNS if c in loc.columns]
    if already:
        raise ContractError(f"location: derived columns supplied by extract.py: {already}")
    fact = tables["fact"]
    already = [c for c in vocab.DERIVED_FACT_COLUMNS if c in fact.columns]
    if already:
        raise ContractError(f"fact: derived columns supplied by extract.py: {already}")
    if len(tables["source"]) != 1:
        raise ContractError("an extract.py must produce exactly 1 source row")
    src = tables["source"]["source_key"].iloc[0]
    derived = vocab.derive_location_labels(
        loc, src, vocab.load_label_maps(), allow_factless=src in allow_factless
    )
    out = dict(tables)
    out["location"] = pd.concat([loc, derived], axis=1)
    try:
        out["fact"] = pd.concat([fact, vocab.derive_type_ids(fact)], axis=1)
    except vocab.VocabError as e:
        raise ContractError(str(e)) from e
    return out


def read_extracted(
    in_dir: Path, allow_factless: frozenset[str] = frozenset()
) -> dict[str, pd.DataFrame]:
    """Read every contract table from ``in_dir``; type-check against the contract."""
    out: dict[str, pd.DataFrame] = {}
    for name, spec in TABLES.items():
        path = in_dir / f"{name}.parquet"
        if not path.exists():
            raise ContractError(f"missing extracted table: {path}")
        con = duckdb.connect()
        desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()
        got = [(r[0], r[1]) for r in desc]
        want = [(c.name, c.type) for c in spec.cols]
        if got != want:
            raise ContractError(
                f"{path}: schema mismatch.\n  got:  {got}\n  want: {want}"
            )
        df = con.execute(f"SELECT * FROM read_parquet('{path}')").df()
        con.close()
        out[name] = df
    validate_tables(out, allow_factless)
    # the label map may have changed since extract.py ran: stale parquet must not build
    src = out["source"]["source_key"].iloc[0]
    loc = out["location"]
    raw = loc.drop(columns=vocab.DERIVED_LOCATION_COLUMNS)
    fresh = vocab.derive_location_labels(
        raw, src, vocab.load_label_maps(), allow_factless=src in allow_factless
    )
    for c in vocab.DERIVED_LOCATION_COLUMNS:
        a = [list(x) if c == "modification_class" else (None if pd.isna(x) else x) for x in loc[c]]
        b = [list(x) if c == "modification_class" else (None if pd.isna(x) else x) for x in fresh[c]]
        if a != b:
            raise ContractError(f"{in_dir}: location.{c} is stale vs the label map; re-run extract.py")
    fact = out["fact"]
    try:
        fresh_ids = vocab.derive_type_ids(fact.drop(columns=vocab.DERIVED_FACT_COLUMNS))
    except vocab.VocabError as e:
        raise ContractError(str(e)) from e
    got_ids = [None if pd.isna(x) else x for x in fact["type_id"]]
    want_ids = [None if pd.isna(x) else x for x in fresh_ids["type_id"]]
    if got_ids != want_ids:
        raise ContractError(f"{in_dir}: fact.type_id is stale vs the attribute declarations; re-run extract.py")
    return out


def _create_typed(con: duckdb.DuckDBPyConnection, name: str, spec: Table) -> None:
    cols = ", ".join(f'"{c.name}" {c.type}' for c in spec.cols)
    con.execute(f'CREATE TABLE "{name}" ({cols})')


def _insert_df(
    con: duckdb.DuckDBPyConnection, name: str, df: pd.DataFrame, spec: Table
) -> None:
    """Insert with explicit casts; python lists in list columns, None for NULL."""
    if len(df) == 0:
        return
    cols = spec.col_names
    ph = ", ".join("?" for _ in cols)
    rows = []
    for rec in df[cols].itertuples(index=False, name=None):
        rows.append(tuple(_py(v, spec.name, c) for v, c in zip(rec, cols)))
    con.executemany(f'INSERT INTO "{name}" VALUES ({ph})', rows)


def _py(v: object, table: str, col: str) -> object:
    if (table, col) in _LIST_COLS:
        if v is None:
            return None
        return [str(x) for x in v]  # type: ignore[attr-defined]
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, float) and v != v:
        return None
    if hasattr(v, "item"):  # numpy scalar
        return v.item()  # type: ignore[attr-defined]
    return v


def validate_tables(
    tables: dict[str, pd.DataFrame], allow_factless: frozenset[str] = frozenset()
) -> None:
    """Assert the contract: columns, NOT NULLs, key uniqueness, FK integrity.

    ``allow_factless`` names sources (``--allow-factless``) that may have an empty fact
    table (e.g. a reference-list-only compilation). A named source that has facts raises.
    """
    for name, spec in TABLES.items():
        if name not in tables:
            raise ContractError(f"missing table {name!r}")
        df = tables[name]
        if list(df.columns) != spec.col_names:
            # allow reordered but complete; in memory, a column of OPTIONAL_COLUMNS may be absent
            # (read_extracted checks the parquet schema strictly, so a build never sees it absent)
            optional = set(OPTIONAL_COLUMNS.get(name, ()))
            if set(df.columns) | optional != set(spec.col_names):
                raise ContractError(
                    f"{name}: columns {list(df.columns)} != contract {spec.col_names}"
                )
        for c in spec.cols:
            if c.required and df[c.name].isna().any():
                raise ContractError(f"{name}.{c.name}: NULL in a required column")
        dup = df.duplicated(list(spec.natural_key), keep=False)
        if dup.any():
            raise ContractError(
                f"{name}: {int(dup.sum())} rows share a natural key "
                f"{spec.natural_key}, e.g. {df[dup][list(spec.natural_key)].iloc[0].tolist()}"
            )
    if len(tables["source"]) != 1:
        raise ContractError(
            f"an extract.py must produce exactly 1 source row, got {len(tables['source'])}"
        )
    src = tables["source"]["source_key"].iloc[0]
    for name, spec in TABLES.items():
        if name == "source":
            continue
        bad = tables[name]["source_key"] != src
        if bad.any():
            raise ContractError(f"{name}: source_key differs from source table")
        for fk in spec.fks:
            _check_fk(tables, name, fk)
    if src in allow_factless:
        if len(tables["fact"]) != 0:
            raise ContractError(
                f"{src}: named in --allow-factless but has {len(tables['fact'])} fact rows"
            )
    elif len(tables["fact"]) == 0:
        raise ContractError("fact table is empty")
    try:
        vocab.check_facts(tables["fact"])
        vocab.check_flags(tables["fact"])
        vocab.check_location_labels(tables["location"])
    except vocab.VocabError as e:
        raise ContractError(str(e)) from e
    unused_methods = set(tables["method"]["method_key"]) - set(tables["fact"]["method_key"])
    if unused_methods:
        raise ContractError(f"{len(unused_methods)} method rows no fact references")
    unused_samples = set(tables["sample"]["sample_key"]) - set(tables["fact"]["sample_key"])
    if unused_samples:
        raise ContractError(f"{len(unused_samples)} sample rows no fact references")


def _check_fk(tables: dict[str, pd.DataFrame], child: str, fk: FK) -> None:
    parent_spec = TABLES[fk.parent]
    child_cols = list(fk.columns)
    parent_cols = list(parent_spec.natural_key)
    if fk.parent == "source":
        parent_cols = ["source_key"]
    # column names differ between child fk columns and parent key only for
    # same-named keys, which the contract guarantees (reference_key etc.)
    parent_keys = set(map(tuple, tables[fk.parent][parent_cols].itertuples(index=False)))
    child_df = tables[child][child_cols]
    if fk.nullable:
        child_df = child_df[child_df.notna().all(axis=1)]
    child_keys = set(map(tuple, child_df.itertuples(index=False)))
    missing = child_keys - parent_keys
    if missing:
        raise ContractError(
            f"{child}: {len(missing)} FK values {child_cols} not in {fk.parent}, "
            f"e.g. {sorted(missing)[0]}"
        )


# --------------------------------------------------------------------------
# Central build: global surrogate keys + DuckDB
# --------------------------------------------------------------------------


def assign_global_keys(
    per_source: list[dict[str, pd.DataFrame]],
) -> dict[str, pd.DataFrame]:
    """Concatenate compilations and assign integer ids in sorted natural-key order.

    Returns global tables keyed by contract name; dims carry ``<x>_id`` and
    ``source_id``; the fact carries the resolved FK ids. Every merge asserts
    it neither dropped nor duplicated rows.
    """
    if not per_source:
        raise ContractError("no compilations given")
    keys = [t["source"]["source_key"].iloc[0] for t in per_source]
    if len(set(keys)) != len(keys):
        raise ContractError(f"duplicate source_key across compilations: {keys}")

    cat = {
        name: pd.concat([t[name] for t in per_source], ignore_index=True)
        for name in TABLES
    }
    out: dict[str, pd.DataFrame] = {}
    for name, spec in TABLES.items():
        df = cat[name].sort_values(list(spec.natural_key), kind="stable").reset_index(
            drop=True
        )
        df.insert(0, ID_COLS[name], range(1, len(df) + 1))
        out[name] = df

    # source_id onto everything
    src_ids = out["source"][["source_key", "source_id"]]
    for name in TABLES:
        if name == "source":
            continue
        out[name] = _merge_checked(out[name], src_ids, ["source_key"], f"{name}->source")

    # FK ids
    for name, spec in TABLES.items():
        for fk in spec.fks:
            if fk.parent == "source":
                continue
            parent_id = ID_COLS[fk.parent]
            pk = list(TABLES[fk.parent].natural_key)
            lookup = out[fk.parent][pk + [parent_id]]
            out[name] = _merge_checked(
                out[name], lookup, pk, f"{name}->{fk.parent}", left_on=list(fk.columns),
                nullable=fk.nullable,
            )
    return out


def _merge_checked(
    left: pd.DataFrame,
    right: pd.DataFrame,
    on: list[str],
    what: str,
    left_on: list[str] | None = None,
    nullable: bool = False,
) -> pd.DataFrame:
    n = len(left)
    lo = left_on or on
    merged = left.merge(right, how="left", left_on=lo, right_on=on, validate="m:1")
    if len(merged) != n:
        raise ContractError(f"{what}: merge changed row count {n} -> {len(merged)}")
    new_cols = [c for c in right.columns if c not in on]
    unresolved = merged[new_cols].isna().any(axis=1)
    if nullable:
        # only rows whose FK columns are all NULL may stay unresolved
        unresolved &= left[lo].notna().all(axis=1).to_numpy()
        for c in new_cols:
            merged[c] = merged[c].astype("Int64")
    if unresolved.any():
        raise ContractError(f"{what}: unresolved foreign key")
    return merged  # how="left" preserves the (already id-sorted) left order


# Columns the central build adds (never an extract.py, so no source needs re-extraction): the habitat ID of each location,
# and each fact's habitat as stated and as an ID. See ``derive_habitat``.
BUILD_DERIVED_COLUMNS: dict[str, tuple[Col, ...]] = {
    "location": (Col("habitat_id", "VARCHAR", False),),
    "fact": (Col("habitat_raw", "VARCHAR", False), Col("habitat_id", "VARCHAR", False)),
}
HABITAT_DIM = "habitat_dim"


def _global_columns(name: str) -> list[Col]:
    """Column list for the global table: id, source_id, FK ids, then payload."""
    spec = TABLES[name]
    fk_cols = {c for fk in spec.fks for c in fk.columns}
    cols: list[Col] = [Col(ID_COLS[name], "INTEGER", True)]
    if name != "source":
        cols.append(Col("source_id", "INTEGER", True))
    for fk in spec.fks:
        if fk.parent == "source":
            continue
        cols.append(Col(ID_COLS[fk.parent], "INTEGER", not fk.nullable))
    for c in spec.cols:
        if name == "fact":
            # facts keep only their own measurement columns + trace ref
            if c.name in fk_cols or c.name in {"fact_key", "source_key"}:
                continue
        elif c.name == "source_key" and name != "source":
            continue
        elif c.name in fk_cols and c.name != "source_key":
            continue  # replaced by the parent id
        cols.append(c)
    cols.extend(BUILD_DERIVED_COLUMNS.get(name, ()))
    return cols


def global_ddl() -> list[str]:
    ddl = [
        f'CREATE OR REPLACE TABLE "{HABITAT_DIM}" ("habitat_id" VARCHAR NOT NULL PRIMARY KEY, '
        '"name" VARCHAR NOT NULL, "bottom_type" VARCHAR)'
    ]
    for name in TABLES:
        cols = _global_columns(name)
        lines = []
        for c in cols:
            nn = " NOT NULL" if c.required else ""
            pk = " PRIMARY KEY" if c.name == ID_COLS[name] else ""
            lines.append(f'"{c.name}" {c.type}{nn}{pk}')
        if any(c.name == "habitat_id" for c in BUILD_DERIVED_COLUMNS.get(name, ())):
            lines.append(f'FOREIGN KEY ("habitat_id") REFERENCES "{HABITAT_DIM}" ("habitat_id")')
        for fk in TABLES[name].fks:
            if fk.parent == "source":
                lines.append(
                    f'FOREIGN KEY ("source_id") REFERENCES "{GLOBAL_NAMES["source"]}" ("source_id")'
                )
            else:
                pid = ID_COLS[fk.parent]
                lines.append(
                    f'FOREIGN KEY ("{pid}") REFERENCES "{GLOBAL_NAMES[fk.parent]}" ("{pid}")'
                )
        body = ",\n    ".join(lines)
        ddl.append(f'CREATE OR REPLACE TABLE "{GLOBAL_NAMES[name]}" (\n    {body}\n)')
    return ddl


def _bulk_insert(
    con: duckdb.DuckDBPyConnection,
    table: str,
    df: pd.DataFrame,
    name: str,
    cols: list[Col],
) -> None:
    """Load ``df`` into ``table`` with one INSERT ... SELECT (no per-row Python round trip).

    Values are normalised exactly as the row-wise path did (``_py``: NaN/NA -> NULL, numpy
    scalars -> Python, list columns -> lists of str, empty list stays ``[]``) and every
    column is cast to its declared type, so the stored contents are the same.
    """
    df = df[[c.name for c in cols]]
    if len(df) == 0:
        return
    clean = pd.DataFrame(
        {
            c.name: pd.Series(
                [_py(v, name, c.name) for v in df[c.name]], index=df.index, dtype=object
            )
            for c in cols
        }
    )
    con.register("_bulk_src", clean)
    try:
        names = ", ".join(f'"{c.name}"' for c in cols)
        sel = ", ".join(f'CAST("{c.name}" AS {c.type})' for c in cols)
        con.execute(f'INSERT INTO "{table}" ({names}) SELECT {sel} FROM _bulk_src')
    finally:
        con.unregister("_bulk_src")
    got = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()
    assert got is not None
    if got[0] != len(df):
        raise ContractError(f"{table}: loaded {got[0]} rows, expected {len(df)}")


def derive_habitat(glob: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Add the habitat columns to the global ``location`` and ``fact`` tables (returns new tables; the input is not changed).

    * ``location.habitat_id``: the Sheet ID of the standard label ``location.habitat`` (NULL when that is NULL). The label
      and the raw ``habitat_type`` are untouched.
    * ``fact.habitat_raw`` and ``fact.habitat_id``: copied from the fact's location (``habitat_type`` and ``habitat_id``).
    * ``fact.flags`` gains ``habitat_missing`` when the source states no habitat (``habitat_raw`` NULL), or
      ``habitat_unclear`` when it states one that maps to no Sheet habitat. Every other fact has neither.

    Habitat is a property of the location in every compilation, so a fact's habitat is its location's. Raises when a flag
    is already on a fact, a standard label is not in the habitat list, or the join changes the number of facts.
    """
    ids = habitat_name_to_id()
    loc = glob["location"].copy()
    unknown = set(loc["habitat"].dropna()) - set(ids)
    if unknown:
        raise ContractError(f"location.habitat labels not in the habitat list: {sorted(unknown)}")
    loc["habitat_id"] = pd.Series(
        [None if pd.isna(h) else ids[h] for h in loc["habitat"]], index=loc.index, dtype=object
    )
    per_loc = loc[["location_id", "habitat_type", "habitat_id"]].rename(columns={"habitat_type": "habitat_raw"})
    fact = glob["fact"]
    merged = fact.merge(per_loc, how="left", on="location_id", validate="m:1")
    if len(merged) != len(fact):
        raise ContractError(f"habitat join changed fact rows {len(fact)} -> {len(merged)}")
    if merged["habitat_id"].isna().sum() and not merged["location_id"].notna().all():
        raise ContractError("fact with no location cannot be given a habitat")
    out_flags = []
    for flags, raw, hid in zip(merged["flags"], merged["habitat_raw"], merged["habitat_id"], strict=True):
        have = set(flags) & set(HABITAT_FLAGS)
        if have:
            raise ContractError(f"fact already carries build-derived habitat flags {sorted(have)}")
        try:
            extra = classify_habitat(raw, hid)
        except HabitatError as e:
            raise ContractError(str(e)) from e
        out_flags.append(list(flags) + ([extra] if extra else []))
    merged["flags"] = pd.Series(out_flags, index=merged.index, dtype=object)
    try:
        check_habitat_ids(list(loc["habitat_id"]) + list(merged["habitat_id"]))
    except HabitatError as e:
        raise ContractError(str(e)) from e
    out = dict(glob)
    out["location"] = loc
    out["fact"] = merged
    return out


def habitat_dim_frame() -> pd.DataFrame:
    hs = load_habitats()
    return pd.DataFrame(
        {"habitat_id": list(hs), "name": [h.name for h in hs.values()], "bottom_type": [h.bottom_type for h in hs.values()]},
        dtype=object,  # keeps NULL as None (the str dtype would turn it into NaN)
    )


CONDITION_DDL = [
    """CREATE OR REPLACE TABLE "measurement_condition_fact" (
    "measurement_id" INTEGER NOT NULL,
    "condition_id" VARCHAR NOT NULL,
    "status" VARCHAR NOT NULL,
    "detail" VARCHAR,
    "origin" VARCHAR,
    "value_text" VARCHAR,
    "value_num" DOUBLE,
    "value_lo" DOUBLE,
    "value_hi" DOUBLE,
    "units_raw" VARCHAR,
    "source_field" VARCHAR,
    PRIMARY KEY ("measurement_id", "condition_id"),
    FOREIGN KEY ("measurement_id") REFERENCES "measurement_fact" ("measurement_id")
)""",
    """CREATE OR REPLACE TABLE "type_condition_dim" (
    "type_id" VARCHAR NOT NULL,
    "condition_id" VARCHAR NOT NULL,
    "required" BOOLEAN NOT NULL,
    PRIMARY KEY ("type_id", "condition_id")
)""",
    """CREATE OR REPLACE TABLE "build_info" ("key" VARCHAR PRIMARY KEY, "value" VARCHAR NOT NULL)""",
]


def derive_conditions(
    glob: dict[str, pd.DataFrame],
    sources: frozenset[str],
    tc: TypeConditions,
    record_dirs: dict[str, Path],
) -> tuple[pd.DataFrame, dict[str, dict[str, str]]]:
    """Condition rows for the opted-in sources (sorted) and each source's map hash. Raises ContractError on any problem.

    ``record_dirs`` maps source_key -> the directory holding its MAPPING.md, which must match the current map.
    """
    built = set(glob["source"]["source_key"])
    unknown = sources - built
    if unknown:
        raise ContractError(f"--conditions names sources not being built: {sorted(unknown)}")
    if not sources:
        return pd.DataFrame({c: pd.Series(dtype=object) for c in CONDITION_COLUMNS}), {}
    cmap = load_condition_map()
    parts, hashes = [], {}
    for src in sorted(sources):
        try:
            sid = glob["source"].loc[glob["source"]["source_key"] == src, "source_id"].iloc[0] if src in set(glob["source"]["source_key"]) else None
            attrs = set(glob["fact"].loc[glob["fact"]["source_id"] == sid, "attribute"])
            hashes[src] = {
                "map-hash": map_hash(src, cmap),
                "type-conditions-hash": tc.snapshot_hash,
                "declarations-hash": vocab.declarations_hash(src, attrs),
            }
            check_mapping_record(record_dirs[src] / MAPPING_RECORD, src, hashes[src])
            parts.append(derive_source_conditions(glob, src, cmap, tc))
        except MapError as e:
            raise ContractError(str(e)) from e
    return pd.concat(parts, ignore_index=True), hashes


def _write_condition_tables(
    con: duckdb.DuckDBPyConnection,
    cond: pd.DataFrame,
    tc: TypeConditions,
    map_hashes: dict[str, dict[str, str]],
) -> None:
    for stmt in CONDITION_DDL:
        con.execute(stmt)
    if len(cond):
        clean = cond.astype(object).where(cond.notna(), None)
        con.register("_cond_src", clean)
        try:
            sel = ", ".join(
                f'CAST("{c}" AS {t}) AS "{c}"' for c, t in
                [("measurement_id", "INTEGER"), ("condition_id", "VARCHAR"), ("status", "VARCHAR"), ("detail", "VARCHAR"),
                 ("origin", "VARCHAR"), ("value_text", "VARCHAR"), ("value_num", "DOUBLE"), ("value_lo", "DOUBLE"),
                 ("value_hi", "DOUBLE"), ("units_raw", "VARCHAR"), ("source_field", "VARCHAR")]
            )
            con.execute(f'INSERT INTO "measurement_condition_fact" SELECT {sel} FROM _cond_src')
        finally:
            con.unregister("_cond_src")
    got = con.execute('SELECT count(*) FROM "measurement_condition_fact"').fetchone()
    assert got is not None
    if got[0] != len(cond):
        raise ContractError(f"measurement_condition_fact: loaded {got[0]} rows, expected {len(cond)}")
    pairs = [(t, k, req) for t, conds in tc.pairs.items() for k, req in conds.items()]
    con.executemany('INSERT INTO "type_condition_dim" VALUES (?, ?, ?)', pairs)
    info = {
        "type_conditions_hash": tc.snapshot_hash,
        "type_conditions_generated": tc.generated,
        "conditions_record_hashes": json.dumps(map_hashes, sort_keys=True),
        "n_condition_rows": str(len(cond)),
    }
    con.executemany('INSERT INTO "build_info" VALUES (?, ?)', list(info.items()))


def write_duckdb(
    path: Path,
    global_tables: dict[str, pd.DataFrame],
    expected_fact_rows: int,
    condition_rows: pd.DataFrame | None = None,
    type_conditions: TypeConditions | None = None,
    condition_map_hashes: dict[str, dict[str, str]] | None = None,
) -> None:
    """Write all global tables in one transaction to a temp file, rename into place.

    The condition tables are always created (empty when no source opted in), and ``build_info`` records which
    sources have condition rows, so a partial build is visible in the file.
    """
    if condition_rows is None:
        condition_rows = pd.DataFrame({c: pd.Series(dtype=object) for c in CONDITION_COLUMNS})
    if type_conditions is None:
        type_conditions = load_type_conditions()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    os.close(fd)
    tmp = Path(tmp_str)
    tmp.unlink()  # duckdb must create the file itself
    try:
        con = duckdb.connect(str(tmp))
        con.execute("BEGIN")
        for stmt in global_ddl():
            con.execute(stmt)
        hd = habitat_dim_frame()
        _bulk_insert(con, HABITAT_DIM, hd, HABITAT_DIM,
                     [Col("habitat_id", "VARCHAR", True), Col("name", "VARCHAR", True), Col("bottom_type", "VARCHAR", False)])
        for name in TABLES:
            _bulk_insert(con, GLOBAL_NAMES[name], global_tables[name], name, _global_columns(name))
        got = con.execute(f'SELECT count(*) FROM "{GLOBAL_NAMES["fact"]}"').fetchone()
        assert got is not None
        if got[0] != expected_fact_rows:
            raise ContractError(
                f"fact rows in DuckDB {got[0]} != expected {expected_fact_rows}"
            )
        _write_condition_tables(con, condition_rows, type_conditions, condition_map_hashes or {})
        con.execute("COMMIT")
        con.close()
        os.replace(tmp, path)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


def build_compilations(
    extracted_dirs: list[Path],
    out_path: Path,
    allow_factless: frozenset[str] = frozenset(),
    conditions: frozenset[str] = frozenset(),
) -> dict[str, int]:
    """Read each extract.py output dir, build global tables, write the DuckDB file.

    ``allow_factless``: source_keys exempt from the empty-fact-table check and from the
    habitat-label-map requirement (only when their location table is empty); each must be
    one of the sources being built and must have no facts.

    ``conditions``: source_keys that opt in to condition rows (``measurement_condition_fact``). Each needs a complete,
    map in ``compilation_condition_maps.csv`` and a ``MAPPING.md`` next to its extracted/ dir whose hashes match that map
    (the written record of how the source was mapped). Sources not named get no condition rows; ``build_info`` records which did.
    """
    per_source = [read_extracted(d, allow_factless) for d in extracted_dirs]
    built = {t["source"]["source_key"].iloc[0] for t in per_source}
    unknown = allow_factless - built
    if unknown:
        raise ContractError(f"--allow-factless names sources not being built: {sorted(unknown)}")
    glob = derive_habitat(assign_global_keys(per_source))
    expected = sum(len(t["fact"]) for t in per_source)
    if len(glob["fact"]) != expected:
        raise ContractError(f"global fact rows {len(glob['fact'])} != sum {expected}")
    tc = load_type_conditions()
    record_dirs = {t["source"]["source_key"].iloc[0]: d.parent for t, d in zip(per_source, extracted_dirs, strict=True)}
    cond, hashes = derive_conditions(glob, conditions, tc, record_dirs)
    write_duckdb(out_path, glob, expected, cond, tc, hashes)
    counts = {GLOBAL_NAMES[n]: len(glob[n]) for n in TABLES}
    counts["measurement_condition_fact"] = len(cond)
    return counts
