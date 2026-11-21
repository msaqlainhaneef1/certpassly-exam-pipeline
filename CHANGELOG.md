# Changelog

## Unreleased (local rate-limit Groq 429 handling)

On HTTP 429 the Groq provider waits using Retry-After, x-ratelimit-reset-tokens, or a "try again in Xs" message, capped at 65 seconds and at most two waits per item, then retries. Calls are paced to a 6000 input-tokens-per-minute budget (of Groq's 7000 ITPM). Wait counts are written to `export/ai-vision.json`.

Tests: `tests/test_ai_vision_groq.py` (mock HTTP, no live calls).

## Unreleased (local branch feat/groq-ai-vision)

A Groq provider can transcribe items still held after the enhance retry and the 400 dpi page-region retry. It is off by default. A private runner can enable it with environment variables. The default model is `qwen/qwen3.8-27b`, temperature is 0, and images are sent as data URIs with a User-Agent header. The API key is read only from `GROQ_API_KEY` and is never logged or written to reports. A per-run cap (default 50 calls), a timeout, and a small retry limit protect usage. The Qwen model accepts at most 3 images in one request, so more than 3 held crops are stitched into one image. The 400 dpi `crop-*` files are preferred. `CERTPASSLY_USE_COMMITTED_AI_READS=false` or `--ignore-committed-ai-reads` skips committed `review/ai-reads.json` so the live provider does the reads. Acceptance still uses the original dual OCR passes and the PDF text layer. Failures stay on the review sheet with the AI text as a suggestion. Provenance (model, request time, image sha256, call count) is written to `export/ai-vision.json`.

Tests: `tests/test_ai_vision_groq.py` (mock HTTP, no live calls).


## Unreleased (local branch feat/page-region-ai-vision)

If the first OCR enhance retry still holds an item, a second scripted pass crops the question region from a 400 dpi render of the PDF page and reruns the same strict gate.

An optional AI vision hook is off by default. Committed `review/ai-reads.json` files are read on the next run. AI text is accepted only when high-confidence OCR words appear in order, PDF text-layer words are covered, and type and key rules pass. Accepted items export with `reviewer_needed` true. Provenance stays in `export/ai-vision.json`. Otherwise the item stays on the review sheet with the AI text as a suggestion.

## Unreleased (local branch feat/ocr-retry-review)

Automatic OCR retry for items held only for OCR quality: re-render the cropped image at about 3x (or raster a PDF page at 300-400 dpi when there is no image), enhance (grayscale, sharpen, contrast), and rerun both fidelity OCR passes. The same strict gate still applies. Settings live in `config/ocr.json` under `retry`. Each attempt is logged in `export/ocr-retry.json`.

Every still-held item is written to `export/review-sheet.json`, `.md` and `.html`, with empty `owner_text` and `owner_decision` fields that are never auto-filled.

A committed `review/owner-corrections.json` is read on the next run. Complete corrections (a filled `owner_decision` plus structured stem, and options or key when needed) are exported as `owner_checked` and still must pass schema and type rules.

Tests: `tests/test_ocr_retry_review.py`.

## 1.3.0 (2026-11-15)

Merges the site v2 technical path (OCR, export, fidelity gate) with the 1.2.0 writing brief, extract fixes, package guard and 1.2.1 operator docs that were already on `main`.

The default command is `certpassly-pipeline --exam CODE --offline`: intake, extract, export, validate_site and package. Search, writing and AI stay on `research` and `verify`. A question is exported only when the fidelity gate can confirm word coverage, OCR, type and key. Held items are listed in `export/fidelity.md` and `export/cannot-convert.json`.

The 15 Nov 2026 (Asia/Karachi) technical runs were: AB-730 48 exported / 44 held of 92; 4A0-AI1 75/5 of 80; ADM-201 231/3 of 234; KCNA 299/1 of 300. Every exported question had 100 percent coverage and passed both site validators. None of those four exams is 100 percent complete. See the README for the table and the ranked gaps.

### Technical path (this release)

- Default CLI: `certpassly-pipeline --exam CODE --offline` runs intake, extract, export, validate_site and package. No web, no AI, no explanations.
- `certpassly-pipeline research` runs catalog, intake, sources, research, extract, textfix, answer_research, intent, author, pages, writing, import and bank (plus intake and extract if needed). `certpassly-pipeline verify` runs the bank validate and package stages.
- The technical export writes one site v2 exam file. `reference/site-format/v2/question.schema.json` is a verbatim copy of the site schema from worktree commit `a3009daa5` (schema file sha256 `da9331c562a0e08cd156cc5efe6181cb8910ec19c523ff83dc43687190dc728e`). Provenance is in `PROVENANCE.md`.
- Question type detection is table-driven from `config/question_type_rules.json`. Rules are mutually exclusive (`any`, `none`, `not_all`). Anything the rules cannot represent exactly is held in `export/cannot-convert.json`. The type is never guessed.
- Local OCR: extract runs Tesseract on images taken from the PDF (`pdftohtml`, and `pdfimages` / `pdftoppm` when needed). Settings live in `config/ocr.json`. Highlighted and checked boxes are detected with simple pixel rules.
- A config-driven fidelity gate (`config/fidelity.json`, OCR thresholds also under `config/ocr.json` `fidelity`) requires 100 percent word coverage of the scrubbed PDF text plus high-confidence image OCR words, no extra words, two OCR passes that agree (per-word 90, overall 95), exactly one type rule plus a matching interaction shape, and a key from the text layer or from two agreeing pixel methods. The key is never inferred.
- Each exam writes `export/fidelity.json` and `export/fidelity.md` with one line per question: exported or held, coverage percent, OCR minimum word confidence, type rule, key source and reason.
- Package zips the exam output without requiring vendor or certification pages. Those pages are included when a research JSON is present. The 1.2.0 package guard still drops raw extracts and scans the zip against the denylist.
- Exam header (vendor, certification, name, exam code) comes from `catalog.csv` only. Domain falls back to Unassigned. Duration, passing score, last vendor update and simulator settings are omitted on the technical path.
- Tests: `tests/test_question_v2.py`, `tests/test_technical_path.py`, `tests/test_fidelity.py`, `tests/test_docs.py`.
- Docs: README, SKILL, HANDOVER, AGENTS and `docs/` describe the two-part workflow, Linux and Windows install (poppler, tesseract, `TESSERACT_DIR`), the site schema copy and how to refresh it, stage inputs and the run folder, the fidelity gate and hold reasons, how to add a vendor or type rule, the 15 Nov 2026 four-PDF results, the writing brief as part 2, the PC bundle push flow, and ranked gaps.

### Kept from 1.2.0 and 1.2.1 (already on main)

- Writing brief, banned AI phrases, search intent, competitor notes as topics only, and the check-then-fix writing loop (part 2).
- Extract fixes: ligature repair, keyed answer image before an empty "Correct Answer:" line.
- Bank: DRAG DROP items become `drag_drop`. Key identity gate (validate 12n). Package guard.
- Research: exam length is never taken from the extra-time rule; discovery prefers the exam's own page and keeps links with a `#fragment`.
- Operator docs: `AGENTS.md`, `docs/AI-OPERATOR-GUIDE.md`, `docs/AI-TRAINING-EXERCISES.md`, and `tests/test_ai_guide.py`.

## 1.2.1 (2026-11-11)

Documentation release. No pipeline behavior changed.

- `AGENTS.md` at the repo root: entry point for any AI agent, the hard rules, and where to go next. `CLAUDE.md`, `.cursor/rules/certpassly.mdc` and `.github/copilot-instructions.md` point to it.
- `docs/AI-OPERATOR-GUIDE.md`: the full self-training manual. Every owner rule; every stage in order with inputs, outputs, exact command, success and common failures; the author pass files with schemas, examples and limits; the author self-check; runbooks for a new exam from a Drive link, a vendor batch and offline; troubleshooting; the release and push flow; a before-you-say-done checklist; and a report template with the proof fields.
- `docs/AI-TRAINING-EXERCISES.md`: a graded path on the synthetic demo (run, break one thing, see the gate fail, fix) with expected outputs from real runs.
- `HANDOVER.md` on main, updated to v1.2.0 and v1.2.1: versions and tags, SC-900 results, CI runs, lessons and open items.
- README and SKILL.md point to the guide (SKILL_BODY.md stays identical to SKILL.md without front matter).
- `tests/test_ai_guide.py`: the guide's stage order must match `run_pipeline.py --list-stages`, every stage name and repo path in the docs must exist, every `certpassly-pipeline` command must use real flags and stages, and the new docs must have no typographic dashes, denylist terms or contact lines.

## 1.2.0 (2026-11-11)

Writing work from the v1.2.0 plan (HANDOVER.md section 8), plus the fixes found by the first real run (Microsoft SC-900 from the owner Drive folder: 253 imported, 0 held).

### Owner rules

- Stems and options get spelling, grammar and punctuation fixes only. Never change meaning, the correct answer, or option order. Official vendor product names stay exact. Every change is logged in `text-fixes.json` and gated by the key and option-order identity check (validate 12n).
- The package zip never ships raw extracts or a denylist term. The package stage fails on a hit.

### Real-run fixes and gates

- Catalog: a sheet with nothing to review no longer crashes; `review.csv` is header only.
- Extract: a keyed answer image placed before an empty "Correct Answer:" line becomes the answer image.
- Extract: words whose fi/fl/ff/ffi/ffl glyph the PDF text layer lost are repaired when a gap is left (`scripts/text_repair.py`, `config/ligature_words.txt`).
- Research: exam length is never taken from the extra-time rule; discovery prefers the exam's own page and keeps links with a `#fragment`.
- Bank: DRAG DROP items become `drag_drop` (tiles as `left`, targets as `right`, key `pairs`). Validate 12f, 12g and 12h check them. Pages: unpublished languages, format and level render as "not published by the vendor".
- New stage `textfix` and `scripts/text_fixes.py`: spelling, grammar and punctuation fixes for stems and options. Script rules (lost ligature with no gap, repeated word, space before punctuation, double space) and author decisions (`authoring/text_fixes_decisions.json` for a/an and possible typos, plus `extra` fixes). Protected words: vendor terms on the saved official pages and capitalized words. Applied in the bank stage, logged in `text-fixes.json`, summarized in REVIEW.md and CLEANUP-LOG.md. New `text_fixes:` block in `config/pipeline.example.yaml`.
- Key identity gate: a digest of key letters, option ids in order, option count and the visual key per item, before and after text fixes. The bank stage refuses to apply a change that moves it; validate 12n recomputes it from `split.json` against `questions.json`.
- `suspect_lost_ligatures` lists words still missing a ligature in REVIEW.md for the owner; `[known_words]` keeps common words from being flagged.
- New `scripts/package_guard.py`: the package stage leaves out raw extracts (`package_exclude` in `pipeline.yaml`, plus any file under `extracted/` that still holds a removed seller line), ships `extracted/cleanups.redacted.json` and `PACKAGE-EXCLUDED.json`, then scans every file in the zip (nested archives, camelCase-glued brands) against `brand_denylist` and `contact_patterns`. Any hit fails the stage and removes the zip. `<zip>.scan.json` reports files and rule numbers, never the term.
- Tests: `tests/test_v120_real.py`.

### Writing brief and the check-then-fix loop

- New `reference/writing-brief.md`: plain English, short sentences, a summary of Google's people-first guidance, the banned AI-phrase list with bad and good examples, the check-then-fix loop, and the self-check.
- New `config/banned_ai_phrases.txt`: the banned AI-phrase list as data. A workspace can add `config/banned_ai_phrases.txt`. `banned_phrases` in `pipeline.yaml` are checked too.
- New stage `intent` and `scripts/search_intent.py`: builds `research/<vendor>/<CODE>.search-intent.json` from research facts only (main query per page, people-also-ask questions from official facts and recorded gaps, and which page answers each). It never invents a number. Topic labels from the optional `research/<vendor>/<CODE>.competitor-notes.json` are recorded as topics only, marked with official support. Labels that are long or name a banned brand are dropped.
- New stage `writing` and `scripts/check_writing.py`: flags banned AI phrases (vendor quotes found word for word on a saved official page are exempt), long sentences, typographic dashes, unsourced numbers, thin pages, reading grade, missed search-intent questions, invented numbers in the intent file, copied competitor wording (8 or more words), and unflagged parts rewritten during a fix round. Writes `writing-review.json`, `WRITING-REVIEW.md` (failed checks only), `writing-self-check.json`, and `authoring/writing_fix_request.json` (only the flagged parts). Shared blocks are checked once as their own part.
- `run_pipeline.py`: `intent` runs before author and pages (and is built on demand if missing); `writing` runs after pages, and a pages rebuild always runs the writing check again (the second check after a fix). The runner still never calls a model.
- `build_pages.py`: each page JSON carries its `search_intent` (main query and assigned questions). It never reads competitor notes.
- `validate.py`: optional check 19 (`writing.validate_gate: true`) requires a current, clean writing review. Competitor-notes files are inputs and are left out of the output scans.
- `build_bank.py`: open writing flags are listed in `REVIEW.md`.
- `shared/site/editorial-policy.json` 1.1.0: one 41-word sentence split into three short ones (found by the new long-sentence check).
- `config/pipeline.example.yaml`: new `writing:` block.
- Demo kit: each demo now has a synthetic competitor-notes file with a sentence that must never reach an output.
- Tests: `tests/test_v120.py` and fixtures in `tests/fixtures/v120/`. Demo keys and option order are unchanged.

## 1.1.5

- Fix Windows: `generic._load_sources`, the Microsoft adapter and `validate.py` now resolve saved-source `path` and `text_path` through a shared `fetch_sources.resolve_sidecar_paths` / `load_sidecar` helper (the same remap `find_saved` already used). A workspace copied from another machine no longer reads empty official pages, so research can find official skill weights without a hand-edited sidecar.
- Fix Windows: Poppler 25.07.0 `pdftohtml -xml` can emit unreliable `top` values (many distinct lines share the same coordinates; some early markers get a huge or flipped `top`). Sorting every element by `(page, top, left)` then put "QUESTION 1" after later items and dropped owner answer keys. The extractor now uses XML document order when tops look untrustworthy, still sorts by `(top, left)` when they are consistent (same-line answer letters), and normalises CRLF in the XML. Not exam- or vendor-specific.
- Tests: `tests/test_v115.py` (foreign absolute sidecar paths; collapsed/flipped tops; CRLF xml).


## 1.1.4

- Real Salesforce Data-Con-101 run finished through author (one batched pass: 65 short explanations and page prose), pages, import, bank, validate, check_bank and package. 65 questions imported, 0 held, 62/62 validate checks passed, check_bank 2841 passed / 0 failed.
- Fix validate check 02: official outlines that state a single weight as `Solution Positioning: 14%` (Salesforce and similar) now match, not only the range form `Name (min-max%)`.
- Fix key facts and simulator settings: when the vendor publishes a price or question count, use the official value and source. Previously the price cell always showed "not published by the vendor" and question count was hardcoded as a site choice. Check 12c now requires an official count when one is published, and site choice only when it is not.
- New `scripts/check_import_conformance.py` checks produced import files against `reference/site-format/v1` (CSV templates, question types, allowed statuses, simulator schema, including `key_source`, `verification_status`, `researched_unverified`, `answer_not_found`, and `scoring_excluded_question_keys`). This is not a live site-importer run.
- `simulator_settings.schema.json` now documents `scoring_excluded_question_keys` and `scoring_excluded_note`.
- Tests: `tests/test_v114.py` (weight wording, conformance of the new fields).


## 1.1.3

- Fix Windows: answer_research stored saved_path with backslashes; evidence paths are now always written with forward slashes so files are portable across OSes.

## 1.1.2

- Fix Windows: validate skip list for raw folders (extracted, media, answer_research) used forward slashes only, so the denylist scan flagged the stripped-text audit file on Windows.

## 1.1.1

- Fix Python 3.11 SyntaxError in build_bank.py REVIEW line (nested f-string quotes) that failed CI on all four jobs.

## 1.1.0 (2026-11-11)

- New owner rule: no-answer items are never held. New `answer_research` stage (`scripts/answer_research.py`): candidate official pages (research sources, listed URLs, site-restricted search on `official_domains`), saved with sha256, ranked matching lines, scripted region boxes for image items. One batched AI pick (`authoring/answer_research.json`) is re-verified by script (official domain, saved copy, verbatim quote, key fits). Imported as `researched_unverified` / `key_source=researched_official` / `verification_status=unverified`, `reviewer_needed`. No evidence: `answer_not_found`, draft, logged searched URLs, excluded from scoring (`scoring_excluded_question_keys` in simulator settings). New gates validate 12l/12m; check_bank exempts answer_not_found from key and region checks. Allowed statuses extended (`researched_unverified`, `answer_not_found`, `key_source`, `verification_status`): the site importer must accept them.
- AB-730 q089 (active_screen) now imported with key r2 "the Sources information icon" from learn.microsoft.com manage-public-web-access (confidence high, unverified).
- Drive download automated in intake (`scripts/drive_fetch.py`): public folder links from catalog.csv, subfolders, sha256 manifest, resume, clear errors. Offline skips it.
- Research JSON generated by script (`scripts/research_init.py`): official page discovery from catalog.csv + vendor patterns, quoted facts, "not published by the vendor" for the rest, `research/gaps.json`. Hand-written files are kept.
- JS-rendered official pages: `scripts/render_page.py` (optional extra `[render]`, Playwright) used when a plain fetch has too little text or the vendor sets `render: true`.
- Catalog: exam-specific labels moved from `build_catalog.py` to `config/catalog_overrides.json`; a grep gate test fails on exam literals in scripts.
- Fixes found on the real Data-Con-101 run: pass-mark line parsed as a domain; "maintainable" read as renewal; sidecar absolute paths broke copied workspaces; runner hid SystemExit messages.
- Tests: `tests/test_v110.py`; demo kits now exercise researched and answer_not_found items.

## 1.0.2 (2026-11-11)

Demo end-to-end runs on two synthetic exams (Microsoft adapter and generic adapter) found and fixed these defects:

- intake: the stage never built `intake/files.json`; it only told you to write it by hand. It now reads `owner-files/<CODE>/` (or `paths.owner_files`), hashes every file, marks PDFs extracted and VCE/binaries skipped, and writes `rights-confirmation.md` from `owner_rights_statement`.
- catalog: the default run failed with "Sheet not found" even when `catalog.csv` existed (the README quick start path). It now keeps the existing catalog when no sheet is given.
- pages: the five sourced tables were computed but never rendered to HTML, so any exam whose author prose had no hand-written tables failed check 11b. Tables are now rendered from research rows when the prose has none (prose that already has tables is unchanged, so the gold rebuild still matches).
- pages: an unpublished pass mark rendered as "None or higher". Unpublished facts now show "not published by the vendor".
- validate 01c: failed every exam whose vendor does not publish a pass mark. It now accepts an empty pass mark when research records the not-published reason.
- bank: an item with no answer in the owner file crashed the key-shape gate instead of being held. It is now held with the reason "no answer in the owner file; key not invented". A missing explanation now stops with a clear author-stage message instead of a KeyError.
- bank: `cover_facts_conflict` given as a list crashed REVIEW.md; REVIEW.md also hardcoded "All 41 image-based items" from the first exam. Both fixed; the count is computed.
- bank: files skipped at intake (VCE) are listed in REVIEW.md even if `bank_meta.skipped_files` omits them. The bank source is the first extracted PDF, not simply the first file.
- import: crashed when a certification research file had no `last_updated`.
- generic adapter: "105 minutes" was never read (regex required `minute\b`), "Languages:" with a capital L was never read, a single language was ignored, and HTML tags were removed without a space so headings merged into domain names. Domains are now parsed per block line.
- vision: OCR crashed when Tesseract was not on PATH (common on Windows). It now returns no OCR draft and the author stage transcribes.
- Windows: the CLI re-runs itself in Python UTF-8 mode when the locale is not UTF-8, and child scripts get `PYTHONUTF8=1`, so UTF-8 official pages (en dashes in weight ranges) parse the same as on Linux.
- tests: the gold regression silently used a hardcoded `/workspace/certpassly` path and showed 8 skipped tests in CI. It now runs only with `CERTPASSLY_GOLD` and is not collected otherwise (0 skipped). New `tests/demo_kit.py`, `tests/test_demo_end_to_end.py` (both adapters, every stage through the CLI) and `tests/test_regressions_v102.py`.
- docs: SKILL_BODY.md had drifted from SKILL.md; a test now keeps them identical. SKILL.md documents the intake folder, the demo, and the remaining limits honestly.

## 1.0.1 (2026-11-11)

- Declare numpy, opencv-python-headless and Pillow as dependencies. The extract stage imports them; 1.0.0 wrongly said stdlib only, which failed on clean CI runners.
- Add GitHub Actions test workflow (Linux and Windows, Python 3.11 and 3.13).

## 1.0.0 (2026-11-11)

First packaged release of the CertPassly exam pipeline skill.

- Scripts-first pipeline (`run_pipeline.py` / `certpassly-pipeline`) with one marked AI stage (`author`).
- Versioned site-format snapshot under `reference/site-format/v1/` so the pipeline never reads the site app, artisan or GitHub.
- Vendor adapter pattern (`scripts/adapters/`) chosen from `config/vendors.yaml`, plus a generic official-source parser.
- Shared content blocks (`shared/`) with a configurable page-share cap (default 40 percent).
- Owner PDF extractor with layout detection and an unparsed-item report.
- Lesson gates in `validate.py` (official settings versus cover facts, skipped VCE files, vendor brand, sidecar meta, delivery partner, shared-section share and banned-term checks).
- Offline regression for a finished exam package (when a gold workspace is present) and a non-vendor-specific dry run that reports official-source gaps honestly.
- Git / pip / zip install: `SKILL.md` at repo root, `pyproject.toml` console entry point, `install.sh` and `install.ps1`.
