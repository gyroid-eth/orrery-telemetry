# Contributing

## Test environment

`packages/agentstack_mail` has real dependencies (fastmcp, sqlmodel,
python-decouple, …), so a bare `python3 -m pytest` cannot even collect its
tests. Create the repo-local venv once and run the suite from it:

```bash
python3 -m venv .venv
.venv/bin/pip install -e packages/agentstack_mail pytest pytest-asyncio pytest-timeout pytest-xdist
PYTHONPATH=. .venv/bin/python -m pytest -q -n auto --dist loadfile
```

`.venv/` is gitignored. Do not install anything into a service venv under
`~/.agentstack/` — those are production artifacts whose contents are pinned
by cutover receipts.

The full suite is about 1,650 tests. Serially it takes 20 minutes on a
laptop; most of that is a long tail of installer and service rehearsals that
each spawn real processes, not any one slow test. `-n auto --dist loadfile`
runs files on parallel workers (6 minutes with six) while keeping the tests
of one file together, since files share fixtures and fake homes. Every run
prints its 25 slowest tests; a test over 120 s is failed by `pytest-timeout`
(both set in `pytest.ini`). Before calling a test "environment-dependent",
note that `tests/conftest.py` strips `AGENTSTACK_*` from the environment for
the whole session, so a shell started by an installed stack runs the suite
the way CI does.

On a machine where other agents are also working, do not run the full suite
with `-n auto`. Several agents following the command above at once stack
dozens of test processes, which can make the machine and the services on it,
such as Mail, stop responding. Run only the test files related to your change,
with `-n 2` at most, and leave the full suite to the pull request's CI.

Draft PRs run documentation checks only. Marking a PR ready for review
starts the normal test plan and its `selected tests passed` check.

With `ORRERY_CI_SHADOW=off`, pull requests whose changes are only Markdown
files or images under `docs/`, other than the input documents named below, run
the documentation, anchor, release-note and publication checks on Ubuntu, together with the tests that read the README,
the examples and `docs/api.md`. The documentation scope never uses shadow
mode: the macOS, Windows and other Ubuntu jobs are skipped, not run alongside.
Shadow mode applies to the code scopes, where those checks and the full
workflow run on all platforms.
The exact paths and test suites in
`scripts/ci_test_scope.py` cover reviewed changes in one area at a time.
Each area includes macOS startup and publication smoke tests and the Windows
portable suite. New area scopes also keep the existing Ubuntu and Mail package
checks.

| Area | Reviewed paths | Examples of reverse dependencies covered by tests |
| --- | --- | --- |
| Quotas | Dashboard quota adapters | Dashboard quota HTTP and provider credential reasons |
| Mail | Archive CLI | Fresh installer payload and Mail runtime contract |
| Dashboard | Chrome readiness probe | Chrome readiness, agent cards, child launch, resume and mobile spawn |
| MCP | Codex App MCP server tests | Native child resume, proxy config, fresh installer payload and integration protocol |
| Hooks | macOS consent guard | LLM-key guard, Gemini hooks and the fresh guard |
| Provider | Human wait, provider/turn stall, and turn outcome readers | Dashboard tmux observation, runtime HTTP and operator confirmation |
| Installer | Claude settings and MCP config mergers | Install, uninstall, runtime defaults and permissions |
| OS contracts | Windows process and spawn catalog helpers | Portable startup on Windows, dashboard and mobile spawn |

The full workflow covers mixed areas, added, renamed or deleted files other
than documentation, changed file types, runtime instructions, shared code,
and unavailable or ambiguous diffs or test paths. Instruction templates and
skill definitions run the full suite because the installer and runtime read
them as input: `claude/CLAUDE.md`, `codex/AGENTS.md`,
`templates/fresh/{claude/CLAUDE,codex/AGENTS}.md`,
`bin/lib/harness_instructions.md`, `skills/*/SKILL.md` and the package
metadata read when a distribution is built, including
`integrations/codex_app/README.md`. So is `docs/agentstack-mail.en.md`, which
tests parse. The WSL anchor and configuration
helpers, the Codex App MCP server and its launcher also use the full workflow
because they support multiple components.
The `selected tests passed` check verifies each planned job, including each
macOS Python version individually.
PRs and pushes to `master` use Python 3.12 on macOS when that job runs.
Pushes to `master`, the daily run at 18:17 UTC, and manual dispatch run all
suites on the existing platforms. The daily and manual runs test Python 3.11,
3.12 and 3.14 on macOS.

Shadow verification is on by default. For a scoped code change, the macOS
runner records both pytest timings and failures outside the selection in the
workflow summary. Cases recorded only as skipped are excluded. The
aggregate check records the results of the other platform jobs. After reviewing
those comparisons, maintainers can set the repository Actions variable
`ORRERY_CI_SHADOW` to `off` to use the selected scope for PRs.

