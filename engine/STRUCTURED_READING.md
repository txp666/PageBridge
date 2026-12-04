# Structured reading engine

`worker.py` `action: "translate"` takes the usual document, output-directory, language, selected-page and service fields. It leaves the original PDF unchanged and publishes `reading.json` plus an identity/hash-bound `manifest.json` in a new attempt directory. The result event carries `artifactType: "structured-reading"`, `readingPath`, `readingSHA256`, `manifestPath`, page counts and completion counters. `pageCount` is the source PDF's total; `selectedPages` and `pages` list only the selected physical pages. The machine-readable contract is [`structured-reading.schema.json`](structured-reading.schema.json). A committed draft is exported to a translated or bilingual PDF with `export_reading` ([protocol](README.md#reading-export)).

## Parsing

The parser is the optional **MinerU 4.0.12 Basic / ONNX CPU** runtime with automatic text/OCR routing. Automatic mode uses up to three subprocesses, and the manual limit is eight. Logical CPU cores, available memory, and selected pages determine the actual number. Each process uses four inference threads and reuses its loaded models across pages. A timed-out or failed page falls back to the source; its process restarts before taking another page. Results are assembled in source-page order. A block without reliable display coordinates is exposed through the client's unpositioned full-text entry.

After parsing, PageBridge compares the identified regions with independently positioned, visible PDF text. Uncovered horizontal passages enter the reading order as `native_text` blocks. Table, code and formula regions keep ownership of their contents. When a single native line and its parsed passage have identical letters, the PDF supplies the word spacing.

- **Lists and indexes** use the original PDF's native text lines or independently matched vector lettering. A separate leading marker glyph in a list remains on the source page. Font spans within the passage stay together. Numeric section and page labels keep their own coordinates. Dot-leader index lines use their character boxes to separate title, number prefix and page-number suffix. The leaders stay in the original page.
- **Tables with native text** keep the original numbers, grid and cell coordinates. Text labels become individually positioned `sourceType: "table_cell"` blocks. The model can refer to nearby labels and introductory text with their numbers removed. Each answer covers only the requested cell and retains its numeric tokens, units, acronyms and unmatched parentheses. A reply with altered numbers is retried without the surrounding context. Numeric-only cells remain in the original PDF. Tables without native text keep their source region plus auxiliary translated plain text.
- **Formulas and figures** are rendered from the original PDF. Before translating a passage, native word geometry can reunite a word split by an inline formula box and return an ordinary prose label or abbreviation to the sentence. Fresh translations and block retries use these same coordinates. Scans without visible text use the parser’s boxes.

## Display fields

- An optional block-level `firstLineIndent` records the measured offset in source-page points between a paragraph's first line and its continuation lines. The reader and PDF exporter scale it with the fitted text. Flush paragraphs, continuations and blocks without reliable line geometry keep their existing placement. Earlier drafts can be regenerated to capture the measurement.
- `backgroundSHA256` identifies `background-<pageNumber>.png` beside `reading.json`. The PNG contains the page with mapped source lettering removed, and readers load it when the page is opened. Existing drafts with an embedded base64 `backgroundImage` remain readable. An outlined passage qualifies when the PDF's glyph geometry matches the paths and a trial removal preserves the surrounding artwork. `backgroundBlocks` lists the translations drawn on the background. An empty list can accompany the original page when every passage needs its original pixels. PDF export uses the same placement check and retains the original number of pages for translated PDFs.
- `layoutRightEdges` gives the usable right edge in page points for single lines with aligned peers. The extra space ends at the column extent, the next block or the first nonuniform background pixel. Readers and export use it for typesetting. The original `bbox` still controls text removal, source font measurement and navigation. Readers can derive missing widths from an older draft's prepared background.
- `cellLayouts` records the verified left and right limits and horizontal alignment of whole labels inside PDF grid cells, including merged cells. The reader and PDF export preserve that alignment on the cleared background. Source bounds still locate the original lettering. Within a measured field, identical labels share one translation. Repeating tables on a page can share a field when their headers and ordered row labels match.
- `backgroundFillBlocks` is an optional subset of `backgroundBlocks` for text that needs a paper-colour fill. A scanned text region must have a solid surrounding background and be clear of other source regions. When native redaction leaves duplicate ink, the remaining pixels must also match the native glyph mask. The prepared PNG and PDF export use the same fills.
- `foregroundColor` keeps the mapped native text colour. Unchanged text, rotated captions and headings that mix several text colours stay original pixels; their translations remain available in the detail view.
- `backgroundColor` (text, heading and list blocks): channel-wise median of samples just outside the region on a low-resolution render, in the same rotated/cropped `page.rect` space. Used for scanned pages and verified uniform-paper residual cleanup; errors default to white.
- `sourceFontSize` is added only by the Windows desktop page response (character-weighted median native font size of the region); it is not written to the artifact.
- `sourceBold` records the dominant weight of the source glyphs in a translated region. The readers and PDF exporter use it for both regular and bold subheadings. Without a measured weight they use the block's role.
- Page-local coordinates subtract the displayed page origin after rotation. `decorationsCoordinateSpace: "page"` marks normalized decoration paths.

## Translation and retry

