"""Condition rows for the compilations build.

Takes the global tables ``assign_global_keys`` returns, plus the condition map
``scripts/reference/reviews/compilation_condition_maps.csv``, and produces one condition row per
(fact, condition the fact's type lists) for each source that opted in. Pure DataFrame logic, no I/O except
reading the map; the shared rules live in :mod:`coastal_crawler.conditions`.

The map is keyed (source, attribute, type_id, condition_id) and every cell of that grid must have a row:
a missing row raises, and ``none`` is how a source states it has no such field. Field kinds:

    none                          the source has no such field            -> not_reported / no_field_in_source
    const:<text>                  the same for every fact of the attribute -> reported, origin attribute
    subfield                      fact.subfield
    col:<table>.<column>[|units]  a column of sample / method / location / fact
    range:<table>.<min>,<max>[|units]   two columns -> value_lo / value_hi
    params:<key>[|units]          a key of method.params (JSON)
    params:<k1>+<k2>              several keys, each present part as key=value
    na                            the condition does not apply -> not_reported / not_applicable

A ``range`` with one end or inverted ends raises, except for the facts in ``KNOWN_ODD_RANGES``.

Values are carried as the source gave them. A NULL or blank is not_reported; for fields that come from a method
row the detail follows ``method_status`` (a join that failed is ``unresolved_in_extraction``, not a blank).
Every opted-in source also needs a ``MAPPING.md`` record next to its data whose embedded hash equals the hash of its
current map rows (:func:`map_hash`), so a map cannot change without its written record being regenerated.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from coastal_crawler.conditions import (
    CONDITION_ID_PATTERN,
    ConditionRow,
    TypeConditions,
    validate_condition_rows,
)

CONDITION_MAP_CSV = (
    Path(__file__).resolve().parents[2] / "scripts" / "reference" / "reviews" / "compilation_condition_maps.csv"
)
MAP_HEADER = ["source_key", "attribute", "type_id", "condition_id", "field", "note"]
MAPPING_RECORD = "MAPPING.md"
TABLES = ("sample", "method", "location", "fact")
# method_status -> detail for a blank that comes from a method row
_METHOD_BLANK_DETAIL = {
    "matched": "blank_in_source",
    "method_id_null": "blank_in_source",
    "method_id_unmatched": "unresolved_in_extraction",
    "ambiguous_duplicate_method_id": "unresolved_in_extraction",
}
OUT_COLUMNS = [
    "measurement_id", "condition_id", "status", "detail", "origin", "value_text", "value_num", "value_lo",
    "value_hi", "units_raw", "source_field",
]


# Facts whose depth interval is one-ended or inverted in the source (a slip in the file, e.g. depth_min 2022 with no
# bottom). Declared by ``source_row_ref``; the condition keeps both ends at face value as labelled text, and the
# source's MAPPING.md lists them. Any other odd range raises, and so does a listed fact that no longer has one.
KNOWN_ODD_RANGES: dict[str, frozenset[str]] = {
    "smithsonian-coastal-carbon": frozenset({
        f"CCN_depthseries.csv#data_row={row}:{attr}" for row, attr in [
            (21570, "dry_bulk_density"), (21570, "fraction_organic_matter"),
            (57624, "dry_bulk_density"), (57624, "fraction_carbon"),
            (59491, "dry_bulk_density"), (59491, "fraction_carbon"),
            (9574, "dry_bulk_density"), (9574, "fraction_organic_matter"),
            (8104, "dry_bulk_density"), (8104, "fraction_carbon"),
        ]
    }),
}


class MapError(Exception):
    """The condition map, or a derivation against it, is invalid."""


@dataclass(frozen=True)
class FieldSpec:
    kind: str  # none / na / const / subfield / col / range / params (one key, or several joined as a composite)
    raw: str
    table: str | None = None
    columns: tuple[str, ...] = ()  # column names (col: one, range: two) or the params key
    text: str | None = None  # const only
    units: str | None = None


def parse_field(raw: str) -> FieldSpec:
    """Parse one field cell of the map; raise MapError on anything outside the grammar."""
    if raw in ("none", "na"):
        return FieldSpec(raw, raw)
    if raw == "subfield":
        return FieldSpec("subfield", raw)
    kind, sep, rest = raw.partition(":")
    if not sep or rest == "":
        raise MapError(f"bad field {raw!r}")
    if kind == "const":
        return FieldSpec("const", raw, text=rest)
    body, bar, units = rest.partition("|")
    if bar and units == "":
        raise MapError(f"bad field {raw!r}: empty units")
    u = units or None
    if kind == "params":
        keys = tuple(body.split("+"))
        if any(k == "" for k in keys):
            raise MapError(f"bad field {raw!r}")
        if len(keys) > 1 and u is not None:
            raise MapError(f"bad field {raw!r}: a composite (several keys) cannot declare units")
        if len(set(keys)) != len(keys):
            raise MapError(f"bad field {raw!r}: repeated key")
        return FieldSpec("params", raw, table="method", columns=keys, units=u)
    if kind in ("col", "range"):
        table, dot, cols = body.partition(".")
        names = tuple(cols.split(","))
        if table not in TABLES or not dot or any(not n for n in names):
            raise MapError(f"bad field {raw!r}: want <table>.<column>, table in {TABLES}")
        if len(names) != (1 if kind == "col" else 2):
            raise MapError(f"bad field {raw!r}: {kind}: needs {'one column' if kind == 'col' else 'two columns'}")
        return FieldSpec(kind, raw, table=table, columns=names, units=u)
    raise MapError(f"bad field {raw!r}: unknown kind {kind!r}")


@dataclass(frozen=True)
class MapRow:
    field: FieldSpec
    note: str  # why: required for ``none`` and ``const`` rows, which are decisions rather than column lookups


MapKey = tuple[str, str, str, str]  # source_key, attribute, type_id, condition_id


def load_condition_map(path: Path = CONDITION_MAP_CSV) -> dict[MapKey, MapRow]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != MAP_HEADER:
        raise MapError(f"{path}: header must be {MAP_HEADER}")
    out: dict[MapKey, MapRow] = {}
    for i, r in enumerate(rows[1:], start=2):
        if len(r) != len(MAP_HEADER):
            raise MapError(f"{path} line {i}: expected {len(MAP_HEADER)} columns, got {len(r)}")
        src, attr, tid, k, field, note = r
        if not CONDITION_ID_PATTERN.fullmatch(k):
            raise MapError(f"{path} line {i}: {k!r} is not a condition id")
        key = (src, attr, tid, k)
        if key in out:
            raise MapError(f"{path} line {i}: duplicate row {key}")
        try:
            spec = parse_field(field)
        except MapError as e:
            raise MapError(f"{path} line {i}: {e}") from e
        if spec.kind in ("none", "na", "const") and note.strip() == "":
            raise MapError(f"{path} line {i}: a {spec.kind} row needs a note saying why")
        out[key] = MapRow(spec, note)
    return out


def map_hash(source_key: str, cmap: Mapping[MapKey, MapRow]) -> str:
    """Hash of one source's map rows (key, field, note), independent of file order and of other sources."""
    rows = sorted([*k, v.field.raw, v.note] for k, v in cmap.items() if k[0] == source_key)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


