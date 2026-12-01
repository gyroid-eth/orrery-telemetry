# pane frame replay fixtures

Each directory holds one real dashboard failure frame that was reduced to
geometry:

- `frame.ansi` — one JSON metadata line, then the ANSI screen. Width, height,
  cursor, colors, box corners, a stray cell beyond a border and OSC 8 runs are
  kept exactly as captured. Conversation prose is replaced by same-width `x`
  runs or neutral text.
- `case.json` — the expected parser view and the expected `/exit` outcome
  (`accept` or `refuse` with the reason), plus the parser fingerprint and the
  keep list used for redaction.

The source frames live only under
`~/.agentstack/runtime/child-agents/*.exit-refusals/` and are never committed.
To add a case:

1. Run `scripts/pane_frame_redact.py FRAME --stats` to record geometry.
2. Run it with `--write` and a `--keep` list of the UI words the parser needs
   (`commands,items,exit`, `esc,interrupt`, and the harness placeholder).
3. Review the redacted frame by eye; `--check` must report no prose tokens.
4. Add `case.json` with the expected view and outcome, and run
   `tests/test_pane_frame_replay.py`.

`test_pane_frame_replay.py` imports the production parser and asserts both the
parser view and whether `/exit` should have been accepted. `case.json.requires`
marks a contract that depends on a parser fix not yet on this branch; the test
skips that case until the capability exists.

The mutation matrix in `tests/test_pane_frame_mutations.py` generates widths,
previous-output lengths, stale cells, scrollbars, truecolor rows and OSC 8
terminators from one clean frame, so a parser change cannot regress only the
captured examples.
