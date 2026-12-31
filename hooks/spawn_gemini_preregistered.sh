#!/usr/bin/env bash

# Dashboard adapter for a Gemini child that ORRERY Mail already registered.
# Accepts the same pre-registered contract used by dashboard/server.py, then
# launches Antigravity in an isolated worktree.
set -euo pipefail

PROG="spawn_gemini_preregistered.sh"
HOOKS_DIR="${AGENTSTACK_HOOKS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
EGO_LAUNCH_ENV_HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/ego_launch_environment.sh"
. "$EGO_LAUNCH_ENV_HELPER" || exit 1
ags_ego_launch_environment interop
AGENTSTACK_HOME_DIR="${AGENTSTACK_HOME:-$(cd "$HOOKS_DIR/.." && pwd)}"
# Use this launcher version's workspace policy even when cleanup hooks differ.
PROJECT_CONTEXT_HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/project-context.sh"
[[ -f "$PROJECT_CONTEXT_HELPER" ]] || PROJECT_CONTEXT_HELPER="$HOOKS_DIR/project-context.sh"
. "$PROJECT_CONTEXT_HELPER" || { echo "$PROG: workspace context helper is unavailable" >&2; exit 1; }
CHILD_SANDBOX="$(agentstack_resolve_setting AGENTSTACK_CHILD_SANDBOX \
  "${AGENTSTACK_CHILD_SANDBOX:-}" off "$AGENTSTACK_HOME_DIR/env.sh")"
PROJECT_KEY="${AGENTSTACK_PROJECT_KEY:-${PROJECT_KEY:-}}"
MCP_URL="${AGENTSTACK_MCP_URL:-http://127.0.0.1:18765/mcp}"
MAIL_ENV="${AGENTSTACK_MAIL_ENV:-$HOME/.agentstack/mail/.env}"
HTTP_BEARER_MODE="${AGENTSTACK_MAIL_HTTP_BEARER_MODE:-auto}"
RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
MANAGED_FILE="${AGENTSTACK_MANAGED_AGENTS_FILE:-$RUNTIME_DIR/managed_agents.txt}"
PYTHON_BIN="${AGENTSTACK_PYTHON:-python3}"
GEMINI_BIN="${AGENTSTACK_GEMINI_BIN:-agy}"
EFFORT="${AGENTSTACK_GEMINI_EFFORT:-high}"
RESOURCES="${AGENTSTACK_GEMINI_RESOURCES:-}"
TASK_FILE="${AGENTSTACK_GEMINI_TASK_FILE:-}"
PRINT_TIMEOUT="${AGENTSTACK_GEMINI_PRINT_TIMEOUT:-30m}"
RESOURCE_TTL="${AGENTSTACK_GEMINI_RESOURCE_TTL:-14400}"
WORKTREE_ROOT="${AGENTSTACK_WORKTREE_ROOT:-${AGENTSTACK_HOME_DIR:-$HOME/.agentstack}/worktrees}"
WORKTREE_BASE_REV=""
USE_WORKTREE=""
STANDALONE=false
ACCESS_FLAG=""
CHILD_NAME=""
CHILD_TOKEN_FILE=""
MODEL="${AGENTSTACK_GEMINI_MODEL:-gemini-4-neon-high}"
WORK_DIR=""

MAIL_HELPER="$AGENTSTACK_HOME_DIR/bin/agentstack-gemini-child-mail"
STREAM_HELPER="$AGENTSTACK_HOME_DIR/bin/agentstack-gemini-stream"
MCP_WRAPPER="$AGENTSTACK_HOME_DIR/bin/agentstack-gemini-mcp"
GEMINI_TOOLS=()
CLEANUP_HELPER="$HOOKS_DIR/cleanup-child-agent.sh"
INTERACTIVE=0
case "$(uname -s)" in Darwin|Linux) INTERACTIVE=1 ;; esac
INTERACTIVE_HELPER="$HOOKS_DIR/gemini_interactive.py"

usage() {
  cat >&2 <<'EOF'
Usage: spawn_gemini_preregistered.sh --pre-registered NAME --child-token-file FILE \
  [--standalone] [--worktree|--no-worktree] [--worktree-base REV] [--tools SPEC] --model MODEL [TASK_SHORT] [WORKDIR]
EOF
}

while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --pre-registered) CHILD_NAME="${2:-}"; shift 2 ;;
    --child-token-file|--token-file) CHILD_TOKEN_FILE="${2:-}"; shift 2 ;;
    --tools)
      [[ $# -ge 2 ]] || { usage; exit 2; }
      GEMINI_TOOLS+=(--tools "$2"); shift 2 ;;
    --model) MODEL="${2:-}"; shift 2 ;;
    --worktree) USE_WORKTREE=true; shift ;;
    --no-worktree) USE_WORKTREE=false; shift ;;
    --worktree-base) WORKTREE_BASE_REV="${2:-}"; shift 2 ;;
    --standalone) STANDALONE=true; shift ;;
    --full-access) ACCESS_FLAG=--full-access; shift ;;
    *) echo "$PROG: unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

TASK_SHORT="${1:-}"
WORK_DIR="${2:-$PWD}"
[[ -n "$CHILD_NAME" ]] || { usage; exit 2; }
[[ -n "$CHILD_TOKEN_FILE" && -s "$CHILD_TOKEN_FILE" ]] || { echo "$PROG: child token file is required" >&2; exit 2; }
[[ -n "$PROJECT_KEY" ]] || { echo "$PROG: AGENTSTACK_PROJECT_KEY is required" >&2; exit 2; }
if [[ "$STANDALONE" == true ]]; then
  [[ "$INTERACTIVE" == 1 ]] || { echo "$PROG: standalone Antigravity requires macOS or Linux" >&2; exit 2; }
  [[ -z "$RESOURCES" ]] || { echo "$PROG: declared resources require a parent" >&2; exit 2; }
  GEMINI_STANDALONE_SANDBOX="$(agentstack_resolve_setting AGENTSTACK_GEMINI_STANDALONE_SANDBOX \
    "${AGENTSTACK_GEMINI_STANDALONE_SANDBOX:-}" "" "$AGENTSTACK_HOME_DIR/env.sh")"
  if [[ -n "$ACCESS_FLAG" ]]; then
    CHILD_SANDBOX=off
    GEMINI_STANDALONE_SANDBOX=off
  fi
  export PARENT_AGENT=""
  USE_WORKTREE="${USE_WORKTREE:-false}"