Each PR and push shard that runs the full macOS suite also summarizes its existing
JUnit report. The first estimate counts failures in files with no OS marker in
their path or source. The second also retains files that import or name those
tests directly, fresh-start and child-launch tests, Codex hook tests, and a
short list from earlier failures and cross-platform skips. Both estimates
report cases with no usable file separately.
These estimates can miss platform checks in dependencies. Neither selects tests
or changes a check result. A missing report is an unavailable measurement.

Caveats learned by measurement:

- Do not pipe pytest through `tail` without `pipefail`: the pipeline exits
  with `tail`'s status and a red suite reads as exit 0. Do not cut the
  output with `tail -3` either: the FAILED lines above the summary are the
  part that says what to fix.
- Run the suite without other heavy processes (or a second concurrent
  pytest): the SIGKILL-timing parity tests in
  `packages/agentstack_mail/tests/test_pending_decision_d8_d9.py` can fail
  under CPU contention and pass in a clean single run.
- A test that starts a daemon must stop it in `finally`, on every path. A
  run that is interrupted or times out otherwise leaves the daemon behind;
  `ps -eo pid,command | grep pytest-of-` after a run should print nothing.

## Browser tests (CDP)

A few page tests need a running Chrome DevTools Protocol browser. They never
launch one themselves. Start the repository's throwaway browser instead of
your own Chrome:

```bash
export "$(scripts/test-browser.sh start)"
PYTHONPATH=. .venv/bin/python -m pytest -q -n 1 \
  tests/test_dashboard_help_map.py tests/test_dashboard_tour_cue.py
scripts/test-browser.sh stop
```

`start` prints `ORRERY_TEST_CDP_URL=http://127.0.0.1:<port>` and selects a free
loopback port, a temporary profile under `$TMPDIR`, and Chrome for Testing,
Chromium, or Google Chrome. `url` prints the same assignment and reuses a live
browser. It always passes `--use-mock-keychain --password-store=basic`, so
macOS does not ask for the Chrome Safe Storage keychain password. It never
reads or writes your normal Chrome profile, and `stop` removes the temporary
profile. Set `ORRERY_TEST_BROWSER_BIN` to choose a specific browser executable.

The required Ubuntu browser job runs 11 selected mobile and desktop cases with
the isolated helper, using `ORRERY_CDP_URL` and `ORRERY_TEST_CDP_URL`.
It verifies exact JUnit case IDs and rejects missing, skipped or failed cases.
The aggregate check requires this job outside docs-only and quota-only selected
runs; shadow runs include it. The JUnit report is uploaded as an artifact.

## S1 terminal submission tests

Run the five-profile terminal regression on macOS, Linux, or WSL with tmux installed.
The fixture runs a keyboard-driven editor in a fresh PTY for each case. It
checks notification submission, retained drafts and retries, approval modals,
and slash-command selection through the production pane protocol.
S1 checks that a verified `/exit` completion sends exactly one Enter. With an
empty `pane_output_generation` field, dsh and Antigravity require a stable,
fully visible single candidate that exactly matches the draft. Ambiguous or
incomplete menus are refused.

```bash
PYTHONPATH=. .venv/bin/python -m pytest --noconftest -q -n 0 tests/test_real_tui_s1.py
```

On Linux or WSL, set `ORRERY_S1_NATIVE=1` on the same command to add probes for installed
`claude`, `codex`, `dsh`, `hermes`, and `agy` executables. The probes require
bubblewrap and Linux user, network, and PID namespaces. Each CLI gets a fresh
home, work directory, and network namespace, with its executable mounted
read-only. Missing binaries, unavailable isolation, and a recognized sign-in
screen are reported as skips. Executables from the managed installation are
excluded from lookup. CLI launchers that require an installation tree outside
the mounted system directories also skip. The deterministic PTY cases run
independently of those prerequisites.

Each case uses a unique tmux socket and ignores user tmux configuration.
Each pane starts a watchdog that stays in its process group until the fixture
releases a private lock. The watchdog signals its own group at teardown.
Teardown also stops and reaps the tmux server and checks that the socket no
longer answers. Fault injection covers missing pane PID replies and server
shutdown timeouts.

## Regression priority: a truly fresh install first

The first environment this project protects is a machine with no existing
ORRERY Mail database, virtual environment, or running service. Keeping an
existing installation working alongside local state is important, but it comes
second. A change that passes only by reusing a developer's machine is not done.

Installer tests construct isolated homes, fake external commands, and local
HTTP servers so the complete bundled-service path is exercised without reading
or changing a developer's production state. The package service tests cover
real process startup and message persistence from the repository-local venv.

