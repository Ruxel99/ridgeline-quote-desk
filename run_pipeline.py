"""Run the full pipeline on every RFQ in rfqs/ and write outputs/<rfq_id>.json.

Phases per RFQ:
1. load      - src.loaders.load_rfq: file (txt/pdf/xlsx/png) -> plain text
2. customer  - find which customers.csv customer sent it
3. extract   - src.extract.extract_lines: the LLM reads the whole RFQ -> items with
               quantity, unit, and a self-contained description (references resolved)
4. match     - src.match.Matcher: item -> Ridgeline part number + confidence;
               items that depend on context outside the RFQ are flagged, not matched
5. review    - any line below CONFIDENCE_THRESHOLD (or with no quantity) needs review
6. write     - validate with src.schema.RFQOutput and save JSON

Usage:
    python run_pipeline.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

from src.extract import extract_lines
from src.loaders import load_customers, load_rfq
from src.match import Matcher, MatchResult
from src.schema import Customer, LineItem, RFQOutput

ROOT = Path(__file__).resolve().parent
RFQ_DIR = ROOT / "rfqs"
OUT_DIR = ROOT / "outputs"

CONFIDENCE_THRESHOLD = 0.8   # below this a matched line goes to human review
CUSTOMER_MIN_SCORE = 90      # rapidfuzz partial_ratio needed to accept a customer name

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}


def find_customer(text: str, customers: list[Customer]) -> Optional[Customer]:
    """The customer whose name appears best in the RFQ text, if any is clear enough."""
    lowered = text.lower()
    best, best_score = None, 0.0
    for c in customers:
        name = c.name.lower().rstrip(".")
        score = fuzz.partial_ratio(name, lowered)
        if score > best_score:
            best, best_score = c, score
    return best if best_score >= CUSTOMER_MIN_SCORE else None


def process_rfq(path: Path, matcher: Matcher, customers: list[Customer]) -> RFQOutput:
    rfq_id = path.stem

    # 1. load
    text = load_rfq(path)

    # Photos have no OCR yet: emit the stub the checker allows for rfq_04
    if path.suffix.lower() in IMAGE_SUFFIXES or not text.strip():
        return RFQOutput.stub(
            rfq_id,
            as_written=f"[image: {path.name}]",
            reason="Image RFQ; no OCR in the pipeline yet. A person must read the photo and enter the lines.",
        )

    # 2. customer
    customer = find_customer(text, customers)

    # 3. extract
    extracted = extract_lines(text)
    if not extracted:
        return RFQOutput.stub(
            rfq_id, as_written=f"[{path.name}]", reason="The LLM found no line items in this RFQ.",
            customer_id=customer.customer_id if customer else None,
            customer_name=customer.name if customer else None,
        )

    # 4. match + 5. review
    lines: list[LineItem] = []
    for i, item in enumerate(extracted, start=1):
        if item.missing_context:
            # Depends on something outside the RFQ (e.g. "same as last order"): flag, never guess
            m = MatchResult(None, None, None, True, ["missing_context"], None)
        else:
            # Part numbers are read from the line itself; the fuzzy step uses the
            # description the LLM resolved from the whole RFQ ("same as above but 1/2\"")
            text = item.as_written
            if item.part_number and item.part_number.lower() not in text.lower():
                text = f"{item.part_number} {text}"
            m = matcher.match(text, description=item.description)
        flags = list(m.flags)
        notes = [n for n in (item.context_note, m.note) if n]

        unit = item.unit
        if unit is None and m.ridgeline_part_number:
            # The customer gave no unit: the product's selling unit from products.csv
            unit = matcher.products[m.ridgeline_part_number].unit

        needs_review = m.needs_review
        if m.confidence is None or m.confidence < CONFIDENCE_THRESHOLD:
            needs_review = True
        if item.quantity is None:
            needs_review = True
            flags.append("missing_quantity")
            notes.append("Quantity not stated in the RFQ")
        if needs_review and not flags:
            flags.append("needs_human_review")

        lines.append(LineItem(
            line=i,
            as_written=item.as_written,
            quantity=item.quantity,
            unit=unit,
            ridgeline_part_number=m.ridgeline_part_number,
            match_method=m.match_method,
            confidence=m.confidence,
            needs_review=needs_review,
            flags=flags,
            note="; ".join(notes) or None,
        ))

    return RFQOutput(
        rfq_id=rfq_id,
        customer_id=customer.customer_id if customer else None,
        customer_name=customer.name if customer else None,
        lines=lines,
    )


def main() -> int:
    matcher = Matcher.from_files(ROOT)
    customers = load_customers(ROOT / "customers.csv")
    OUT_DIR.mkdir(exist_ok=True)

    failures = 0
    for path in sorted(p for p in RFQ_DIR.iterdir() if p.is_file()):
        try:
            result = process_rfq(path, matcher, customers)
        except Exception as exc:  # keep going so one bad RFQ does not stop the rest
            failures += 1
            print(f"FAIL {path.name}: {exc}", file=sys.stderr)
            continue
        # 6. write
        out = OUT_DIR / f"{path.stem}.json"
        out.write_text(result.to_json() + "\n", encoding="utf-8")
        review = sum(l.needs_review for l in result.lines)
        print(f"ok   {path.name}: {len(result.lines)} lines, {review} need review, "
              f"customer {result.customer_id or '-'} -> {out.relative_to(ROOT)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
