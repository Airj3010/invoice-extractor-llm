"""Offline tests for caching, rate limiting, batching, evals and the web API."""

import asyncio
import io
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from google.genai import types
from PIL import Image

from evals.run_eval import score_case
from invoice_extractor import ExtractionError, ExtractionResult, Invoice, LineItem, Party
from invoice_extractor.batch import extract_many
from invoice_extractor.schema import DocumentReview, ModelOutput
from invoice_extractor.cache import ResultStore, cache_key
from invoice_extractor.extractor import NetworkError, sniff_mime
from web.app import client_ip, create_app
from web.ratelimit import RateLimiter
from web.settings import Settings


def png_bytes(color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


def sample_invoice() -> Invoice:
    return Invoice(
        invoice_number="INV-1",
        vendor=Party(name="Acme"),
        customer=Party(name="Bob"),
        line_items=[LineItem(description="Widget", quantity=2, unit_price=5, amount=10)],
        subtotal=10,
        tax=1,
        total=11,
        currency="USD",
    )


def sample_result() -> ExtractionResult:
    return ExtractionResult(invoice=sample_invoice(), warnings=[], input_tokens=5, output_tokens=3)


# ------------------------------------------------------------------ library


class SniffTests(unittest.TestCase):
    def test_types(self):
        self.assertEqual(sniff_mime(b"%PDF-1.7 ..."), "application/pdf")
        self.assertEqual(sniff_mime(png_bytes()), "image/png")
        self.assertEqual(sniff_mime(b"\xff\xd8\xff\xe0...."), "image/jpeg")
        self.assertEqual(sniff_mime(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertEqual(sniff_mime(b"\x00\x00\x00\x18ftypheic...."), "image/heic")

    def test_rejects_disguised_files(self):
        self.assertIsNone(sniff_mime(b"<html><script>alert(1)</script>"))
        self.assertIsNone(sniff_mime(b"MZ\x90\x00 windows exe"))
        self.assertIsNone(sniff_mime(b""))


class CacheTests(unittest.TestCase):
    def test_roundtrip_and_ttl(self):
        store = ResultStore(":memory:", ttl_seconds=60)
        key = cache_key(b"abc", "m")
        self.assertIsNone(store.get(key))
        store.put(key, sample_result())
        got = store.get(key)
        self.assertTrue(got.cached)
        self.assertEqual(got.invoice, sample_invoice())

        store.ttl = 0.0001
        time.sleep(0.01)
        self.assertIsNone(store.get(key))

    def test_key_depends_on_content_and_model(self):
        self.assertNotEqual(cache_key(b"a", "m"), cache_key(b"b", "m"))
        self.assertNotEqual(cache_key(b"a", "m1"), cache_key(b"a", "m2"))

    def test_daily_cap(self):
        store = ResultStore(":memory:")
        self.assertTrue(store.try_reserve_call(2))
        self.assertTrue(store.try_reserve_call(2))
        self.assertFalse(store.try_reserve_call(2))
        self.assertEqual(store.calls_today(), 2)
        self.assertTrue(store.try_reserve_call(0))  # 0 = unlimited

    def test_persists_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "s.sqlite"
            s = ResultStore(path)
            s.put("k", sample_result())
            s.close()
            s2 = ResultStore(path)
            self.assertIsNotNone(s2.get("k"))
            s2.close()


class RateLimiterTests(unittest.TestCase):
    def test_window(self):
        rl = RateLimiter(limit=2, window_seconds=100)
        self.assertIsNone(rl.check("a", now=0))
        self.assertIsNone(rl.check("a", now=1))
        wait = rl.check("a", now=2)
        self.assertIsNotNone(wait)
        self.assertGreater(wait, 90)
        self.assertIsNone(rl.check("b", now=2))  # other clients unaffected
        self.assertIsNone(rl.check("a", now=101))  # first hit expired

    def test_disabled(self):
        rl = RateLimiter(limit=0)
        for _ in range(100):
            self.assertIsNone(rl.check("a"))

    def test_sweep_drops_idle_clients(self):
        rl = RateLimiter(limit=5, window_seconds=10)
        rl.check("a", now=0)
        rl.check("b", now=25)
        self.assertNotIn("a", rl._hits)


class FakeAioModels:
    def __init__(self, fail_names=()):
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self.fail_names = fail_names

    async def generate_content(self, model, contents, config):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.02)
        self.active -= 1
        return SimpleNamespace(
            prompt_feedback=None,
            candidates=[SimpleNamespace(finish_reason=types.FinishReason.STOP)],
            text=ModelOutput(document_type="invoice", invoice=sample_invoice(), document_review=DocumentReview(concerns=[], verdict="no_concerns")).model_dump_json(),
            usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5),
        )


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.files = []
        for i in range(6):
            p = self.dir / f"inv{i}.png"
            p.write_bytes(png_bytes((i * 40, 0, 0)))
            self.files.append(p)

    def tearDown(self):
        self.tmp.cleanup()

    def test_concurrency_cap_order_and_cache(self):
        models = FakeAioModels()
        client = SimpleNamespace(aio=SimpleNamespace(models=models))
        store = ResultStore(":memory:")
        out = asyncio.run(extract_many(self.files, client, model="m", concurrency=2, store=store))
        self.assertEqual([o.path for o in out], self.files)
        self.assertTrue(all(o.result and not o.error for o in out))
        self.assertLessEqual(models.max_active, 2)
        self.assertEqual(models.calls, 6)

        out2 = asyncio.run(extract_many(self.files, client, model="m", concurrency=2, store=store))
        self.assertEqual(models.calls, 6)  # all served from cache
        self.assertTrue(all(o.result.cached for o in out2))

    def test_bad_file_does_not_abort_batch(self):
        bad = self.dir / "fake.png"
        bad.write_bytes(b"not really a png")
        client = SimpleNamespace(aio=SimpleNamespace(models=FakeAioModels()))
        out = asyncio.run(extract_many([self.files[0], bad], client, model="m"))
        self.assertIsNotNone(out[0].result)
        self.assertIn("not a supported file", out[1].error)


class NetworkRetryTests(unittest.TestCase):
    def setUp(self):
        import invoice_extractor.extractor as ex
        self.ex = ex
        self._delays = ex.NETWORK_RETRY_DELAYS
        ex.NETWORK_RETRY_DELAYS = (0, 0)

    def tearDown(self):
        self.ex.NETWORK_RETRY_DELAYS = self._delays

    def flaky_client(self, failures):
        import httpx
        models = FakeAioModels()
        real = models.generate_content
        state = {"left": failures}

        async def generate_content(**kw):
            if state["left"] > 0:
                state["left"] -= 1
                raise httpx.ReadError("connection dropped")
            return await real(**kw)

        models.generate_content = generate_content
        return SimpleNamespace(aio=SimpleNamespace(models=models)), models

    def test_recovers_from_dropped_connection(self):
        client, models = self.flaky_client(failures=2)
        r = asyncio.run(self.ex.extract_invoice_bytes_async(png_bytes(), "a.png", client, "m"))
        self.assertEqual(r.invoice.total, 11)
        self.assertEqual(models.calls, 1)

    def test_gives_up_with_network_error(self):
        client, _ = self.flaky_client(failures=99)
        with self.assertRaises(self.ex.NetworkError):
            asyncio.run(self.ex.extract_invoice_bytes_async(png_bytes(), "a.png", client, "m"))


class EvalScoringTests(unittest.TestCase):
    def test_scoring(self):
        expected = {
            "invoice_number": "inv-1 ",       # case/whitespace-insensitive
            "vendor": "ACME",
            "total": 11.0,
            "currency": "EUR",                 # wrong
            "line_items": [{"description": "Widget", "amount": 10}],
        }
        checks = {name: ok for name, ok, _, _ in score_case(expected, sample_result())}
        self.assertTrue(checks["invoice_number"])
        self.assertTrue(checks["vendor.name"])
        self.assertTrue(checks["total"])
        self.assertFalse(checks["currency"])
        self.assertTrue(checks["line_items.count"])
        self.assertTrue(checks["line_items.amount"])


# ------------------------------------------------------------------ web


class ClientIpTests(unittest.TestCase):
    def req(self, xff=None, peer="10.0.0.1"):
        headers = {"x-forwarded-for": xff} if xff else {}
        return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)

    def test_ignores_forwarded_header_by_default(self):
        self.assertEqual(client_ip(self.req("6.6.6.6"), 0), "10.0.0.1")

    def test_spoofed_entries_are_ignored(self):
        # Client sent "6.6.6.6"; the one trusted proxy appended the real IP 1.2.3.4.
        self.assertEqual(client_ip(self.req("6.6.6.6, 1.2.3.4"), 1), "1.2.3.4")
        self.assertEqual(client_ip(self.req("6.6.6.6, 1.2.3.4, 10.9.9.9"), 2), "1.2.3.4")