RECORD_HASHES = ("map-hash", "type-conditions-hash", "declarations-hash")
_HASH_LINE = re.compile(r"^(" + "|".join(RECORD_HASHES) + r"): ([0-9a-f]{64})$", re.MULTILINE)


def check_mapping_record(record: Path, source_key: str, expected: Mapping[str, str]) -> None:
    """The source's MAPPING.md must exist and carry every hash in ``expected`` (name -> current value)."""
    if set(expected) != set(RECORD_HASHES):
        raise MapError(f"expected hashes must be exactly {RECORD_HASHES}, got {sorted(expected)}")
    if not record.exists():
        raise MapError(f"{source_key}: no mapping record {record}; generate it before building condition rows")
    found = dict(_HASH_LINE.findall(record.read_text(encoding="utf-8")))
    for k, v in expected.items():
        if found.get(k) != v:
            raise MapError(f"{source_key}: {record} is stale: {k} is {found.get(k)!r}, current is {v!r}; regenerate it")


# ------------------------------------------------------------------ evaluating a field over facts


def _blank(s: pd.Series) -> pd.Series:
    b = s.isna()
    if s.dtype == object:
        b = b | s.map(lambda v: isinstance(v, str) and v.strip() == "")
    return b


def _frame(n_index: pd.Index, **cols: object) -> pd.DataFrame:
    return pd.DataFrame(cols, index=n_index)


