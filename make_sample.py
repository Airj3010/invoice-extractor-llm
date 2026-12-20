"""Render a fictional sample invoice to samples/sample_invoice.png for testing.

The ground truth is written next to it as sample_invoice.expected.json so you can
compare the extractor's output against known values.
"""

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ITEMS = [
    ("Website redesign - design phase", 1, 2400.00),
    ("Frontend development (hours)", 32, 85.00),
    ("Stock photo license", 5, 19.99),
    ("Hosting setup", 1, 150.00),
]
TAX_RATE = 0.08

subtotal = round(sum(q * p for _, q, p in ITEMS), 2)
tax = round(subtotal * TAX_RATE, 2)
total = round(subtotal + tax, 2)


def font(size):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


img = Image.new("RGB", (1240, 1754), "white")
d = ImageDraw.Draw(img)
big, med, small = font(48), font(26), font(22)

d.text((80, 80), "Northwind Pixel Studio", font=big, fill="#1b3a5c")
d.text((80, 145), "42 Harbor Lane, Portland, OR 97201", font=small, fill="#333")
d.text((80, 175), "billing@northwind-pixel.example  |  EIN 12-3456789", font=small, fill="#333")
d.text((860, 80), "INVOICE", font=big, fill="#1b3a5c")
d.text((860, 150), "No: NPS-2026-0147", font=med, fill="#000")
d.text((860, 185), "Date: Nov 18, 2026", font=med, fill="#000")
d.text((860, 220), "Due: Dec 18, 2026", font=med, fill="#000")

d.text((80, 290), "Bill to:", font=med, fill="#1b3a5c")
d.text((80, 325), "Tidewater Coffee Co.", font=med, fill="#000")
d.text((80, 360), "880 Market St, Suite 3, San Francisco, CA 94102", font=small, fill="#333")

y = 460
d.rectangle((80, y, 1160, y + 50), fill="#1b3a5c")
for x, h in ((95, "Description"), (720, "Qty"), (830, "Unit price"), (1010, "Amount")):
    d.text((x, y + 12), h, font=med, fill="white")
y += 70
for desc, q, p in ITEMS:
    d.text((95, y), desc, font=small, fill="#000")
    d.text((730, y), str(q), font=small, fill="#000")
    d.text((840, y), f"${p:,.2f}", font=small, fill="#000")
    d.text((1010, y), f"${q * p:,.2f}", font=small, fill="#000")
    y += 50
    d.line((80, y - 10, 1160, y - 10), fill="#ddd")

y += 30
for label, val in (("Subtotal", subtotal), (f"Sales tax ({TAX_RATE:.0%})", tax), ("Total due", total)):
    d.text((780, y), label, font=med, fill="#000")
    d.text((1010, y), f"${val:,.2f}", font=med, fill="#000")
    y += 45

d.text((80, y + 80), "Payment terms: Net 30. Bank transfer preferred.", font=small, fill="#333")
d.text((80, y + 115), "Thank you for your business!", font=small, fill="#333")

out = Path("samples")
out.mkdir(exist_ok=True)
img.save(out / "sample_invoice.png")

expected = {
    "invoice_number": "NPS-2026-0147",
    "invoice_date": "2026-11-18",
    "due_date": "2026-12-18",
    "currency": "USD",
    "vendor": "Northwind Pixel Studio",
    "customer": "Tidewater Coffee Co.",
    "line_items": [{"description": d_, "quantity": q, "unit_price": p, "amount": round(q * p, 2)}
                   for d_, q, p in ITEMS],
    "subtotal": subtotal,
    "tax": tax,
    "total": total,
}
(out / "sample_invoice.expected.json").write_text(json.dumps(expected, indent=2))
print(f"Wrote samples/sample_invoice.png (total ${total:,.2f})")

# The same picture, but with the metadata an AI image generator attaches to its output
# (IPTC "digital source type" = trainedAlgorithmicMedia, in XMP). Used to demo and test
# the "possible fake" check. It has no .expected.json, so the eval script skips it.
from PIL import PngImagePlugin