## Docs Definition Of Done

When a change modifies behavior, startup flow, install behavior, or agent
coordination rules, review the docs in the same PR before calling the work
done:

- `README.md` and `README.en.md` (the English quick start and document table
  must list the same steps and guides as the Japanese original)
- `AGENTS.md` (the instructions an installing agent follows)
- `docs/install.md`, `docs/hooks.md` and the reference the change touches
- `claude/CLAUDE.md`
- `codex/AGENTS.md`

Facts that drift silently — the default ORRERY Mail port, the number of
approval prompts, the number of Claude event hooks, the guide list — are
checked against the implementation by `tests/test_docs_consistency.py`.
Extend that test when you add such a fact instead of relying on review.

When a change adds an endpoint or field that other programs (ORRERY cockpit
and others) rely on, or changes what one means, raise the `api` generation in
`GET /api/version` (`dashboard/server.py`) by one and say so in the
CHANGELOG fragment. Do not raise it for anything else; see `docs/api.md`.

The docs must not contradict the implementation. If no docs change is needed,
that should be an explicit review decision, not an accidental omission.

## Changelog fragments and releases

Each PR adds one file in `changelog.d/`. Use `branch-slug.md` (for example,
`fix/startup` becomes `branch-fix-startup.md`) or `NNNNNN-description.md`
with the six-digit zero-padded PR number. Use lowercase ASCII letters, digits
and hyphens, starting with a letter or digit. No rename is needed for branch
files. Releases list numbered files in descending PR order, followed by
branch files in ascending filename order.

Multiple change headings from one PR share its file.
Start with `### A user-facing change`, followed by the same prose or bullets
used in a released CHANGELOG section. Use Japanese, describe the resulting
behavior, and record any API generation change here. Use `../docs/...` for
links from a fragment to repository documentation; the release script rebases
inline and reference-definition links one directory up.

Do not add an `Unreleased` section or pending items to `CHANGELOG.md`, and do
not duplicate a fragment there. CI and the release script share one structural
check: level 2 headings are release dates only, and no change headings may
precede the first release. Heading checks and link rebasing ignore fenced
code blocks. Every fence must close within its own fragment. CI and release
also share the checks for every fragment's filename, leading `###`, heading
levels, and closed fences, so invalid fragments fail before merge.
`CHANGELOG.md` contains released changes only.

To release, start from an up-to-date clean branch and run:

```bash
python3 scripts/changelog-release.py YYYY.MM.DD
```

Replace `YYYY.MM.DD` with the new release date.

For another release on the same date, use `YYYY.MM.DD.N`, starting at `.1`
and increasing the positive integer each time. For example, `2026.10.22.1`
follows `2026.10.22`. Revisions are ordered numerically, so `.10` follows
`.9`. Do not reuse a version, overwrite its tag, or choose a future date to
make the ordering check pass.

The stdlib-only script inserts
a version section before the newest release, in the order above,
then removes the consumed fragments. Other `.md` filenames are
rejected. The permanent `changelog.d/README.txt` is never consumed and keeps
the directory and documentation links present in a fresh release checkout.
It leaves the introduction and older releases intact. With valid CHANGELOG
structure and no fragments, including a second run, it does nothing. It refuses
an already released version when fragments remain; do not append new changes
to an existing release. If interrupted after the CHANGELOG write, review the
saved section and remaining fragments before completing their removal; do not
rerun with another version. Run only one release process at a time.

Review the generated diff and update the root `VERSION` to the same release
version (including any same-day revision) in the release commit. The script deliberately does not change `VERSION`
or the dashboard `API_GENERATION`: that generation goes up only when an
existing endpoint or field changes meaning or is removed, not for additions or
for assembling release notes. See [the API reference](docs/api.en.md). A change that raises
it edits two places: `API_GENERATION` in `dashboard/server.py` and
`SUPPORTED_APIS` in `integrations/chatgpt_mcp/src/orrery_chatgpt_mcp/model.py`.
Docs do not repeat the current number. Check the release with:

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_changelog_release.py tests/test_docs_consistency.py
```

Commit `CHANGELOG.md`, `VERSION`, and the consumed fragment removals together.
The PR adding a change edits only its own fragment; assembling notes is a
release operation.

## Where new code goes

- Start a new feature in its own file when it shares no mutable state with the
  existing file and borrows at most about eight names from it.
- Such a file never imports `server`. Pass in what it needs.
- Code that adds a value to an existing roster row stays in the file that builds the row.

## Shell compatibility (macOS bash 3.2)

The launchers and hooks use `#!/bin/bash`, and macOS ships GNU bash **3.2** as
`/bin/bash`, so they must run correctly there — not only on a newer homebrew
bash. The most common trap is a **self-referencing `local`/`declare`**: bash 4+/5
make an earlier name in the same statement visible to a later initializer, but
bash 3.2 does not, so under `set -u` it aborts with `<name>: unbound variable`.

