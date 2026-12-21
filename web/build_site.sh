#!/usr/bin/env bash
# Assemble the static web map into a directory (default: _site).
#   web/build_site.sh [DEST] [WORKDIR]
# Needs: the package installed (pip install -e .) and tippecanoe on the PATH.
set -euo pipefail
DEST=${1:-_site}
WORK=${2:-work}
ROOT=$(cd "$(dirname "$0")/.." && pwd)

rm -rf "$DEST"
mkdir -p "$DEST/downloads"
cp "$ROOT"/outputs/*.parquet "$ROOT/outputs/LICENCE.md" "$DEST/downloads/"
# GeoPackages are not committed (too large for git); make zipped copies from the GeoParquet files.
python -m protected_area_watersheds.publish gpkg --zip --outdir "$ROOT/outputs" --dest "$DEST/downloads"
# Wales and Scotland: outputs/<country>/, downloaded as <country>_<designation>_watersheds.*
for C in wales scotland; do
  [ -d "$ROOT/outputs/$C" ] || continue
  for F in "$ROOT/outputs/$C"/*_watersheds.parquet; do cp "$F" "$DEST/downloads/${C}_$(basename "$F")"; done
  python -m protected_area_watersheds.publish gpkg --zip --outdir "$ROOT/outputs/$C" --dest "$DEST/downloads" \
    --prefix "${C}_"
done
python "$ROOT/web/build_data.py" --outputs "$ROOT/outputs" --workdir "$WORK" --dest "$DEST/data" \
  --downloads "$DEST/downloads"
cp "$ROOT/web/index.html" "$ROOT/web/app.js" "$ROOT/web/style.css" "$DEST/"
cp -r "$ROOT/web/vendor" "$DEST/"
touch "$DEST/.nojekyll"
echo "Site assembled in $DEST"
