"""Why a New agent launch failed, in words that are safe to show anywhere.

A failed launch used to reach the phone as a fixed "check the launch settings"
and the desktop as the launcher's exit status, while the cause sat only in
``dashboard/logs/spawn.log`` (2026-11-29: a broken ``git`` on the machine).

Launcher output can hold paths, file names and credentials, so none of it is
passed on. A failure is reduced to a fixed code from ``TEXTS``, a few integers
(exit status, seconds) and a CLI name from a fixed set; ``text`` builds the
sentence from those alone. Launchers name the cause with one line::

    [launch-failure] code=early_exit cli=Claude seconds=2 exit=1

and a dashboard without that line (or an older Telemetry) is mapped from its
error text by fixed patterns. Nothing here changes how a launch runs.
"""
from __future__ import annotations

import re

LOG_HINT = "dashboard/logs/spawn.log"
LINE_PREFIX = "[launch-failure] "
CLIS = ("Claude", "Codex", "dsh", "Hermes", "Antigravity")

# code -> (stage, sentence). Placeholders take only validated values.
TEXTS = {
    "launch_folder": ("settings", "The launch folder cannot be used. Choose another folder."),
    "agent_name": ("settings", "The agent name cannot be used. Choose another name."),
    "model_unavailable": ("settings", "The model or harness is not available. Choose another one."),
    "effort_not_declared": ("settings", "This model does not list that effort. Clear Effort or choose another level."),
    "invalid_effort": ("settings", "This harness cannot use that effort. Clear Effort or choose another level."),
    "server_url_changed": ("settings", "The connection changed. Refresh and select the model again."),
    "url_selection_required": ("settings", "The connection is missing. Refresh and select the model again."),
    "credential_item_missing": ("settings", "The keyring has no item for this connection. "
                                            "Add the credential, then try again."),
    "credential_keyring_locked": ("settings", "The ORRERY keyring is locked. In Ubuntu, open Passwords and Keys, "
                                              "right-click the ORRERY keyring and choose Unlock, then try again."),
    "tools_unavailable": ("settings", "The selected tools cannot be used with this harness."),
    "browser_setup": ("settings", "The browser for this agent is not set up on the computer."),
    "ego_profile_setup": ("settings", "ego lite needs a configured profile in Telemetry Settings for this sign-in choice."),
    "codex_browser_config": ("settings", "Codex Browser requires [mcp_servers.chrome-devtools] "
                                         "or a chrome-devtools-mcp server in config.toml."),
    "codex_hook_review": ("settings", "The current ORRERY hooks need review. Open Codex /hooks, "
                                      "review and approve the hooks, then retry."),
    "codex_hook_status": ("settings", "ORRERY could not verify Codex hook approval. "
                                      "Check the current hooks in Codex /hooks, then retry."),
    "request_rejected": ("settings", "The launch request was not accepted."),
    "remote_parent_peer": ("settings", "Configure Peer Mail for the parent's machine before launching."),
    "remote_parent_roster": ("settings", "The parent's machine could not provide a current agent list."),
    "remote_parent_upgrade_required": ("settings", "Update ORRERY Mail on the parent's machine before launching."),
    "remote_parent_missing": ("settings", "The selected parent is missing from the peer's agent list or active Mail registrations."),
    "remote_parent_conflict": ("settings", "The selected parent's Mail name matches multiple registrations on the peer."),
    "registration": ("registration", "The agent could not be registered with ORRERY Mail."),
    "checkout": ("checkout", "The worktree checkout did not finish."),
    "cd_failed": ("workspace", "The agent's shell could not enter the working folder."),
    "git_metadata": ("workspace", "Git could not read the working folder's repository."),
    "workspace": ("workspace", "The working folder check failed in the agent's shell."),
    "cli_missing": ("startup", "{cli} could not be found on the computer."),
    "cli_setup": ("startup", "{cli} needs its first-run setup on the computer. Open it once in a terminal."),
    "cli_question": ("startup", "{cli} is asking a one-time question on the computer. "
                                "Open it once in a terminal and answer it."),
    "codex_trust_aborted": ("startup", "The wait for Codex folder trust ended. ORRERY cancelled the launch."),
    "codex_model_migration": ("startup", "Codex is waiting at a model migration screen. "
                                         "Choose another model and retry."),
    "cli_screen": ("startup", "{cli} showed a screen ORRERY does not recognise."),
    "login_exit": ("startup", "{cli} did not start. Its login shell stopped before the working folder check was recorded."),
    "pane_identity": ("startup", "The launcher could not identify the {cli} pane."),
    "early_exit": ("startup", "{cli} exited {seconds}after start, before it was ready."),
    "not_ready": ("startup", "{cli} did not become ready in time."),
    "first_task": ("startup", "{cli} did not accept its first task."),
    "mcp_not_ready": ("startup", "{cli} could not confirm required tools in /mcp before the first task."),
    "quota_limit": ("startup", "{cli} hit its quota limit{reset}."),
    "launcher_exit": ("launcher", "The launcher stopped."),
    "dashboard_unavailable": ("launcher", "The dashboard could not process the launch."),
    "launch_unconfirmed": ("launcher", "The launch could not be confirmed. Check the agent list before retrying."),
}
STAGES = ("settings", "registration", "checkout", "workspace", "startup", "launcher")
# Codes whose detail is only in the launcher's log on the computer.
_LOG_CODES = {"cd_failed", "workspace", "login_exit", "pane_identity", "cli_screen", "early_exit", "not_ready",
              "first_task", "mcp_not_ready", "launcher_exit", "dashboard_unavailable"}

