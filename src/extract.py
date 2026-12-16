"""Extract requested line items (text, quantity, unit) from RFQ text with an LLM.

Uses any OpenAI-compatible endpoint. Connection settings come from .env:
    LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME

Usage:
    python -m src.extract rfqs/rfq_01_email.txt
"""

from __future__ import annotations

import json
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field

from .loaders import load_rfq

ROOT = Path(__file__).resolve().parent.parent

SYSTEM_PROMPT = """\
You extract requested line items from a customer's request for quote (RFQ) \
sent to an industrial supplier.

Read the WHOLE RFQ first (headers, notes columns, earlier lines, every message of a \
forwarded chain); a line often only makes sense with that context.

Return a JSON object with exactly this shape:
{"lines": [{"as_written": string, "quantity": number | null, "unit": string | null,
            "part_number": string | null, "description": string | null,
            "missing_context": boolean, "context_note": string | null}]}

Rules:
- One entry per item the customer asks to be quoted, in the same order as in the RFQ.
- "as_written": the item text copied exactly as the customer wrote it \
(the whole item line, quantity included). Do not fix typos or reword.
- "quantity": the requested quantity as a number, only if the customer states it. \
Use null if it is missing, unclear or ambiguous.
- "unit": the unit of measure only if the customer states it, normalized to an \
uppercase code: EA (each/ea/pcs/units), CS (case/cases), BX (box/boxes), \
PR (pair/pairs), PK (pack/pkg), RL (roll), FT (feet), GAL (gallon). \
Use null if no unit is stated; do not infer one from the product type.
- "part_number": the part number the customer wrote for THIS item (theirs, a \
competitor's or a Ridgeline RL number), exactly as written; null if none. Never copy \
the part number of another line, even when this line says "same as above": a \
different size is a different part.
- "description": a short, self-contained description of the product this line asks \
for, written so it can be matched against a catalog WITHOUT seeing the rest of the RFQ. \
Resolve references using the RFQ itself: "same as above but 1/2\\"" becomes the above \
line's product with the 1/2" size; include specs from a notes column or from later \
messages in a chain. Leave out quantities and part numbers. Use only facts stated in \
the RFQ; never add specs, brands or sizes that are not there. Null if there is nothing \
to describe.
- "missing_context": true when the item depends on information that is NOT in this \
RFQ (e.g. "same as last order", "what we usually get", an attachment that is not \
included), so the product cannot be identified from the text; otherwise false.
- "context_note": one short sentence when "description" resolves a reference or \
"missing_context" is true (say what was resolved, or what is missing); otherwise null.
- Never invent a value. If something is not in the text, use null.
- Do not include things that are not items: greetings, signatures, ship-to or \
billing addresses, delivery dates, notes, headers, totals, or quoted text that \
only repeats an item already listed.
- If a later message in a forwarded chain changes an item (quantity, removal, \
substitution), output the final requested version once, at the item's original position.
- Return only the JSON object.
"""


class ExtractedLine(BaseModel):
    model_config = ConfigDict(extra="ignore")

    as_written: str = Field(min_length=1)
    quantity: Optional[float] = None
    unit: Optional[str] = None
    part_number: Optional[str] = None
    description: Optional[str] = None      # self-contained, resolved with the whole RFQ
    missing_context: bool = False          # refers to something outside the RFQ
    context_note: Optional[str] = None


class Extraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lines: list[ExtractedLine]


@lru_cache(maxsize=1)
def _client() -> tuple[OpenAI, str]:
    load_dotenv(ROOT / ".env")
    missing = [k for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL_NAME") if not os.getenv(k)]
    if missing:
        raise RuntimeError(f"missing in .env: {', '.join(missing)}")
    client = OpenAI(api_key=os.environ["LLM_API_KEY"], base_url=os.environ["LLM_BASE_URL"])
    return client, os.environ["LLM_MODEL_NAME"]


def extract_lines(rfq_text: str) -> list[ExtractedLine]:
    """Ask the LLM for the RFQ's line items, in RFQ order."""
    if not rfq_text.strip():
        return []
    client, model = _client()
    response = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"RFQ:\n<<<\n{rfq_text}\n>>>"},
        ],
    )
    content = response.choices[0].message.content or "{}"
    lines = Extraction.model_validate(json.loads(content)).lines
    for line in lines:
        if line.unit is not None:
            line.unit = line.unit.strip().upper() or None
    return lines


def extract_file(path: Path) -> list[ExtractedLine]:
    """Load an RFQ file of any supported format and extract its lines."""
    return extract_lines(load_rfq(Path(path)))


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m src.extract <rfq file>", file=sys.stderr)
        return 2
    lines = extract_file(Path(argv[0]))
    print(json.dumps({"lines": [l.model_dump() for l in lines]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
