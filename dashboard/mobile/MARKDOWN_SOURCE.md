# Bundled Markdown renderer

`conversation_markdown.js` is from `gyroid-eth/orrery`,
`bridge/conversation_markdown.js` at commit `fe38205`, under the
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
Its source blob is `0c063a2909cac4926d5d6f3cfb0bef92cefa0d6d`. Copy the upstream body without editing it.
The helper shares link activation, headings, media elements and reading position.
