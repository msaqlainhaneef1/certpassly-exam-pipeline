# OCR settings

File: `config/ocr.json`.

Local Tesseract reads text out of images taken from the owner PDF. There is no cloud OCR and no AI. Settings in this file are general. Do not add per-exam branches.

## Extract fill (the `ocr.json` root)

These keys control how extract fills stems, choices, tables and matrix rows, and how it looks for answer marks:

- `engine`: `tesseract`
- `lang`: `eng`
- `psm`: page segmentation mode for the fill pass (default 3)
- `scale` and `dpi`: image scale and the raster DPI used when a page is rendered with `pdftoppm`
- `min_word_confidence` and `min_item_confidence` / `hold_below_confidence`: looser floors used while filling text (the fidelity gate applies its own, stricter floors)
- `extract_tools`: `pdftohtml`, `pdftoppm`, `pdfimages`
- `rasterize_pages_when_no_images`: render a page when the item has no images and no usable text
- `marker`, `highlight`, `checkbox`: pixel rules for dark marks, coloured highlights and checked boxes

Install hints live under `install.apt_packages`. On Linux: `sudo apt-get install -y poppler-utils tesseract-ocr tesseract-ocr-eng`. On Windows, install Poppler and Tesseract (Chocolatey or the UB Mannheim installer) and set `TESSERACT_DIR` if `tesseract.exe` is not on PATH. See the README.

## Fidelity block

The `fidelity` object in this file is merged with `config/fidelity.json`. It names the two OCR passes and the safe confidence floors:

- `min_word_confidence`: 90
- `min_overall_confidence`: 95
- `require_pass_agreement`: true
- `passes`: two entries, by default `psm` 3 with no preprocess, and `psm` 6 with a threshold preprocess

Both passes must agree on the normalised text. If they do not, or a word is below 90, or overall confidence is below 95, the question is held and the low words or the disagreement are written into the fidelity reason.

## How to tune safely

Prefer leaving the fidelity floors at 90 and 95. Safer changes:

- Raise `min_word_confidence` or `min_overall_confidence`.
- Keep `require_pass_agreement` true.
- Add a third pass only if you still require all passes to agree.
- Raise `dpi` or `scale` so the same thresholds see a sharper image.

Less safe (will export unconfirmed text):

- Lowering the 90/95 floors
- Turning off pass agreement
- Treating a single pixel method as a key (that is a fidelity key setting, not an OCR fill setting)

Record a change in `CHANGELOG.md` and rerun the unit tests plus a real PDF before you trust a new threshold.

## Retry block

The `retry` object in `config/ocr.json` controls an automatic second OCR pass for items held only for OCR quality (low word or overall confidence, or disagreeing passes). Type and key holds are not retried.

Default settings:

- `enabled`: true
- `dpi`: 350 (used when a PDF page is rasterised because the item has no cropped image)
- `scale`: 3 (used on existing cropped question images)
- `grayscale`, `sharpen`, `clahe`: true
- `contrast`: 1.5
- `binarize`: false (optional)
- `prefer_pdf_raster`: true, but only when the item has no source images
- `pdf_enhance_scale`: 1 (do not scale a high-dpi raster again)

The retry writes enhanced images under `out/media/retry`, reruns both fidelity OCR passes, and exports the item only if the same strict gate passes (100 percent word coverage, passes agree, per-word 90, overall 95). Every attempt and outcome is written to `export/ocr-retry.json`.

Items that are still held after the retry (and any other hold) are written to a review sheet: `export/review-sheet.json`, `export/review-sheet.md` and `export/review-sheet.html`. Each row has the image path, OCR text, PDF text, hold reason, and empty `owner_text` / `owner_decision` fields. Those fields are never auto-filled.

Owner corrections live in `exams/CODE/review/owner-corrections.json` in raw-exam. The file is copied into the workspace `review/` folder on the next run. A row is applied only when `owner_decision` and a structured `stem` are both non-empty (plus options and `answer_raw` when the type needs them). A bare `owner_text` blob is not parsed. Corrected items are exported with the `owner_checked` tag and a short `answer.source` record (who, when, image sha256). A full record is also written to `export/owner-checked.json`. Schema and type rules still apply. OCR or coverage holds are skipped only for a complete owner correction, because that is the point of the owner review.

See `examples/owner-corrections.example.json`.

## Page-region retry

When the first enhance retry still holds an item for OCR quality, a second scripted pass renders the full PDF page at 400 dpi (`retry.page_region.dpi`) and crops the question image region using the pdftohtml boxes in `extracted/raw.xml`. The crop is enhanced at scale 1 (already high dpi), then both fidelity OCR passes run again. The same strict gate still decides export. This pass is logged in `export/ocr-retry.json` with `stage` set to `page_region`.

## AI vision hook

If both scripted retries still hold the item, an AI vision provider can transcribe the held images. The hook in `scripts/ai_vision.py` is off by default (`ai_vision.enabled` is false, `provider` is `none`). A private runner can set `CERTPASSLY_AI_VISION_ENABLED=true` and `CERTPASSLY_AI_VISION_PROVIDER=groq` to call Groq after the scripted retries. The Groq model default is `qwen/qwen3.8-27b`, temperature is 0, and the prompt asks for a strict transcription only. The API key is read from the environment variable `GROQ_API_KEY` and is never written to logs or reports. A per-run cap (`ai_vision.max_calls_per_run`, default 50) limits provider calls. Requests use a User-Agent header and send images as data URIs. The Qwen model allows at most 3 images per request, so extra 400 dpi crops are stitched into one image. Timeouts and a small number of retries apply to transient HTTP errors. On HTTP 429 the provider reads Retry-After or x-ratelimit-reset-tokens, or parses a "try again in Xs" message, waits that long (capped at 65 seconds, at most two waits per item), and retries. Calls are also paced to an input-token budget (`ai_vision.input_tokens_per_minute`, default 6000 of Groq's 7000 ITPM) so later items are less likely to hit the limit. Wait counts are stored in `export/ai-vision.json`.

Committed `review/ai-reads.json` (or `review/ai-reads/QUESTION.json`) files are used when `ai_vision.use_committed_reads` is true (the default). Set `CERTPASSLY_USE_COMMITTED_AI_READS=false` or pass `--ignore-committed-ai-reads` so the live provider does the reads instead. A `hook_module` remains supported for other providers. The hook never auto-fills empty owner-correction files.

An AI transcription is accepted only when:

- every OCR word with confidence 90 or above, from both original fidelity passes (not a later failed retry), appears in the AI text in order
- every PDF text-layer word is still covered (by the AI text plus the already extracted stem and choices)
- type and key rules pass, and the site v2 schema still accepts the question

Accepted items are exported with `answer.reviewer_needed` set to true. The `ai_vision` provenance (source, provider, model, request time, duration, image sha256, transcribed text, call count) is written to `export/ai-vision.json` in raw-exam reports, not to site-file fields the schema forbids. The API key is never stored in that report. If the AI text is not accepted, the item stays on the review sheet and the AI text is stored as `ai_suggestion` only. `owner_text` and `owner_decision` stay empty.

See `examples/ai-reads.example.json`.

