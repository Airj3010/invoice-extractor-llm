"""Offline tests for the fake / AI-made invoice risk signals and the AI label."""

import datetime as dt
import io
import unittest

from PIL import Image, PngImagePlugin

from invoice_extractor.authenticity import assess, metadata_signals
from invoice_extractor.extractor import AI_NOTICE, extracted_by
from invoice_extractor.schema import DocumentReview, Invoice, LineItem, Party

TODAY = dt.date(2026, 12, 20)


def png(text_chunks=None, exif_software=None) -> bytes:
    img = Image.new("RGB", (8, 8), "white")
    info = PngImagePlugin.PngInfo()
    for k, v in (text_chunks or {}).items():
        info.add_text(k, v)
    exif = None
    if exif_software:
        exif = Image.Exif()
        exif[0x0131] = exif_software
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=info, **({"exif": exif} if exif else {}))
    return buf.getvalue()


def pdf(producer: str, body: str = "") -> bytes:
    return (f"%PDF-1.4\n1 0 obj << /Producer ({producer}) >> endobj\n"
            f"2 0 obj << /Length 44 >> stream\nBT ({body}) Tj ET\nendstream endobj\n%%EOF").encode()


def invoice(**kw) -> Invoice:
    base = dict(
        invoice_number="INV-7",
        invoice_date="2026-11-01",
        due_date="2026-12-01",
        vendor=Party(name="Acme", address="1 Main St"),
        customer=Party(name="Bob"),
        line_items=[LineItem(description="Widget", quantity=1, unit_price=10, amount=10)],
        subtotal=10, total=10,
    )
    base.update(kw)
    return Invoice(**base)


NO_CONCERNS = DocumentReview(concerns=[], verdict="no_concerns")


def risk(data, inv=None, review=NO_CONCERNS, warnings=()):
    return assess(data, inv or invoice(), review, list(warnings), today=TODAY)


class MetadataTests(unittest.TestCase):
    def test_clean_image_is_low_risk(self):
        a = risk(png())
        self.assertEqual(a.risk, "low")
        self.assertEqual([s for s in a.signals if s.severity != "info"], [])

    def test_iptc_ai_marker(self):
        xmp = b'<x:xmpmeta><Iptc4xmpExt:DigitalSourceType>http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia</Iptc4xmpExt:DigitalSourceType></x:xmpmeta>'
        data = png() + xmp  # where the bytes sit doesn't matter for this marker
        a = risk(data)
        self.assertEqual(a.risk, "high")
        self.assertIn("created by generative AI", a.signals[0].message)

    def test_iptc_ai_edited_marker(self):
        a = risk(png() + b"compositeWithTrainedAlgorithmicMedia")
        self.assertEqual(a.risk, "high")
        self.assertIn("edited with generative AI", a.signals[0].message)

    def test_stable_diffusion_png_parameters(self):
        a = risk(png({"parameters": "invoice, steps: 30, sampler: Euler a"}))
        self.assertEqual(a.risk, "high")

    def test_generator_name_in_exif_software(self):
        a = risk(png(exif_software="DALL-E 3"))
        self.assertEqual(a.risk, "high")
        self.assertIn("dall-e", a.signals[0].message)

    def test_ordinary_software_is_info_only(self):
        a = risk(png(exif_software="Adobe Photoshop 26.0"))
        self.assertEqual(a.risk, "low")
        self.assertTrue(any("Photoshop" in s.message for s in a.signals))

    def test_pdf_producer(self):
        self.assertEqual(risk(pdf("ChatGPT")).risk, "high")
        self.assertEqual(risk(pdf("Microsoft Word for Microsoft 365")).risk, "low")

    def test_invoice_text_mentioning_ai_is_not_flagged(self):
        # An honest invoice *for* AI services must not be flagged just for naming them.
        self.assertEqual(risk(pdf("LibreOffice", body="OpenAI API usage - Midjourney plan")).risk, "low")

    def test_c2pa_is_reported_as_info(self):
        sigs = metadata_signals(png() + b"jumb...c2pa.claim...")
        self.assertTrue(any("Content Credentials" in s.message and s.severity == "info" for s in sigs))


class ConsistencyAndVisualTests(unittest.TestCase):
    def test_due_before_issue_and_future_date(self):
        a = risk(png(), invoice(invoice_date="2027-03-01", due_date="2027-01-01"))
        msgs = " ".join(s.message for s in a.signals)
        self.assertIn("future", msgs)
        self.assertIn("before the invoice date", msgs)
        self.assertEqual(a.risk, "review")  # consistency alone is capped below "high"

    def test_model_opinion_alone_is_capped_at_review(self):
        review = DocumentReview(concerns=["Logo letters are warped", "Digits in total use a different font",
                                          "Address is not a real street"], verdict="likely_fabricated")
        self.assertEqual(risk(png(), review=review).risk, "review")

    def test_model_opinion_plus_bad_math(self):
        bad_math = ["Line items sum to 9, but subtotal is 10"]
        mild = DocumentReview(concerns=["Garbled text in the header"], verdict="some_concerns")
        self.assertEqual(risk(png(), review=mild, warnings=bad_math).risk, "review")
        strong = DocumentReview(concerns=["Garbled text in the header"], verdict="likely_fabricated")
        self.assertEqual(risk(png(), review=strong, warnings=bad_math).risk, "high")

    def test_concerns_with_no_concerns_verdict_are_info(self):
        review = DocumentReview(concerns=["Slightly blurry scan"], verdict="no_concerns")
        self.assertEqual(risk(png(), review=review).risk, "low")

    def test_missing_contact_is_info_only(self):
        a = risk(png(), invoice(vendor=Party(name="Acme")))
        self.assertEqual(a.risk, "low")

    def test_roundtrip(self):
        from invoice_extractor.authenticity import Authenticity
        a = risk(png(exif_software="Midjourney"))
        self.assertEqual(Authenticity.from_dict(a.to_dict()), a)


class AiLabelTests(unittest.TestCase):
    def test_label(self):
        lab = extracted_by("gemini-x")
        self.assertEqual(lab["method"], "ai")
        self.assertEqual(lab["model"], "gemini-x")
        self.assertEqual(lab["notice"], AI_NOTICE)


if __name__ == "__main__":
    unittest.main()
