"""Measurement conditions: the shared, source-agnostic layer.

A measurement *type* (a Sheet type ID such as ``C35``) lists the *conditions* (Sheet K IDs such as ``K01``) that
describe how a value was obtained, each marked required or optional. This module owns what every producer of
facts (the compilations build, the paper-extraction warehouse) shares:

* ``TypeConditions``: the type -> {condition: required} lookup, loaded from the committed ``type_conditions.csv``
  (written by a generator that lives with the private vocabulary notebook; this module never reads the Sheet).
* ``ConditionRow``: the contract for one (fact, condition) row.
* ``validate_condition_rows``: pure, returns every violation as data and never raises, so a caller chooses the
  policy. The compilations build raises on a non-empty result; the paper pipeline logs and skips.

Every fact of a typed measurement has exactly one row for every condition its type lists, required or optional.
A condition the source does not give is a ``not_reported`` row (with the reason in ``detail``), never a missing row.
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections import Counter
from collections.abc import Hashable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

CONDITION_ID_PATTERN = re.compile(r"K[0-9]{2}")
TYPE_ID_PATTERN = re.compile(r"[GCBP][0-9]{2}")

REPORTED = "reported"
NOT_REPORTED = "not_reported"
STATUSES = frozenset({REPORTED, NOT_REPORTED})
# why a not_reported row has no value. ``unresolved_in_extraction``: the source may well give it but our own join
# failed (e.g. a method row that could not be matched), which is not the same as the source leaving it blank.
NOT_REPORTED_DETAILS = frozenset(
    {"blank_in_source", "no_field_in_source", "not_applicable", "not_stated_in_paper", "model_omitted",
     "unresolved_in_extraction"}
)
# where a reported value came from
ORIGINS = frozenset({"row", "attribute", "subfield", "derived", "model"})

TYPE_CONDITIONS_CSV = Path(__file__).with_name("type_conditions.csv")
TYPE_CONDITIONS_META = Path(__file__).with_name("type_conditions.meta.json")
CSV_HEADER = ["type_id", "condition_id", "required"]


class ConditionError(Exception):
    """The type-conditions data or a lookup against it is malformed."""


# ------------------------------------------------------------------ type -> conditions


@dataclass(frozen=True)
class TypeConditions:
    """Which conditions each measurement type lists, and which of them are required."""

    pairs: Mapping[str, Mapping[str, bool]]  # type_id -> {condition_id: required}; a type may list none
    snapshot_hash: str  # hash of the Sheet's Measurement ID + Conditions columns the file was generated from
    generated: str  # ISO date of that generation

    @property
    def type_ids(self) -> frozenset[str]:
        return frozenset(self.pairs)

    @property
    def condition_ids(self) -> frozenset[str]:
        return frozenset(k for conds in self.pairs.values() for k in conds)

    def conditions_for(self, type_id: str) -> Mapping[str, bool]:
        """{condition_id: required} for a type, in the Sheet's order. Unknown type raises."""
        if type_id not in self.pairs:
            raise ConditionError(f"unknown measurement type {type_id!r}")
        return self.pairs[type_id]

    def required_for(self, type_id: str) -> tuple[str, ...]:
        return tuple(k for k, req in self.conditions_for(type_id).items() if req)


def load_type_conditions(
    csv_path: Path = TYPE_CONDITIONS_CSV, meta_path: Path = TYPE_CONDITIONS_META
) -> TypeConditions:
    """Read and validate the committed type-conditions files. Any malformation raises."""
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if set(meta) != {"measurement_types_hash", "generated", "type_ids", "n_pairs"}:
        raise ConditionError(f"{meta_path}: unexpected keys {sorted(meta)}")
    type_ids = meta["type_ids"]
    if not isinstance(type_ids, list) or len(set(type_ids)) != len(type_ids):
        raise ConditionError(f"{meta_path}: type_ids must be a list without duplicates")
    for t in type_ids:
        if not TYPE_ID_PATTERN.fullmatch(t):
            raise ConditionError(f"{meta_path}: {t!r} is not a type id")
    pairs: dict[str, dict[str, bool]] = {t: {} for t in type_ids}
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != CSV_HEADER:
        raise ConditionError(f"{csv_path}: header must be {CSV_HEADER}")
    for i, r in enumerate(rows[1:], start=2):
        if len(r) != 3:
            raise ConditionError(f"{csv_path} line {i}: expected 3 columns, got {len(r)}")
        t, k, req = r
        if t not in pairs:
            raise ConditionError(f"{csv_path} line {i}: type {t!r} is not in the metadata's type_ids")
        if not CONDITION_ID_PATTERN.fullmatch(k):
            raise ConditionError(f"{csv_path} line {i}: {k!r} is not a condition id")
        if req not in ("0", "1"):
            raise ConditionError(f"{csv_path} line {i}: required must be 0 or 1, got {req!r}")
        if k in pairs[t]:
            raise ConditionError(f"{csv_path} line {i}: duplicate pair ({t}, {k})")
        pairs[t][k] = req == "1"
    n = sum(len(v) for v in pairs.values())
    if n != meta["n_pairs"]:
        raise ConditionError(f"{csv_path}: {n} pairs but the metadata says {meta['n_pairs']}")
    return TypeConditions(pairs=pairs, snapshot_hash=meta["measurement_types_hash"], generated=meta["generated"])