_INT = re.compile(r"-?\d{1,6}")
_RESET_TIME = re.compile(
    r"(?:(?:[A-Za-z]{3,9} \d{1,2}(?:st|nd|rd|th)?,?(?: \d{4})? )|(?:today|tomorrow) )?"
    r"\d{1,2}:\d{2}(?: ?(?:AM|PM))?"
    r"(?: (?-i:UTC|GMT|JST|KST|PST|PDT|MST|MDT|CST|CDT|EST|EDT|CET|CEST|BST|IST|AEST|AEDT))?"
    r"|\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?",
    re.IGNORECASE,
)
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
_PROVIDER = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_EXIT_IN_ERROR = re.compile(r"\((?:spawn launcher|worktree checkout) exited with status (-?\d{1,6})\)\s*(?:;|$)"
                            r"|^(?:spawn launcher|worktree checkout) exited with status (-?\d{1,6})\b")
_CLAUDE_CLI_MISSING = "could not find the claude a child would run"
_PERSONAL_BROWSER_ERRORS = tuple(
    prefix.format(app=app)
    for app in ("Google Chrome", "Brave Browser", "Microsoft Edge")
    for prefix in ("{app} was not found ", "Start {app} on ", "Remote debugging is unavailable in {app} ",
                   "ORRERY cannot read {app}'s debugging status.", "ORRERY cannot check {app} on ",
                   "{app}'s DevTools did not respond ", "ORRERY could not check {app} on ")
)

# Fixed prefixes of dashboard and launcher errors (never their free text).
_ERROR_CODES = (
    (("remote parent requires", "remote parent machine "), "remote_parent_peer"),
    (("remote parent roster unavailable", "remote parent Mail lookup unavailable"), "remote_parent_roster"),
    (("remote parent Mail upgrade required",), "remote_parent_upgrade_required"),
    (("remote parent Mail recipient ",), "remote_parent_conflict"),
    (("remote parent '",), "remote_parent_missing"),
    (("Error: The ORRERY keyring is locked",), "credential_keyring_locked"),
    (("dir must ", "dir does not exist:", "working directory ", "work_dir ",
      "Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS",
      "This connection is available only in its configured workspaces."), "launch_folder"),
    (("name invalid", "name is occupied", "no available agent name"), "agent_name"),
    (("configured URL/model selection is unavailable", "model not allowed", "unsupported model",
      "model and harness are unavailable", "unsupported harness", "unsupported helper model", "provider not allowed",
      "effort not supported", "effort required"),
     "model_unavailable"),
    (("unsupported_mcp_selection",), "tools_unavailable"),
    (("ego_public_profile_required:", "ego_profile_required:", "ego_profile_missing:", "ego lite needs "),
     "ego_profile_setup"),
    (("ego_not_running", "ego_not_installed:", "ego_interop_unavailable:", "ego_timeout:", "ego_error:",
      "ego_platform_unsupported:", "ego_shim_path:", "On WSL2, ego lite ", "ego lite ",
      "ego-browser.exe is not installed ", "The ego lite shim ", "My Browser ", "This My Browser choice ",
      "My Chrome requires ", "Install Node.js to use Chrome DevTools", "Temporary Chrome needs ",
      "Windows interop is unavailable", "Windows interop could not resolve the My Browser data directory.",
      "Windows did not report a local browser data directory.",
      "An inherited browser MCP has tool restrictions.", "Chrome is not running on ",
      "Chrome's remote debugging is unavailable on ", "Chrome's DevTools did not respond ",
      "ORRERY cannot read Chrome's debugging status.", "ORRERY cannot check Windows Chrome from WSL.",
      "ORRERY could not check Chrome on ", *_PERSONAL_BROWSER_ERRORS), "browser_setup"),
    (("child_resume: tools.browser for a Codex child needs ",), "codex_browser_config"),
    (("register_agent ", "set_contact_policy failed", "invalid child name from register",
      "parent registration token unavailable"), "registration"),
    (("worktree checkout",), "checkout"),
    (("agentstack: cannot resolve repository metadata",), "git_metadata"),
    (("agentstack: ",), "workspace"),
    (("Error: no usable Codex CLI found", _CLAUDE_CLI_MISSING), "cli_missing"),
    (("Claude Code's first-run setup",), "cli_setup"),
    (("Claude Code is asking a one-time question",), "cli_question"),
    (("spawn launcher did not finish readiness checks",), "not_ready"),
)
# Fixed launcher lines that name a cause the error does not (exact prefixes).
_DETAIL_CODES = (
    ("Harness prepare failed: unsupported_mcp_selection", "tools_unavailable"),
    ("Harness prepare failed: credential_item_missing", "credential_item_missing"),
    ("Harness command failed: credential_item_missing", "credential_item_missing"),
    ("child_resume: tools.browser for a Codex child needs ", "codex_browser_config"),
)
_REQUEST_ERRORS = re.compile(r"^(?:unknown spawn fields\b|\w+ must be (?:a |an )?\w+$"
                             r"|task (?:description |is )?required|parent name invalid|resources required)")
