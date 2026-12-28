#!/usr/bin/env bash
# Run from telemetry, with a sibling cockpit checkout.
set -euo pipefail
telemetry=$(pwd -P)
cockpit=$(cd "${COCKPIT_ROOT:?}" && pwd -P)
work=${RUNNER_TEMP:?}/screen
mkdir -p "$work/shots"
case "$1" in
  cockpit) cd "$cockpit/bridge" ;;
  telemetry) ;;
  *) exit 2 ;;
esac
export PYTHONPATH=. ORRERY_TEST_TELEMETRY_ROOT="$telemetry" ORRERY_COCKPIT_CONTRACT_ROOT="$cockpit"
export ORRERY_TELEMETRY_DIR="$telemetry" ORRERY_TELEMETRY_ROOT="$telemetry"
export ORRERY_TELEMETRY_NETWORK_CORE="$telemetry/dashboard/network_core.js"
export ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT="$cockpit/bridge" ORRERY_DEMO_BRIDGE_ROOT="$cockpit/bridge"
export VISUAL_BRIDGE="$cockpit/bridge" READ_PLAYER="$cockpit/bridge/conversation_pdf_speech.js"
# Both requirement sets are installed in this interpreter.
COCKPIT_PYTHON="$(command -v python)"; export COCKPIT_PYTHON
export ORRERY_TEST_WEBKIT=1 AGENTSTACK_THEME_BROWSER=1 ORRERY_TEST_CDP_TIMEOUT=60
export ORRERY_SHOT_DIR="$work/shots" ORRERY_PEER_SHOTS="$work/shots"
export ORRERY_HEAD_SHOTS="$work/shots" ORRERY_LIGHTBOX_SHOTS="$work/shots"
if [[ $2 != collect ]]; then
  export TMPDIR="$work"
  # Software WebGL only. Rendering the entire UI in SwiftShader delays Reader layout.
  export SCREEN_CHROME="${ORRERY_TEST_BROWSER_BIN:-$(command -v google-chrome)}"
  test -x "$SCREEN_CHROME"
  export ORRERY_TEST_BROWSER_BIN="$work/chrome"
  printf '%s\n' '#!/bin/sh' 'exec "$SCREEN_CHROME" --use-gl=angle --use-angle=swiftshader-webgl "$@"' > "$work/chrome"
  chmod +x "$work/chrome"
  browser="$cockpit/scripts/test-browser.sh"
  binding=$("$browser" start)
  trap '"$browser" stop' EXIT
  export "$binding"
  export ORRERY_CDP_URL="${ORRERY_TEST_CDP_URL:?}"
fi
python "$telemetry/scripts/ci_screen.py" "$1" "$work/$1.json" "$2"
