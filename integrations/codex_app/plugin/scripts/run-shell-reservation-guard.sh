#!/bin/bash
# The shell guard applies only to managed Codex CLI launches.
if [[ "${AGENTSTACK_CODEX_APP_RUNTIME_DIR+x}" == x && -z "${AGENTSTACK_FRESH_LAUNCH_ID:-}" ]]; then
  exit 0
fi
if [[ -z "${AGENTSTACK_CODEX_LAUNCH_BINDING:-}" && -z "${AGENTSTACK_FRESH_LAUNCH_ID:-}" \
      && "${AGENTSTACK_FRESH_PYTHON+x}" != x \
      && -z "${AGENTSTACK_CLIENT_CONFIG:-}" && "${AGENTSTACK_PROTECTION_CONTEXT:-}" != workspace-v1 ]]; then
  exit 0
fi

CORE_HOME="${AGENTSTACK_FRESH_WRAPPER_ROOT:-${AGENTSTACK_HOME:-$HOME/.agentstack}}"
if [[ ! -f "$CORE_HOME/hooks/codex_shell_targets.py" ]]; then
  printf '%s\n' '{"systemMessage":"Codex shell reservation guard is unavailable. Refresh the core installation and plugin, then review /hooks."}'
  exit 0
fi
RUNNER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run-reservation-guard.sh"
if /bin/bash "$RUNNER"; then
  exit 0
fi
exit 2
