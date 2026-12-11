#!/usr/bin/env bash
# Build the web map from outputs/ and serve it locally.
#
#   scripts/run_web_app.sh [--port PORT] [--rebuild | --no-build]
#
# Run inside the pixi environment (pixi run web), or anywhere the package is
# installed and tippecanoe is on the PATH.  The first build downloads the Natural
# England site boundaries into work/ (cached afterwards) and takes several
# minutes; later runs reuse _site/ unless --rebuild is given or outputs/ changed.
#
# On Posit Workbench, open the port through the session's proxy: in VS Code or
# Positron sessions use the Ports panel; in RStudio sessions run
#   rstudioapi::translateLocalUrl("http://localhost:PORT", absolute = TRUE)
# and open the URL it returns.  The app uses relative URLs, so it works under the
# proxy's path prefix.
set -euo pipefail

PORT=8000
MODE=auto
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --rebuild) MODE=rebuild; shift ;;
    --no-build) MODE=none; shift ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SITE="$ROOT/_site"
WORK="$ROOT/work"
cd "$ROOT"

needs_build() {
  [[ ! -f "$SITE/data/index.json" ]] && return 0
  # rebuild if any output layer or web file is newer than the last build
  [[ -n "$(find outputs web -newer "$SITE/data/index.json" -type f -print -quit)" ]]
}

if [[ "$MODE" == rebuild ]] || { [[ "$MODE" == auto ]] && needs_build; }; then
  command -v tippecanoe >/dev/null || { echo "tippecanoe not found: run this with 'pixi run web'" >&2; exit 1; }
  echo "Building the web map into $SITE ..."
  bash web/build_site.sh "$SITE" "$WORK"
elif [[ ! -f "$SITE/index.html" ]]; then
  echo "No site in $SITE yet: run without --no-build first" >&2
  exit 1
fi

echo
echo "Serving $SITE at http://localhost:$PORT  (Ctrl+C to stop)"
echo "On Posit Workbench, open port $PORT through the session proxy (see the top of this script)."
exec python -m http.server "$PORT" --bind 127.0.0.1 --directory "$SITE"
