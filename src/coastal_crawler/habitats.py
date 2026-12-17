"""The global habitat list, and the rules that attach a habitat to a measurement.

The list is ``habitat_types.csv`` next to this file: the Sheet's ``Habitat Types`` IDs (``H01``..) with the short name used
by the label maps and the bottom type each implies. It is the one place the pipeline learns habitat IDs. It is written from
the Sheet snapshot by a generator that lives with the private vocabulary notebook (this module never reads the Sheet), and
``habitat_types.meta.json`` records the hash of the Sheet's ID and name columns it was written from.

Every measurement, whether it comes from a compilation or from a paper, records its habitat the same way:

* ``habitat_raw``: the habitat as the source states it, word for word (NULL when the source states none);
* ``habitat_id``: the Sheet ID that ``habitat_raw`` maps to (NULL when there is no mapping);
* a flag when ``habitat_id`` is NULL, saying why: ``habitat_missing`` (nothing was stated) or ``habitat_unclear``
  (something was stated, but no single Sheet habitat is a good match).
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

HABITAT_FILE = Path(__file__).with_name("habitat_types.csv")
HABITAT_ID_PATTERN = re.compile(r"H[0-9]{2}")
HABITAT_MISSING = "habitat_missing"
HABITAT_UNCLEAR = "habitat_unclear"
HABITAT_FLAGS = (HABITAT_MISSING, HABITAT_UNCLEAR)


class HabitatError(Exception):
    """The habitat list or a habitat assignment is inconsistent."""


@dataclass(frozen=True)
class Habitat:
    habitat_id: str
    name: str
    bottom_type: str | None


def load_habitats(path: Path = HABITAT_FILE) -> dict[str, Habitat]:
    """habitat_id -> Habitat, in file order. Raises on a malformed file."""
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        if rd.fieldnames != ["habitat_id", "name", "bottom_type"]:
            raise HabitatError(f"{path.name}: columns {rd.fieldnames}")
        out: dict[str, Habitat] = {}
        for r in rd:
            if not HABITAT_ID_PATTERN.fullmatch(r["habitat_id"]):
                raise HabitatError(f"{path.name}: bad habitat_id {r['habitat_id']!r}")
            if r["habitat_id"] in out:
                raise HabitatError(f"{path.name}: duplicate habitat_id {r['habitat_id']!r}")
            if not r["name"]:
                raise HabitatError(f"{path.name}: {r['habitat_id']} has no name")
            out[r["habitat_id"]] = Habitat(r["habitat_id"], r["name"], r["bottom_type"] or None)
    if len({h.name for h in out.values()}) != len(out):
        raise HabitatError(f"{path.name}: duplicate habitat names")
    if not out:
        raise HabitatError(f"{path.name}: no habitats")
    return out


def name_to_id(habitats: dict[str, Habitat] | None = None) -> dict[str, str]:
    hs = habitats if habitats is not None else load_habitats()
    return {h.name: h.habitat_id for h in hs.values()}


def classify(raw: object, habitat_id: object) -> str | None:
    """The flag a (raw, id) pair needs: None when the ID is set, else ``habitat_missing`` or ``habitat_unclear``.

    Raises when an ID is set without a stated habitat, since an ID must come from what the source said.
    """
    has_raw = raw is not None and not _isna(raw) and str(raw) != ""
    has_id = habitat_id is not None and not _isna(habitat_id)
    if has_id:
        if not has_raw:
            raise HabitatError("habitat_id set with no habitat_raw")
        return None
    return HABITAT_UNCLEAR if has_raw else HABITAT_MISSING


def _isna(v: object) -> bool:
    return v is None or bool(pd.isna(v))


def check_ids(ids: Iterable[object], habitats: dict[str, Habitat] | None = None) -> None:
    """Every non-null ID must be in the list."""
    hs = habitats if habitats is not None else load_habitats()
    bad = {i for i in ids if i is not None and not _isna(i)} - set(hs)
    if bad:
        raise HabitatError(f"habitat_id not in the habitat list: {sorted(bad)}")
