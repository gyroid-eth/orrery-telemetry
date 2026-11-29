# Bundled Markdown renderer

`conversation_markdown.js` is from `gyroid-eth/orrery`,
`bridge/conversation_markdown.js` at commit `0ed525a`, under the
PolyForm Perimeter License 1.0.1 (Copyright © 2026 gyroid).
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
HTTP(S) image targets become links. An absolute raster path on its own line in
an assistant reply opens the preview when tapped if the event has an ID for it.

`conversation_document.js` mirrors `bridge/conversation_document.js` from the same repository.
Its source blob is `086c9a46e36e5a8e8401ae65a3e1a003cb754e23`. Copy the upstream body without editing it.
The helper shares link activation, headings, media elements and reading position.