def _not_reported(idx: pd.Index, detail: pd.Series | str, field: str) -> pd.DataFrame:
    return _frame(idx, status="not_reported", detail=detail, origin=None, value_text=None, value_num=None,
                  value_lo=None, value_hi=None, units_raw=None, source_field=field)


def _num_or_text(values: pd.Series, units: str | None, field: str, blank_detail: pd.Series | str) -> pd.DataFrame:
    """Reported rows where the value is present, not_reported where blank. Numbers stay numbers, the rest is text."""
    blank = _blank(values)
    is_num = values.map(lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)) | (
        pd.api.types.is_numeric_dtype(values) and not pd.api.types.is_bool_dtype(values)
    )
    num = pd.to_numeric(values.where(is_num & ~blank), errors="coerce")
    text = values.where(~is_num & ~blank).map(lambda v: None if v is None or (isinstance(v, float) and v != v) else str(v))
    out = pd.DataFrame(index=values.index)
    out["status"] = (~blank).map({True: "reported", False: "not_reported"})
    detail = pd.Series(blank_detail, index=values.index) if isinstance(blank_detail, str) else blank_detail
    out["detail"] = detail.astype(object).where(blank, None)
    out["origin"] = pd.Series(["row"] * len(values), index=values.index).where(~blank, None)
    out["value_text"] = text
    out["value_num"] = num.astype(object).where(num.notna(), None)
    out["value_lo"] = None
    out["value_hi"] = None
    # declared units go on every reported row, text or number: "24" with |h is 24 hours, not a unitless string
    out["units_raw"] = pd.Series([units] * len(values), index=values.index, dtype=object).where(~blank, None)
    out["source_field"] = field
    return out


