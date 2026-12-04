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
python "$ROOT/web/build_data.py" --outputs "$ROOT/outputs" --workdir "$WORK" --dest "$DEST/data"
cp "$ROOT/web/index.html" "$ROOT/web/app.js" "$ROOT/web/style.css" "$DEST/"
cp -r "$ROOT/web/vendor" "$DEST/"
cp "$ROOT"/outputs/*.parquet "$ROOT"/outputs/*.gpkg "$ROOT/outputs/LICENCE.md" "$DEST/downloads/"
touch "$DEST/.nojekyll"
echo "Site assembled in $DEST"
