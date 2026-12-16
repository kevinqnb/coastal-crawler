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
