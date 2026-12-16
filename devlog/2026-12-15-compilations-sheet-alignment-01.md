---
id: 2026-12-15-compilations-sheet-alignment-01
kind: build
---

## Session 2026-12-15

### Prompts
- Evaluate the current state of `scripts/reference/reviews/` and `data/reference/reviews/` against the literature review tab of the shared vocabulary Sheet: complete, well organized, what is missing or partial.
- The Sheet is the source of truth and was updated recently, so the code should reflect it. The one exception is each review's listed groups and types and its size: those were initial guesses and should be updated from what we actually built.
- Fix the problems found in the review tab (missing Foster row, ID typo, stale notes); refresh the README; remove the integration plan.
- Push the Sheet; record that Ray measures both denitrification and net N2 flux; keep Sheet type content out of committed code; rename `measurement_type` to match the Sheet; then devlog and commit.

### Implemented
The compilations layer now follows the Sheet's measurement groups (renumbered; `J1` and the macrofauna group are gone) and adds a derived `fact.type_id` for the Sheet's fine-grained type, declared per (attribute, subfield) in `compilation_vocab.ATTRIBUTES` and NULL, with a written note, where the Sheet has no type. `fact.measurement_type` is renamed `measurement_group`. `src/coastal_crawler/compilations.py` derives and checks `type_id` on write and read. All nine compilations were re-extracted and rebuilt; per-(source, attribute, subfield) fact counts and value sums are identical to the previous build. The compilations README and the per-source READMEs and docstrings were refreshed for the new layout, and the stale integration plan was deleted. The review tab was updated from the built data and pushed. No config files were touched (not a run).

### Commits
0abe50f Align compilations vocabulary with the shared vocabulary Sheet

## Session 2026-12-16

### Prompts
- Rebase onto origin/main and resolve the conflicts (44 upstream commits, 12 new compilations adapted to the Sheet's groups and type IDs).
- Re-extract everything as a qsub job, rebuild `compilations.duckdb`, and update the review tab for the 12 new compilations from the built data.
- Goal: no gaps in the type list. Review the attributes with no Sheet type; keep only quantities papers report directly (not derived); fold forms into conditions and flags instead of types; drop Shao cellular N content from the extraction; then update the Sheet and the database.

### Implemented
Rebased and pushed. Every attribute that had no Sheet type now maps to one: four new types (C62, C63, C64, G13) were added to the Sheet, nitrogen and phosphorus fractions use the existing K12 condition on C03 and C52, and total and unstated carbon are C01 in their own subfields. The `carbon_type_unknown` null check was fixed (289 facts had been unflagged). Shao's cellular N content is no longer loaded. `extract_all_job.sh` re-runs the extracts as a qsub job (optional subset). The rebuilt database has 21 sources and 695,074 facts (695,589 minus Shao's 515); no `type_id` is NULL: 13 USGS productivity facts with no stated method are typed as NPP (B23) on the release's sheet-level definition and flagged `method_missing`. The review tab was updated from the built data.

### Commits
deef567 Close the vocabulary gaps: new Sheet types, drop Shao cellular N