def evaluate_field(
    spec: FieldSpec, facts: pd.DataFrame, params: pd.Series,
    odd_ok: frozenset[str] = frozenset(), odd_seen: set[str] | None = None,
) -> pd.DataFrame:
    """Condition columns (status ... source_field) for every row of ``facts`` under one field spec.

    ``facts`` carries fact columns plus ``sample.*`` / ``method.*`` / ``location.*`` joined columns and
    ``method.method_status``; ``params`` is the parsed method.params dict per fact row. ``odd_ok`` are the
    ``source_row_ref`` values allowed to have a one-ended or inverted range, and ``odd_seen`` collects those met.
    """
    idx = facts.index
    if spec.kind == "none":
        return _not_reported(idx, "no_field_in_source", spec.raw)
    if spec.kind == "na":
        return _not_reported(idx, "not_applicable", spec.raw)
    if spec.kind == "const":
        return _frame(idx, status="reported", detail=None, origin="attribute", value_text=spec.text, value_num=None,
                      value_lo=None, value_hi=None, units_raw=None, source_field=spec.raw)
    if spec.kind == "subfield":
        out = _num_or_text(facts["subfield"], None, spec.raw, "blank_in_source")
        out["origin"] = out["origin"].where(out["origin"].isna(), "subfield")
        return out

    def col(table: str, name: str) -> pd.Series:
        key = name if table == "fact" else f"{table}.{name}"
        if key not in facts.columns:
            raise MapError(f"{spec.raw}: no column {key!r}")
        return facts[key]

    if spec.table == "method":
        bad = set(facts["method.method_status"]) - set(_METHOD_BLANK_DETAIL)
        if bad:
            raise MapError(f"unknown method_status {sorted(bad)}")
        blank_detail: pd.Series | str = facts["method.method_status"].map(_METHOD_BLANK_DETAIL)
    else:
        blank_detail = "blank_in_source"
    def as_value(v: object) -> object:
        if v is None or isinstance(v, (str, int, float)) and not isinstance(v, bool):
            return v
        return str(v).lower() if isinstance(v, bool) else json.dumps(v, sort_keys=True)

    if spec.kind == "params" and len(spec.columns) > 1:
        # composite: each present part verbatim and labelled by its key; reported if any part is present
        def join(d: dict[str, object]) -> str | None:
            parts = []
            for key in spec.columns:
                v = as_value(d.get(key))
                if v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and v.strip() == ""):
                    continue
                parts.append(f"{key}={v}")
            return "; ".join(parts) or None

        return _num_or_text(params.map(join).astype(object), None, spec.raw, blank_detail)
    if spec.kind == "params":
        return _num_or_text(params.map(lambda d: as_value(d.get(spec.columns[0]))), spec.units, spec.raw, blank_detail)
    assert spec.table is not None
    if spec.kind == "col":
        return _num_or_text(col(spec.table, spec.columns[0]), spec.units, spec.raw, blank_detail)
    lo, hi = (pd.to_numeric(col(spec.table, c), errors="raise") for c in spec.columns)
    none_ = lo.isna() & hi.isna()
    # a range with one end, or with its ends inverted, is a source slip. It raises unless the fact is declared in
    # KNOWN_ODD_RANGES, in which case both ends are kept at face value as labelled text (never silently turned into a range)
    odd = (lo.isna() ^ hi.isna()) | (lo > hi)
    refs = facts["source_row_ref"]
    unlisted = odd & ~refs.isin(odd_ok)
    if unlisted.any():
        raise MapError(f"{spec.raw}: {int(unlisted.sum())} facts have only one end of the range, or inverted ends, "
                       f"and are not in KNOWN_ODD_RANGES, e.g. {list(refs[unlisted][:3])}")
    if odd_seen is not None:
        odd_seen.update(refs[odd])
    out = _not_reported(idx, blank_detail, spec.raw)
    ok = ~none_
    out.loc[ok, "status"] = "reported"
    out.loc[ok, "detail"] = None
    out.loc[ok, "origin"] = "row"
    full = ok & ~odd
    out["value_lo"] = lo.astype(object).where(full, None)
    out["value_hi"] = hi.astype(object).where(full, None)
    names = spec.columns

    def label(i: object) -> str:
        return "; ".join(f"{n}={v:g}" for n, v in zip(names, (lo[i], hi[i])) if v == v)

    out.loc[odd, "value_text"] = pd.Series([label(i) for i in idx[odd]], index=idx[odd], dtype=object)
    out["units_raw"] = pd.Series([spec.units] * len(idx), index=idx, dtype=object).where(ok, None)
    return out


# ------------------------------------------------------------------ one source


def _joined(glob: Mapping[str, pd.DataFrame], source_id: int) -> pd.DataFrame:
    fact = glob["fact"]
    fact = fact[fact["source_id"] == source_id]
    out = fact[["measurement_id", "sample_id", "method_id", "location_id", "attribute", "subfield", "type_id", "units_raw", "source_row_ref"]].copy()
    for table, key in (("sample", "sample_id"), ("method", "method_id"), ("location", "location_id")):
        dim = glob[table]
        dim = dim[dim["source_id"] == source_id]
        dim = dim.drop(columns=["source_id", *[c for c in ("source_key",) if c in dim.columns]]).add_prefix(f"{table}.")
        dim = dim.rename(columns={f"{table}.{key}": key})
        merged = out.merge(dim, how="left", on=key, validate="m:1")
        if len(merged) != len(out) or merged[key].isna().any():
            raise MapError(f"{table} join changed or lost rows")
        out = merged
    return out.reset_index(drop=True)


