"""Pydantic schemas for the documents we extract: invoices and salary slips.

The model returns JSON that matches `ModelOutput` (enforced by structured outputs),
so every field here is something the LLM fills in from the document.
"""

from __future__ import annotations

from typing import List, Literal, Optional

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


class DocumentReview(BaseModel):
    """The model's own look at whether the document seems generated or tampered with."""

    concerns: List[str] = Field(
        description=(
            "Specific visual or content oddities suggesting the document may be AI-generated "
            "or edited: garbled or nonsensical text, warped or melted characters, mixed fonts "
            "or misaligned digits inside one field, distorted logos, misspelled company names, "
            "impossible addresses or phone numbers, numbers that look pasted in. Empty list if "
            "none. Normal scan or photo artifacts (blur, skew, shadows, stamps, handwriting, "
            "low resolution) are NOT concerns. Being a salary slip rather than an invoice (or "
            "the reverse) is NOT a concern."
        )
    )
    verdict: Literal["no_concerns", "some_concerns", "likely_fabricated"] = Field(
        description=(
            "Overall impression. Be conservative: most real documents are 'no_concerns'. Use "
            "'likely_fabricated' only for clear, specific evidence."
        )
    )


# --------------------------------------------------------------------------- salary slips
# Deliberately no fields for national ID numbers (SSN, PAN, Aadhaar, NI number...) or
# bank account numbers: they aren't needed for the pay figures and are the most damaging
# data to leak.


class Employer(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = Field(None, description="Full postal address, one line")
    registration_id: Optional[str] = Field(
        None, description="Company tax / registration number of the employer, if shown"
    )


class Employee(BaseModel):
    name: Optional[str] = None
    employee_id: Optional[str] = Field(None, description="Employer's internal staff number")
    job_title: Optional[str] = None
    department: Optional[str] = None


class PayItem(BaseModel):
    description: str = Field(description="e.g. Basic salary, HRA, Overtime, Income tax, Pension")
    amount: float = Field(description="Amount for this pay period, as a positive number")


class SalarySlip(BaseModel):
    employer: Employer
    employee: Employee
    pay_period_start: Optional[str] = Field(None, description="ISO 8601 date, YYYY-MM-DD")
    pay_period_end: Optional[str] = Field(None, description="ISO 8601 date, YYYY-MM-DD")
    pay_date: Optional[str] = Field(None, description="Date paid, ISO 8601 YYYY-MM-DD")
    currency: Optional[str] = Field(None, description="ISO 4217 code, e.g. USD, EUR, INR")
    earnings: List[PayItem] = Field(description="Every earnings line for this period, in order")
    deductions: List[PayItem] = Field(
        description="Every deduction for this period from every section of the slip "
        "(taxes, social insurance, other deductions), in order"
    )
    gross_pay: Optional[float] = Field(None, description="Total earnings for this period")
    total_deductions: Optional[float] = Field(None, description="Sum of all deductions listed")
    net_pay: Optional[float] = Field(None, description="Amount actually paid out to the employee")
    notes: Optional[str] = Field(
        None, description="Anything unclear, illegible or ambiguous in the document"
    )


# --------------------------------------------------------------------------- model reply

DocumentType = Literal["invoice", "salary_slip", "other"]


class ModelOutput(BaseModel):
    """What the model returns: the document type, the extracted data and its review."""

    document_type: DocumentType = Field(
        description="'invoice' for invoices and bills, 'salary_slip' for payslips / pay "
        "stubs / salary statements, 'other' for anything else"
    )
    invoice: Optional[Invoice] = Field(None, description="Fill only when document_type is 'invoice'")
    salary_slip: Optional[SalarySlip] = Field(
        None, description="Fill only when document_type is 'salary_slip'"
    )
    document_review: DocumentReview
