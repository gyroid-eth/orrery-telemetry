#!/usr/bin/env bash
# Shared launchd observation helpers.
#
# bootout can return before the job leaves the domain. Poll the service in
# its explicit domain so a caller can wait before bootstrapping a replacement.
# Source this file from Bash 3.2 or later.

AGENTSTACK_LAUNCHD_UNLOADED=0
AGENTSTACK_LAUNCHD_TIMEOUT=1
AGENTSTACK_LAUNCHD_UNOBSERVABLE=2

AGENTSTACK_LAUNCHD_POLL_INTERVAL="${AGENTSTACK_LAUNCHD_POLL_INTERVAL:-0.1}"

_agentstack_launchd_individual_absence() {
  local stderr="$1" expected="$2" line
  while IFS= read -r line; do
    [ "$line" = "$expected" ] && return 0
  done <<< "$stderr"
  return 1
}

# agentstack_wait_launchd_unloaded <domain> <label> [timeout_sec=30]
#
# 0  UNLOADED      two consecutive service lookups report this exact service
#                  missing from this domain (exit 113).
# 1  TIMEOUT       the service was still registered at the deadline.
# 2  UNOBSERVABLE  the domain disappeared (112), the diagnostic did not match,
#                  or launchctl returned another error.
agentstack_wait_launchd_unloaded() {
  local domain="${1:-}" label="${2:-}" timeout="${3:-30}"
  local interval="$AGENTSTACK_LAUNCHD_POLL_INTERVAL"
  local target_domain domain_id expected deadline status stderr absent=0

  [[ -n "$label" && "$label" != */* && "$label" != *[[:space:]]* ]] || \
    return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
  case "$domain" in
    gui/*) target_domain="user gui"; domain_id="${domain#gui/}" ;;
    user/*) target_domain=uid; domain_id="${domain#user/}" ;;
    pid/*) target_domain=pid; domain_id="${domain#pid/}" ;;
    system) target_domain=system; domain_id="" ;;
    *) return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE" ;;
  esac
  if [ "$domain" != system ]; then
    [[ "$domain_id" =~ ^[0-9]+$ ]] || return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
    target_domain="$target_domain: $domain_id"
  fi
  expected="Could not find service \"$label\" in domain for $target_domain"
  [[ "$timeout" =~ ^[0-9]+$ ]] || timeout=30
  deadline=$((SECONDS + 10#$timeout))

  while :; do
    status=0
    stderr="$(LC_ALL=C launchctl print "$domain/$label" 2>&1 >/dev/null)" || status=$?
    case "$status" in
      0) absent=0 ;;
      113)
        _agentstack_launchd_individual_absence "$stderr" "$expected" || \
          return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
        if (( absent )); then
          return "$AGENTSTACK_LAUNCHD_UNLOADED"
        fi
        # Check the service again before accepting absence. A disappearing
        # domain or a reappearing service changes the result.
        absent=1
        continue
        ;;
      *) return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE" ;;
    esac
    if (( SECONDS >= deadline )); then
      return "$AGENTSTACK_LAUNCHD_TIMEOUT"
    fi
    sleep "$interval"
  done
}
