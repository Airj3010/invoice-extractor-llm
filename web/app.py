"""Public web app: upload an invoice or salary slip, get structured data back.

Run locally:  uvicorn web.app:app --reload
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Awaitable, Callable, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from google.genai import errors as genai_errors

from invoice_extractor.cache import ResultStore, cache_key
from invoice_extractor.extractor import (
    ExtractionError,
    ExtractionResult,
    NetworkError,
    UnsupportedDocumentError,
    UnsupportedFileError,
    extract_invoice_bytes_async,
    extracted_by,
    make_client,
    sniff_mime,
)

from .ratelimit import RateLimiter
from .settings import Settings

log = logging.getLogger("invoice_web")
STATIC = Path(__file__).parent / "static"

Extractor = Callable[[bytes, str], Awaitable[ExtractionResult]]

# Multipart framing adds a little on top of the file itself.
MULTIPART_OVERHEAD = 64 * 1024

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def client_ip(request: Request, trusted_hops: int) -> str:
    """The visitor's IP. Behind N trusted proxies, read it from X-Forwarded-For."""
    direct = request.client.host if request.client else "unknown"
    if trusted_hops <= 0:
        return direct
    chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    # Each trusted proxy appends the address it received the request from, so the
    # real client is `trusted_hops` entries from the right. Entries further left
    # can be forged by the client and are ignored.
    if len(chain) >= trusted_hops:
        return chain[-trusted_hops]
    return direct


def create_app(settings: Optional[Settings] = None, extractor: Optional[Extractor] = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal extractor
        if extractor is None:
            client = make_client()  # fails fast at startup if no API key is configured

            async def extractor(data: bytes, filename: str) -> ExtractionResult:  # noqa: F811
                return await extract_invoice_bytes_async(data, filename, client, settings.model)

        app.state.extract = extractor
        app.state.store = ResultStore(
            ":memory:" if settings.data_dir == ":memory:" else Path(settings.data_dir) / "store.sqlite",
            ttl_seconds=settings.cache_ttl_hours * 3600,
        )
        app.state.store.purge_expired()
        app.state.limiter = RateLimiter(settings.per_ip_per_hour)
        app.state.slots = asyncio.Semaphore(max(1, settings.max_concurrent))
        log.info("Invoice extractor ready (model=%s)", settings.model)
        yield
        app.state.store.close()

    app = FastAPI(title="Invoice Extractor", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings

    @app.middleware("http")
    async def guard(request: Request, call_next):
        response = None
        if request.method == "POST" and request.url.path == "/api/extract":
            # Reject oversized uploads before the body is read or spooled to disk.
            length = request.headers.get("content-length")
            if length is None:
                response = _error(411, "Upload size is required (Content-Length).")
            elif not length.isdigit() or int(length) > settings.max_file_bytes + MULTIPART_OVERHEAD:
                response = _error(413, f"File is too large (max {settings.max_file_mb} MB).")
        if response is None:
            response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    if os.environ.get("SHOW_IP_DEBUG") == "1":
        # Temporary helper for setting TRUSTED_PROXY_HOPS after deploying: open
        # /api/debug/ip and pick the value that makes `seen_as` your real IP.
        # Turn it off again (unset SHOW_IP_DEBUG) once configured.
        @app.get("/api/debug/ip")
        async def debug_ip(request: Request):
            return {
                "direct_peer": request.client.host if request.client else None,
                "x_forwarded_for": request.headers.get("x-forwarded-for"),
                "trusted_proxy_hops": settings.trusted_proxy_hops,
                "seen_as": client_ip(request, settings.trusted_proxy_hops),
            }

    @app.get("/api/config")
    async def config():
        return {
            "max_file_mb": settings.max_file_mb,
            "per_ip_per_hour": settings.per_ip_per_hour,
            "cache_ttl_hours": settings.cache_ttl_hours,
            "accept": ".pdf,.png,.jpg,.jpeg,.webp,.heic,.heif",
        }

    @app.post("/api/extract")
    async def extract(request: Request, file: UploadFile = File(...)):
        state = request.app.state
        name = (file.filename or "upload")[:200]

        wait = state.limiter.check(client_ip(request, settings.trusted_proxy_hops))
        if wait is not None:
            raise HTTPException(
                429,
                f"Too many uploads. Try again in {max(1, wait // 60)} min.",
                headers={"Retry-After": str(wait)},
            )

        data = await file.read(settings.max_file_bytes + 1)
        if len(data) > settings.max_file_bytes:
            raise HTTPException(413, f"File is too large (max {settings.max_file_mb} MB).")
        mime = sniff_mime(data)
        if mime is None:
            raise HTTPException(415, "Unsupported file. Upload a PDF, PNG, JPG, WEBP or HEIC.")

        key = cache_key(data, settings.model)
        cached = state.store.get(key)
        if cached:
            return _ok(name, cached)

        if not state.store.try_reserve_call(settings.daily_cap):
            raise HTTPException(503, "The site has reached today's processing limit. Try again tomorrow.")

        try:
            async with state.slots:
                result = await asyncio.wait_for(state.extract(data, name), settings.timeout_seconds)
        except UnsupportedFileError as e:
            raise HTTPException(415, str(e))
        except UnsupportedDocumentError:
            raise HTTPException(422, "This doesn't look like an invoice or a salary slip.")
        except NetworkError as e:
            log.error("Network error talking to Gemini: %s", e.__cause__ or e)
            raise HTTPException(503, "Couldn't reach the AI service. Try again in a moment.")
        except ExtractionError as e:
            log.warning("Extraction failed (%s, %d bytes): %s", mime, len(data), e)
            raise HTTPException(422, "Couldn't read this document. Try a clearer scan or photo.")
        except asyncio.TimeoutError:
            log.warning("Extraction timed out (%s, %d bytes)", mime, len(data))
            raise HTTPException(504, "Processing took too long. Try a smaller or clearer file.")
        except genai_errors.APIError as e:
            log.error("Gemini API error %s: %s", getattr(e, "code", "?"), e)
            raise HTTPException(502, "The AI service is busy or unavailable. Try again shortly.")
        except Exception:
            # Safety net: never answer with a bare crash; details go to the server log only.
            log.exception("Unexpected error during extraction (%s, %d bytes)", mime, len(data))
            raise HTTPException(500, "Something went wrong on our side. Try again.")

        # Salary slips are personal data: never keep them on the server, even briefly.
        if result.document_type != "salary_slip":
            state.store.put(key, result)
        return _ok(name, result)

    return app


def _ok(name: str, r: ExtractionResult) -> dict:
    return {
        "filename": name,
        "document_type": r.document_type,
        "invoice": r.invoice.model_dump() if r.invoice else None,
        "salary_slip": r.salary_slip.model_dump() if r.salary_slip else None,
        "warnings": r.warnings,
        "authenticity": r.authenticity.to_dict() if r.authenticity else None,
        "extracted_by": extracted_by(r.model),
        "cached": r.cached,
    }


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status)


def _make_default_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()


app = _make_default_app()
