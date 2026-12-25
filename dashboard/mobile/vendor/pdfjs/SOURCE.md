# Bundled PDF.js sources

Vendored from the official npm registry without modification, under Apache License 2.0 (`LICENSE`).
No CDN is used. Only files needed for in-app rendering without scripting, forms, XFA, or WASM are included.

- Package: `pdfjs-dist`
- Version: `6.5.438`
- License: `Apache-2.0` (bundled asset licenses kept in `cmaps/LICENSE`, `standard_fonts/LICENSE_*`, `wasm/LICENSE_*`)
- Source URL: `https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-6.5.438.tgz`
- Tarball SHA-256: `7461aefcd27c4ef0dd76f9ca5760f09466eb6b3f934432670c12132e7b3d6faa`
- Registry integrity: `sha512-vg8Pw1x+AFKy4AMDvhuWl5cOYV8d698UoEANoFFhc79hqXDnZQqnOXoxw3HG907WHOg1JYOvLhP756boddFxpA==`
- Retrieved: `2026-12-26`

## Why `legacy/build/` and actual minimum browser version

The Android app repository (`minSdk` / minimum WebView version) is outside this worktree.
The `legacy/build/` bundle is selected conservatively over `build/` (+37 KB gzipped total:
`pdf.min.mjs` 156,160 B vs 136,463 B gz, `pdf.worker.min.mjs` 395,650 B vs 379,227 B gz).

Minimum version verified from the shipped bundle:
- `legacy/build/pdf.min.mjs` / `pdf.worker.min.mjs` include real `static { ... }` class
  initialization blocks (e.g. `pdf.mjs` line 23438), requiring **Chrome/Android WebView 94+,
  Safari 16.4+, Firefox 93+**.
- Polyfills included via `core-js` in `legacy/build/` cover newer runtime APIs (`URL.parse`,
  `Promise.try`, `Iterator.*`, `Set.*`, `Uint8Array.fromBase64`, `Map.getOrInsert*`).
- Upstream `mozilla/pdf.js` `gulpfile.mjs` targets `Chrome >= 125`, `Safari >= 18`, `Firefox ESR`
  for the standard build.
- Older WebViews/browsers that fail dynamic `import()` or syntax parsing show a short message
  instead of a blank screen.
- Desktop PC browsers continue using the native `<iframe>` PDF viewer (preserving text selection,
  copy, search, and print). Only Android, iPhone, and iPad use the in-app PDF.js viewer.

## Per-directory necessity (raw / gzipped)

- `pdf.min.mjs` (537,769 B / 156,160 B gz): main-thread PDF.js API.
- `pdf.worker.min.mjs` (1,327,591 B / 395,650 B gz): PDF parsing worker (`worker-src 'self'`).
- `cmaps/` (169 files, 1,167,747 B / 979,800 B gz): without Japanese CMaps (65 files, 433,580 B raw), Japanese PDFs without embedded fonts render garbled or blank text; keeping all 169 also prevents garbled Chinese/Korean PDFs.
- `standard_fonts/` (16 files, 798,046 B / 544,825 B gz): without them, PDFs using non-embedded standard 14 Latin fonts (Helvetica/Times/Courier/Symbol/ZapfDingbats) get wrong metrics or missing symbols.
- `wasm/` (6 files, 487,711 B / 138,676 B gz): `jbig2_nowasm_fallback.js` (132,439 B / 41,893 B gz) decodes scanned B&W JBIG2 PDFs and `openjpeg_nowasm_fallback.js` (338,458 B / 90,043 B gz) decodes JPEG2000 PDF images without `wasm-unsafe-eval`; without them those images render blank.

## Excluded components

- `web/` (full PDF.js viewer UI)
- `pdf.sandbox*.mjs` and `wasm/quickjs-eval.*` (PDF scripting disabled)
- `pdf.renderer*.mjs` (renderer runs on the main canvas via `disableWorkerRendering: true`)
- `*.wasm` (CSP forbids `wasm-unsafe-eval`; JBIG2/JPX use pure-JS `*_nowasm_fallback.js` under `useWasm: false`)
- `*.map`, `types/`, `image_decoders/`, `iccs/`

## Included files

- `pdf.min.mjs` — 537769 bytes; SHA-256 `522ad2c83bc8a0010e7f0cc60d0892b77c8d2bf2c9702dc12288311d94270f42`
- `pdf.worker.min.mjs` — 1327591 bytes; SHA-256 `b4c8353ded0d88d2e2009574a29eb4e0c3ff7e942ecdf51ef5f71566a9667f31`
- `LICENSE` — 10174 bytes; SHA-256 `0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594`
- `wasm/jbig2_nowasm_fallback.js` — 132439 bytes; SHA-256 `70150223396487e1ccfef7eac61fc780074ad7fcc9e843b702a8a3bc23107494`
- `wasm/openjpeg_nowasm_fallback.js` — 338458 bytes; SHA-256 `2855f1590e7fd7abbbf204cd13a5c09d30c92fe2c9313fb72b64aa763fe8b4f3`
- `cmaps/` — 169 files, 1167747 bytes (all `.bcmap` tables + `LICENSE`)
- `standard_fonts/` — 16 files, 798046 bytes (Foxit/Liberation fonts + licenses)
- `wasm/` — 6 files, 487711 bytes (2 JS fallbacks + 4 license files)

Total vendored bytes (excluding this file): 4329038 (194 files).
All files are loaded lazily only when a user opens a PDF.
