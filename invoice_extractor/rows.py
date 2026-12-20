"""Flatten results into one table that works for both invoices and salary slips.

Each row is one line of a document: an invoice line item, or a salary slip earning or
deduction. The web page builds the same columns in JavaScript (web/static/app.js).
"""

from __future__ import annotations

from typing import Iterator, List

from .extractor import ExtractionResult

CSV_COLUMNS: List[str] = [
    "file", "document_type", "issuer", "recipient", "reference", "date", "period",
    "currency", "line_type", "description", "quantity", "unit_price", "amount",
    "document_total", "authenticity_risk", "extracted_by",
]


def csv_rows(filename: str, r: ExtractionResult) -> Iterator[list]:
    risk = r.authenticity.risk if r.authenticity else ""
    if r.document_type == "salary_slip" and r.salary_slip:
        s = r.salary_slip
        period = f"{s.pay_period_start or ''} to {s.pay_period_end or ''}".strip()
        base = [filename, "salary_slip", s.employer.name, s.employee.name, s.employee.employee_id,
                s.pay_date, period if period != "to" else "", s.currency]
        for kind, items in (("earning", s.earnings), ("deduction", s.deductions)):
            for it in items:
                yield base + [kind, it.description, None, None, it.amount, s.net_pay, risk, "AI"]
    elif r.invoice:
        inv = r.invoice
        base = [filename, "invoice", inv.vendor.name, inv.customer.name, inv.invoice_number,
                inv.invoice_date, "", inv.currency]
        for li in inv.line_items:
            yield base + ["item", li.description, li.quantity, li.unit_price, li.amount,
                          inv.total, risk, "AI"]


def summary_line(r: ExtractionResult) -> str:
    """One-line console summary of a result."""
    if r.document_type == "salary_slip" and r.salary_slip:
        s = r.salary_slip
        return (f"salary slip | {s.employer.name} | {s.pay_period_start}..{s.pay_period_end} | "
                f"net {s.net_pay} {s.currency or ''} | "
                f"{len(s.earnings)} earnings, {len(s.deductions)} deductions")
    inv = r.invoice
    return (f"invoice | {inv.invoice_number} | {inv.vendor.name} | "
            f"{inv.total} {inv.currency or ''} | {len(inv.line_items)} items")
