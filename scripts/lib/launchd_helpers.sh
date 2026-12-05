#!/usr/bin/env bash
# Shared launchd observation helpers.
#
# A bare `launchctl list` says nothing about *which* domain the question was
# asked in, and `bootout` returns before the job has actually left the domain.
# Calling `bootstrap` in that window is what produced EIO and sent callers into
# an unsupervised `nohup` fallback (measured on macOS, 2026-12-05).  Observe the
# explicit GUI domain instead: a job is only "unloaded" when the domain is
# reachable, its service list is structurally complete and does not contain the
# label, and addressing the individual label says it does not exist.
#
# Source this file; it only defines functions and constants.  It is compatible
# with the /bin/bash 3.2 that ships with macOS.

# Return values from agentstack_wait_launchd_unloaded().
AGENTSTACK_LAUNCHD_UNLOADED=0
AGENTSTACK_LAUNCHD_TIMEOUT=1
AGENTSTACK_LAUNCHD_UNOBSERVABLE=2

# How long to sleep between observations.  Kept as an override so tests can
# poll quickly without changing the function's timeout contract.
AGENTSTACK_LAUNCHD_POLL_INTERVAL="${AGENTSTACK_LAUNCHD_POLL_INTERVAL:-0.1}"

# Classify a `launchctl print <domain>` listing.
#
# Exit 0: the listing is structurally complete and the label is absent.
# Exit 1: structurally complete and the label is present.
# Exit 2: unparseable/truncated/unknown structure, or no service block.
#
# The whole listing is read to EOF on purpose: exiting early would give the
# producer SIGPIPE under `set -o pipefail`, which used to turn a large but
# perfectly valid domain listing into UNOBSERVABLE.
_agentstack_launchd_listing_state() {
  local domain="$1" label="$2" listing="$3"
  AGENTSTACK_LAUNCHD_LOOKUP_LABEL="$label" awk -v domain="$domain" '
    function complete_label(value) {
      return value != "" && !index(value, "...") && !index(value, "…")
    }
    BEGIN {
      label = ENVIRON["AGENTSTACK_LAUNCHD_LOOKUP_LABEL"]
      header = 0
      services = 0
      services_closed = 0
      depth = 0
      found = 0
      bad = 0
    }
    {
      line = $0
      sub(/[[:space:]]+$/, "", line)
      if (line == "") next
      if (!header) {
        if (line == domain " = {") {
          header = 1
          depth = 1
          next
        }
        bad = 1
        next
      }
      if (depth == 0) {
        bad = 1
        next
      }

      opens = gsub(/\{/, "{", line)
      closes = gsub(/\}/, "}", line)

      if (depth == 1) {
        if (line ~ /^[[:space:]]*\}$/) {
          depth = 0
          next
        }
        # Top level of the domain object.  Look for the services block, then
        # keep tracking other top-level entries only through brace depth.
        if (line ~ /^[[:space:]]*services = \{[[:space:]]*$/) {
          if (services) { bad = 1 }
          services = 1
          depth += opens - closes
          if (depth < 2) { bad = 1; depth = 2 }
          next
        }
        depth += opens - closes
        if (depth < 1) bad = 1
        next
      }

      if (services && !services_closed && depth == 2) {
        # Direct entries of the services block.
        if (line ~ /^[[:space:]]*\}[[:space:]]*$/) {
          depth += opens - closes
          services_closed = 1
          next
        }
        if (line ~ /^[[:space:]]*"/) {
          if (match(line, /^[[:space:]]*"[^"]+"/)) {
            quoted = substr(line, RSTART, RLENGTH)
            sub(/^[[:space:]]*"/, "", quoted)
            sub(/"$/, "", quoted)
            if (!complete_label(quoted)) bad = 1
            else if (("" quoted) == ("" label)) found = 1
          } else {
            bad = 1
          }
          depth += opens - closes
          if (depth < 2) { bad = 1; depth = 2 }
          next
        }
        # Classic form: "<pid>\t<status>\t<label>". macOS can put a
        # symbolic status such as (pe) in the middle column.
        entry = line
        sub(/^[[:space:]]+/, "", entry)
        sub(/[[:space:]]+$/, "", entry)
        count = split(entry, fields, /[[:space:]]+/)
        if (count == 3 && fields[1] ~ /^([0-9]+|-)$/ && !opens && !closes &&
            fields[2] ~ /^(-|-?[0-9]+|\([A-Za-z0-9,._+-]+\))$/ &&
            complete_label(fields[3]) && !index(fields[3], "\"")) {
          if (("" fields[3]) == ("" label)) found = 1
          next
        }
        # A bare token (for example "...") is not a real service line.
        bad = 1
        next
      }

      # Nested object body (a service entry, or any other structure).
      depth += opens - closes
      if (services && !services_closed && depth < 2) { bad = 1; depth = 2 }
      if (depth < 1) bad = 1
    }
    END {
      if (!header || !services || !services_closed || depth != 0 || bad) exit 2
      if (found) exit 1
      exit 0
    }
  ' <<< "$listing"
}

# Does a failed `launchctl print <domain>/<label>` prove the job is absent?
# "Could not find service" is the documented not-found answer (exit 113 on
# current macOS); a permissions or manager error is not absence.
_agentstack_launchd_individual_absence() {
  local status="$1" output="$2" label="$3" domain="$4"
  [[ "$status" -ne 0 ]] || return 1
  grep -Eiq \
    'could not find (the )?service|no such process|service not found|could not find specified service' \
    <<< "$output" || return 1
  # A generic "No such process" says nothing about this label.  Extract the
  # *subject* of the absence sentence and compare it exactly: a diagnosis that
  # mentions our label somewhere else (for example "org.example.job+helper" as
  # the subject and our label in the domain description) must not count.
  local subjects subject
  subjects="$(sed -n 's/.*[Cc]ould not find [^"]*service[[:space:]]*"\([^"]*\)".*/\1/p' <<< "$output")"
  if [[ -z "$subjects" ]]; then
    subjects="$(sed -n 's/.*[Cc]ould not find [^"]*service[[:space:]]*\([^[:space:]]*\).*/\1/p' <<< "$output")"
  fi
  while IFS= read -r subject; do
    [[ -n "$subject" ]] || continue
    if [[ "$subject" == "$label" || "$subject" == "$domain/$label" ]]; then
      return 0
    fi
  done <<< "$subjects"
  return 1
}