else
  [[ -z "$ACCESS_FLAG" ]] || { echo "$PROG: --full-access requires standalone" >&2; exit 2; }
  [[ -n "${PARENT_AGENT:-}" ]] || { echo "$PROG: PARENT_AGENT is required" >&2; exit 2; }
  [[ -n "$RESOURCES" || -n "${AGENTSTACK_GEMINI_SWITCH:-}" ]] || { echo "$PROG: Gemini dashboard launch requires declared resources" >&2; exit 2; }
  USE_WORKTREE="${USE_WORKTREE:-true}"
  if [[ "$USE_WORKTREE" == false && "$INTERACTIVE" != 1 ]]; then
    echo "$PROG: Antigravity without a worktree requires macOS or Linux" >&2
    exit 2
  fi
fi
if [[ "$USE_WORKTREE" == false && -n "$WORKTREE_BASE_REV" ]]; then
  echo "$PROG: --worktree-base requires a worktree" >&2
  exit 2
fi
[[ -n "$TASK_FILE" && -s "$TASK_FILE" ]] || { echo "$PROG: full task handoff file is missing" >&2; exit 2; }
[[ -d "$WORK_DIR" ]] || { echo "$PROG: workdir does not exist: $WORK_DIR" >&2; exit 2; }
case "$MODEL" in gemini-pro-orchestrator|gemini-pro-orchestrator-*) EFFORT="" ;; esac
_ags_effort_ok() {
  local LC_ALL=C
  local re='^[a-z][a-z0-9_-]{0,31}$'
  [[ "$1" =~ $re ]]
}
if [[ -n "$EFFORT" ]] && ! _ags_effort_ok "$EFFORT"; then
  echo "$PROG: invalid effort: $EFFORT" >&2
  exit 2
fi
EFFORT_OPTION=""
if [[ -n "$EFFORT" ]]; then
  EFFORT_OPTION="--effort $(printf '%q' "$EFFORT")"
