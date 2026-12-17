#!/usr/bin/env python3
"""One-shot rebuild of the DuckDB star-schema warehouse from Postgres.

Reads `papers`/`extractions` from Postgres (the landing zone, left
unchanged), resolves entities, carries through the model-parsed value fields
(`qualifiers`/`point_value`/`lower`/`upper`/`list_values`/`tolerance`/
`standard_deviation`, from scholarlm's `_parse_quantities`), and writes a fresh `Settings.warehouse_path` DuckDB file — full replacement,
not an incremental update (see the fact-grain decision in
notes/coastal-crawler/builds/2026-08-12-warehouse-init-01.md). Standalone
script, not wired into the experiment contract (params.stage) — see that
build note's "Out of scope".

**Skip and log, not fail loud** — a deliberate, named exception to
CLAUDE.md's fail-loud default (see the build note's done_when item 4): any
row that can't be translated (unknown attribute, null value, or no
model parse because the parse call failed) is skipped and recorded in `<warehouse_path>.skip_report.jsonl`
(one JSON object per skipped row: extraction_id, paper_id, reason, detail)
rather than crashing the run. A summary count by reason is logged at the
end.

Usage:
    uv run scripts/build_warehouse.py
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb
import structlog
from sqlalchemy import select

from coastal_crawler.config import get_settings
from coastal_crawler.db.engine import get_session
from coastal_crawler.db.models import Attribution, Extraction, Paper
from coastal_crawler.habitats import load_habitats
from coastal_crawler.measurement_schema import ATTRIBUTE_INFO_DICT
from coastal_crawler.warehouse import (
    SCHEMA_DDL,
    dedupe_exact_fact_rows,
    hash_prompt,
    extract_parsed_quantity,
    checked_habitat_id,
    majority_value,
    resolve_entities,
)

log = structlog.get_logger(__name__)

# extraction_lm.py hardcodes this as ExtractionLM's sampling-params default
# (see __init__'s `self.sampling_params`) — not a Settings field today, so
# it can't be read from config. Recorded here as "the constant currently in
# effect," not silently fixed — see the build note's model_dim resolution.
_EXTRACTION_LM_DEFAULT_TEMPERATURE = 0.6


def _load_papers(session: Any) -> list[Paper]:
    return list(session.scalars(select(Paper)).all())


def _load_extractions(session: Any) -> list[Extraction]:
    return list(session.scalars(select(Extraction)).all())


def _load_attributions(session: Any) -> list[Attribution]:
    return list(session.scalars(select(Attribution)).all())


def main() -> None:
    settings = get_settings()
    skip_records: list[dict[str, Any]] = []
    skip_reasons: Counter[str] = Counter()

    def _skip(extraction_id: int, paper_id: int, reason: str, detail: str) -> None:
        skip_records.append(
            {"extraction_id": extraction_id, "paper_id": paper_id, "reason": reason, "detail": detail}
        )
        skip_reasons[reason] += 1

    with get_session() as session:
        papers = _load_papers(session)
        extractions = _load_extractions(session)
        attributions = _load_attributions(session)
        # Detach plain values while the session is open — Extraction.data is
        # a JSONB dict, safe to read after close, but keeping the read
        # inside the session block is simplest.
        extraction_rows: list[dict[str, Any]] = [
            {
                "id": e.id,
                "paper_id": e.paper_id,
                "schema_name": e.schema_name,
                "model_version": e.model_version,
                "data": dict(e.data or {}),
                "latitude": e.latitude,
                "longitude": e.longitude,
                "page_number": e.page_number,
                "confidence": e.confidence,
                "probe_score": e.probe_score,
            }
            for e in extractions
        ]
        attribution_dim_rows = [
            (a.extraction_id, a.method, a.snippet, list(a.tokens), list(a.scores))
            for a in attributions
        ]
        paper_rows = [
            {
                "id": p.id,
                "doi": p.doi,
                "title": p.title,
                "authors": list(p.authors) if p.authors else None,
                "publication_date": p.publication_date,
                "discovered_from": p.discovered_from,
                "openalex_id": p.openalex_id,
                "semantic_scholar_id": p.semantic_scholar_id,
            }
            for p in papers
        ]

    log.info(
        "loaded_from_postgres",
        papers=len(paper_rows),
        extractions=len(extraction_rows),
        attributions=len(attribution_dim_rows),
    )

    # ---------------------------------------------------------------- model_dim
    current_model_version = settings.extraction_model_version or (
        f"doc_lm={settings.doc_lm_model}+meas_lm={settings.meas_lm_model}"
    )
    distinct_models = sorted(
        {(r["schema_name"], r["model_version"]) for r in extraction_rows}
    )
    model_id_by_version: dict[str, int] = {}
    model_dim_rows: list[tuple[Any, ...]] = []
    for i, (_schema_name, model_version) in enumerate(distinct_models, start=1):
        model_id_by_version[model_version] = i
        is_current = model_version == current_model_version
        model_dim_rows.append((
            i,
            model_version,
            hash_prompt(settings.meas_lm_entity_identification_prompt) if is_current else None,
            settings.meas_lm_seed if is_current else None,
            _EXTRACTION_LM_DEFAULT_TEMPERATURE if is_current else None,
            "extraction",
        ))
    log.info(
        "model_dim_built",
        distinct_model_versions=len(distinct_models),
        current_model_version=current_model_version,
        current_version_present=current_model_version in model_id_by_version,
    )

    # ---------------------------------------------------------------- paper_dim
    paper_dim_rows = [
        (
            p["id"],
            p["doi"],
            p["title"],
            p["authors"],
            p["publication_date"],
            None,  # publisher: no source data today across any discovery source — see build note
            p["discovered_from"],
            p["openalex_id"],
            p["semantic_scholar_id"],
        )
        for p in paper_rows
    ]
    known_paper_ids = {p["id"] for p in paper_rows}

    # ---------------------------------------------------------------- entity_dim
    entity_input_rows: list[tuple[int, str | None, float | None, float | None]] = [
        (r["id"], r["data"].get("name"), r["latitude"], r["longitude"]) for r in extraction_rows
    ]
    row_to_entity = resolve_entities(
        entity_input_rows,
        settings.location_distance_threshold_km,
        settings.location_name_similarity_threshold,
    )
    entities_by_id = {e.entity_id: e for e in row_to_entity.values()}
    contributing_by_entity: dict[int, list[dict[str, Any]]] = {}
    for r in extraction_rows:
        entity = row_to_entity[r["id"]]
        contributing_by_entity.setdefault(entity.entity_id, []).append(r["data"])

    entity_dim_rows = []
    for entity_id, entity in sorted(entities_by_id.items()):
        contributing = contributing_by_entity.get(entity_id, [])
        entity_dim_rows.append((
            entity_id,
            entity.latitude,
            entity.longitude,
            entity.name,
            majority_value([d.get("location") for d in contributing]),
            majority_value([d.get("identifiers") for d in contributing]),
            entity.resolution_method,
        ))
    log.info(
        "entity_dim_built",
        entities=len(entity_dim_rows),
        by_method=dict(Counter(e.resolution_method for e in entities_by_id.values())),
    )

    habitats = load_habitats()

    # ---------------------------------------------------------------- event_dim
    # Dedupe by the (date, sub_location, additional_details) tuple — many
    # fact rows share "no event info at all" (None, None, None).
    event_key_to_id: dict[tuple[Any, Any, Any], int] = {}
    event_dim_rows = []

    def _event_id_for(data: dict[str, Any]) -> int:
        key = (data.get("date"), data.get("sub_location"), data.get("additional_details"))
        if key not in event_key_to_id:
            event_id = len(event_key_to_id) + 1
            event_key_to_id[key] = event_id
            event_dim_rows.append((event_id, key[0], key[1], key[2]))
        return event_key_to_id[key]

    # ---------------------------------------------------------- extractions_fact
    candidate_rows: list[dict[str, Any]] = []
    for r in extraction_rows:
        extraction_id, paper_id, data = r["id"], r["paper_id"], r["data"]
        if paper_id not in known_paper_ids:
            _skip(extraction_id, paper_id, "orphaned_paper", f"paper_id {paper_id} not found")
            continue

        attribute = data.get("attribute")
        if attribute not in ATTRIBUTE_INFO_DICT:
            _skip(extraction_id, paper_id, "unknown_attribute", f"attribute={attribute!r}")
            continue

        raw_value = data.get("value")
        if raw_value is None:
            _skip(extraction_id, paper_id, "null_value", "value is null")
            continue

        parsed = extract_parsed_quantity(data)
        if parsed is None:
            _skip(extraction_id, paper_id, "missing_parse", f"value={raw_value!r}")
            continue

        raw_units = data.get("units")
        event_id = _event_id_for(data)
        entity_id = row_to_entity[extraction_id].entity_id
        model_id = model_id_by_version[r["model_version"]]

        candidate_rows.append({
            "extraction_id": extraction_id,
            "paper_id": paper_id,
            "model_id": model_id,
            "entity_id": entity_id,
            "event_id": event_id,
            "attribute": attribute,
            "quantity_raw": raw_value,
            "units_raw": raw_units,
            "qualifiers": parsed.qualifiers,
            "point_value": parsed.point_value,
            "lower": parsed.lower,
            "upper": parsed.upper,
            "list_values": parsed.list_values,
            "tolerance": parsed.tolerance,
            "standard_deviation": parsed.standard_deviation,
            "page_number": r["page_number"],
            "confidence": r["confidence"],
            "probe_score": r["probe_score"],
            # the habitat as the paper states it. The extraction record still names this field ecosystem_type (extraction
            # logic is unchanged); the warehouse calls it habitat_raw.
            "habitat_raw": data.get("ecosystem_type"),
            "habitat_id": checked_habitat_id(data.get("habitat_id"), habitats),  # reported by the extraction record; never inferred here
        })

    # Drop fact rows that are exact duplicates of another (same measurement
    # recorded twice) — see the build note's fact-row-dedup resolution.
    # Genuinely distinct measurements that merely share a reported value
    # differ on entity_id/event_id/etc. and are never touched by this pass.
    kept_rows, duplicate_rows = dedupe_exact_fact_rows(candidate_rows)
    for row in duplicate_rows:
        _skip(
            row["extraction_id"],
            row["paper_id"],
            "duplicate_fact_row",
            f"identical to a kept fact row for paper_id={row['paper_id']} attribute={row['attribute']!r}",
        )

    fact_rows = [
        (
            i,
            row["extraction_id"],
            row["paper_id"],
            row["model_id"],
            row["entity_id"],
            row["event_id"],
            row["attribute"],
            row["quantity_raw"],
            row["units_raw"],
            row["qualifiers"],
            row["point_value"],
            row["lower"],
            row["upper"],
            row["list_values"],
            row["tolerance"],
            row["standard_deviation"],
            row["page_number"],
            row["confidence"],
            row["probe_score"],
            row["habitat_raw"],
            row["habitat_id"],
        )
        for i, row in enumerate(kept_rows, start=1)
    ]

    log.info(
        "extractions_fact_built",
        fact_rows=len(fact_rows),
        duplicate_fact_rows=len(duplicate_rows),
        skipped=len(skip_records),
        skip_reasons=dict(skip_reasons),
        source_rows=len(extraction_rows),
    )

    # ---------------------------------------------------------------- write
    warehouse_path = Path(settings.warehouse_path)
    warehouse_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path_str = tempfile.mkstemp(
        dir=warehouse_path.parent, prefix=f".{warehouse_path.name}.", suffix=".tmp"
    )
    os.close(fd)
    tmp_path = Path(tmp_path_str)
    tmp_path.unlink()  # duckdb.connect() must create the file itself

    def _insert_many(con: duckdb.DuckDBPyConnection, sql: str, rows: list[tuple[Any, ...]]) -> None:
        # duckdb's executemany() rejects an empty parameter list outright —
        # every one of these can legitimately be empty (e.g. zero surviving
        # fact rows means zero events too).
        if rows:
            con.executemany(sql, rows)

    con = duckdb.connect(str(tmp_path))
    try:
        for ddl in SCHEMA_DDL:
            con.execute(ddl)
        _insert_many(con, "INSERT INTO model_dim VALUES (?, ?, ?, ?, ?, ?)", model_dim_rows)
        _insert_many(
            con, "INSERT INTO paper_dim VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", paper_dim_rows
        )
        _insert_many(
            con, "INSERT INTO entity_dim VALUES (?, ?, ?, ?, ?, ?, ?)", entity_dim_rows
        )
        _insert_many(con, "INSERT INTO event_dim VALUES (?, ?, ?, ?)", event_dim_rows)
        _insert_many(
            con, "INSERT INTO habitat_dim VALUES (?, ?, ?)",
            [(h.habitat_id, h.name, h.bottom_type) for h in habitats.values()],
        )
        _insert_many(
            con,
            "INSERT INTO extractions_fact VALUES (" + ", ".join("?" * 21) + ")",
            fact_rows,
        )
        _insert_many(
            con, "INSERT INTO attribution_fact VALUES (?, ?, ?, ?, ?)", attribution_dim_rows
        )
    finally:
        con.close()

    os.replace(tmp_path, warehouse_path)
    log.info("warehouse_written", path=str(warehouse_path))

    report_path = warehouse_path.with_name(warehouse_path.name + ".skip_report.jsonl")
    with open(report_path, "w") as f:
        for record in skip_records:
            f.write(json.dumps(record) + "\n")
    log.info("skip_report_written", path=str(report_path), rows=len(skip_records))


if __name__ == "__main__":
    main()
