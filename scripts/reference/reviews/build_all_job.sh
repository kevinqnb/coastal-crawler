#!/bin/bash -l
#
# CPU-only SGE job: build the compilations DuckDB from every compilation's extracted/ parquet (full rebuild, atomic
# rename). Condition rows are written only for the sources named in CONDITIONS (each needs a complete map in
# compilation_condition_maps.csv and a current MAPPING.md); the file's build_info table records which.
#
# Submit (both variables are required, nothing is defaulted):
#   qsub -P mcnet -v OUT=data/reference/reviews/compilations.conditions-draft.duckdb,CONDITIONS=cloern-phytoplankton \
#       /projectnb/mcnet/kevin/coastal/coastal-crawler/scripts/reference/reviews/build_all_job.sh
# CONDITIONS is a list of source keys separated by "+" (qsub -v cannot carry spaces); use CONDITIONS=none for a build
# with no condition rows.
#
#$ -N build-compilations
#$ -l h_rt=02:00:00
#$ -pe omp 4
#$ -j n
#$ -o out/build-compilations_out.txt
#$ -e out/build-compilations_error.txt
#$ -m e

REPO=/projectnb/mcnet/kevin/coastal/coastal-crawler
cd "$REPO" || exit 1
: "${OUT:?OUT is required}"
: "${CONDITIONS:?CONDITIONS is required (source keys joined by +, or none)}"
module load python3/3.12.4

args=()
if [ "$CONDITIONS" != "none" ]; then
    IFS='+' read -ra srcs <<< "$CONDITIONS"
    for s in "${srcs[@]}"; do args+=(--conditions "$s"); done
fi
echo "build start $(date +%T): out=$OUT conditions=$CONDITIONS"
.venv/bin/python -I scripts/reference/reviews/build_compilations.py --out "$OUT" \
    --allow-factless ribeiro-mangrove "${args[@]}" data/reference/reviews/*/extracted
rc=$?
echo "build end $(date +%T) rc=$rc"
exit $rc