_FRESH_ERRORS = {
    "FRESH_SPAWN_DIRECTORY_REQUIRED": "launch_folder",
    "FRESH_SPAWN_DIRECTORY_INVALID": "launch_folder",
    "FRESH_SPAWN_DIRECTORY_OUTSIDE_ROOTS": "launch_folder",
    "FRESH_SPAWN_NAME_REQUIRED": "agent_name",
    "FRESH_SPAWN_NAME_INVALID": "agent_name",
    "FRESH_SPAWN_NAME_OCCUPIED": "agent_name",
    "FRESH_SPAWN_FIELDS_INVALID": "request_rejected",
    "FRESH_SPAWN_ARGUMENTS_INVALID": "request_rejected",
    "FRESH_SPAWN_FEATURE_UNAVAILABLE": "request_rejected",
    "FRESH_SPAWN_ANNOTATION_UNAVAILABLE": "request_rejected",
    "FRESH_LOGICAL_PARENT_CONFLICT": "request_rejected",
    "FRESH_LOGICAL_PARENT_REQUIRED": "request_rejected",
    "FRESH_CHILD_TASK_INVALID": "request_rejected",
    "FRESH_CHILD_RESOURCES_REQUIRED": "request_rejected",
    "FRESH_SPAWN_PREPARED_NOT_CONFIRMED": "launch_unconfirmed",
    "FRESH_DASHBOARD_UNAVAILABLE": "dashboard_unavailable",
}
_RESULT_ERROR_CODES = {
    "launch_directory": "launch_folder",
    "connection_workspace_not_allowed": "launch_folder",
    "spawn_pair_unavailable": "model_unavailable",
    "url_selection_required": "url_selection_required",
    "effort_not_declared": "effort_not_declared",
    "invalid_effort": "invalid_effort",
}


def parse_line(line: str) -> dict | None:
    """The validated fields of one ``[launch-failure]`` line, or None."""
    if not isinstance(line, str) or not line.startswith(LINE_PREFIX):
        return None
    fields: dict = {}
    for token in line[len(LINE_PREFIX):].split():
        key, _, value = token.partition("=")
        if key == "code" and value in TEXTS:
            fields["code"] = value
        elif key in ("exit", "seconds") and _INT.fullmatch(value):
            fields["exit_status" if key == "exit" else "seconds"] = int(value)
        elif key == "cli" and value in CLIS:
            fields["cli"] = value
        elif key == "reset" and len(value) <= 40:
            normalized = value.replace("_", " ")
            if _RESET_TIME.fullmatch(normalized):
                fields["reset"] = normalized
    return fields if "code" in fields else None


def from_log(text: str) -> dict | None:
    """The first ``[launch-failure]`` line of a launcher's output."""
    for line in (text or "").splitlines():
        fields = parse_line(line.strip())
        if fields:
            return fields
    return None