New drafts default to `translateTables: true`. With it disabled, native table cells, scanned table text, table captions and table footnotes keep their original content. Appends and retries inherit the committed draft's setting. A draft created before this field was introduced uses the enabled behavior.

Every non-empty text, heading, list and table-label block is translated independently as a complete passage. Pure decimal numbers, dotted section numbers, parser `page_number` blocks and parser `code` blocks stay `preserved`. Each reply must contain exactly the source formula markers. An empty or truncated reply or a marker mismatch gets one more attempt with the same passage. A complete first reply can instead receive the existing glossary revision. Persistent failures affect only that block. Service and access errors are reported directly.

The same service then reviews the selected source passages and drafts in page-local groups. It can return corrections by block ID. The engine checks formula markers, numbers and glossary terms before accepting an edit. When review is unavailable or an edit fails validation, the initial translation remains available with `reviewed: false`. Export reports how many translations were positioned, how many stayed in the reading draft, unchanged model responses, failures and incomplete reviews.

A model reply identical to the source is counted as `preserved`. The segment detail offers a retry. To retry blocks, send the same request with the committed `readingPath` and `retryBlockIds: ["p00001-b00002"]`. The engine verifies the source hash and languages, reuses the stored source passages without reparsing, updates only those blocks and publishes a new complete artifact. A changed model is recorded per block. A page with no extracted blocks needs a full regeneration, which replaces the artifact and its page selection.

The pinned Basic OCR dictionary has no Arabic alphabet. When `sourceLanguage` is `ar` and a selected page has no extractable Arabic letters, that page becomes `source_fallback` with a capability message and no blocks, without OCR or translation. If every selected page is in this category, runtime preparation is not started.

## Runtime preparation

`action: "prepare_reading"` needs no translation service; a reading request also prepares the runtime when needed. For development:

```sh
printf '{"protocolVersion":1,"jobId":"dev","attemptId":"prepare","action":"prepare_reading"}\n' |
  PAGEBRIDGE_MINERU_RUNTIME="$PWD/validation/my-mineru-runtime" \
  PAGEBRIDGE_UV="$PWD/engine/.tools/bin/uv" \
  engine/.venv/bin/python engine/worker.py
```

The default location is `~/Library/Application Support/PageBridge/mineru/4.0.12` on macOS, `%LOCALAPPDATA%\PageBridge\mineru\4.0.12` on Windows and the XDG data directory elsewhere; `PAGEBRIDGE_MINERU_RUNTIME` overrides it. uv is taken from `PAGEBRIDGE_UV`, the app's bundled `tools/uv` (`uv.exe` on Windows), `engine/.tools/bin/uv` or `PATH`. The runtime has its own managed CPython 3.12.12 (`python/`), `.venv/`, models (`home/models/`) and download caches, independent of the app's Python. The app bundles only the integration files and uv, not the model weights.

Preparation creates the environment and installs [`mineru-requirements.txt`](mineru-requirements.txt) (pinned versions, separate from `uv.lock`). Dependency installation tries the Tsinghua mirror, official PyPI, then the Aliyun mirror, switching after a failed attempt or its 30-minute timeout. Disk-space and write-permission errors stop immediately; changing indexes cannot resolve them. `PAGEBRIDGE_PYPI_INDEX` selects a preferred index before the built-in fallbacks (duplicate URLs are skipped). Each attempt uses one index, independently of uv's global index/configuration settings; proxy settings are preserved. Errors distinguish network access, unsatisfied dependency versions, disk space, permissions, installation timeouts and unclassified failures. A 403 reported alongside an unsatisfiable-resolution summary is treated as a network failure.

The 13 Basic files (818 MiB) and both immutable, provider-specific snapshot URLs are listed in [the model manifest](mineru-models.json). Normal preparation reuses files matching any supported size and SHA-256 pair, including the original SLANet Plus model. The settings action `update_mineru_models` selects the preferred pair for each file. Both actions request only missing or mismatched files. Downloads try ModelScope followed by Hugging Face, retain resumable partials in `model-downloads/`, and replace each file atomically after verification. A stalled read times out after 120 seconds. Integrity failures identify the file and source attempts appear in `setup.log`. An OS lock serializes preparation and updates. The atomic `ready.json` binds the runtime to the requirements, manifest and verified file metadata. An older receipt triggers local revalidation.

When adopting a new model snapshot, pin the complete commit ID for each source, verify the preferred files against both sources, and record still-compatible versions with their paired sizes and digests. Upstream default-branch changes do not alter the files requested by shipped releases.

Parsing runs offline with local models and never calls a remote parser. Python-path variables and API/token/secret environment variables are removed from child environments; translation credentials stay in the main worker's request memory and are never written to artifacts.

## Tests

`engine/tests/test_structured_reading.py` covers partial block/page completion, retry without reparsing, unchanged source identity, cancellation before publication, redirect and truncated-response handling, coordinates and isolated runtime preparation. `engine/tests/test_mineru_models.py` exercises offline migration, pinned mirrors, targeted updates, cancellation, partial downloads and file integrity. `engine/tests/test_mineru_install.py` covers dependency-source fallback, error classification, custom indexes, cancellation and installer log handling. The process-tree test needs process enumeration permission and is skipped in restricted sandboxes.