fi
INTEROP_MODE=""
selection=""
if [[ ${#GEMINI_TOOLS[@]} -gt 0 ]]; then
  interactive_options=()
  [[ "$INTERACTIVE" != 1 ]] || interactive_options=(--gemini-interactive)
  selection="$("$PYTHON_BIN" "$HOOKS_DIR/child_tools.py" parse --provider gemini \
    ${interactive_options[@]+"${interactive_options[@]}"} "${GEMINI_TOOLS[@]}")" || exit 2
  if [[ "$INTERACTIVE" == 1 ]]; then
    INTEROP_MODE="$(ags_ego_interop_mode "$selection")"
  fi
fi

command -v tmux >/dev/null 2>&1 || { echo "$PROG: tmux not found" >&2; exit 1; }
command -v "$GEMINI_BIN" >/dev/null 2>&1 || { echo "$PROG: Antigravity CLI (agy) not found on PATH. See https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md" >&2; exit 1; }
command -v "$PYTHON_BIN" >/dev/null 2>&1 || [[ -x "$PYTHON_BIN" ]] || { echo "$PROG: selected Python is unavailable" >&2; exit 1; }
[[ -x "$MAIL_HELPER" && -x "$STREAM_HELPER" && -x "$MCP_WRAPPER" ]] || { echo "$PROG: Gemini provider helpers are not installed" >&2; exit 1; }

# Defend the resource boundary independently of the Dashboard. Without ROOT,
# check declaration syntax and print the canonical form; with ROOT, also
# reject any existing symlink component, at any depth of any path a resource
# covers, that resolves outside ROOT.
validate_resources() {
  "$PYTHON_BIN" - "$RESOURCES" "${1:-}" "$USE_WORKTREE" <<'PY'
import fnmatch, os, re, sys, unicodedata
raw, root, worktree = sys.argv[1:4]
root_label = "worktree" if worktree == "true" else "workspace"
def fail(message):
    sys.stderr.write("spawn_gemini_preregistered.sh: " + message + "\n")
    raise SystemExit(2)
if re.search(r"[\x00-\x1f\x7f]", raw):
    fail("resource contains a control character")
canonical = []
for item in (value.strip() for value in raw.split(",")):
    if not item:
        continue
    if item.startswith(("~", "/", "-")) or "\\" in item:
        fail("unsafe resource declaration: " + item)
    parts = [part for part in item.split("/") if part not in ("", ".")]
    # ./-rf normalizes to -rf, so check the form that is handed on as well.
    if (not parts or parts[0].startswith("-") or ".." in parts
            or any(part.lower() == ".git" for part in parts)):
        fail("unsafe resource declaration: " + item)
    value = "/".join(parts)
    if value not in canonical:
        canonical.append(value)
if not canonical:
    fail("Gemini dashboard launch requires declared resources")
if root:
    base = os.path.realpath(root)
    budget = [200000]
    def inside(path):
        return path == base or path.startswith(base.rstrip(os.sep) + os.sep)
    def names_git(path):
        return inside(path) and any(
            part.casefold() == ".git" for part in os.path.relpath(path, base).split(os.sep))
    # Resolve one hop at a time and classify every location visited inside the
    # worktree, so src/meta -> ../.git is metadata whether .git is a directory,
    # a gitdir file, or a symlink to a differently named store.
    def reaches_git(start, names):
        current, pending, hops = start, list(reversed(names)), 0
        while pending and hops <= 40:
            name = pending.pop()
            if name in ("", "."):
                continue
            if name == "..":
                current = os.path.dirname(current)
                continue
            candidate = os.path.join(current, name)
            if names_git(candidate):
                return True
            try:
                target = os.readlink(candidate)
            except OSError:
                current = candidate
                continue
            hops += 1
            if target.startswith("/"):
                current = "/"
            pending.extend(reversed(target.split("/")))
        return names_git(os.path.realpath(os.path.join(start, *names)))
    def closure(pattern, positions):
        closed, stack = set(), list(positions)
        while stack:
            index = stack.pop()
            if index not in closed:
                closed.add(index)
                if index < len(pattern) and pattern[index] == "**":
                    stack.append(index + 1)
        return frozenset((len(pattern),)) if len(pattern) in closed else frozenset(closed)
    # Default APFS equates case variants (with full folding) and normalization
    # forms, so SR? opens src and .GI? opens .git. A component also matches
    # after casefolding both sides, or through folded(), which compares the
    # canonical caseless forms: a positive ASCII class folds to lowercase
    # members; ? and any other class widen to one or more characters, since
    # one character can fold to several and [!s] excludes only one case; and
    # combining marks at a literal edge next to such a wildcard can be
    # reordered across it, so the wildcard absorbs them. Folding only adds
    # matches and reads names alone, so case-sensitive roots get the same answer.
    def fold(text):
        return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())
    def trim(text, start, end):
        while start and text and unicodedata.combining(text[0]):
            text = text[1:]
        while end and text and unicodedata.combining(text[-1]):
            text = text[:-1]
        return text
    folded_cache = {}
    def folded(part):
        if part in folded_cache:
            return folded_cache[part]
        tokens, index = [], 0
        while index < len(part):
            char = part[index]
            index += 1
            if char == "[":
                end = index + (part[index:index + 1] == "!")
                end = part.find("]", end + (part[end:end + 1] == "]"))
                if end >= 0:
                    token, index = part[index - 1:end + 1], end + 1
                    # fnmatch decides negation: [a-[!.] drops its empty range to [!.].
                    if token.isascii() and not fnmatch.fnmatchcase("\u0100", token):
                        members = sorted({chr(code).lower() for code in range(128)
                                          if fnmatch.fnmatchcase(chr(code), token)})
                        tokens.append(("class", "[" + "".join(map(re.escape, members)) + "]"
                                       if members else "(?!)"))
                    else:
                        tokens.append(("wild", ".+"))
                    continue
            if char in "*?":
                tokens.append(("wild", ".*" if char == "*" else ".+"))
            elif tokens and tokens[-1][0] == "literal":
                tokens[-1] = ("literal", tokens[-1][1] + char)
            else:
                tokens.append(("literal", char))
        regex = []
        for position, (kind, value) in enumerate(tokens):
            if kind == "literal":
                start = position > 0 and tokens[position - 1][0] == "wild"
                end = position + 1 < len(tokens) and tokens[position + 1][0] == "wild"
                value = trim(unicodedata.normalize("NFD", value), start, end)
                value = re.escape(trim(fold(value), start, end))
            regex.append(value)
        folded_cache[part] = re.compile("".join(regex), re.S)
        return folded_cache[part]
    def matches(name, part):
        try:
            return (fnmatch.fnmatchcase(name, part)
                    or fnmatch.fnmatchcase(name.casefold(), part.casefold())
                    or folded(part).fullmatch(fold(name)) is not None)
        except re.error:
            # Some interpreters reject a reversed range such as casefolded [Z-a].
            return True
    def step(pattern, states, name):
        # len(pattern) marks a match; a matched directory covers its subtree.
        if len(pattern) in states:
            return frozenset((len(pattern),))
        nxt = set()
        for index in states:
            if pattern[index] == "**":
                nxt.add(index)
            elif matches(name, pattern[index]):
                nxt.add(index + 1)
        return closure(pattern, nxt)
    def unverifiable(value, where):
        if budget[0] < 0:
            fail("resource covers too many paths to verify the worktree boundary: " + value)
        fail("could not verify the worktree boundary for resource: " + value + " (" + where + ")")
    # Walk every existing path the pattern covers at any depth. Symlinks are
    # resolved, never followed implicitly; an inside directory target is walked
    # once per (real directory, pattern state), so cycles terminate. Missing
    # paths pass; unreadable directories and an exhausted budget fail closed.
    # An inside symlink on a covered path that reaches git metadata is covered.
    def escape(value, literal, pattern):
        pending = [(os.path.realpath(os.path.join(base, *literal)), "/".join(literal),
                    closure(pattern, {0}), reaches_git(base, literal))]
        seen = set()
        first_escape = ""
        while pending:
            directory, relative, states, in_git = pending.pop()
            if (directory, states, in_git) in seen:
                continue
            seen.add((directory, states, in_git))
            try:
                entries = os.scandir(directory)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                unverifiable(value, relative or ".")
            try:
                with entries:
                    for entry in entries:
                        budget[0] -= 1
                        if budget[0] < 0:
                            unverifiable(value, relative or ".")
                        nxt = step(pattern, states, entry.name)
                        if not nxt:
                            continue
                        path = relative + "/" + entry.name if relative else entry.name
                        covered_git = in_git or entry.name.casefold() == ".git"
                        if covered_git and len(pattern) in nxt:
                            return ("git", path)
                        if entry.is_symlink():
                            target = os.path.realpath(entry.path)
                            if not inside(target):
                                if not first_escape:
                                    first_escape = path
                                continue
                            if reaches_git(directory, [entry.name]):
                                return ("git", path)
                            if os.path.isdir(target):
                                pending.append((target, path, nxt, covered_git))
                        elif entry.is_dir(follow_symlinks=False):
                            pending.append((entry.path, path, nxt, covered_git))
            except OSError:
                unverifiable(value, relative or ".")
        return ("escape", first_escape) if first_escape else ("", "")
    for value in canonical:
        parts = value.split("/")
        literal = []
        for part in parts:
            if set("*?[") & set(part):
                break
            literal.append(part)
        for index in range(1, len(literal) + 1):
            if not inside(os.path.realpath(os.path.join(base, *literal[:index]))):
                fail(f"resource escapes the {root_label} through a symlink: " + value)
        for index in range(1, len(literal) + 1):
            if reaches_git(base, literal[:index]):
                fail("resource must not cover git metadata: " + value + " ("
                     + "/".join(literal[:index]) + ")")
        found_kind, found_path = escape(value, literal, parts[len(literal):])
        if found_kind == "git":
            fail("resource must not cover git metadata: " + value + " (" + found_path + ")")
        if found_kind:
            fail(f"resource escapes the {root_label} through a symlink: " + value + " (" + found_path + ")")
print(",".join(canonical))
PY
}
if [[ -n "$RESOURCES" ]]; then
  RESOURCES="$(validate_resources)" || exit 2
fi

agentstack_apply_workspace_context "$WORK_DIR" "$PROJECT_KEY" || exit 1
WORK_DIR="$AGENTSTACK_PROJECT_WORK_DIR"
if [[ "$USE_WORKTREE" == true ]]; then
  SOURCE_REPO="$(git -C "$WORK_DIR" rev-parse --show-toplevel 2>/dev/null || true)"
  [[ -n "$SOURCE_REPO" ]] || { echo "$PROG: Gemini dashboard launch requires a git repository when worktree is enabled (pass --no-worktree to use a plain directory)" >&2; exit 1; }
  BASE_REV="$(git -C "$SOURCE_REPO" rev-parse --verify "${WORKTREE_BASE_REV:-HEAD}^{commit}" 2>/dev/null || true)"
  [[ -n "$BASE_REV" ]] || { echo "$PROG: could not resolve worktree base" >&2; exit 1; }
  mkdir -p "$WORKTREE_ROOT"
fi

mkdir -p "$RUNTIME_DIR"
chmod 700 "$RUNTIME_DIR" 2>/dev/null || true
TOKEN_KEY="$(printf '%s' "$CHILD_NAME" | LC_ALL=C tr -c 'A-Za-z0-9_.-' '_')"
DURABLE_TOKEN="$RUNTIME_DIR/agent_token_$TOKEN_KEY"
WORKTREE_DIR="$WORKTREE_ROOT/$CHILD_NAME"
WORKSPACE_DIR="$WORK_DIR"
BRANCH_NAME="exp/$CHILD_NAME"
MCP_CONFIG=""
GIT_EXCLUDES_FILE=""
TASK_EVENT_FILE="$RUNTIME_DIR/gemini-task-$CHILD_NAME.ndjson"
RUNNER_FILE="$RUNTIME_DIR/gemini-runner-$CHILD_NAME.sh"
RESULT_LOG="$RUNTIME_DIR/gemini-$CHILD_NAME.ndjson"
STDERR_LOG="$RUNTIME_DIR/gemini-$CHILD_NAME.stderr.log"
DECODE_LAUNCH_ID=""
if [[ "$INTERACTIVE" != 1 ]]; then
  DECODE_LAUNCH_ID="$("$PYTHON_BIN" -c 'import uuid; print(uuid.uuid4().hex)' 2>/dev/null || true)"
fi
LAUNCH_NOTE=""

discard_launch_note() {
  [[ -z "$LAUNCH_NOTE" ]] || rm -f "$LAUNCH_NOTE" 2>/dev/null || true
}

# One machine-readable cause for the dashboard (dashboard/spawn_failure.py).
report_start_failure() {
  local code="$1" reset="${2:-}" line stage="" status="" kind="" reset_field=""
  if [[ -n "$LAUNCH_NOTE" && -s "$LAUNCH_NOTE" ]]; then
    while IFS= read -r line; do
      if [[ "$line" == kind=git_metadata ]]; then
        kind=git_metadata
      elif [[ "$line" =~ ^stage=(cd|workspace)\ exit=([0-9]{1,3})$ ]]; then
        stage="${BASH_REMATCH[1]}" status="${BASH_REMATCH[2]}"
      fi
    done < <(head -c 128 "$LAUNCH_NOTE" 2>/dev/null)
  fi
  if [[ "$stage" == cd ]]; then
    code=cd_failed
  elif [[ "$stage" == workspace ]]; then
    code="${kind:-workspace}"
  elif [[ "$code" == quota_limit && -n "$reset" ]]; then
    reset_field=" reset=$reset"
  fi
  echo "[launch-failure] code=$code cli=Antigravity${reset_field}${status:+ exit=$status}" >&2
}
WORKTREE_CREATED=false
RESERVED=false
TMUX_STARTED=false
INTERACTIVE_PREPARED=false
AGY_CONFIG_PREEXISTED=false
RESERVATION_SCOPE=()
RESERVATION_TOKEN="$DURABLE_TOKEN"
if [[ "$INTERACTIVE" == 1 ]]; then
  if [[ "$USE_WORKTREE" == true ]]; then
    RESERVATION_SCOPE=(--worktree "$WORKTREE_DIR")
  else
    RESERVATION_SCOPE=(--worktree "$WORKSPACE_DIR")
  fi
  RESERVATION_TOKEN="$CHILD_TOKEN_FILE"
fi

mail_helper() {
  AGENTSTACK_HOME="$AGENTSTACK_HOME_DIR" \
  AGENTSTACK_MCP_URL="$MCP_URL" \
  AGENTSTACK_MAIL_ENV="$MAIL_ENV" \
  AGENTSTACK_MAIL_HTTP_BEARER_MODE="$HTTP_BEARER_MODE" \
    "$PYTHON_BIN" "$MAIL_HELPER" "$@"
}

cleanup_failure() {
  status=$?
  discard_launch_note
  if [[ $status -ne 0 ]]; then
    if [[ "$TMUX_STARTED" == true && -n "$CHILD_NAME" ]]; then
      tmux kill-session -t "=$CHILD_NAME" >/dev/null 2>&1 || true
      TMUX_STARTED=false
    fi
    if [[ "$RESERVED" == true && -s "$RESERVATION_TOKEN" ]]; then
      mail_helper release --project-key "$PROJECT_KEY" --agent-name "$CHILD_NAME" \
        --token-file "$RESERVATION_TOKEN" --paths "$RESOURCES" ${RESERVATION_SCOPE[@]+"${RESERVATION_SCOPE[@]}"} >/dev/null 2>&1 || true
    fi
    if [[ -s "$DURABLE_TOKEN" ]]; then
      mail_helper retire --project-key "$PROJECT_KEY" --agent-name "$CHILD_NAME" \
        --token-file "$DURABLE_TOKEN" >/dev/null 2>&1 || true
    elif [[ "$INTERACTIVE" == 1 && -s "$CHILD_TOKEN_FILE" ]]; then
      mail_helper retire --project-key "$PROJECT_KEY" --agent-name "$CHILD_NAME" \
        --token-file "$CHILD_TOKEN_FILE" >/dev/null 2>&1 || true
    fi
    if [[ "$WORKTREE_CREATED" == true ]]; then
      git -C "$SOURCE_REPO" worktree remove --force "$WORKTREE_DIR" >/dev/null 2>&1 &&
        [[ -n "$BRANCH_NAME" && -n "$BASE_REV" ]] &&
        git -C "$SOURCE_REPO" update-ref --no-deref -d "refs/heads/$BRANCH_NAME" "$BASE_REV" 2>/dev/null ||
        echo "Cleanup incomplete. Check $BRANCH_NAME and its commits before retrying." >&2
    fi
    rm -f "$TASK_EVENT_FILE" "$RUNNER_FILE" "$MCP_CONFIG" "$DURABLE_TOKEN" "$GIT_EXCLUDES_FILE" "$TASK_FILE"
    if [[ "$INTERACTIVE_PREPARED" == true ]]; then
      rm -f "$RUNTIME_DIR/child-agents/$CHILD_NAME.json" "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-status.startup"
      if [[ "$STANDALONE" == true || "$USE_WORKTREE" == false ]]; then
        if [[ "$AGY_CONFIG_PREEXISTED" == false && -d "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config" && ! -L "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config" && -O "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config" ]]; then
          rm -rf "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config"
        fi
      fi
    fi
    if [[ "$INTERACTIVE" == 1 ]]; then
      rm -f "$CHILD_TOKEN_FILE" "$CHILD_TOKEN_FILE.binding.json"
    fi
  fi
}
trap cleanup_failure EXIT
# A readiness timeout signals this launcher; exit non-zero so the EXIT cleanup
# releases, retires, and removes what was created so far.
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Consume the one-shot token into the stable per-agent runtime path expected by
# the MCP wrapper. The token value and token-file path are not embedded in the
# workspace MCP config.
if [[ "$INTERACTIVE" == 0 ]]; then
  ( umask 077 && cat "$CHILD_TOKEN_FILE" > "$DURABLE_TOKEN" )
  chmod 600 "$DURABLE_TOKEN"
  rm -f "$CHILD_TOKEN_FILE"
fi

if [[ "$USE_WORKTREE" == true ]]; then
  [[ ! -e "$WORKTREE_DIR" ]] || { echo "$PROG: worktree path already exists: $WORKTREE_DIR" >&2; exit 1; }
  if git -C "$SOURCE_REPO" show-ref --verify --quiet "refs/heads/$BRANCH_NAME"; then
    echo "$PROG: child branch already exists: $BRANCH_NAME" >&2
    exit 1
  fi
  agentstack_record_spawn_phase checkout
  git -C "$SOURCE_REPO" worktree add -b "$BRANCH_NAME" "$WORKTREE_DIR" "$BASE_REV" >/dev/null
  agentstack_record_spawn_phase startup
  WORKTREE_CREATED=true
  WORKSPACE_DIR="$WORKTREE_DIR"
  agentstack_apply_workspace_context "$WORKSPACE_DIR" "$PROJECT_KEY" || exit 1
  if [[ "$STANDALONE" != true ]]; then
    # Linked worktrees share .git/info/exclude. Use a child-owned excludes file.
    GIT_EXCLUDES_FILE="$RUNTIME_DIR/gemini-git-excludes-$CHILD_NAME"
    ( umask 077 && printf '%s\n' '.agents/mcp_config.json' '.agents/hooks.json' \
      '.agents/rules/orrery-tool-refusals.md' > "$GIT_EXCLUDES_FILE" )
  fi
fi

if [[ -n "$RESOURCES" ]]; then
# Check the physical workspace that the child will use.
RESOURCES="$(validate_resources "$WORKSPACE_DIR")" || exit 2

mail_helper reserve --project-key "$PROJECT_KEY" --agent-name "$CHILD_NAME" \
  --token-file "$RESERVATION_TOKEN" --paths "$RESOURCES" --ttl "$RESOURCE_TTL" ${RESERVATION_SCOPE[@]+"${RESERVATION_SCOPE[@]}"}
RESERVED=true
fi

if [[ "$STANDALONE" != true ]]; then
if [[ "$USE_WORKTREE" == true ]]; then
  if git -C "$WORKTREE_DIR" ls-files --error-unmatch .agents/mcp_config.json >/dev/null 2>&1; then
    echo "$PROG: tracked .agents/mcp_config.json exists; refusing to overwrite it" >&2
    exit 1
  fi
  mkdir -p "$WORKTREE_DIR/.agents"
fi
if [[ "$INTERACTIVE" == 0 ]]; then
"$PYTHON_BIN" "$INTERACTIVE_HELPER" tool-refusal-rule "$WORKTREE_DIR"
MCP_CONFIG="$WORKTREE_DIR/.agents/mcp_config.json"
AGS_GEMINI_MCP_PATH="$MCP_CONFIG" \
AGS_GEMINI_MCP_COMMAND="$MCP_WRAPPER" \
"$PYTHON_BIN" - <<'PY'
import json, os
from pathlib import Path
path = Path(os.environ["AGS_GEMINI_MCP_PATH"])
entry = {
    "command": os.environ["AGS_GEMINI_MCP_COMMAND"],
    "args": [],
}
path.write_text(json.dumps({"mcpServers": {"orrery-mail": entry}}, indent=2) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY
fi
fi

"$PYTHON_BIN" -B - "$TASK_FILE" "$TASK_EVENT_FILE" "$CHILD_NAME" "$PARENT_AGENT" "$RESOURCES" "$WORKSPACE_DIR" "$INTERACTIVE" "$USE_WORKTREE" "$HOOKS_DIR" "${selection%%$'\t'*}" <<'PY'
import json, os, sys
from pathlib import Path
raw_path, event_path, child, parent, resources, workspace, interactive, worktree, hooks, selection = sys.argv[1:]
sys.path.insert(0, hooks)
from child_tools import ToolsError, default_tool_selections, efficient_file_io_prompt, parse_cli

if selection:
    tools = json.loads(selection)["tools"]
else:
    try:
        common, _ = default_tool_selections(os.environ.get("AGENTSTACK_CHILD_DEFAULT_TOOLS", ""))
        tools = parse_cli([common]) if common.strip() else {}
    except ToolsError:
        tools = {}
file_io = efficient_file_io_prompt(tools)
workspace_root = Path(workspace).resolve(strict=False)
location = "worktree" if worktree == "true" else "workspace"
boundary = ("Work only in this isolated worktree. " if worktree == "true"
            else "Work only in the selected shared workspace. ")
search_boundary = ("Do not search the source checkout, $HOME, or parent directories for them. "
                   if worktree == "true" else "Do not search outside the workspace for them. ")
task = open(raw_path, encoding="utf-8").read()
# validate_resources already produced canonical repository-relative entries,
# so each one anchors lexically inside the workspace.
anchored_resources = [
    os.fspath(workspace_root / item) for item in resources.split(",") if item
]
resource_text = "\n".join(f"- {item}" for item in anchored_resources) or "- (explicitly none)"
recipient = f"@{parent}" if "@" in parent and not parent.startswith("@") else parent
prefix = (
    f"You are {child}, a delegated Antigravity child of {parent}. "
    f"Your active workspace root is {workspace_root}. "
    f"{boundary}The launcher already reserved the declared resources. "
    "Resolve every relative path in the task and every declared resource strictly against this workspace root. "
    f"Use the {location}-anchored resource paths below. {search_boundary}"
    f"If a declared resource is absent from this {location}, report that exact failure instead of searching elsewhere. "
    f"Any matching path mentioned in the canonical task refers to the {location}-anchored path below. "
    "Do not register another ORRERY identity. "
    + (f"Report to {recipient} using the ORRERY Mail MCP send_message tool. "
       "After sending your completion report or a question that blocks your work, end your turn and keep the session open. "
       "Replies arrive as ORRERY Mail notifications. Do not wait in a sleep loop. "
       + (file_io or "Use the native file edit tools and hold a file reservation for every edit.")
       + " After a resume, obtain any needed reservations again.\n"
       if interactive == "1" else "The launcher will report your final result to the parent automatically.\n"
       + (file_io + "\n" if file_io else ""))
    +
    f"Declared resources ({location}-anchored):\n{resource_text}\n\nCanonical task:\n"
) if parent else (
    f"You are {child}, an independent Antigravity agent. Your working directory is {workspace_root}. "
    "Use the existing bound ORRERY Mail identity. Take a reservation before editing any file. "
    "Resolve relative paths against your working directory.\n\n"
    + (file_io + "\n\n" if file_io else "")
)
with open(event_path, "w", encoding="utf-8") as fh:
    json.dump({"event": "user", "message": {"content": prefix + task}}, fh, ensure_ascii=False, separators=(",", ":"))
    fh.write("\n")
os.chmod(event_path, 0o600)
PY
rm -f "$TASK_FILE"

if [[ "$INTERACTIVE" == 1 ]]; then
  interactive_args=(${GEMINI_TOOLS[@]+"${GEMINI_TOOLS[@]}"})
  if [[ "$STANDALONE" == true ]]; then
    interactive_args+=(--standalone)
    [[ -z "$ACCESS_FLAG" ]] || interactive_args+=("$ACCESS_FLAG")
  elif [[ "$USE_WORKTREE" == false ]]; then
    interactive_args+=(--no-worktree)
  fi
  PANE_LAUNCH_ID=$(AGENT_NAME="$CHILD_NAME" AGENTSTACK_PROJECT_KEY="$PROJECT_KEY" AGENTSTACK_RUNTIME_DIR="$RUNTIME_DIR" \
    AGENTSTACK_CHILD_SANDBOX="$CHILD_SANDBOX" AGENTSTACK_GEMINI_STANDALONE_SANDBOX="${GEMINI_STANDALONE_SANDBOX:-}" \
    "$PYTHON_BIN" "$INTERACTIVE_HELPER" prepare "$CHILD_TOKEN_FILE" "$WORKSPACE_DIR" "$GEMINI_BIN" "$MODEL" "$EFFORT" ${interactive_args[@]+"${interactive_args[@]}"})
  if [[ -e "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config" || -L "$RUNTIME_DIR/child-agents/$CHILD_NAME.agy-config" ]]; then
    AGY_CONFIG_PREEXISTED=true
  fi
  INTERACTIVE_PREPARED=true
  RESERVATION_TOKEN="$DURABLE_TOKEN"
  rm -f "$CHILD_TOKEN_FILE" "$CHILD_TOKEN_FILE.binding.json"
fi

# Optional private note for failures before Antigravity starts.
LAUNCH_NOTE="$(mktemp "$RUNTIME_DIR/gemini-$CHILD_NAME.launch-note.XXXXXX" 2>/dev/null)" || LAUNCH_NOTE=""
cat > "$RUNNER_FILE" <<EOF
#!/usr/bin/env bash
set -uo pipefail
unset NO_COLOR
unset AGENTSTACK_AUTO_OPEN_CHILD
_ags_note() {
  local note=$(printf '%q' "$LAUNCH_NOTE")
  if [[ -f "\$note" ]]; then
    (printf 'stage=%s exit=%s\n' "\$1" "\$2" >> "\$note") 2>/dev/null || :
  fi
}
cd $(printf '%q' "$WORKSPACE_DIR") || { _ags_note cd "\$?"; exit 1; }
export AGENT_NAME=$(printf '%q' "$CHILD_NAME")
export PARENT_AGENT=$(printf '%q' "$PARENT_AGENT")
export AGENTSTACK_RESERVED_IDENTITY=1
export PATH=$(printf '%q' "$AGENTSTACK_HOME_DIR/bin/git-shim"):"\$PATH"
export AGENTSTACK_PROJECT_KEY=$(printf '%q' "$PROJECT_KEY")
export AGENTSTACK_HOME=$(printf '%q' "$AGENTSTACK_HOME_DIR")
export AGENTSTACK_CHILD_SANDBOX=$(printf '%q' "$CHILD_SANDBOX")
if [[ "$STANDALONE" == true ]]; then
  # An empty setting clears any value inherited from the tmux server.
  export AGENTSTACK_GEMINI_STANDALONE_SANDBOX=$(printf '%q' "${GEMINI_STANDALONE_SANDBOX:-}")
fi
export AGENTSTACK_HOOKS_DIR=$(printf '%q' "$HOOKS_DIR")
export AGENTSTACK_RUNTIME_DIR=$(printf '%q' "$RUNTIME_DIR")
export AGENTSTACK_WORKTREE_ROOT=$(printf '%q' "$WORKTREE_ROOT")
export AGENTSTACK_PORT=$(printf '%q' "${AGENTSTACK_PORT:-8770}")
export AGENTSTACK_MCP_URL=$(printf '%q' "$MCP_URL")
export AGENTSTACK_MAIL_ENV=$(printf '%q' "$MAIL_ENV")
export AGENTSTACK_MAIL_HTTP_BEARER_MODE=$(printf '%q' "$HTTP_BEARER_MODE")
export AGENTSTACK_PYTHON=$(printf '%q' "$PYTHON_BIN")
${AGENTSTACK_DSH_NODE:+export AGENTSTACK_DSH_NODE=$(printf '%q' "$AGENTSTACK_DSH_NODE")}
${WSL_DISTRO_NAME:+export WSL_DISTRO_NAME=$(printf '%q' "$WSL_DISTRO_NAME")}
export AGENTSTACK_EXTRA_PROTECTED_ROOTS=$(printf '%q' "$AGENTSTACK_EXTRA_PROTECTED_ROOTS")
. $(printf '%q' "$PROJECT_CONTEXT_HELPER") || { _ags_note workspace "\$?"; exit 1; }
AGENTSTACK_LAUNCH_SHELL_LOG=$(printf '%q' "$LAUNCH_NOTE") \
  agentstack_apply_workspace_context "\$PWD" "\$AGENTSTACK_PROJECT_KEY" || { _ags_note workspace "\$?"; exit 1; }
. $(printf '%q' "$EGO_LAUNCH_ENV_HELPER") && ags_ego_launch_environment $(printf '%q' "$INTEROP_MODE") || exit 1
$(if [[ "$INTEROP_MODE" == interop && -n "${WSL_INTEROP:-}" ]]; then printf 'export WSL_INTEROP=%q' "$WSL_INTEROP"; fi)
git_excludes_file=$(printf '%q' "$GIT_EXCLUDES_FILE")
git_config_count="\${GIT_CONFIG_COUNT:-0}"
case "\$git_config_count" in
  ''|*[!0-9]*) git_config_count=0 ;;
esac
if [[ -n "\$git_excludes_file" ]]; then
  export "GIT_CONFIG_KEY_\${git_config_count}=core.excludesFile"
  export "GIT_CONFIG_VALUE_\${git_config_count}=\$git_excludes_file"
  export GIT_CONFIG_COUNT="\$((git_config_count + 1))"
fi

if [[ $(printf '%q' "$INTERACTIVE") == 1 ]]; then
  rm -f -- "\$0"
  exec $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$INTERACTIVE_HELPER") run \
    $ACCESS_FLAG --task-file $(printf '%q' "$TASK_EVENT_FILE")
fi

set +e
cat $(printf '%q' "$TASK_EVENT_FILE") | \
  $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$INTERACTIVE_HELPER") exec-headless \
    $(printf '%q' "$GEMINI_BIN") --input-format stream-json --output-format stream-json \
    --model $(printf '%q' "$MODEL") $EFFORT_OPTION \
    --print-timeout $(printf '%q' "$PRINT_TIMEOUT") \
    2> >(tee $(printf '%q' "$STDERR_LOG") >&2) | \
  $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$STREAM_HELPER") $(printf '%q' "$RESULT_LOG")
pipeline_status=("\${PIPESTATUS[@]}")
agy_status="\${pipeline_status[1]:-1}"
stream_status="\${pipeline_status[2]:-1}"
if [[ "\$agy_status" -ne 0 ]]; then
  child_status="\$agy_status"
else
  child_status="\$stream_status"
fi
set -e
AGENTSTACK_HOME=$(printf '%q' "$AGENTSTACK_HOME_DIR") \
AGENTSTACK_MCP_URL=$(printf '%q' "$MCP_URL") \
AGENTSTACK_MAIL_ENV=$(printf '%q' "$MAIL_ENV") \
AGENTSTACK_MAIL_HTTP_BEARER_MODE=$(printf '%q' "$HTTP_BEARER_MODE") \
  $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$MAIL_HELPER") report --project-key $(printf '%q' "$PROJECT_KEY") \
    --agent-name $(printf '%q' "$CHILD_NAME") --token-file $(printf '%q' "$DURABLE_TOKEN") \
    --parent $(printf '%q' "$PARENT_AGENT") --result-log $(printf '%q' "$RESULT_LOG") \
    --worktree $(printf '%q' "$WORKTREE_DIR") --runner-status "\$child_status" || true
AGENTSTACK_HOME=$(printf '%q' "$AGENTSTACK_HOME_DIR") \
AGENTSTACK_MCP_URL=$(printf '%q' "$MCP_URL") \
AGENTSTACK_MAIL_ENV=$(printf '%q' "$MAIL_ENV") \
AGENTSTACK_MAIL_HTTP_BEARER_MODE=$(printf '%q' "$HTTP_BEARER_MODE") \
  $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$MAIL_HELPER") release --project-key $(printf '%q' "$PROJECT_KEY") \
    --agent-name $(printf '%q' "$CHILD_NAME") --token-file $(printf '%q' "$DURABLE_TOKEN") \
    --paths $(printf '%q' "$RESOURCES") || true
AGENTSTACK_HOME=$(printf '%q' "$AGENTSTACK_HOME_DIR") \
AGENTSTACK_MCP_URL=$(printf '%q' "$MCP_URL") \
AGENTSTACK_MAIL_ENV=$(printf '%q' "$MAIL_ENV") \
AGENTSTACK_MAIL_HTTP_BEARER_MODE=$(printf '%q' "$HTTP_BEARER_MODE") \
  $(printf '%q' "$PYTHON_BIN") $(printf '%q' "$MAIL_HELPER") retire --project-key $(printf '%q' "$PROJECT_KEY") \
    --agent-name $(printf '%q' "$CHILD_NAME") --token-file $(printf '%q' "$DURABLE_TOKEN") || true
[[ -x $(printf '%q' "$CLEANUP_HELPER") ]] && $(printf '%q' "$CLEANUP_HELPER") || true
rm -f $(printf '%q' "$TASK_EVENT_FILE") $(printf '%q' "$DURABLE_TOKEN") $(printf '%q' "$MCP_CONFIG") \
  $(printf '%q' "$GIT_EXCLUDES_FILE") $(printf '%q' "$RUNNER_FILE")
echo "[antigravity] child finished; worktree retained at $(printf '%q' "$WORKTREE_DIR")"
exit "\$child_status"
EOF
chmod 700 "$RUNNER_FILE"

unset NO_COLOR
tmux new-session -d -s "$CHILD_NAME" -c "$WORKSPACE_DIR" \
  -e "AGENTSTACK_PANE_LAUNCH_ID=${PANE_LAUNCH_ID:-}" \
  -e "AGENT_NAME=$CHILD_NAME" -e "PARENT_AGENT=$PARENT_AGENT" \
  -e "AGENTSTACK_RESERVED_IDENTITY=1" \
  -e "AGENTSTACK_AGY_HEADLESS_DECODE_LAUNCH=$DECODE_LAUNCH_ID" \
  -e "AGENTSTACK_GEMINI_INTERACTIVE=$INTERACTIVE" \
  /bin/bash "$RUNNER_FILE"
TMUX_STARTED=true

if [[ "$INTERACTIVE" == 1 ]]; then
  identity="$(tmux display-message -p -t "=$CHILD_NAME:" '#{session_name}|#{session_id}|#{session_created}|#{pid}')" || {
    lookup_status=$?
    report_start_failure pane_identity || true
    exit "$lookup_status"
  }
  deadline=$((SECONDS + 25))
  first_task_pending=false
  # The helper looks again by itself for a second: starting Python for every look takes longer than the look.
  until startup_status=$(AGENTSTACK_RUNTIME_DIR="$RUNTIME_DIR" "$PYTHON_BIN" "$INTERACTIVE_HELPER" ready "$CHILD_NAME" "$identity" --wait 1); do
    ready_status=$?
    # The bound helper reports when its first-task attempt starts. Give
    # it its 45-second window and time to report a specific failure.
    if [[ "$ready_status" == 3 && "$first_task_pending" == false ]]; then
      first_task_pending=true
      deadline=$((SECONDS + 55))
    fi
    if [[ -n "$startup_status" ]]; then
      echo "$PROG: $startup_status" >&2
      if [[ "$startup_status" == "Antigravity MCP tools did not become ready ("* ]]; then
        report_start_failure mcp_not_ready
      elif [[ "$startup_status" == "Antigravity CLI quota limit reached"* ]]; then
        quota_reset=""
        quota_reset_re='\(resets ([A-Za-z0-9,:+ -]{1,40})\)\.$'
        if [[ "$startup_status" =~ $quota_reset_re ]]; then
          quota_reset="${BASH_REMATCH[1]// /_}"
        fi
        report_start_failure quota_limit "$quota_reset"
      else
        report_start_failure first_task
      fi
      exit 1
    elif (( SECONDS >= deadline )); then
      echo "$PROG: Antigravity did not accept its first task. Check CLI sign-in, worktree trust and MCP setup." >&2
      report_start_failure first_task
      exit 1
    elif ! tmux has-session -t "=$CHILD_NAME" 2>/dev/null; then
      echo "$PROG: Antigravity exited before it was ready." >&2
      report_start_failure early_exit
      exit 1
    fi
    sleep 0.1
  done
fi

mkdir -p "$(dirname "$MANAGED_FILE")"
grep -qxF "$CHILD_NAME" "$MANAGED_FILE" 2>/dev/null || printf '%s\n' "$CHILD_NAME" >> "$MANAGED_FILE"
discard_launch_note
trap - EXIT HUP INT TERM
printf '%s\n' "$CHILD_NAME"
