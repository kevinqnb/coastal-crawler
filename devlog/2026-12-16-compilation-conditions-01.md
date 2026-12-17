---
id: 2026-12-16-compilation-conditions-01
kind: build
---

## Session 2026-12-16

### Prompts
- Does the database built from `data/reference/reviews/` store measurement conditions cleanly, in a separate fact table, in line with the shared vocabulary Sheet? If not, update it and the extraction/derivation so condition information is recorded and correctly organized; keep it reusable for unseen papers (bad or missing values skipped and logged, recorded at face value; prompts and extraction systems are out of scope).
- One row per (fact, condition its type lists), required and optional; keep a local record of which conditions each type lists and which are required.
- Instead of a review gate, write a `MAPPING.md` in every review directory describing the mapping from the source to Sheet types and conditions; any proposed mapping goes past the advisor first.
- Map the remaining sources, each confirmed with the advisor; then submit the full rebuild by qsub and devlog.

### Implemented
`measurement_condition_fact` (one row per fact and listed condition, with status, detail, origin and value columns), `type_condition_dim` and `build_info` were added to the compilations build, with the row contract in `src/coastal_crawler/conditions.py` so the paper pipeline can reuse it. Each source opts in with `--conditions`; its mapping lives in `scripts/reference/reviews/compilation_condition_maps.csv` (a small field grammar, every cell required, a missing or extra row raises) and in a hash-checked `MAPPING.md` generated per source. All 21 sources are mapped, in advisor-reviewed batches. `scripts/reference/reviews/build_all_job.sh` runs the full opt-in build.

### Commits
5c66639 Add per-fact measurement conditions to the compilations build
53f4d92 Replace the condition-map review gate with a hashed MAPPING.md record; keep declared units on text values
b5f7c67 Add the na map field (not_applicable detail) and composite params fields; apply them to Cloern and Tang
6193ff4 Tang water_o2 K03: none, not a coverage-derived constant (advisor review)
6e085cd Map conditions for Boynton, Chang, Fulweiler, Jorgensen and Shao (advisor-reviewed)
6ea7bc0 Condition maps: allow col:fact.units_raw; declare the 10 known odd Smithsonian depth ranges
8985388 Map conditions for Smithsonian, Mouw, Stratmann SCOC and Stratmann BenBioDen (advisor-reviewed)
3ca76d9 Map conditions for Foster, Strydom, Pessarrodona, USGS and MOSAIC (advisor-reviewed)
69d98e9 Condition derivation: a source with no facts yields no condition rows
9c68be9 Map conditions for the last 5 sources (Rosentreter, Davis, Ray, Francesco, Ribeiro); record MOSAIC calculated-flag shares
