"""Pydantic schema for structured invoice data.

The model returns JSON that matches `Invoice` (enforced by structured outputs),
so every field here is something the LLM fills in from the document.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class Party(BaseModel):
    name: Optional[str] = Field(None, description="Company or person name")
    address: Optional[str] = Field(None, description="Full postal address, one line")
    tax_id: Optional[str] = Field(None, description="VAT / GST / EIN / tax number if shown")
    email: Optional[str] = None
    phone: Optional[str] = None


class LineItem(BaseModel):
    description: str
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    amount: Optional[float] = Field(None, description="Line total as printed")


class Invoice(BaseModel):
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = Field(None, description="ISO 8601 date, YYYY-MM-DD")
    due_date: Optional[str] = Field(None, description="ISO 8601 date, YYYY-MM-DD")
    currency: Optional[str] = Field(None, description="ISO 4217 code, e.g. USD, EUR, INR")
    vendor: Party
    customer: Party
    line_items: List[LineItem]
    subtotal: Optional[float] = None
    tax: Optional[float] = Field(None, description="Total tax amount")
    discount: Optional[float] = None
    shipping: Optional[float] = None
    total: Optional[float] = Field(None, description="Grand total / amount due")
    payment_terms: Optional[str] = None
    notes: Optional[str] = Field(
        None, description="Anything unclear, illegible or ambiguous in the document"
    )