def _code_from_error(error: str) -> str:
    if error in _FRESH_ERRORS:
        return _FRESH_ERRORS[error]
    if error == "not_running":
        return "browser_setup"
    for prefixes, code in _ERROR_CODES:
        if error.startswith(prefixes):
            return code
    if _REQUEST_ERRORS.match(error):
        return "request_rejected"
    return "launcher_exit"


def _known_fields(failure: dict) -> dict:
    if not isinstance(failure, dict):
        return {}
    code = failure.get("code")
    if not isinstance(code, str) or code not in TEXTS:
        return {}
    fields = {"code": code}
    if failure.get("cli") in CLIS:
        fields["cli"] = failure["cli"]
    for key, low, high in (("exit_status", -999, 999), ("seconds", 0, 99999)):
        number = failure.get(key)
        if type(number) is int and low <= number <= high:
            fields[key] = number
    reset = failure.get("reset")
    if isinstance(reset, str) and len(reset) <= 40 and _RESET_TIME.fullmatch(reset):
        fields["reset"] = reset
    return fields


def _sentence(failure: dict) -> str:
    code = failure["code"]
    cli = failure.get("cli", "The agent")
    seconds = failure.get("seconds")
    seconds = f"{seconds}s " if seconds is not None else ""
    reset = failure.get("reset")
    reset = f" (resets {reset})" if reset else ""
    sentence = TEXTS[code][1].format(cli=cli, seconds=seconds, reset=reset)
    status = failure.get("exit_status")
    if status is not None and code in ("early_exit", "launcher_exit", "cd_failed", "workspace", "git_metadata"):
        sentence = sentence[:-1] + f" (exit status {status})."
    if code == "git_metadata":
        sentence += " Check the Git installation on the computer."
    if code in _LOG_CODES:
        sentence += f" Details are in {LOG_HINT} on the computer."
    return sentence


def describe(result: dict) -> dict:
    """The public failure record for a failed launch result."""
    result = result if isinstance(result, dict) else {}
    failure = _known_fields(result.get("launch_failure"))
    error = result["error"].strip() if isinstance(result.get("error"), str) else ""
    if not failure:
        error_code = result.get("error_code")
        code = _RESULT_ERROR_CODES.get(error_code) if isinstance(error_code, str) else None
        failure["code"] = code or _code_from_error(error)
        detail = result.get("detail") if isinstance(result.get("detail"), str) else ""
        if failure["code"] == "launcher_exit":
            for line in detail.splitlines():
                code = next((code for prefix, code in _DETAIL_CODES if line.startswith(prefix)), None)
                if code:
                    failure["code"] = code
                    break
    if failure["code"] == "cli_missing" and error.startswith(_CLAUDE_CLI_MISSING):
        failure.setdefault("cli", "Claude")
    if "exit_status" not in failure:
        match = _EXIT_IN_ERROR.search(error)
        if match:
            failure["exit_status"] = int(match.group(1) or match.group(2))
    return public({**failure, "registration_retained": result.get("registration_retained"),
                   "cleanup_incomplete": result.get("cleanup_incomplete")})


def public(failure: dict, *, legacy_result: dict | None = None) -> dict:
    """Rebuild a record from its validated fields; drops anything else."""
    failure = failure if isinstance(failure, dict) else {}
    clean = _known_fields(failure)
    if not clean and legacy_result is not None:
        return describe(legacy_result)
    clean.setdefault("code", "launcher_exit")
    clean["stage"] = TEXTS[clean["code"]][0]
    clean["text"] = _sentence(clean)
    clean["log"] = LOG_HINT
    clean["registration_retained"] = failure.get("registration_retained") is True
    clean["cleanup_incomplete"] = failure.get("cleanup_incomplete") is True
    return clean


def log_line(name: str, provider: str, failure: dict) -> str:
    """The single dashboard.log line for one failed launch (no free text)."""
    failure = public(failure)
    name = name if isinstance(name, str) and _NAME.fullmatch(name) else "-"
    provider = provider if isinstance(provider, str) and _PROVIDER.fullmatch(provider) else "-"
    extra = "".join(f" {key}={failure[key]}" for key in ("exit_status", "seconds") if key in failure)
    retained = " registration=retained" if failure["registration_retained"] else ""
    return (f"spawn failed: name={name} provider={provider} stage={failure['stage']} code={failure['code']}"
            f"{extra}{retained} text={failure['text']}")
