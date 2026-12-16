"""Match one RFQ item to a Ridgeline part.

Order of attempts:
1. A Ridgeline part number in the text that exists in products.csv
   -> match_method "ridgeline_part_number"
2. A competitor part number found in cross_reference.csv
   -> match_method "cross_reference"
3. Fuzzy match of the description against product descriptions (rapidfuzz)
   -> match_method "description"; low confidence or a near tie -> flag "ambiguous"
4. Nothing good enough -> ridgeline_part_number = None, match_method = None

Discontinued products are swapped for their replacement and flagged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz, process

from .loaders import load_cross_reference, load_products
from .schema import CrossReference, MatchMethod, Product

# Fuzzy thresholds (confidence is 0..1)
ACCEPT = 0.85        # at or above, with a clear lead: accepted without review
MINIMUM = 0.60       # below: no match at all
TIE_MARGIN = 0.05    # top two closer than this: confidence is cut, so it reads as ambiguous
TIE_FLOOR = 0.6      # confidence factor for an exact tie (gap 0)

PART_CONFIDENCE = 1.0
XREF_CONFIDENCE = 0.97
XREF_CAVEAT_CONFIDENCE = 0.85   # cross-reference row has a note like "close sub"

RL_PATTERN = re.compile(r"^RL\d+$")

# Abbreviations customers use -> wording in products.csv
SYNONYMS = {
    "gr": "grade",
    "hyd": "hydraulic",
    "fp": "full port",
    "ss": "stainless steel",
    "brg": "bearing",
    "brgs": "bearing",
    "bearings": "bearing",
    "belts": "belt",
    "bolts": "bolt",
    "bolt": "hex cap screw",
    "gaskets": "gasket",
    "gloves": "glove",
    "valves": "valve",
    "cartridges": "cartridge",
    "elem": "element",
    "vbelt": "v belt",
    "buna": "buna n",
}

# Words that carry no product meaning (quantities, filler from emails)
STOPWORDS = {
    "x", "qty", "ea", "each", "pc", "pcs", "the", "of", "a", "and", "as", "but", "same",
    "above", "last", "order", "need", "we", "usually", "get", "few", "whatever", "you",
    "have", "thats", "equivalent", "please", "quote", "for", "box", "boxes", "case", "cases",
}


@dataclass
class MatchResult:
    ridgeline_part_number: Optional[str]
    match_method: Optional[MatchMethod]
    confidence: Optional[float]
    needs_review: bool
    flags: list[str] = field(default_factory=list)
    note: Optional[str] = None


def normalize(text: str) -> str:
    """Lowercase, unify inches/grades/separators and expand abbreviations."""
    t = text.lower()
    t = t.replace('"', " in ").replace("''", " in ")
    t = re.sub(r"\bgr(?:ade)?\.?\s*(\d)", r"grade \1", t)        # gr5, gr 8, grade8
    t = re.sub(r"(\d)(zz|2rs)\b", r"\1 \2", t)                   # 6206zz -> 6206 zz
    t = re.sub(r"[,;()\[\]#]", " ", t)
    # mixed fractions are one size: 1-1/2 and 1 1/2 -> 1_1/2, so "1/2" never matches "1-1/2"
    t = re.sub(r"(?<![\d/.])(\d{1,2})[\s-]+(\d{1,2}/\d{1,2})(?![\d/])", r"\1_\2", t)
    t = re.sub(r"(?<=[a-z0-9])-(?=[a-z0-9])", " ", t)            # 6204-2rs, 5/16-18
    t = re.sub(r"\.(?!\d)", " ", t)                              # hyd. -> hyd
    t = re.sub(r"\bgal\b", "gallon", t)
    # glue units to their number so "3 hp" is not confused with "3 phase"
    t = re.sub(r"(\d(?:\.\d+)?)\s*(hp|phase|rpm|micron|mil|oz|gallon|ft)\b", r"\1\2", t)
    words = [SYNONYMS.get(w, w) for w in t.split() if w not in STOPWORDS]
    return " ".join(" ".join(words).split())


QTY_PATTERNS = [
    r"\bqty\.?\s*:?\s*\d+(?:\.\d+)?",          # qty 24
    r"(?:^|\s)[x\u00d7]\s*\d+\s*$",             # ... x 4   (at the end)
    r"\s-\s*\d+\b",                             # ... - 300
    r"^\s*\d+(?:\.\d+)?\s*(?:ea|pcs?|each)\s+",          # 20 ea ...
    r"^\s*\d+\s+(?=[a-z]*\d)",                          # 10 A42 ... (next token is a spec)
    r",?\s*\d+\s*(?:boxes|box|cases|case|bx|cs)\b",  # 2 boxes
]


def strip_quantity(text: str) -> str:
    """Best-effort removal of the quantity from an item line, for fuzzy matching only."""
    t = text.lower()
    for pat in QTY_PATTERNS:
        t = re.sub(pat, " ", t)
    return t


def _numeric_tokens(text: str) -> set[str]:
    return {w for w in text.split() if any(c.isdigit() for c in w)}


def _tokens(text: str) -> list[str]:
    """Candidate part-number tokens: whitespace split, outer punctuation stripped, uppercased."""
    return [t.strip(".,;:()[]\"'").upper() for t in text.split() if t.strip(".,;:()[]\"'")]


class Matcher:
    def __init__(self, products: list[Product], cross_reference: list[CrossReference]):
        self.products = {p.part_number.upper(): p for p in products}
        self.xref = {x.competitor_part_number.upper(): x for x in cross_reference}
        # Competitor prefixes seen in the cross-reference (APX, NF, MRD...), to flag unknown ones
        self.competitor_prefixes = {re.match(r"[A-Z]+", k).group() for k in self.xref if re.match(r"[A-Z]+", k)}
        self._part_numbers = list(self.products)
        self._descriptions = [normalize(p.description) for p in self.products.values()]

    @classmethod
    def from_files(cls, root: Path = Path(".")) -> "Matcher":
        root = Path(root)
        return cls(load_products(root / "products.csv"), load_cross_reference(root / "cross_reference.csv"))

    # -- public -------------------------------------------------------------

    def match(self, as_written: str, description: Optional[str] = None) -> MatchResult:
        """Match one item. `description` (item text without quantity) improves the fuzzy step."""
        flags: list[str] = []
        tokens = _tokens(as_written)

        # 1. Ridgeline part number
        for tok in tokens:
            if tok in self.products:
                return self._finish(tok, "ridgeline_part_number", PART_CONFIDENCE, flags)
            if RL_PATTERN.match(tok):
                flags.append("unknown_part_number")

        # 2. Competitor part number via cross-reference
        for tok in tokens:
            row = self.xref.get(tok)
            if row is not None:
                return self._from_xref(row, flags)
            if self._looks_competitor(tok):
                flags.append("not_in_cross_reference")

        # 3. Fuzzy description
        query_text = description or strip_quantity(as_written)
        for tok in tokens:  # part numbers that did not resolve only add noise
            if RL_PATTERN.match(tok) or self._looks_competitor(tok):
                query_text = re.sub(re.escape(tok), " ", query_text, flags=re.IGNORECASE)
        return self._fuzzy(query_text, flags)

    # -- steps --------------------------------------------------------------

    def _looks_competitor(self, tok: str) -> bool:
        m = re.match(r"([A-Z]+)[-\d]", tok)
        return bool(m and m.group(1) in self.competitor_prefixes and any(c.isdigit() for c in tok))

    def _from_xref(self, row: CrossReference, flags: list[str]) -> MatchResult:
        target = row.ridgeline_part_number.upper()
        if target not in self.products:
            return MatchResult(None, None, None, True, flags + ["xref_target_missing"],
                               f"{row.competitor_part_number} maps to {target}, which is not in products.csv")
        note = None
        confidence = XREF_CONFIDENCE
        if row.notes:
            flags = flags + [re.sub(r"\W+", "_", row.notes.strip().lower())]   # close_sub, pkg_qty_differs
            note = f"Cross-reference note: {row.notes}"
            confidence = XREF_CAVEAT_CONFIDENCE
        return self._finish(target, "cross_reference", confidence, flags, note,
                            review=confidence < XREF_CONFIDENCE)

    def _fuzzy(self, query_text: str, flags: list[str]) -> MatchResult:
        query = normalize(query_text)
        if not any(len(w) >= 3 and w.isalpha() for w in query.split()):
            return MatchResult(None, None, None, True, flags + ["no_match"], "No description to match")

        q_nums = _numeric_tokens(query)
        candidates = process.extract(query, self._descriptions, scorer=fuzz.token_set_ratio, limit=25)
        scored = []
        for _desc, text_score, idx in candidates:
            score = text_score / 100
            if q_nums:  # sizes and specs must agree: 6204 is not 6201
                overlap = len(q_nums & _numeric_tokens(self._descriptions[idx])) / len(q_nums)
                score = 0.5 * score + 0.5 * overlap
            scored.append((round(score, 3), self._part_numbers[idx]))
        scored.sort(key=lambda s: s[0], reverse=True)

        best_score, best_part = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0.0

        if best_score < MINIMUM:
            return MatchResult(None, None, round(best_score, 2), True, flags + ["no_match"],
                               f"Best description match {best_part} scored only {best_score:.2f}")

        # A near tie means we cannot tell the candidates apart: lower the confidence
        gap = best_score - runner_up
        confidence = best_score * (TIE_FLOOR + (1 - TIE_FLOOR) * min(1.0, gap / TIE_MARGIN))

        ambiguous = confidence < ACCEPT
        note = None
        if ambiguous:
            flags = flags + ["ambiguous"]
            alts = [p for s, p in scored[1:4] if best_score - s < 0.10]
            note = f"Low-confidence description match (text score {best_score:.2f}, lead {gap:.2f})" + (
                f"; alternatives: {', '.join(alts)}" if alts else "")
        return self._finish(best_part, "description", confidence, flags, note, review=ambiguous)

    def _finish(self, part: str, method: MatchMethod, confidence: float, flags: list[str],
                note: Optional[str] = None, review: bool = False) -> MatchResult:
        """Apply discontinued -> replacement and build the result."""
        product = self.products[part]
        if product.status == "discontinued":
            repl = (product.replaced_by or "").upper()
            if repl in self.products:
                flags = flags + ["discontinued_replaced"]
                note = _join(note, f"{part} is discontinued; quoting replacement {repl}")
                part = repl
            else:
                flags = flags + ["discontinued"]
                note = _join(note, f"{part} is discontinued with no replacement")
            review = True
        if flags:
            review = True
        return MatchResult(part, method, round(confidence, 2), review, flags, note)


def _join(a: Optional[str], b: str) -> str:
    return f"{a}; {b}" if a else b