def derive_source_conditions(
    glob: Mapping[str, pd.DataFrame],
    source_key: str,
    cmap: Mapping[MapKey, MapRow],
    tc: TypeConditions,
) -> pd.DataFrame:
    """Condition rows (columns ``OUT_COLUMNS``) for every fact of one source.

    Raises MapError on: a map row missing for any (attribute, type, condition) the facts need, a map row that matches
    no fact, and any violation :func:`validate_condition_rows` finds. The mapping record is checked by the caller.
    """
    src = glob["source"]
    ids = src.loc[src["source_key"] == source_key, "source_id"]
    if len(ids) != 1:
        raise MapError(f"source {source_key!r} is not in the build")
    facts = _joined(glob, int(ids.iloc[0]))
    if facts["type_id"].isna().any():
        raise MapError(f"{source_key}: {int(facts['type_id'].isna().sum())} facts have no Sheet type; "
                       "conditions are defined per type")
    groups = facts.groupby(["attribute", "type_id"], sort=True).groups
    needed = {(source_key, a, t, k) for (a, t) in groups for k in tc.conditions_for(str(t))}
    mine = {k for k in cmap if k[0] == source_key}
    missing, extra = sorted(needed - mine), sorted(mine - needed)
    if missing:
        raise MapError(f"{source_key}: {len(missing)} map rows missing, e.g. {missing[:3]}")
    if extra:
        raise MapError(f"{source_key}: {len(extra)} map rows match no fact/type condition, e.g. {extra[:3]}")
    params = facts["method.params"].map(lambda p: json.loads(p) if isinstance(p, str) else {})
    odd_ok = KNOWN_ODD_RANGES.get(source_key, frozenset())
    odd_seen: set[str] = set()
    frames = []
    for (attr, tid), rows in groups.items():
        sub = facts.loc[rows]
        for k in tc.conditions_for(str(tid)):
            part = evaluate_field(cmap[(source_key, str(attr), str(tid), k)].field, sub, params.loc[rows],
                                  odd_ok, odd_seen)
            part.insert(0, "condition_id", k)
            part.insert(0, "measurement_id", sub["measurement_id"].to_numpy())
            frames.append(part)
    if odd_ok - odd_seen:
        raise MapError(f"{source_key}: KNOWN_ODD_RANGES lists facts that no longer have an odd range: "
                       f"{sorted(odd_ok - odd_seen)[:3]}")
    if not frames:  # a source with no facts (declared factless in the build) has no conditions
        return pd.DataFrame({c: pd.Series(dtype=object) for c in OUT_COLUMNS})
    cond = pd.concat(frames, ignore_index=True)[OUT_COLUMNS]
    cond = cond.sort_values(["measurement_id", "condition_id"], kind="stable").reset_index(drop=True)
    _check(facts, cond, tc, source_key)
    return cond


def _check(facts: pd.DataFrame, cond: pd.DataFrame, tc: TypeConditions, source_key: str) -> None:
    def rows() -> Iterator[ConditionRow]:
        for r in cond.itertuples(index=False):
            yield ConditionRow(
                fact_id=r.measurement_id, condition_id=r.condition_id, status=r.status,
                detail=None if pd.isna(r.detail) else r.detail, origin=None if pd.isna(r.origin) else r.origin,
                value_text=None if pd.isna(r.value_text) else r.value_text,
                value_num=None if pd.isna(r.value_num) else float(r.value_num),
                value_lo=None if pd.isna(r.value_lo) else float(r.value_lo),
                value_hi=None if pd.isna(r.value_hi) else float(r.value_hi),
                units_raw=None if pd.isna(r.units_raw) else r.units_raw, source_field=r.source_field,
            )

    fact_types = dict(zip(facts["measurement_id"], facts["type_id"], strict=True))
    bad = validate_condition_rows(fact_types, rows(), tc)
    if bad:
        by = Counter(v.code for v in bad)
        raise MapError(f"{source_key}: {len(bad)} condition violations {dict(by)}, first: {bad[0]}")
    if len(cond) != sum(len(tc.conditions_for(str(t))) for t in facts["type_id"]):
        raise MapError(f"{source_key}: condition row count does not equal sum of per-type condition counts")