# agentstack_wait_launchd_unloaded <domain> <label> [timeout_sec=30]
#
# 0  UNLOADED      domain reachable, service list structurally complete and
#                  without the label, individual label lookup confirms absence.
# 1  TIMEOUT       the label was still loaded when the deadline passed.
# 2  UNOBSERVABLE  the domain was unreachable or vanished, the listing was
#                  truncated/malformed, or a lookup failed for a reason other
#                  than a confirmed absence.  Callers must not treat this as
#                  success.
agentstack_wait_launchd_unloaded() {
  local domain="${1:-}"
  local label="${2:-}"
  local timeout="${3:-30}"
  local interval="${AGENTSTACK_LAUNCHD_POLL_INTERVAL:-0.1}"
  local deadline
  local domain_output="" domain_status=0
  local individual_output="" individual_status=0
  local listing_state listing_status

  [[ -n "$domain" && -n "$label" ]] || return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
  case "$domain" in
    gui/*|user/*|system/*|pid/*) ;;
    *) return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE" ;;
  esac
  [[ "$label" != */* && "$label" != *[[:space:]]* ]] || \
    return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
  [[ "$timeout" =~ ^[0-9]+$ ]] || timeout=30

  deadline=$((SECONDS + timeout))
  while :; do
    # Every observation resets both status and output.  Re-declaring `local`
    # inside the loop does not discard a previous assignment on Bash 3.2, and
    # reusing a stale 113 would let a loaded job look unloaded.
    domain_status=0
    individual_status=0
    domain_output=""
    individual_output=""

    domain_output="$(launchctl print "$domain" 2>&1)" || domain_status=$?
    if [[ "$domain_status" -ne 0 ]]; then
      return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
    fi

    listing_status=0
    _agentstack_launchd_listing_state "$domain" "$label" "$domain_output" || \
      listing_status=$?
    case "$listing_status" in
      1) : ;; # label present; fall through to the deadline check
      0)
        # The list says absent.  Confirm through the individual lookup, then
        # re-observe the domain: it can disappear between the two calls, and a
        # "not found" from a vanished domain is not proof of an unloaded job.
        individual_output="$(launchctl print "$domain/$label" 2>&1)" || \
          individual_status=$?
        if [[ "$individual_status" -eq 0 ]]; then
          : # still loaded; fall through to the deadline check
        elif _agentstack_launchd_individual_absence \
            "$individual_status" "$individual_output" "$label" "$domain"; then
          domain_status=0
          domain_output=""
          domain_output="$(launchctl print "$domain" 2>&1)" || domain_status=$?
          if [[ "$domain_status" -ne 0 ]]; then
            return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
          fi
          listing_status=0
          _agentstack_launchd_listing_state "$domain" "$label" "$domain_output" || \
            listing_status=$?
          case "$listing_status" in
            0) return "$AGENTSTACK_LAUNCHD_UNLOADED" ;;
            1) : ;; # reappeared; keep waiting or time out
            *) return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE" ;;
          esac
        else
          # A lookup failure that is not a confirmed absence (permission,
          # manager error, malformed answer) proves nothing.
          return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE"
        fi
        ;;
      *) return "$AGENTSTACK_LAUNCHD_UNOBSERVABLE" ;;
    esac

    if (( SECONDS >= deadline )); then
      return "$AGENTSTACK_LAUNCHD_TIMEOUT"
    fi
    sleep "$interval"
  done
}
