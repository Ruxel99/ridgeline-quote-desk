# Ridgeline Quote Desk

## Repository

https://github.com/Ruxel99/ridgeline-quote-desk

## How to Run

Requirements: Python 3.10+ (developed on 3.14) and an API key for an OpenAI-compatible LLM endpoint.

**LLM provider in use:** [DeepSeek](https://api.deepseek.com), model `deepseek-chat`, called through the `openai` Python SDK with a custom base URL. The code is provider-agnostic: any OpenAI-compatible endpoint that supports JSON mode works by changing the three variables in `.env`.

1. Create a virtual environment and install the dependencies:

   ```bash
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Configure the LLM. Copy `.env.example` to `.env` and fill it in (`.env` is git-ignored):

   ```
   LLM_API_KEY=<your key>
   LLM_BASE_URL=https://api.deepseek.com
   LLM_MODEL_NAME=deepseek-chat
   ```

3. Run the pipeline on every RFQ in `rfqs/`. It writes one `outputs/<rfq_id>.json` per RFQ:

   ```bash
   python run_pipeline.py
   ```

4. Optional: see only the LLM extraction for one file:

   ```bash
   python -m src.extract rfqs/rfq_01_email.txt
   ```

5. Score the outputs for `rfq_01` to `rfq_03` against `answer_key/`. This writes `evaluation/results.json` and makes no LLM calls, so run step 3 first:

   ```bash
   python evaluation/evaluate.py
   ```

6. Check the deliverables and build the submission zip:

   ```bash
   python check_submission.py
   ```

| Path | What it does |
|---|---|
| `run_pipeline.py` | Runs load → customer → extract → match → review → write for each RFQ |
| `src/loaders.py` | One plain-text reader per format (`load_txt`, `load_pdf`, `load_xlsx`, `load_image`) and the CSV loaders |
| `src/extract.py` | LLM extraction of line items (quantity, unit, part number, self-contained description) |
| `src/match.py` | Deterministic part matching: Ridgeline number → cross-reference → fuzzy description |
| `src/schema.py` | Pydantic models for the output format and the reference CSVs |
| `evaluation/evaluate.py` | Compares `outputs/` with `answer_key/` and writes `evaluation/results.json`. The only code that reads the answer key |

## Approach

The LLM reads, the code decides. The model only turns messy RFQ text into structured line items. Every part number comes from deterministic lookups against `products.csv` and `cross_reference.csv`, so a match can always be traced and the LLM can never invent a part.

1. **Load (`src/loaders.py`).** Each format becomes plain text: emails as they are, PDFs page by page (pdfplumber), Excel as tab-separated rows (openpyxl). The photo (`rfq_04`) has no OCR yet. It becomes the one-line `stub` the challenge allows, with `needs_review: true` and the reason in `note`.
2. **Customer.** A rapidfuzz `partial_ratio` search finds the `customers.csv` name in the text (score ≥ 90), which gives `customer_id` and `customer_name`. No confident hit gives `null`.
3. **Extract (`src/extract.py`).** One LLM call per RFQ, `temperature=0`, JSON mode, validated with Pydantic. For each item the prompt asks for:
   - `as_written`: copied verbatim from the RFQ.
   - `quantity` and `unit`: only if the customer stated them, never guessed.
   - `part_number`: the number the customer wrote for this item, if any.
   - `description`: written to stand on its own, so "same as above but 1/2"" becomes the full product with the new size, and notes columns and later messages in a forwarded chain are folded in.
   - `missing_context`: set when the item points outside the RFQ, such as "same grease as last order".

   When a later email in a chain changes an item, only the final version is kept.
4. **Match (`src/match.py`).** In order:
   - A Ridgeline `RL…` number found in `products.csv` gives `ridgeline_part_number`, confidence 1.0.
   - A competitor number found in `cross_reference.csv` gives `cross_reference`, confidence 0.97. When the row's notes say "close sub" or "pkg qty differs", confidence drops to 0.85 and the line is flagged for review.
   - Otherwise the description is fuzzy-matched with rapidfuzz `token_set_ratio`, combined 50/50 with how many sizes and specs agree, so a 6204 bearing never matches a 6201. The text is cleaned first (inches, `gr5`→`grade 5`, `3 hp` vs `3 phase`, mixed fractions, abbreviations), and quantities are dropped. A near tie between the top candidates lowers the confidence.
   - Confidence below 0.85 is flagged `ambiguous`, and the note lists the alternatives. Below 0.60 there is no match: part and method are `null`, flagged `no_match`.
   - Discontinued parts are swapped for their `replaced_by` part, flagged `discontinued_replaced`.
5. **Review.** A line gets `needs_review: true` when any of these hold:
   - Its confidence is below the **threshold of 0.8**.
   - It has any flag (for example `ambiguous`, `no_match` or `not_in_cross_reference`).
   - It has no quantity (`missing_quantity`).
   - It needs context from outside the RFQ (`missing_context`). These lines are never matched.
6. **Write.** Every RFQ is validated against `RFQOutput` (`src/schema.py`) before it is saved, so a malformed output fails loudly instead of being submitted.

**Trade-offs.** We would rather send a line to a person than quote the wrong part. Precision on auto-accepted lines matters more than the number of lines handled without review. The cross-reference is incomplete on purpose, so unknown competitor numbers fall back to the description step and are flagged.

## Evaluation

`evaluation/evaluate.py` compares the pipeline outputs for `rfq_01` to `rfq_03` with `answer_key/`. It is the only code that reads the answer key; the pipeline never does. There is no key for `rfq_04` to `rfq_06`, so those are checked by hand. Results go to `evaluation/results.json`, with each wrong line listed under `errors`.

Output lines are paired with answer-key lines by text similarity (most similar pairs first, ties go to the closer position). A missing or extra line is therefore counted once instead of shifting every later line. A line is **auto-accepted** when it has a part number, `needs_review` is false and its confidence is at least the threshold.

**Results** on 3 RFQs with 19 answer-key lines, from the current `outputs/`:

| Metric | Definition | Result |
|---|---|---|
| `threshold` | Confidence below which a line goes to human review | 0.8 |
| `extraction_accuracy` | Answer-key lines extracted with the right quantity **and** unit ÷ all answer-key lines | 1.00 (19/19) |
| `match_precision` | Auto-accepted lines with the correct part ÷ all auto-accepted lines (extra lines count as wrong) | 1.00 (13/13) |
| `match_recall` | Answer-key lines with the correct part, reviewed or not ÷ answer-key lines that expect a part | 1.00 (17/17) |

`additional_metrics` in `results.json`:

| Metric | Definition | Result |
|---|---|---|
| `quantity_accuracy` / `unit_accuracy` | The two halves of `extraction_accuracy` | 1.00 / 1.00 |
| `line_count_match` | RFQs whose number of output lines equals the key | 1.00 (3/3) |
| `missed_lines` / `extra_lines` | Key lines with no output line / output lines not in the key | 0 / 0 |
| `customer_accuracy` | RFQs with the correct `customer_id` | 1.00 (3/3) |
| `review_rate` | Output lines sent to human review | 0.32 (6/19) |
| `auto_accepted_lines` | Lines quoted without a person | 13 |
| `false_accept_rate` | 1 − `match_precision` | 0.00 |
| `precision_all_predictions` | Correct ÷ all lines with a part number, reviewed or not | 1.00 (17/17) |
| `precision_by_method` | `match_precision` split by `ridgeline_part_number`, `cross_reference` and `description` | 1.00 each |
| `match_method_accuracy` | Paired lines whose `match_method` equals the key's | 1.00 |
| `no_match_correct` | Key lines that expect no part, left `null` and sent to review | 1.00 (2/2) |

**The 6 reviewed lines.** Each goes to a person for a reason the answer key agrees with:
- rfq_01 line 5, "same grease as last order": `missing_context`, not guessed.
- rfq_02 line 3: discontinued part, replaced by RL120374.
- rfq_02 line 4: competitor number missing from the cross-reference, matched by description.
- rfq_03 line 3, "same as above but 1/2"": correct part, but flagged `ambiguous` (confidence 0.51).
- rfq_03 line 5: the cross-reference row has a caveat.
- rfq_03 line 8, chlorine test kit: not carried, `no_match`.

The trade-off is visible: no wrong part is quoted automatically, and about a third of lines get a quick human check.

**How far to trust these numbers.**
- The sample is small: 19 lines across 3 RFQs.
- The matching rules were tuned while reading these same RFQs (though never the key), so the scores are optimistic.
- The LLM step can change between runs, so re-run step 3 and step 5 together.
- `rfq_05` and `rfq_06` have no key. Their outputs need a manual check.

**Checking the checker.** Errors planted in a copy of `outputs/` were each caught and counted once: a wrong auto-accepted part, a wrong quantity, a dropped line and an extra non-item line.

## Production

How the pipeline would run on live RFQs. Nothing reaches a customer without a person approving it.

```mermaid
flowchart TD
    A["Email intake<br/>quotes@ inbox: body + attachments"] --> B{"Format reader<br/>by file type"}
    B -->|".txt / email body"| C1["Text reader"]
    B -->|".pdf"| C2["PDF reader"]
    B -->|".xlsx"| C3["Excel reader"]
    B -->|"photo / scan"| C4["OCR or vision model"]
    C1 & C2 & C3 & C4 --> D["LLM extraction<br/>customer + line items:<br/>as_written, quantity, unit, description"]
    D --> E["Customer lookup<br/>customers.csv / CRM"]
    E --> F{"Part matching"}
    F -->|"RL number in products"| G1["ridgeline_part_number"]
    F -->|"competitor number"| G2["cross_reference"]
    F -->|"neither"| G3["description<br/>rapidfuzz"]
    G1 & G2 & G3 --> H{"Confidence check"}
    H -->|"high, no flags"| I["ERP: stock + customer price"]
    H -->|"low / ambiguous / no match"| R["Review queue<br/>flags + alternatives"]
    R -->|"human picks the part"| I
    I --> J["Draft quote"]
    J --> K["Human reviews and approves"]
    K --> L["Quote sent to customer"]
    K -.->|"corrections"| M["Feedback: new cross-references,<br/>synonyms, thresholds"]
    M -.-> F
```