```bash
# BROKEN on bash 3.2:
local agent_name="$1" state_file="$CHILD_STATE_DIR/$agent_name.json"
# OK — split into two statements:
local agent_name="$1"
local state_file="$CHILD_STATE_DIR/$agent_name.json"
```

Before pushing shell changes, create the repository-local `.venv` and install
the dependencies in [Test environment](#test-environment). From the repository
root, pass the Bash 3.2 guard and the test files affected by your change to
one pytest invocation. A test failure makes the command exit with a nonzero
status. This example checks the launchers and Mail watcher.

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q \
  tests/test_bash32_local_selfref.py tests/test_await_reply.py \
  tests/test_codex_launch.py tests/test_mail_watcher_service.py \
  tests/test_transcript_ownership.py
```

`tests/test_bash32_local_selfref.py` fails the build on any self-referencing
`local`/`declare`. When feasible, also exercise the actual code path on
`/bin/bash` (3.2), not just a newer bash.

## Windows contributions (community lane)

Native Windows is not a supported platform; WSL2 is the Windows path the
maintainer verifies. Windows-native work is still welcome, on one condition:
**it must not be able to change how the macOS install behaves.** The layout
below makes that a property of the tree rather than of each review.

- **Placement.** Windows-only scripts go in `scripts/windows/`, Windows-only
  tests in `tests/windows/` (collected only on `win32`, see its `conftest.py`),
  Windows-only guides as `docs/windows-*.md`. Do not add Windows files next to
  the macOS ones.
- **Shared code.** A change to a shared module (for example `storage.py` or
  `dashboard/server.py`) is acceptable only when the non-Windows path is
  unchanged and the Windows branch is guarded by `sys.platform == "win32"` and
  covered by a test in `tests/windows/`. Say so in the PR description.
- **Off limits without prior discussion in an issue:** `scripts/install.sh`,
  the hooks, launchers, `docs/install.md`, and the README support table. The
  support table stays as it is; a Windows guide may be linked from it in one
  sentence at most.
- **Docs.** Start every `docs/windows-*.md` with a line that says it is
  community-maintained and experimental, and list what was actually run
  (Windows build, Python, shell). Do not write "supported".
- **CI.** The `portable startup (Windows)` job runs `tests/windows/` plus the
  portable startup tests. The macOS matrix ignores `tests/windows/`, so a red
  Windows job never blocks a macOS fix and a macOS change never has to know
  about Windows.
- **Review.** The maintainer reviews Windows PRs for the boundary above, not
  for Windows correctness; the contributor's own validation log in the PR is
  the evidence. Keep one concern per PR (see #7 for the shape that merges
  quickly).

## Dashboard UI changes

The dashboard has a design language, and it is the maintainer's, not a
matter of taste per PR. Read [docs/design.en.md](docs/design.en.md)
([日本語](docs/design.md)) before touching `dashboard/index.html`,
`theme_light.css`, or anything the page renders, and before asking an AI to
build UI for it. Compose new elements from the tokens, the two typefaces, and
the hierarchy described there; a new hue, a new face, or a literal colour is a
regression. If what you need does not fit, open an issue with a screenshot
before writing code. Include dark and light screenshots in the PR (light is
one console call away, see the design document's light-theme section).

## License of contributions

Work written for ORRERY Telemetry in this repository ("AgentStack" in file names is the former project name) is under the
[Apache License 2.0 with the "Commons Clause" License Condition v1.0](LICENSE).
It is source-available, not open source in the OSI sense: you may use, modify,
port, and redistribute the software, including for work, and build plug-ins or
services; selling the software, or a product or service whose value derives
entirely or substantially from it, requires the maintainer's permission. The
OpenAI/Anthropic Rider belongs only to copied or derived AgentMail
components; see [the third-party boundary](docs/third-party.md).

By submitting new work written for ORRERY Telemetry you agree that it is
licensed under the Apache License 2.0 with the "Commons Clause" License
Condition v1.0. Changes to derived AgentMail components must retain the
upstream copyright and full upstream license, including its rider.

By submitting a contribution you keep your copyright, but you grant the
maintainer a perpetual, worldwide, non-exclusive, royalty-free licence to use,
reproduce, modify, distribute, sublicense and relicense the contribution under
any terms, including commercial ones. You confirm that you have the right to
grant this licence. Small fixes are welcome without further paperwork; this
paragraph is the whole agreement.
