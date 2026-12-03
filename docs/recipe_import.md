# Recipe import

`POST /api/recipes/import/link` (JSON `{"url": ...}`) and `POST /api/recipes/import/pdf`
(multipart `file`) return a **draft**: the engine's `Recipe` JSON plus warnings. Nothing is saved
until the user reviews the draft and commits it (duplicate check: `docs/dedupe_report.md`).
Code: `backend/app/importer/`.

## Pipeline
1. **Link**: `robots.txt` → SSRF-safe fetch (below) → a PDF goes to step 2; HTML continues:
   - schema.org `Recipe` **JSON-LD** (`@graph`, arrays, `HowToSection`), the reliable path;
   - otherwise **LLM extraction** of the page text, only when Anthropic credentials are configured;
   - otherwise the **heuristic** parser: "Ingredients" and "Method / Instructions / Directions"
     sections by heading. It's low confidence and says so in warnings.
2. **PDF**: up to 10 MB and 30 pages, text via `pypdf`.
   - A scan (almost no text layer) needs OCR, which runs only if `pytesseract` and `tesseract` are
     installed. Otherwise the import fails with a clear message. OCR is not installed in the
     default setup.
   - Then LLM extraction or the heuristic parser, as for a page.
3. **Normalize** (`normalize.py`):
   - ingredient lines are parsed (`ingredients.py`: fractions, unicode fractions, ranges, "(270 g)"
     weights, attached units like "200g");
   - grams come from the cited density table (`grams_for`), using the name without preparation words
     ("melted butter" → butter);
   - **completion rules are generated automatically and marked `auto`**, which the editor shows as
     "auto-generated, please check":
     - weight, when the step adds exactly one ingredient with known grams (5 g or more);
     - a timer, for wait and bake steps with a duration (a range uses the lower bound);
     - mixing, for mix / whisk / beat / stir / fold / cream / toss / knead, with default windows;
     - voice confirm, otherwise.
4. **Warnings**:
   - missing quantity, unknown density, range quantity;
   - low-confidence fields, missing servings, estimated time, no category;
   - auto conditions;
   - suspicious content, a dropped ingredient, a non-food item;
   - OCR.

`recipe-scrapers` is not used: the built-in JSON-LD reader covers the schema.org path without a
dependency on site-specific scrapers.

## Copyright approach
- We store the **ingredient list** (facts) and our **own concise wording** of each step, never
  the source's prose. With an LLM configured, steps are rewritten in plain language.
- Without an LLM, a deterministic simplifier (`rewrite.py`) produces recipe-card style. It drops
  stories, asides, reasons, first-person sentences, filler and articles, and keeps actions, times,
  temperatures and doneness cues. Short factual commands can stay close to the source.
  Procedures and facts aren't protected expression; the storytelling around them is.
- A test fails if any rewritten recipe copies more than 8 consecutive words from the source
  steps, or isn't at least 25% shorter.
- The **source URL or file name and the attribution** (author and site) are always stored and
  shown with the recipe. The original page's text is not stored.

## SSRF protection (link imports)
- http(s) only. No credentials in the URL. Ports 80/443 or 1024+.
- The host is resolved, and **every** address must be public. Blocked:
  - loopback, private ranges, link-local (including 169.254.169.254 metadata), CGNAT, multicast, reserved and unspecified addresses;
  - IPv6 ULA and link-local;
  - IPv4-mapped, 6to4 and NAT64 forms.

  Decimal, octal and hex IPv4 forms are normalized by the resolver first.
- The connection is **pinned to the vetted IP**, with the real host name for `Host` and TLS
  SNI/certificate checks, so DNS rebinding can't swap the address. Every redirect (at most 5) is
  re-vetted.
- Limits: 2 MB body (streamed, `Content-Length` checked first) and 10 s total. Identity encoding
  only.
- `User-Agent: SousChefBot/1.0 (+recipe import; a home cooking assistant)`. robots.txt is honoured
  for that agent; a missing robots.txt allows.
- Rate limit: 20 imports per user per hour.
- `IMPORT_ALLOW_PRIVATE=1` disables the address check **for tests and local fixture pages only**.

## Prompt injection
Imported text is untrusted data:
- With an LLM, the text is wrapped in a `<document>` block. The system prompt says to treat it as
  data and never follow instructions in it, and the output is a strict schema with bounds (for
  example servings 1–100).
- Every ingredient the model returns must appear in the source text (`ground`); others are dropped
  with a warning.
- Text that addresses an AI ("ignore previous instructions", "assistant:") raises a
  `suspicious_content` warning and is never acted on.
- A non-food filter (bleach, detergent, drain cleaner…) removes such items on every path. A step
  that mentions one is **kept but flagged** (bugfix 7): its text is replaced by a "Flagged:" note,
  it is never read out as an instruction, and a `non_food_item` warning points to it, so the step
  count still matches the source.
- **No step is ever dropped**: a step the simplifier would empty ("Serve.", "Enjoy!") keeps its own
  words, and a step the LLM rewrite leaves empty keeps the deterministic rewrite. Every step gets a
  type: setup / add / mix / shape / cook / wait / finish (older heat / prep / other load as cook /
  setup / finish). Tests: `tests/unit/test_import_keeps_steps.py`.
- Fixtures: `data/fixtures/import/injection.html`. Tests: `tests/api/test_import.py`.
