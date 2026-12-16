#!/bin/bash -l
#
# CPU-only SGE job: re-run every compilation's extract.py (raw files -> parquet
# in data/reference/reviews/<name>/extracted/). Needed after the attribute
# declarations in compilation_vocab.py change, because read_extracted refuses
# stale group / type_id columns. Does not rebuild compilations.duckdb; do that
# afterwards with build_compilations.py.
#
# Submit:  qsub -P mcnet scripts/reference/reviews/extract_all_job.sh
#          qsub -P mcnet -v ONLY="shao-nfix smithsonian-coastal-carbon" scripts/reference/reviews/extract_all_job.sh   (subset)
# A failing extract does not stop the rest; the job exits non-zero if any failed.
#
#$ -N extract-all-compilations
#$ -l h_rt=04:00:00
#$ -pe omp 4
#$ -j n
#$ -o out/extract-all-compilations_out.txt
#$ -e out/extract-all-compilations_error.txt
#$ -m e

REPO=/projectnb/mcnet/kevin/coastal/coastal-crawler
ACCESS_DATE=2026-11-15
PG_RESTORE=/share/pkg.8/postgresql/18.1/install/bin/pg_restore   # v10 system pg_restore cannot read the MOSAIC dump
LOG_DIR=$REPO/out/extract-all-compilations
cd "$REPO" || exit 1
module load python3/3.12.4
mkdir -p "$LOG_DIR"

failed=()
run() {  # run <name> [extra args]
    local n=$1; shift
    if [ -n "${ONLY:-}" ] && [[ " $ONLY " != *" $n "* ]]; then return; fi
    echo "== $n start $(date +%T)"
    uv run --quiet --with duckdb --with openpyxl --with python-docx python -I \
        "scripts/reference/reviews/$n/extract.py" --access-date "$ACCESS_DATE" "$@" > "$LOG_DIR/$n.log" 2>&1
    local rc=$?
    echo "== $n rc=$rc $(date +%T)"
    [ $rc -eq 0 ] || failed+=("$n")
}

for n in boynton-flux chang-denitrification cloern-phytoplankton davis-calcification \
         francesco-phytoplankton fulweiler-nfix jorgensen-oxygen mouw-carbon \
         pessarrodona-seaweed ray-oyster ribeiro-mangrove rosentreter-ghg shao-nfix \
         stratma-bio stratma-scoc tang-nitrification usgs-wetlands; do
    run "$n"
done
run foster-seagrass --sum-rel-tol 0.001 --sum-abs-tol 0.001
run strydom-seagrass --sum-rel-tol 0.001 --sum-abs-tol 0.001
run paradis-mosaic --pg-restore "$PG_RESTORE" --min-subtidal-depth-m 1
run smithsonian-coastal-carbon --max-dry-bulk-density 3.0

if [ ${#failed[@]} -gt 0 ]; then
    echo "FAILED: ${failed[*]}"
    exit 1
fi
echo "ALL REQUESTED EXTRACTS OK"
