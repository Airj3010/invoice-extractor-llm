"""Offline tests for salary slip support."""

import asyncio
import datetime as dt
import io
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient
from google.genai import types
from PIL import Image

from evals.run_eval import score_case
from invoice_extractor import (
    ExtractionResult,
    PayItem,
    SalarySlip,
    UnsupportedDocumentError,
    validate_salary_slip,
)
from invoice_extractor.authenticity import assess
from invoice_extractor.extractor import extract_invoice_bytes_async
from invoice_extractor.rows import CSV_COLUMNS, csv_rows
from invoice_extractor.schema import DocumentReview, Employee, Employer, ModelOutput
from web.app import create_app
from web.settings import Settings

TODAY = dt.date(2026, 12, 20)
NO_CONCERNS = DocumentReview(concerns=[], verdict="no_concerns")


def png_bytes(color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


def slip(**kw) -> SalarySlip:
    base = dict(
        employer=Employer(name="Bluepeak Logistics Ltd", address="Leeds"),
        employee=Employee(name="Jordan Lee", employee_id="E-1"),
        pay_period_start="2026-11-01", pay_period_end="2026-11-30", pay_date="2026-11-28",
        currency="USD",
        earnings=[PayItem(description="Basic", amount=4200), PayItem(description="Housing", amount=900)],
        deductions=[PayItem(description="Tax", amount=800), PayItem(description="Pension", amount=250)],
        gross_pay=5100, total_deductions=1050, net_pay=4050,
    )
    base.update(kw)
    return SalarySlip(**base)


def fake_client(output: ModelOutput):
    async def generate_content(**kw):
        return SimpleNamespace(
            prompt_feedback=None,
            candidates=[SimpleNamespace(finish_reason=types.FinishReason.STOP)],
            text=output.model_dump_json(),
            usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5),
        )
    return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))


class SalaryMathTests(unittest.TestCase):
    def test_consistent_slip(self):
        self.assertEqual(validate_salary_slip(slip()), [])

    def test_earnings_dont_match_gross(self):
        w = validate_salary_slip(slip(gross_pay=5000, net_pay=3950))
        self.assertTrue(any("Earnings add up to 5100.00" in x for x in w))

    def test_net_mismatch(self):
        w = validate_salary_slip(slip(net_pay=4500))
        self.assertTrue(any("net pay is 4500.00" in x for x in w))

    def test_missing_total_deductions_uses_sum(self):
        self.assertEqual(validate_salary_slip(slip(total_deductions=None)), [])


class SalaryAuthenticityTests(unittest.TestCase):
    def risk(self, s, warnings=()):
        return assess(png_bytes(), s, NO_CONCERNS, list(warnings), today=TODAY)

    def test_normal_slip_is_low_risk(self):
        a = self.risk(slip())
        self.assertEqual(a.risk, "low")
        # Invoice-only checks must not fire on a payslip.
        self.assertFalse(any("invoice" in s.message.lower() for s in a.signals))

    def test_period_backwards_and_future_pay_date(self):
        a = self.risk(slip(pay_period_start="2026-12-01", pay_period_end="2026-11-01", pay_date="2027-02-01"))
        msgs = " ".join(s.message for s in a.signals)
        self.assertIn("ends", msgs)
        self.assertIn("future", msgs)
        self.assertEqual(a.risk, "review")

    def test_net_above_gross(self):
        a = self.risk(slip(net_pay=6000))
        self.assertTrue(any("higher than gross" in s.message for s in a.signals))


class SalaryExtractionTests(unittest.TestCase):
    def test_salary_slip_result(self):
        out = ModelOutput(document_type="salary_slip", salary_slip=slip(), document_review=NO_CONCERNS)
        r = asyncio.run(extract_invoice_bytes_async(png_bytes(), "p.png", fake_client(out), "m"))
        self.assertEqual(r.document_type, "salary_slip")
        self.assertIsNone(r.invoice)
        self.assertEqual(r.document.net_pay, 4050)
        self.assertEqual(r.warnings, [])
        self.assertEqual(ExtractionResult.from_dict(r.to_dict()).salary_slip, r.salary_slip)

    def test_other_documents_are_rejected(self):
        out = ModelOutput(document_type="other", document_review=NO_CONCERNS)
        with self.assertRaises(UnsupportedDocumentError):
            asyncio.run(extract_invoice_bytes_async(png_bytes(), "menu.png", fake_client(out), "m"))

    def test_csv_rows(self):
        r = ExtractionResult(document_type="salary_slip", salary_slip=slip())
        rows = list(csv_rows("p.png", r))
        self.assertEqual(len(rows), 4)  # 2 earnings + 2 deductions
        self.assertTrue(all(len(row) == len(CSV_COLUMNS) for row in rows))
        self.assertEqual([row[8] for row in rows], ["earning", "earning", "deduction", "deduction"])
        self.assertEqual(rows[0][13], 4050)  # document_total = net pay

    def test_eval_scoring(self):
        r = ExtractionResult(document_type="salary_slip", salary_slip=slip())
        expected = {"document_type": "salary_slip", "employer": "bluepeak logistics ltd",
                    "employee": {"employee_id": "E-1"}, "net_pay": 4050,
                    "deductions": [{"description": "Tax", "amount": 800}, {"description": "Pension", "amount": 250}]}
        checks = {n: ok for n, ok, _, _ in score_case(expected, r)}
        self.assertTrue(all(checks.values()), checks)


class SalaryWebTests(unittest.TestCase):
    def test_salary_slips_are_never_cached(self):
        calls = {"n": 0}

        async def extractor(data, filename):
            calls["n"] += 1
            return ExtractionResult(document_type="salary_slip", salary_slip=slip(), model="m")

        with TestClient(create_app(Settings(data_dir=":memory:"), extractor=extractor)) as c:
            for _ in range(2):
                r = c.post("/api/extract", files={"file": ("p.png", png_bytes(), "image/png")})
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                self.assertEqual(body["document_type"], "salary_slip")
                self.assertFalse(body["cached"])
            self.assertEqual(calls["n"], 2)

    def test_other_document_message(self):
        async def extractor(data, filename):
            raise UnsupportedDocumentError("nope")

        with TestClient(create_app(Settings(data_dir=":memory:"), extractor=extractor)) as c:
            r = c.post("/api/extract", files={"file": ("menu.png", png_bytes(), "image/png")})
            self.assertEqual(r.status_code, 422)
            self.assertIn("invoice or a salary slip", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
