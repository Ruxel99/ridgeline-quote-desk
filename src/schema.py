"""Pydantic models for the Ridgeline Quote Desk.

Output models mirror the format enforced by check_submission.py
(outputs/<rfq_id>.json). Reference models mirror the columns of
products.csv, customers.csv and cross_reference.csv.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MatchMethod = Literal["ridgeline_part_number", "cross_reference", "description", "llm"]

STUB_FLAG = "stub"


# --------------------------------------------------------------------------
# Output format (one JSON file per RFQ in outputs/)
# --------------------------------------------------------------------------


class LineItem(BaseModel):
    """One requested item in an RFQ, matched (or not) to a Ridgeline part."""

    model_config = ConfigDict(extra="forbid")

    line: int = Field(ge=1, description="1-based position; must run 1, 2, 3...")
    as_written: str = Field(min_length=1, description="The item text exactly as the customer wrote it")
    quantity: Optional[float] = Field(description="Requested quantity, null if not stated or unclear")
    unit: Optional[str] = Field(description="Unit of measure (EA, CS, PR, BX...), null if unknown")
    ridgeline_part_number: Optional[str] = Field(description="Matched RL part number, null if no match")
    match_method: Optional[MatchMethod] = Field(description="How the part was matched, null if unmatched")
    confidence: Optional[float] = Field(ge=0, le=1, description="Match confidence 0..1, null if unmatched")
    needs_review: bool = Field(description="True when a human should check this line")
    flags: list[str] = Field(default_factory=list, description="Short machine-readable issue tags")
    note: Optional[str] = Field(default=None, description="Free-text explanation for the reviewer")

    @model_validator(mode="after")
    def _stub_rules(self) -> "LineItem":
        if STUB_FLAG in self.flags:
            if not self.needs_review:
                raise ValueError("a stub line must have needs_review = true")
            if not (self.note and self.note.strip()):
                raise ValueError("a stub line needs the reason in note")
        return self


class RFQOutput(BaseModel):
    """The full result for one RFQ: who sent it and the matched lines."""

    model_config = ConfigDict(extra="forbid")

    rfq_id: str = Field(description="RFQ file name without extension, e.g. rfq_01_email")
    customer_id: Optional[str] = Field(description="Customer id from customers.csv, null if unknown")
    customer_name: Optional[str] = Field(default=None, description="Customer name from customers.csv")
    lines: list[LineItem] = Field(min_length=1)
    non_item_rows: list[str] = Field(
        default_factory=list,
        description="Rows that look like items but are not (ship-to, notes, signatures...)",
    )

    @field_validator("lines")
    @classmethod
    def _lines_in_sequence(cls, lines: list[LineItem]) -> list[LineItem]:
        for i, item in enumerate(lines, start=1):
            if item.line != i:
                raise ValueError(f"lines[{i - 1}].line is {item.line}; expected {i}")
        return lines

    @model_validator(mode="after")
    def _stub_is_single_line(self) -> "RFQOutput":
        if any(STUB_FLAG in item.flags for item in self.lines) and len(self.lines) != 1:
            raise ValueError("a stubbed RFQ has a single line")
        return self

    @classmethod
    def stub(cls, rfq_id: str, as_written: str, reason: str,
             customer_id: Optional[str] = None, customer_name: Optional[str] = None) -> "RFQOutput":
        """A one-line placeholder for an RFQ the pipeline cannot read (only rfq_04 may be stubbed)."""
        return cls(
            rfq_id=rfq_id,
            customer_id=customer_id,
            customer_name=customer_name,
            lines=[LineItem(
                line=1, as_written=as_written, quantity=None, unit=None,
                ridgeline_part_number=None, match_method=None, confidence=None,
                needs_review=True, flags=[STUB_FLAG], note=reason,
            )],
        )

    def to_json(self) -> str:
        """JSON with every key present (nulls included), as the checker expects."""
        return self.model_dump_json(indent=2)


# --------------------------------------------------------------------------
# Reference data (the CSV files)
# --------------------------------------------------------------------------


class Product(BaseModel):
    """A row of products.csv."""

    part_number: str
    description: str
    category: str
    unit: str
    list_price: float
    status: Literal["active", "discontinued"]
    replaced_by: Optional[str] = None
    primary_warehouse: str

    @field_validator("replaced_by", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return v or None


class Customer(BaseModel):
    """A row of customers.csv."""

    customer_id: str
    name: str
    region: str
    pricing_tier: str


class CrossReference(BaseModel):
    """A row of cross_reference.csv: a competitor part mapped to a Ridgeline part."""

    competitor: str
    competitor_part_number: str
    ridgeline_part_number: str
    notes: Optional[str] = None
    last_verified: Optional[str] = None

    @field_validator("notes", "last_verified", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return v or None
