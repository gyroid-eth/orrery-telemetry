#!/usr/bin/env bash
# Run from the telemetry checkout. Keep cockpit in a sibling checkout.
set -euo pipefail
telemetry=$(pwd -P)
cockpit=$(cd "${COCKPIT_ROOT:?}" && pwd -P)
work=${RUNNER_TEMP:?}/screen
mkdir -p "$work"
case "${1:?}" in
  cockpit) cd "$cockpit/bridge" ;;
  telemetry) ;;
  *) exit 2 ;;
esac
export PYTHONPATH="$telemetry/scripts:."
export ORRERY_TEST_TELEMETRY_ROOT="$telemetry" ORRERY_COCKPIT_CONTRACT_ROOT="$cockpit"
manifest="$work/$1.json"
python "$telemetry/scripts/ci_screen.py" > "$work/$1.files"
test -s "$work/$1.files"
suite=(python -m pytest --rootdir=. -q -p ci_screen "@$work/$1.files")
if [[ $2 == discover ]]; then
  unset ORRERY_CDP_URL ORRERY_TEST_CDP_URL ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT ORRERY_DEMO_BRIDGE_ROOT VISUAL_BRIDGE READ_PLAYER
  "${suite[@]}" -rs --screen-save="$manifest"
  python - "$manifest" "${3:?}" <<'PY'
from collections import Counter
import json, sys
rows = json.load(open(sys.argv[1]))
print(len(rows), "screen cases", dict(Counter(rows.values())))
if len(rows) < int(sys.argv[2]):
    sys.exit("Fewer browser cases than expected. Check skipped reasons and candidate files.")
PY
  exit
fi
export ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT="$cockpit/bridge" ORRERY_DEMO_BRIDGE_ROOT="$cockpit/bridge"
export VISUAL_BRIDGE="$cockpit/bridge" READ_PLAYER="$cockpit/bridge/conversation_pdf_speech.js"
export TMPDIR="$work/browser" ORRERY_TEST_CDP_TIMEOUT=60
# The approval screenshot case checks its output directory after CDP setup.
export ORRERY_SHOT_DIR="$work/shots"
mkdir -p "$TMPDIR" "$ORRERY_SHOT_DIR"
# Use software WebGL for mesh previews without rendering the entire UI in SwiftShader.
export SCREEN_CHROME="${ORRERY_TEST_BROWSER_BIN:-$(command -v google-chrome)}"
test -x "$SCREEN_CHROME"
export ORRERY_TEST_BROWSER_BIN="$work/chrome"
cat > "$ORRERY_TEST_BROWSER_BIN" <<'SH'
#!/bin/sh
exec "$SCREEN_CHROME" --use-gl=angle --use-angle=swiftshader-webgl "$@"
SH
chmod +x "$ORRERY_TEST_BROWSER_BIN"
browser="$cockpit/scripts/test-browser.sh"
binding=$("$browser" start)
trap '"$browser" stop' EXIT
export "$binding"
export ORRERY_CDP_URL="${ORRERY_TEST_CDP_URL:?}"
"${suite[@]}" --screen-from="$manifest" --screen-part="$2" --durations=10 --tb=short -rs
