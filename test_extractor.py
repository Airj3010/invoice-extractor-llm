"""Offline tests: no API calls are made."""

import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from invoice_extractor import ExtractionError, Invoice, LineItem, Party, extract_invoice, validate
from invoice_extractor.schema import DocumentReview, ModelOutput
from google.genai import types

from invoice_extractor.extractor import OUTPUT_SCHEMA, MAX_INLINE_BYTES, build_part


def make_invoice(**kw):
    base = dict(
        vendor=Party(name="V"),
        customer=Party(name="C"),
        line_items=[
            LineItem(description="a", quantity=2, unit_price=10, amount=20),
            LineItem(description="b", quantity=1, unit_price=5.5, amount=5.5),
        ],
        subtotal=25.5,
        tax=2.04,
        total=27.54,
    )
    base.update(kw)
    return Invoice(**base)


class FakeModels:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def fake_client(invoice, finish_reason=types.FinishReason.STOP, block_reason=None):
    resp = SimpleNamespace(
        prompt_feedback=SimpleNamespace(block_reason=block_reason),
        candidates=[SimpleNamespace(finish_reason=finish_reason)],
        text=ModelOutput(document_type="invoice", invoice=invoice, document_review=DocumentReview(concerns=[], verdict="no_concerns")).model_dump_json() if invoice else None,
        usage_metadata=SimpleNamespace(prompt_token_count=1000, candidates_token_count=200),
    )
    return SimpleNamespace(models=FakeModels(resp))


class ValidateTests(unittest.TestCase):
    def test_consistent_invoice_has_no_warnings(self):
        self.assertEqual(validate(make_invoice()), [])

    def test_line_math_mismatch(self):
        inv = make_invoice(line_items=[LineItem(description="a", quantity=2, unit_price=10, amount=21)],
                           subtotal=21, total=23.04)
        self.assertTrue(any("Line 1" in w for w in validate(inv)))

    def test_total_mismatch(self):
        self.assertTrue(any("total is" in w for w in validate(make_invoice(total=99))))

    def test_discount_and_shipping(self):
        self.assertEqual(validate(make_invoice(discount=5, shipping=3, total=25.54)), [])


class ContentBlockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_png(self):
        p = self.dir / "x.png"
        Image.new("RGB", (10, 10)).save(p)
        self.assertEqual(build_part(p).inline_data.mime_type, "image/png")

    def test_pdf(self):
        p = self.dir / "x.pdf"
        p.write_bytes(b"%PDF-1.4 fake")
        self.assertEqual(build_part(p).inline_data.mime_type, "application/pdf")

    def test_unsupported(self):
        p = self.dir / "x.docx"
        p.write_bytes(b"x")
        with self.assertRaises(ExtractionError):
            build_part(p)

    def test_oversized_image_is_shrunk(self):
        import os
        p = self.dir / "big.png"
        Image.frombytes("RGB", (2600, 2600), os.urandom(2600 * 2600 * 3)).save(p)
        self.assertGreater(p.stat().st_size, MAX_INLINE_BYTES)
        part = build_part(p)
        self.assertLessEqual(len(part.inline_data.data), MAX_INLINE_BYTES)
        self.assertEqual(part.inline_data.mime_type, "image/jpeg")


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.png = Path(self.tmp.name) / "inv.png"
        Image.new("RGB", (10, 10)).save(self.png)

    def tearDown(self):
        self.tmp.cleanup()

    def test_request_shape_and_result(self):
        client = fake_client(make_invoice())
        r = extract_invoice(self.png, client=client, model="gemini-3.5-flash-lite")
        kw = client.models.kwargs
        self.assertEqual(kw["model"], "gemini-3.5-flash-lite")
        self.assertEqual(kw["config"].response_mime_type, "application/json")
        self.assertEqual(kw["config"].response_json_schema, OUTPUT_SCHEMA)
        self.assertEqual(kw["contents"][0].inline_data.mime_type, "image/png")
        self.assertEqual(r.invoice, make_invoice())
        self.assertEqual(r.warnings, [])
        self.assertEqual(r.input_tokens, 1000)

    def test_blocked_raises(self):
        with self.assertRaises(ExtractionError):
            extract_invoice(self.png, client=fake_client(None, block_reason="SAFETY"))

    def test_safety_stop_raises(self):
        with self.assertRaises(ExtractionError):
            extract_invoice(self.png, client=fake_client(None, finish_reason=types.FinishReason.SAFETY))

    def test_max_tokens_raises(self):
        with self.assertRaises(ExtractionError):
            extract_invoice(self.png, client=fake_client(None, finish_reason=types.FinishReason.MAX_TOKENS))


class SchemaTests(unittest.TestCase):
    def test_schema_is_flat(self):
        import json
        self.assertNotIn("$ref", json.dumps(OUTPUT_SCHEMA))
        inv = next(o for o in OUTPUT_SCHEMA["properties"]["invoice"]["anyOf"] if o.get("type") == "object")
        self.assertIn("properties", inv["properties"]["vendor"])
        self.assertEqual(OUTPUT_SCHEMA["properties"]["document_type"]["enum"],
                         ["invoice", "salary_slip", "other"])

    def test_schema_has_required_top_level_fields(self):
        props = Invoice.model_json_schema()["properties"]
        for f in ("invoice_number", "vendor", "line_items", "total", "currency"):
            self.assertIn(f, props)


if __name__ == "__main__":
    unittest.main()