XMP = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
    'Iptc4xmpExt:DigitalSourceType="http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"/>'
    "</rdf:RDF></x:xmpmeta>"
)
meta = PngImagePlugin.PngInfo()
meta.add_itxt("XML:com.adobe.xmp", XMP)
img.save(out / "sample_invoice_ai_tagged.png", pnginfo=meta)
print("Wrote samples/sample_invoice_ai_tagged.png (same invoice, metadata marks it as AI-generated)")


# --------------------------------------------------------------------------- salary slip
# A fictional payslip (made-up company and person) with its correct answers.
EARNINGS = [("Basic salary", 4200.00), ("Housing allowance", 900.00), ("Overtime (12 h)", 345.00)]
DEDUCTIONS = [("Income tax", 812.40), ("Pension contribution", 252.00), ("Health insurance", 120.00)]
gross = round(sum(a for _, a in EARNINGS), 2)
total_ded = round(sum(a for _, a in DEDUCTIONS), 2)
net = round(gross - total_ded, 2)

slip = Image.new("RGB", (1240, 1200), "white")
d = ImageDraw.Draw(slip)
d.text((80, 70), "Bluepeak Logistics Ltd", font=big, fill="#234d3a")
d.text((80, 135), "Unit 4, Riverside Park, Leeds LS1 4AP  |  Company No. 09876543", font=small, fill="#333")
d.text((860, 70), "PAYSLIP", font=big, fill="#234d3a")

d.rectangle((80, 200, 1160, 330), outline="#bbb")
rows = [("Employee", "Jordan Lee"), ("Employee ID", "E-10482"), ("Job title", "Warehouse Supervisor")]
for i, (k, v) in enumerate(rows):
    d.text((100, 215 + i * 36), f"{k}:", font=small, fill="#555")
    d.text((280, 215 + i * 36), v, font=small, fill="#000")
rows = [("Pay period", "01/11/2026 - 30/11/2026"), ("Pay date", "28/11/2026"), ("Currency", "USD")]
for i, (k, v) in enumerate(rows):
    d.text((640, 215 + i * 36), f"{k}:", font=small, fill="#555")
    d.text((800, 215 + i * 36), v, font=small, fill="#000")

def table(x, title, items, total_label, total):
    y = 380
    d.rectangle((x, y, x + 520, y + 46), fill="#234d3a")
    d.text((x + 14, y + 10), title, font=med, fill="white")
    d.text((x + 400, y + 10), "Amount", font=med, fill="white")
    y += 64
    for desc, amt in items:
        d.text((x + 14, y), desc, font=small, fill="#000")
        d.text((x + 400, y), f"{amt:,.2f}", font=small, fill="#000")
        y += 44
    d.line((x, y, x + 520, y), fill="#999")
    d.text((x + 14, y + 12), total_label, font=med, fill="#000")
    d.text((x + 400, y + 12), f"{total:,.2f}", font=med, fill="#000")

table(80, "Earnings", EARNINGS, "Gross pay", gross)
table(640, "Deductions", DEDUCTIONS, "Total deductions", total_ded)
d.rectangle((640, 720, 1160, 790), fill="#e8f2ec")
d.text((660, 740), "NET PAY", font=med, fill="#234d3a")
d.text((1000, 740), f"{net:,.2f}", font=med, fill="#234d3a")
d.text((80, 860), "This is a computer-generated payslip. Sample document for testing only.", font=small, fill="#666")

slip.save(out / "sample_salary_slip.png")
(out / "sample_salary_slip.expected.json").write_text(json.dumps({
    "document_type": "salary_slip",
    "employer": "Bluepeak Logistics Ltd",
    "employee": {"name": "Jordan Lee", "employee_id": "E-10482"},
    "pay_period_start": "2026-11-01",
    "pay_period_end": "2026-11-30",
    "pay_date": "2026-11-28",
    "currency": "USD",
    "earnings": [{"description": k, "amount": v} for k, v in EARNINGS],
    "deductions": [{"description": k, "amount": v} for k, v in DEDUCTIONS],
    "gross_pay": gross,
    "total_deductions": total_ded,
    "net_pay": net,
}, indent=2))
print(f"Wrote samples/sample_salary_slip.png (net pay ${net:,.2f})")