class WebTests(unittest.TestCase):
    def make(self, **overrides):
        self.calls = 0

        async def extractor(data, filename):
            self.calls += 1
            if filename == "boom.png":
                raise ExtractionError("model said no")
            if filename == "offline.png":
                raise NetworkError("ReadError")
            if filename == "crash.png":
                raise RuntimeError("secret internal detail")
            return sample_result()

        settings = Settings(data_dir=":memory:", **overrides)
        return TestClient(create_app(settings, extractor=extractor))

    def upload(self, client, data=None, name="inv.png"):
        return client.post("/api/extract", files={"file": (name, data or png_bytes(), "image/png")})

    def test_index_and_security_headers(self):
        with self.make() as c:
            r = c.get("/")
            self.assertEqual(r.status_code, 200)
            self.assertIn("Salary Slip Extractor", r.text)
            self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
            self.assertEqual(c.get("/static/app.js").status_code, 200)
            self.assertEqual(c.get("/healthz").json(), {"ok": True})
            self.assertEqual(c.get("/api/config").json()["max_file_mb"], 10)

    def test_extract_and_cache(self):
        with self.make() as c:
            r = self.upload(c)
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertEqual(body["invoice"]["total"], 11)
            self.assertFalse(body["cached"])
            r2 = self.upload(c)
            self.assertTrue(r2.json()["cached"])
            self.assertEqual(self.calls, 1)

    def test_rejects_non_invoice_files(self):
        with self.make() as c:
            r = self.upload(c, b"<html>hi</html>", "evil.png")
            self.assertEqual(r.status_code, 415)
            self.assertEqual(self.calls, 0)

    def test_size_limit(self):
        with self.make(max_file_mb=1) as c:
            big = b"%PDF-" + b"0" * (2 * 1024 * 1024)
            r = self.upload(c, big, "big.pdf")
            self.assertEqual(r.status_code, 413)
            self.assertEqual(self.calls, 0)

    def test_rate_limit(self):
        with self.make(per_ip_per_hour=2) as c:
            self.assertEqual(self.upload(c).status_code, 200)
            self.assertEqual(self.upload(c).status_code, 200)
            r = self.upload(c)
            self.assertEqual(r.status_code, 429)
            self.assertIn("Retry-After", r.headers)

    def test_daily_cap_skips_cached(self):
        with self.make(daily_cap=1) as c:
            self.assertEqual(self.upload(c, png_bytes((1, 1, 1))).status_code, 200)
            self.assertEqual(self.upload(c, png_bytes((1, 1, 1))).status_code, 200)  # cached: free
            r = self.upload(c, png_bytes((2, 2, 2)))
            self.assertEqual(r.status_code, 503)
            self.assertEqual(self.calls, 1)

    def test_extraction_error_is_generic(self):
        with self.make() as c:
            r = self.upload(c, name="boom.png")
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("model said no", r.text)

    def test_network_error_is_503(self):
        with self.make() as c:
            r = self.upload(c, name="offline.png")
            self.assertEqual(r.status_code, 503)
            self.assertIn("Couldn't reach", r.json()["detail"])

    def test_unexpected_error_is_readable_json(self):
        with self.make() as c:
            r = self.upload(c, name="crash.png")
            self.assertEqual(r.status_code, 500)
            self.assertIn("Something went wrong", r.json()["detail"])
            self.assertNotIn("secret internal detail", r.text)

    def test_debug_ip_endpoint_off_by_default(self):
        with self.make() as c:
            self.assertEqual(c.get("/api/debug/ip").status_code, 404)


if __name__ == "__main__":
    unittest.main()
