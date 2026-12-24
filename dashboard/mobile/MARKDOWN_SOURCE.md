# Bundled Markdown renderer

`conversation_markdown.js` is from `gyroid-eth/orrery`,
`bridge/conversation_markdown.js` at commit `136b32d`, under the
Apache License 2.0 with the "Commons Clause" License Condition v1.0 (Copyright © 2026 gyroid).
The first line records provenance; every byte after that line is unchanged.
Mobile styling and integration belong in `mobile.css` and `conversation.js`.
Do not edit the bundled parser independently.

To update, replace the body from the upstream file, update its commit in the
first line and here, then update the pinned SHA-256 in
`tests/test_mobile_markdown_source.py`. Run the source comparison with
`ORRERY_MARKDOWN_SOURCE` pointing to the upstream `bridge/conversation_markdown.js`:

```sh
PYTHONPATH=. .venv/bin/python -m pytest -q tests/test_mobile_markdown_source.py
```

The checksum always runs. The byte comparison skips if no upstream source is
supplied. Both run without a network request or an upstream checkout dependency.
The mobile Reader decorates the renderer's `a[data-markdown-image]` markers.
Local raster images use only preview IDs issued for their conversation event.
HTTP(S) image targets become links. An absolute path in an assistant reply
becomes a link only after the cockpit's existing path probe; tapping it opens
the same preview as the PC cockpit (Markdown, text or image).

`conversation_document.js` mirrors `bridge/conversation_document.js` from the same repository.
Its source blob is `ef45204268b738d38ef30e1fc82ff750927cf0e6`. Copy the upstream body without editing it.
The helper shares link activation, headings, media elements and reading position.
It needs `conversation_document_quote.js`, a copy of the upstream file of the same name
(source blob `769e7fe93e3f199f20ff6a56c990e3457f9d8fe7`), loaded before it.
The phone's own quote icon and the room beside the text are set in `conversation.js` and `mobile.css`.