# ------------------------------------------------------------------ rows and validation


@dataclass(frozen=True)
class ConditionRow:
    """One condition of one fact. ``fact_id`` is whatever key the producer uses for its facts."""

    fact_id: Hashable
    condition_id: str
    status: str  # REPORTED / NOT_REPORTED
    detail: str | None = None  # NOT_REPORTED only: one of NOT_REPORTED_DETAILS
    origin: str | None = None  # REPORTED only: one of ORIGINS
    value_text: str | None = None
    value_num: float | None = None
    value_lo: float | None = None
    value_hi: float | None = None
    units_raw: str | None = None
    source_field: str | None = None  # the column, key or rule the value came from


@dataclass(frozen=True)
class Violation:
    """One structural problem. ``code`` is machine-readable; callers decide whether it is fatal."""

    code: str
    fact_id: Hashable | None
    condition_id: str | None
    message: str


def _bad_number(x: float | None) -> bool:
    return x is not None and not math.isfinite(x)


def _row_problems(row: ConditionRow) -> Iterator[tuple[str, str]]:
    """(code, message) for everything wrong inside one row, independent of its fact's type."""
    has_range = row.value_lo is not None or row.value_hi is not None
    has_value = row.value_text is not None or row.value_num is not None or has_range
    if row.status not in STATUSES:
        yield "bad_status", f"status {row.status!r} is not one of {sorted(STATUSES)}"
        return
    if row.status == REPORTED:
        if not has_value:
            yield "reported_without_value", "status is reported but there is no value"
        if row.origin not in ORIGINS:
            yield "bad_origin", f"a reported row needs an origin from {sorted(ORIGINS)}, got {row.origin!r}"
        if row.detail is not None:
            yield "detail_on_reported", f"a reported row cannot carry detail {row.detail!r}"
    else:
        if has_value or row.units_raw is not None:
            yield "value_on_not_reported", "a not_reported row cannot carry a value or units"
        if row.detail not in NOT_REPORTED_DETAILS:
            yield "bad_detail", f"a not_reported row needs a detail from {sorted(NOT_REPORTED_DETAILS)}, got {row.detail!r}"
        if row.origin is not None:
            yield "origin_on_not_reported", f"a not_reported row cannot carry origin {row.origin!r}"
    if (row.value_lo is None) != (row.value_hi is None):
        yield "half_range", "value_lo and value_hi must be given together"
    elif row.value_lo is not None and row.value_hi is not None and row.value_lo > row.value_hi:
        yield "inverted_range", f"value_lo {row.value_lo} is above value_hi {row.value_hi}"
    if any(_bad_number(x) for x in (row.value_num, row.value_lo, row.value_hi)):
        yield "non_finite_value", "a numeric value is NaN or infinite"
    if row.value_num is not None and has_range:
        yield "num_and_range", "a row carries either value_num or a range, not both"


def validate_condition_rows(
    fact_types: Mapping[Hashable, str | None],
    rows: Iterable[ConditionRow],
    type_conditions: TypeConditions,
) -> list[Violation]:
    """Check condition rows against the facts they describe. Returns every violation; never raises.

    ``fact_types`` maps each fact to its Sheet type ID, or ``None`` for a fact with no Sheet type (it has no
    conditions, so any row for it is a violation). Per fact, the rows must be exactly the conditions its type
    lists, once each, required or optional.
    """
    out: list[Violation] = []
    by_fact: dict[Hashable, list[ConditionRow]] = {}
    seen: Counter[tuple[Hashable, str]] = Counter()
    for row in rows:
        seen[(row.fact_id, row.condition_id)] += 1
        by_fact.setdefault(row.fact_id, []).append(row)
        for code, msg in _row_problems(row):
            out.append(Violation(code, row.fact_id, row.condition_id, msg))
    for (fid, k), n in seen.items():
        if n > 1:
            out.append(Violation("duplicate_row", fid, k, f"{n} rows for one (fact, condition)"))
    for fid in by_fact:
        if fid not in fact_types:
            out.append(Violation("unknown_fact", fid, None, "condition rows for a fact that is not in fact_types"))
    known_conditions = type_conditions.condition_ids
    for fid, tid in fact_types.items():
        rows_here = by_fact.get(fid, [])
        have = {r.condition_id for r in rows_here}
        if tid is None:
            for k in sorted(have):
                out.append(Violation("row_for_untyped_fact", fid, k, "fact has no Sheet type, so it has no conditions"))
            continue
        if tid not in type_conditions.pairs:
            out.append(Violation("unknown_type", fid, None, f"type {tid!r} is not in the type-conditions file"))
            continue
        want = type_conditions.pairs[tid]
        for k in want:
            if k not in have:
                out.append(Violation("missing_condition", fid, k, f"type {tid} lists {k} but the fact has no row for it"))
        for k in sorted(have - set(want)):
            code = "unknown_condition" if k not in known_conditions else "condition_not_on_type"
            out.append(Violation(code, fid, k, f"type {tid} does not list {k}"))
    return out
